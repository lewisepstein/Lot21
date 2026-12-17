"""
Gemini balance: an ESTIMATE of the client's remaining Google credit.

An admin enters the real balance from Google AI Studio (Agent Settings > Gemini Balance).
Every Gemini call Lottie makes is priced from the token counts Google returns with the reply
and stored in gemini_usage. Remaining = last entered balance - cost of calls since then.

Not counted: usage outside Lottie (e.g. AI Studio testing), Google Search grounding fees
(5,000 free requests a month), and price changes Google makes that are not in PRICES below.
Re-enter the balance from AI Studio now and then to correct the drift.
"""
from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Any, Dict, List, Optional

from service_utils.db_utils.pg_db import PostgresDB
from service_utils.log_management import get_logger

logger = get_logger(__name__)

# USD per 1M tokens from ai.google.dev/gemini-api/docs/pricing (paid tier, checked 11 Dec 2026):
# (valid from, (input, cached input, text output incl. thinking, image output))
PRICES = {
    "gemini-3.8-flash": [
        (date(2026, 1, 1), (0.75, 0.075, 3.75, 0.0)),
        (date(2027, 1, 1), (1.50, 0.15, 7.50, 0.0)),  # Google's announced price rise
    ],
    # Cached input price is not published for this model: charged at the input price
    "gemini-nano-banana-2.1": [
        (date(2026, 1, 1), (1.50, 1.50, 7.50, 30.00)),
    ],
}
# Models without a published price (e.g. the backup model) are charged at this one's rates
DEFAULT_PRICE_MODEL = "gemini-3.8-flash"
LOW_BALANCE_USD = Decimal("5.00")


def _rates(model: str, on: date):
    table = PRICES.get(model) or PRICES[DEFAULT_PRICE_MODEL]
    return [r for start, r in table if start <= on][-1]


# Tokens Google counts for one 1K image (Nano Banana 2.1 pricing page)
TOKENS_PER_IMAGE = 1120


def usage_cost(model: str, usage: Any, on: date, images: int = 0) -> Dict[str, Any]:
    """Token counts and cost of one reply, from the usage_metadata Google returned."""
    def n(name):
        return getattr(usage, name, None) or 0

    prompt = n("prompt_token_count") + n("tool_use_prompt_token_count")
    cached = n("cached_content_token_count")
    image_out = sum(
        (d.token_count or 0)
        for d in (getattr(usage, "candidates_tokens_details", None) or [])
        if str(getattr(d, "modality", "")).endswith("IMAGE")
    )
    if images and not image_out:
        # No per-modality breakdown: price the images as image tokens, not text
        image_out = min(n("candidates_token_count"), images * TOKENS_PER_IMAGE)
    text_out = max(n("candidates_token_count") - image_out, 0) + n("thoughts_token_count")
    rate_in, rate_cached, rate_out, rate_img = _rates(model, on)
    cost = (
        max(prompt - cached, 0) * rate_in + cached * rate_cached
        + text_out * rate_out + image_out * rate_img
    ) / 1_000_000
    return {
        "prompt_tokens": prompt,
        "cached_tokens": cached,
        "output_tokens": text_out,
        "image_tokens": image_out,
        "cost_usd": Decimal(str(round(cost, 6))),
    }


def record_usage(model: str, response: Any) -> None:
    """Store the cost of one Gemini reply. Never raises: billing must not break a reply."""
    try:
        usage = getattr(response, "usage_metadata", None)
        if not usage:
            return
        images = sum(
            1
            for c in (getattr(response, "candidates", None) or [])
            for p in (getattr(getattr(c, "content", None), "parts", None) or [])
            if (getattr(getattr(p, "inline_data", None), "mime_type", None) or "").startswith("image/")
        )
        row = usage_cost(model, usage, datetime.now(timezone.utc).date(), images)
        PostgresDB().create("gemini_usage", {"model": model, "images": images, **row})
    except Exception as e:
        logger.warning(f"Could not record Gemini usage for {model}: {e}")


def track_usage(client):
    """Make every client.models.generate_content call record its cost. Returns the client."""
    if client is None:
        return client
    original = client.models.generate_content

    def generate_content(*args, **kwargs):
        response = original(*args, **kwargs)
        record_usage(str(kwargs.get("model") or (args[0] if args else "")), response)
        return response

    client.models.generate_content = generate_content
    return client


def set_balance(balance_usd: Decimal, set_by: str) -> None:
    """Start counting down from a balance read from Google AI Studio."""
    if balance_usd < 0:
        raise ValueError("Balance cannot be negative.")
    PostgresDB().create("gemini_balance", {"balance_usd": balance_usd, "set_by": set_by})


def balance_summary(recent: int = 25) -> Dict[str, Any]:
    """Everything the Gemini Balance page shows."""
    db = PostgresDB()
    latest = db.read("gemini_balance", order_by=[("id", False)], limit=1)
    if not latest:
        return {"balance": None}
    start = latest[0]
    since = start["set_on"]
    totals = db.execute_raw_sql(
        """SELECT COALESCE(SUM(cost_usd), 0) AS spent, COUNT(*) AS calls,
                  COALESCE(SUM(images), 0) AS images,
                  COALESCE(SUM(cost_usd) FILTER (WHERE created_on >= date_trunc('day', now())), 0) AS today
           FROM gemini_usage WHERE created_on >= :since""",
        {"since": since},
    )[0]
    by_model = db.execute_raw_sql(
        """SELECT model, COUNT(*) AS calls, COALESCE(SUM(images), 0) AS images,
                  SUM(cost_usd) AS cost
           FROM gemini_usage WHERE created_on >= :since GROUP BY model ORDER BY cost DESC""",
        {"since": since},
    )
    rows: List[Dict[str, Any]] = db.read(
        "gemini_usage", conditions={"created_on__gte": since},
        order_by=[("id", False)], limit=recent,
    )
    # Times shown as UTC whatever the database session time zone is
    since_utc = since.astimezone(timezone.utc)
    for r in rows:
        r["created_on"] = r["created_on"].astimezone(timezone.utc)
    # Balance left after each call, newest first
    remaining = start["balance_usd"] - totals.spent
    left = remaining
    for r in rows:
        r["balance_after"] = left
        left += r["cost_usd"]
    return {
        "balance": start["balance_usd"],
        "set_on": since_utc,
        "set_by": start["set_by"],
        "spent": totals.spent,
        "today": totals.today,
        "calls": totals.calls,
        "images": totals.images,
        "remaining": remaining,
        "low": remaining <= LOW_BALANCE_USD,
        "low_threshold": LOW_BALANCE_USD,
        "by_model": by_model,
        "recent": rows,
    }
