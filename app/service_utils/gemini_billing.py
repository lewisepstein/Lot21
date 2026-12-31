"""
Gemini balance: an ESTIMATE of the client's remaining Google credit.

An admin enters the real balance from Google AI Studio (Agent Settings > Gemini Balance).
Every Gemini call Lottie makes is priced from the token counts Google returns with the reply
and stored in gemini_usage. Remaining = last entered balance - cost of calls since then.

Not counted: usage outside Lottie (e.g. AI Studio testing), Google Search grounding fees
(5,000 free requests a month), and price changes Google makes that are not in PRICES below.
Re-enter the balance from AI Studio now and then to correct the drift.
"""
import functools
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from datetime import date, datetime, timedelta, timezone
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


# Which Lottie feature is calling Gemini, and the start of the user's request.
# Set with usage_label() around a feature; every call inside is stored with it.
_label: ContextVar = ContextVar("gemini_usage_label", default=(None, None))


@contextmanager
def usage_label(feature: str, prompt: Optional[str] = None):
    """Tag the Gemini calls made inside this block. Without prompt, keeps the outer one."""
    outer_prompt = _label.get()[1]
    text = " ".join(str(prompt or "").replace("\x00", "").split())[:200] or outer_prompt
    token = _label.set((feature, text))
    try:
        yield
    finally:
        _label.reset(token)


def labelled(feature: str):
    """Decorator: tag every Gemini call the function makes with this feature."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            with usage_label(feature):
                return fn(*args, **kwargs)
        return wrapper
    return deco


def in_context(fn):
    """fn bound to the current label, for running in a thread pool (threads lose it)."""
    ctx = copy_context()
    return lambda *a, **k: ctx.run(fn, *a, **k)


# Share of this request's input the old setup would have sent (see optimised())
_baseline_share: ContextVar = ContextVar("gemini_baseline_share", default=None)


@contextmanager
def optimised(share: float):
    """Calls inside used Lottie's cost optimisations; without them the input would
    have been `share` of its size. Stored so the Usage Review can show the saving."""
    token = _baseline_share.set(max(0.0, min(share, 1.0)))
    try:
        yield
    finally:
        _baseline_share.reset(token)


def _label_fields() -> Dict[str, Any]:
    feature, prompt = _label.get()
    return {"feature": feature, "prompt": prompt}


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
        share = _baseline_share.get()
        baseline = None if share is None else round(row["prompt_tokens"] * share)
        PostgresDB().create("gemini_usage", {
            "model": model, "images": images, **row, **_label_fields(), "baseline_prompt_tokens": baseline,
        })
    except Exception as e:
        logger.warning(f"Could not record Gemini usage for {model}: {e}")


CACHE_FEATURE = "Free Form long-chat cache"

# Explicit cache storage, USD per 1M tokens per hour (aistudio.google.com/docs/pricing, 31 Dec 2026)
CACHE_STORAGE_PRICES = {
    "gemini-3.8-flash": [(date(2026, 1, 1), 0.50), (date(2027, 1, 1), 1.00)],
}


def record_cache_cost(model: str, tokens: int, ttl_seconds: int) -> None:
    """Store the cost of creating a Gemini cache: its tokens at the input price (Google
    does not say whether creation is billed, so assume it is) plus storage for the TTL."""
    try:
        today = datetime.now(timezone.utc).date()
        table = CACHE_STORAGE_PRICES.get(model) or CACHE_STORAGE_PRICES[DEFAULT_PRICE_MODEL]
        storage = [r for start, r in table if start <= today][-1]
        cost = tokens * (_rates(model, today)[0] + storage * ttl_seconds / 3600) / 1_000_000
        PostgresDB().create("gemini_usage", {
            "model": f"{model} (cache)", "prompt_tokens": tokens, "cached_tokens": 0,
            "output_tokens": 0, "image_tokens": 0, "images": 0,
            "cost_usd": Decimal(str(round(cost, 6))),
            **_label_fields(), "feature": CACHE_FEATURE,
            "baseline_prompt_tokens": 0,  # a cache fee would not exist without the optimisation
        })
    except Exception as e:
        logger.warning(f"Could not record Gemini cache cost for {model}: {e}")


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
        """SELECT COALESCE(SUM(cost_usd), 0) AS spent,
                  COUNT(*) FILTER (WHERE model NOT LIKE '%(cache)') AS calls,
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


