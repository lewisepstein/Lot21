from datetime import date
from decimal import Decimal
from types import SimpleNamespace as NS

from service_utils import gemini_billing as gb


def _usage(prompt=1000, out=500, thoughts=0, cached=0, image_tokens=0):
    details = [NS(modality="MediaModality.IMAGE", token_count=image_tokens)] if image_tokens else []
    return NS(prompt_token_count=prompt, candidates_token_count=out + image_tokens,
              thoughts_token_count=thoughts, cached_content_token_count=cached,
              tool_use_prompt_token_count=0, candidates_tokens_details=details)


def test_text_cost_and_price_rise():
    u = _usage(prompt=1_000_000, out=1_000_000, thoughts=0)
    assert gb.usage_cost("gemini-3.8-flash", u, date(2026, 12, 15))["cost_usd"] == Decimal("4.5")   # 0.75 + 3.75
    assert gb.usage_cost("gemini-3.8-flash", u, date(2027, 1, 1))["cost_usd"] == Decimal("9.0")     # 1.50 + 7.50


def test_thinking_and_cache():
    u = _usage(prompt=1_000_000, out=0, thoughts=1_000_000, cached=400_000)
    row = gb.usage_cost("gemini-3.8-flash", u, date(2026, 12, 15))
    # 600k input * 0.75 + 400k cached * 0.075 + 1M thinking * 3.75
    assert row["cost_usd"] == Decimal("4.23") and row["output_tokens"] == 1_000_000


def test_image_tokens_priced_once_at_image_rate():
    # One 1K image = 1120 image tokens = $0.0336; plus a little text in and out
    u = _usage(prompt=200, out=10, image_tokens=1120)
    row = gb.usage_cost("gemini-nano-banana-2.1", u, date(2026, 12, 15))
    assert row["image_tokens"] == 1120 and row["output_tokens"] == 10
    assert row["cost_usd"] == Decimal("0.033975")   # 200*1.5 + 10*7.5 + 1120*30, per 1M


def test_unknown_model_uses_default_price():
    u = _usage(prompt=1_000_000, out=0)
    assert gb.usage_cost("gemini-3.5-flash", u, date(2026, 12, 15))["cost_usd"] == Decimal("0.75")


def test_record_usage_never_raises(monkeypatch):
    class BrokenDB:
        def create(self, *a, **k):
            raise RuntimeError("table missing")
    monkeypatch.setattr(gb, "PostgresDB", BrokenDB)
    gb.record_usage("gemini-3.8-flash", NS(usage_metadata=_usage(), candidates=[]))  # no exception
    gb.record_usage("gemini-3.8-flash", None)


def test_track_usage_records_and_returns_reply(monkeypatch):
    seen = []
    monkeypatch.setattr(gb, "record_usage", lambda model, resp: seen.append((model, resp)))
    reply = NS(text="hi")
    client = NS(models=NS(generate_content=lambda **kw: reply))
    gb.track_usage(client)
    assert client.models.generate_content(model="gemini-3.8-flash", contents="x") is reply
    assert seen == [("gemini-3.8-flash", reply)]
    assert gb.track_usage(None) is None


def test_set_balance_route():
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    import main
    c = TestClient(main.app)
    assert c.post("/user/gemini-balance", json={"balance_usd": "10"}, follow_redirects=False).status_code == 302
    user = (True, 200, "ok", {"email": "t@example.com"})
    with patch("auth_module.auth_utils.verify_session_auth", return_value=user), \
         patch("service_utils.gemini_billing.set_balance") as sb:
        r = c.post("/user/gemini-balance", json={"balance_usd": "42.50"}, cookies={"session_token": "x"})
        assert r.status_code == 200 and sb.call_args.args == (Decimal("42.50"), "t@example.com")
        assert c.post("/user/gemini-balance", json={"balance_usd": "-5"}, cookies={"session_token": "x"}).status_code == 422


def test_images_without_modality_breakdown_still_priced_as_images():
    u = NS(prompt_token_count=200, candidates_token_count=1130, thoughts_token_count=0,
           cached_content_token_count=0, tool_use_prompt_token_count=0, candidates_tokens_details=None)
    row = gb.usage_cost("gemini-nano-banana-2.1", u, date(2026, 12, 15), images=1)
    assert row["image_tokens"] == 1120 and row["output_tokens"] == 10


def test_image_part_without_mime_type_is_still_recorded(monkeypatch):
    stored = []
    monkeypatch.setattr(gb, "PostgresDB", lambda: NS(create=lambda table, data: stored.append(data)))
    part = NS(inline_data=NS(mime_type=None))
    gb.record_usage("gemini-nano-banana-2.1", NS(usage_metadata=_usage(), candidates=[NS(content=NS(parts=[part]))]))
    assert len(stored) == 1 and stored[0]["images"] == 0


def test_cache_cost_is_creation_plus_storage(monkeypatch):
    stored = []
    monkeypatch.setattr(gb, "PostgresDB", lambda: NS(create=lambda table, data: stored.append(data)))
    gb.record_cache_cost("gemini-3.8-flash", 1_000_000, 900)
    rate_in = gb._rates("gemini-3.8-flash", date.today())[0]
    storage = 1.00 if date.today() >= date(2027, 1, 1) else 0.50
    assert stored[0]["cost_usd"] == Decimal(str(round(rate_in + storage / 4, 6)))
    assert stored[0]["model"] == "gemini-3.8-flash (cache)"