# --- Usage Review page: where the credit goes, worked out live on every visit ---

PERIODS = {
    "today": "Today (UTC)", "7": "Last 7 days", "30": "Last 30 days",
    "balance": "Since balance entered", "all": "All time",
}
# Calls stored before features were tracked are grouped by what they produced
_FEATURE_SQL = """COALESCE(feature, CASE
    WHEN model LIKE '%(cache)' THEN 'Free Form long-chat cache'
    WHEN images > 0 OR model LIKE '%banana%' THEN 'Images (before feature tracking)'
    ELSE 'Text (before feature tracking)' END)"""


def _period_start(db: PostgresDB, period: str) -> Optional[datetime]:
    now = datetime.now(timezone.utc)
    if period == "today":
        return now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period in ("7", "30"):
        return now - timedelta(days=int(period))
    if period == "balance":
        latest = db.read("gemini_balance", order_by=[("id", False)], limit=1)
        return latest[0]["set_on"] if latest else None
    return None


def _summarise(db: PostgresDB, since: datetime, until: datetime, costliest: int = 15) -> Dict[str, Any]:
    """Cost by feature and by day, with and without optimisation, for since <= time < until."""
    groups = db.execute_raw_sql(
        f"""SELECT {_FEATURE_SQL} AS feature, model,
                   (created_on AT TIME ZONE 'UTC')::date AS day,
                   baseline_prompt_tokens IS NOT NULL AS optimised,
                   COUNT(*) AS calls, COALESCE(SUM(images), 0) AS images,
                   COALESCE(SUM(prompt_tokens), 0) AS prompt, COALESCE(SUM(cached_tokens), 0) AS cached,
                   COALESCE(SUM(output_tokens), 0) AS output, COALESCE(SUM(image_tokens), 0) AS image_tokens,
                   COALESCE(SUM(COALESCE(baseline_prompt_tokens, prompt_tokens)), 0) AS base_prompt,
                   COALESCE(SUM(cost_usd), 0) AS cost
            FROM gemini_usage WHERE created_on >= :since AND created_on < :until GROUP BY 1, 2, 3, 4""",
        {"since": since, "until": until},
    )
    features: Dict[str, Dict[str, Any]] = {}
    days: Dict[date, Dict[str, Any]] = {}
    for g in groups:
        f = features.setdefault(g.feature, {
            "feature": g.feature, "calls": 0, "images": 0, "prompt": 0, "cached": 0, "output": 0,
            "cost": 0.0, "input_cost": 0.0, "output_cost": 0.0, "image_cost": 0.0, "baseline": 0.0,
        })
        cost = float(g.cost)
        is_cache = g.feature == CACHE_FEATURE
        baseline = 0.0  # a cache fee would not exist without the optimisation
        if is_cache:
            f["input_cost"] += cost  # the cache's own creation and storage fees
        else:
            rate_in, rate_cached, rate_out, rate_img = _rates(g.model, g.day)
            f["input_cost"] += ((g.prompt - g.cached) * rate_in + g.cached * rate_cached) / 1_000_000
            f["output_cost"] += g.output * rate_out / 1_000_000
            f["image_cost"] += g.image_tokens * rate_img / 1_000_000
            # Without optimisation: the old setup's input at the full price, no cache.
            # Requests Lottie did not optimise cost the same either way (any automatic
            # Google discount applied to the old setup too).
            baseline = (
                (g.base_prompt * rate_in + g.output * rate_out + g.image_tokens * rate_img) / 1_000_000
                if g.optimised else cost
            )
            f["calls"] += g.calls
        for k in ("images", "prompt", "cached", "output"):
            f[k] += getattr(g, k)
        f["cost"] += cost
        f["baseline"] += baseline
        d = days.setdefault(g.day, {"day": g.day, "calls": 0, "images": 0, "cost": 0.0, "baseline": 0.0})
        d["calls"] += 0 if is_cache else g.calls
        d["images"] += g.images
        d["cost"] += cost
        d["baseline"] += baseline

    total = sum(f["cost"] for f in features.values())
    rows = sorted(features.values(), key=lambda f: -f["cost"])
    for f in rows:
        f["share"] = 100 * f["cost"] / total if total else 0
        n = f["calls"] or 1
        f["avg_cost"], f["avg_in"], f["avg_out"] = f["cost"] / n, f["prompt"] // n, f["output"] // n
        f["cached_pct"] = 100 * f["cached"] / f["prompt"] if f["prompt"] else 0
        f["saved"] = f["baseline"] - f["cost"]
    daily = sorted(days.values(), key=lambda d: d["day"])
    top_day = max(daily, key=lambda d: d["cost"], default=None)
    for d in daily:
        d["bar"] = 100 * d["cost"] / top_day["cost"] if top_day and top_day["cost"] else 0
        d["saved"] = d["baseline"] - d["cost"]
    baseline_total = sum(f["baseline"] for f in rows)
    calls = sum(f["calls"] for f in rows)
    top = db.execute_raw_sql(
        f"""SELECT created_on, {_FEATURE_SQL} AS feature, prompt, prompt_tokens, cached_tokens,
                   output_tokens, images, cost_usd
            FROM gemini_usage WHERE created_on >= :since AND created_on < :until AND model NOT LIKE '%(cache)'
            ORDER BY cost_usd DESC LIMIT :n""",
        {"since": since, "until": until, "n": costliest},
    ) if costliest else []
    return {
        "total": total, "calls": calls, "images": sum(f["images"] for f in rows),
        "avg_cost": total / calls if calls else 0,
        "baseline": baseline_total, "saved": baseline_total - total,
        "cache_fees": features.get(CACHE_FEATURE, {}).get("cost", 0.0),
        "saved_pct": 100 * (baseline_total - total) / baseline_total if baseline_total else 0,
        "features": rows, "daily": daily, "top_day": top_day,
        "costliest": [{**r._asdict(), "created_on": r.created_on.astimezone(timezone.utc)} for r in top],
    }


# Figures compared with the previous period on the page and in the monthly summary
_COMPARED = ("total", "calls", "images", "avg_cost", "saved")


def _change(cur: float, prev: float) -> Optional[float]:
    """Percentage change; None when there is nothing to compare with."""
    return 100 * (cur - prev) / abs(prev) if prev else None


def _compare(cur: Dict[str, Any], prev: Dict[str, Any], label: str) -> None:
    """Add the change on the previous period to each figure and feature of cur."""
    cur["prev"], cur["prev_label"] = prev, label
    cur["change"] = {k: _change(cur[k], prev[k]) for k in _COMPARED}
    before = {f["feature"]: f["cost"] for f in prev["features"]}
    for f in cur["features"]:
        f["prev_cost"] = before.get(f["feature"], 0.0)
        f["change"] = _change(f["cost"], f["prev_cost"])
    # Feature whose cost moved most, for the findings
    moves = [(f["feature"], f["cost"] - before.get(f["feature"], 0.0)) for f in cur["features"]]
    moves += [(name, -cost) for name, cost in before.items() if name not in {f["feature"] for f in cur["features"]}]
    cur["biggest_move"] = max(moves, key=lambda m: abs(m[1]), default=None)


def usage_review(period: str = "30") -> Dict[str, Any]:
    """The Usage Review page: cost by feature, by day, costliest requests, what drives the
    cost, the saving from optimisation, and the change on the previous period."""
    period = period if period in PERIODS else "30"
    db = PostgresDB()
    now = datetime.now(timezone.utc)
    start = _period_start(db, period)
    since = start or datetime(2000, 1, 1, tzinfo=timezone.utc)
    u = _summarise(db, since, now)
    # Same length of time just before; "today" is compared with yesterday up to this time
    if period in ("today", "7", "30"):
        step = timedelta(days=1) if period == "today" else now - since
        label = {"today": "yesterday at this time", "7": "the previous 7 days", "30": "the previous 30 days"}[period]
        _compare(u, _summarise(db, since - step, now - step, costliest=0), label)
    u.update({
        "period": period, "periods": PERIODS, "no_balance": period == "balance" and start is None,
        "since": start.astimezone(timezone.utc) if start else None, "updated": now,
        "months": available_months(db),
    })
    u["insights"] = _insights(u)
    return u


def available_months(db: Optional[PostgresDB] = None) -> List[Dict[str, str]]:
    """Months with any Gemini usage, newest first: {"key": "2026-12", "label": "December 2026"}."""
    rows = (db or PostgresDB()).execute_raw_sql(
        """SELECT DISTINCT to_char(created_on AT TIME ZONE 'UTC', 'YYYY-MM') AS month
           FROM gemini_usage ORDER BY 1 DESC"""
    )
    return [{"key": r.month, "label": datetime.strptime(r.month, "%Y-%m").strftime("%B %Y")} for r in rows]


def monthly_summary(month: str) -> Dict[str, Any]:
    """One calendar month (YYYY-MM, UTC), compared with the month before."""
    first = datetime.strptime(month, "%Y-%m").replace(tzinfo=timezone.utc)
    nxt = (first + timedelta(days=32)).replace(day=1)
    prev_first = (first - timedelta(days=1)).replace(day=1)
    now = datetime.now(timezone.utc)
    db = PostgresDB()
    partial = first <= now < nxt
    until = now if partial else nxt
    m = _summarise(db, first, until, costliest=10)
    if partial:  # month so far: compare with the same stretch of the previous month
        prev_until = min(prev_first + (until - first), first)
        last = prev_until - timedelta(seconds=1)
        label = f"1–{last.day} {prev_first.strftime('%B %Y')}"
    else:
        prev_until, label = first, prev_first.strftime("%B %Y")
    _compare(m, _summarise(db, prev_first, prev_until, costliest=0), label)
    m.update({
        "month": first.strftime("%B %Y"), "month_key": month, "partial": partial,
        "until": until, "generated": now,
    })
    m["insights"] = _insights(m)
    return m


def _insights(u: Dict[str, Any]) -> List[str]:
    """Plain-language findings worked out from the figures."""
    rows, total, baseline_total = u["features"], u["total"], u["baseline"]
    cache_fees, top_day = u["cache_fees"], u["top_day"]
    if not total:
        return []
    out = []
    change = (u.get("change") or {}).get("total")
    if change is not None:
        line = f"Spending is {'up' if change >= 0 else 'down'} {abs(change):.0f}% compared with {u['prev_label']}"
        name, delta = u.get("biggest_move") or (None, 0)
        if name and abs(delta) >= 0.0005:
            line += f", mostly from {name} ({'+' if delta >= 0 else '-'}${abs(delta):.3f})"
        out.append(line + ".")
    top = rows[0]
    out.append(f"{top['feature']} uses the most credit: {top['share']:.0f}% of the total.")
    for f in rows[:4]:
        if f["feature"] == CACHE_FEATURE or f["calls"] < 3 or not f["cost"]:
            continue
        written = (f["output_cost"] + f["image_cost"]) / f["cost"]
        if f["image_cost"] / f["cost"] > 0.6:
            out.append(f"{f['feature']}: about ${f['image_cost'] / max(f['images'], 1):.3f} per image; "
                       "images are most of its cost.")
        elif written > 0.6:
            out.append(f"{f['feature']}: {written:.0%} of its cost is what the AI writes (reply and thinking), "
                       "so longer replies cost more than longer prompts.")
        elif written < 0.4:
            out.append(f"{f['feature']}: {1 - written:.0%} of its cost is the text sent to the AI "
                       "(instructions, chat history, documents), so it costs less when less is sent.")
    saved = baseline_total - total
    if abs(saved) >= 0.0005:
        out.append(f"Without Lottie's cost optimisations this would have cost about ${baseline_total:.3f}; "
                   f"it cost ${total:.3f} (including ${cache_fees:.3f} of cache fees): "
                   + (f"{saved / baseline_total:.0%} saved." if saved > 0 else f"${-saved:.3f} more."))
    if top_day and len(rows) and top_day["cost"]:
        out.append(f"Busiest day by cost: {top_day['day'].strftime('%d %b %Y')} (${top_day['cost']:.3f}).")
    return out
