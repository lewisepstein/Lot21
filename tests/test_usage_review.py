"""Usage Review: every Gemini call is stored with the Lottie feature that made it,
and the page works out cost by feature, by day and what drives it, live."""
import threading
from collections import namedtuple
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from types import SimpleNamespace as NS

from service_utils import gemini_billing as gb


def _usage():
    return NS(prompt_token_count=1000, cached_content_token_count=0, candidates_token_count=100,
              thoughts_token_count=0, tool_use_prompt_token_count=0, candidates_tokens_details=None)


def _store(monkeypatch):
    stored = []
    monkeypatch.setattr(gb, "PostgresDB", lambda: NS(create=lambda table, data: stored.append(data)))
    return stored


def test_calls_are_stored_with_feature_and_prompt(monkeypatch):
    stored = _store(monkeypatch)
    reply = NS(usage_metadata=_usage(), candidates=[])
    gb.record_usage("gemini-3.8-flash", reply)
    with gb.usage_label("Free Form chat", "Write a  long\nreport " + "x" * 300):
        gb.record_usage("gemini-3.8-flash", reply)
        with gb.usage_label("Free Form image"):  # inner feature keeps the user's request
            gb.record_usage("gemini-3.8-flash", reply)
    assert stored[0]["feature"] is None and stored[0]["prompt"] is None
    assert stored[1]["feature"] == "Free Form chat"
    assert stored[1]["prompt"].startswith("Write a long report x") and len(stored[1]["prompt"]) == 200
    assert stored[2]["feature"] == "Free Form image" and stored[2]["prompt"] == stored[1]["prompt"]


def test_label_survives_thread_pools_and_decorator(monkeypatch):
    stored = _store(monkeypatch)
    reply = NS(usage_metadata=_usage(), candidates=[])

    @gb.labelled("Lot21 AI web search")
    def search():
        gb.record_usage("gemini-3.8-flash", reply)

    with gb.usage_label("Lot21 AI draft", "Solar farms in Kenya"):
        t = threading.Thread(target=gb.in_context(search))
        t.start(); t.join()
    assert stored[0]["feature"] == "Lot21 AI web search"
    assert stored[0]["prompt"] == "Solar farms in Kenya"


def test_cache_cost_is_stored_as_its_own_feature(monkeypatch):
    stored = _store(monkeypatch)
    with gb.usage_label("Free Form chat", "hello"):
        gb.record_cache_cost("gemini-3.8-flash", 8000, 900)
    assert stored[0]["feature"] == gb.CACHE_FEATURE and stored[0]["prompt"] == "hello"


Group = namedtuple("Group", "feature model day optimised calls images prompt cached output image_tokens base_prompt cost")
Top = namedtuple("Top", "created_on feature prompt prompt_tokens cached_tokens output_tokens images cost_usd")


TOP = [Top(datetime(2026, 12, 20, 9, tzinfo=timezone.utc), "Lot21 AI draft", "Big <b>report</b>", 9000, 0, 6000, 0,
           Decimal("0.03"))]


def _fake_db(monkeypatch, groups, previous=()):
    """groups for the asked period; previous for the period before it (the later of two ranges asked)."""
    ranges = []

    def sql(query, params=None):
        if "DISTINCT to_char" in query:
            return [NS(month="2026-12"), NS(month="2026-11")]
        if "GROUP BY" in query:
            ranges.append((params["since"], params["until"]))
            return groups if len(ranges) == 1 else list(previous)
        return TOP
    monkeypatch.setattr(gb, "PostgresDB", lambda: NS(execute_raw_sql=sql, read=lambda *a, **k: []))
    return ranges


def _review(monkeypatch, groups, period="30", previous=()):
    _fake_db(monkeypatch, groups, previous)
    return gb.usage_review(period)


def test_review_splits_cost_by_feature_and_source(monkeypatch):
    day = date(2026, 12, 20)
    groups = [
        # 10 chat replies: 100k tokens in (80k cached), 10k out
        # without optimisation the old setup would have sent 70k tokens in
        Group("Free Form chat", "gemini-3.8-flash", day, True, 10, 0, 100_000, 80_000, 10_000, 0, 70_000,
              Decimal(str((20_000 * 0.75 + 80_000 * 0.075 + 10_000 * 3.75) / 1e6))),
        Group(gb.CACHE_FEATURE, "gemini-3.8-flash (cache)", day, True, 2, 0, 16_000, 0, 0, 0, 0, Decimal("0.0136")),
        # 4 images
        Group("Free Form image", "gemini-nano-banana-2.1", day, False, 4, 4, 400, 0, 0, 4480, 400,
              Decimal(str((400 * 1.5 + 4480 * 30) / 1e6))),
    ]
    u = _review(monkeypatch, groups)
    f = {r["feature"]: r for r in u["features"]}
    chat = f["Free Form chat"]
    assert round(chat["input_cost"], 6) == round((20_000 * 0.75 + 80_000 * 0.075) / 1e6, 6)
    assert round(chat["output_cost"], 6) == round(10_000 * 3.75 / 1e6, 6)
    assert chat["cached_pct"] == 80 and chat["avg_in"] == 10_000 and chat["calls"] == 10
    assert f[gb.CACHE_FEATURE]["calls"] == 0  # fees, not requests
    assert u["calls"] == 14 and u["images"] == 4
    # chat without optimisation: 70k in at full price + same output
    assert round(chat["baseline"], 6) == round((70_000 * 0.75 + 10_000 * 3.75) / 1e6, 6)
    assert f[gb.CACHE_FEATURE]["baseline"] == 0 and f[gb.CACHE_FEATURE]["saved"] == -0.0136
    assert round(f["Free Form image"]["saved"], 9) == 0  # images: no optimisation
    assert round(u["saved"], 6) == round(u["baseline"] - u["total"], 6)
    assert round(u["saved"], 6) == round(chat["baseline"] - chat["cost"] - 0.0136, 6)
    assert 0 < u["saved_pct"] < 100
    assert round(u["daily"][0]["saved"], 6) == round(u["saved"], 6)
    assert round(sum(r["share"] for r in u["features"])) == 100
    assert u["features"][0]["feature"] == "Free Form image"  # most expensive first
    text = " ".join(u["insights"])
    assert "Free Form image uses the most credit" in text and "per image" in text
    assert u["costliest"][0]["prompt"] == "Big <b>report</b>"
    assert u["daily"][0]["bar"] == 100


def test_review_uses_new_prices_from_2027(monkeypatch):
    groups = [Group("Lot21 AI draft", "gemini-3.8-flash", date(2027, 1, 5), False, 3, 0, 3000, 0, 3000, 0, 3000, Decimal("0.027"))]
    u = _review(monkeypatch, groups, period="all")
    row = u["features"][0]
    assert round(row["input_cost"], 6) == round(3000 * 1.50 / 1e6, 6)
    assert round(row["output_cost"], 6) == round(3000 * 7.50 / 1e6, 6)
    assert any("what the AI writes" in line for line in u["insights"])


def test_review_with_no_usage_and_bad_period(monkeypatch):
    u = _review(monkeypatch, [], period="nonsense")
    assert u["period"] == "30" and u["total"] == 0 and u["insights"] == [] and u["features"] == []
    assert u["saved"] == 0 and u["saved_pct"] == 0 and not u["no_balance"]


def test_since_balance_without_a_balance_says_so(monkeypatch):
    u = _review(monkeypatch, [], period="balance")
    assert u["no_balance"] and u["since"] is None


def test_usage_review_page():
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    import main
    c = TestClient(main.app)
    assert c.get("/user/usage-review", follow_redirects=False).status_code == 302  # login needed
    user = (True, 200, "ok", {"email": "t@example.com"})
    fake = {
        "period": "7", "periods": gb.PERIODS, "since": datetime(2026, 12, 24, tzinfo=timezone.utc),
        "updated": datetime(2026, 12, 31, 12, tzinfo=timezone.utc), "total": 0.5, "calls": 20, "images": 2,
        "avg_cost": 0.025, "baseline": 0.8, "saved": 0.3, "saved_pct": 37.5, "cache_fees": 0.01, "no_balance": False,
        "features": [{"feature": "Free Form chat", "calls": 20, "cost": 0.5, "share": 100.0, "avg_cost": 0.025,
                      "avg_in": 9000, "avg_out": 500, "cached_pct": 80.0, "input_cost": 0.2,
                      "output_cost": 0.3, "image_cost": 0.0, "images": 2, "baseline": 0.8, "saved": 0.3,
                      "prev_cost": 0.4, "change": 25.0}],
        "daily": [{"day": date(2026, 12, 30), "calls": 20, "images": 2, "cost": 0.5, "bar": 100,
                   "baseline": 0.8, "saved": 0.3}],
        "top_day": None, "insights": ["Free Form chat uses the most credit: 100% of the total."],
        "prev": {"total": 0.4}, "prev_label": "the previous 7 days",
        "change": {"total": 25.0, "calls": -10.0, "images": None, "avg_cost": 38.9, "saved": 50.0},
        "months": [{"key": "2026-12", "label": "December 2026"}],
        "costliest": [{"created_on": datetime(2026, 12, 30, 10, tzinfo=timezone.utc), "feature": "Free Form chat",
                       "prompt": "Summarise <b>this</b>", "prompt_tokens": 9000, "cached_tokens": 0,
                       "output_tokens": 500, "images": 0, "cost_usd": Decimal("0.02")}],
    }
    with patch("auth_module.auth_utils.verify_session_auth", return_value=user), \
         patch("service_utils.gemini_billing.usage_review", return_value=fake) as ur:
        r = c.get("/user/usage-review?period=7", cookies={"session_token": "x"})
    assert r.status_code == 200 and ur.call_args.args == ("7",)
    for text in ("Cost by feature", "Free Form chat", "uses the most credit", "Most expensive requests",
                 "Cost with and without optimisation", "$0.800", "$0.300", "38%",
                 "+25% vs the previous 7 days", "-10% vs the previous 7 days", "+50% vs the previous 7 days",
                 'action="/user/usage-review/monthly"', '<option value="2026-12">December 2026</option>'):
        assert text in r.text
    assert "<b>this</b>" not in r.text  # user text is escaped


def test_optimised_calls_store_the_baseline_input(monkeypatch):
    stored = _store(monkeypatch)
    reply = NS(usage_metadata=_usage(), candidates=[])  # 1000 tokens in
    gb.record_usage("gemini-3.8-flash", reply)
    with gb.optimised(0.7):
        gb.record_usage("gemini-3.8-flash", reply)
    gb.record_cache_cost("gemini-3.8-flash", 8000, 900)
    assert stored[0]["baseline_prompt_tokens"] is None  # not optimised: same as sent
    assert stored[1]["baseline_prompt_tokens"] == 700
    assert stored[2]["baseline_prompt_tokens"] == 0  # cache fee: would not exist


def test_every_stored_field_is_a_real_column(monkeypatch):
    # record_usage never raises, so a wrong column name would silently lose rows
    from models.gemini_billing import GeminiUsage
    columns = set(GeminiUsage.__table__.columns.keys())
    stored = _store(monkeypatch)
    with gb.usage_label("Free Form chat", "hi"), gb.optimised(0.5):
        gb.record_usage("gemini-3.8-flash", NS(usage_metadata=_usage(), candidates=[]))
        gb.record_cache_cost("gemini-3.8-flash", 5000, 900)
    for row in stored:
        assert set(row) <= columns, set(row) - columns


def test_migration_adds_the_same_columns():
    import re
    from pathlib import Path
    from models.gemini_billing import GeminiUsage
    text = Path(__file__).parents[1].joinpath(
        "app/alembic/versions/f3b8d2e6a1c4_add_feature_and_prompt_to_gemini_usage.py").read_text()
    added = set(re.findall(r"add_column\('gemini_usage', sa\.Column\('(\w+)'", text))
    assert added == {"feature", "prompt", "baseline_prompt_tokens"}
    assert added <= set(GeminiUsage.__table__.columns.keys())



def _chat(day, cost, calls=10):
    return Group("Free Form chat", "gemini-3.8-flash", day, False, calls, 0, 10_000 * calls, 0, 500 * calls, 0, 10_000 * calls,
                 Decimal(str(cost)))


def test_change_on_the_previous_period(monkeypatch):
    day = date(2026, 12, 28)
    image = Group("Free Form image", "gemini-nano-banana-2.1", day, False, 2, 2, 200, 0, 0, 2240, 200, Decimal("0.0675"))
    u = _review(monkeypatch, [_chat(day, 0.12), image], period="7", previous=[_chat(day, 0.10, calls=8)])
    assert u["prev_label"] == "the previous 7 days"
    assert round(u["change"]["total"]) == round(100 * (0.1875 - 0.10) / 0.10)
    assert round(u["change"]["calls"]) == 50  # 12 requests vs 8
    assert u["change"]["images"] is None  # none before: nothing to compare with
    f = {r["feature"]: r for r in u["features"]}
    assert round(f["Free Form chat"]["change"]) == 20 and f["Free Form chat"]["prev_cost"] == 0.10
    assert f["Free Form image"]["change"] is None
    assert u["insights"][0].startswith(
        "Spending is up 88% compared with the previous 7 days, mostly from Free Form image (+$0.068)")


def test_previous_period_is_the_same_length_just_before(monkeypatch):
    for period in ("7", "30", "today"):
        ranges = _fake_db(monkeypatch, [])
        gb.usage_review(period)
        (since, until), (p_since, p_until) = ranges
        step = timedelta(days=1) if period == "today" else until - since
        assert p_since == since - step and p_until == until - step
    ranges = _fake_db(monkeypatch, [])
    u = gb.usage_review("all")
    assert len(ranges) == 1 and "prev" not in u  # no comparison for all time


def test_monthly_summary_ranges(monkeypatch):
    ranges = _fake_db(monkeypatch, [_chat(date(2026, 11, 3), 0.2)], previous=[_chat(date(2026, 10, 3), 0.1)])
    m = gb.monthly_summary("2026-11")
    utc = timezone.utc
    assert ranges == [(datetime(2026, 11, 1, tzinfo=utc), datetime(2026, 12, 1, tzinfo=utc)),
                      (datetime(2026, 10, 1, tzinfo=utc), datetime(2026, 11, 1, tzinfo=utc))]
    assert m["month"] == "November 2026" and m["prev_label"] == "October 2026" and not m["partial"]
    assert round(m["change"]["total"]) == 100
    ranges = _fake_db(monkeypatch, [])
    m = gb.monthly_summary("2027-01")  # January compares with December of the year before
    assert ranges[1][0] == datetime(2026, 12, 1, tzinfo=utc) and m["prev_label"] == "December 2026"


def test_monthly_summary_pdf(monkeypatch):
    import io
    import pdfplumber
    from service_utils import usage_report
    _fake_db(monkeypatch, [_chat(date(2026, 11, 3), 0.2)], previous=[_chat(date(2026, 10, 3), 0.1)])
    pdf = usage_report.monthly_summary_pdf("2026-11")
    assert pdf.startswith(b"%PDF")
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        text = " ".join(p.extract_text() for p in doc.pages)
    for part in ("Lottie Gemini usage: November 2026", "Key figures", "October 2026", "+100%",
                 "Cost with and without optimisation", "Cost by feature", "Free Form chat",
                 "Most expensive requests", "Big <b>report</b>", "Spending is up 100% compared with October 2026"):
        assert part in text, part


def test_monthly_pdf_route():
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    import main
    c = TestClient(main.app)
    assert c.get("/user/usage-review/monthly?month=2026-12", follow_redirects=False).status_code == 302
    user = (True, 200, "ok", {"email": "t@example.com"})
    with patch("auth_module.auth_utils.verify_session_auth", return_value=user), \
         patch("service_utils.usage_report.monthly_summary_pdf", return_value=b"%PDF-1.4 x") as make:
        r = c.get("/user/usage-review/monthly?month=2026-12", cookies={"session_token": "x"})
        assert r.status_code == 200 and r.content == b"%PDF-1.4 x" and make.call_args.args == ("2026-12",)
        assert r.headers["content-type"] == "application/pdf"
        assert 'attachment; filename="Lottie_usage_summary_2026-12.pdf"' == r.headers["content-disposition"]
        for bad in ("2026-13", "12-2026", "../etc", "", "2099-01"):  # 2099: future month
            assert c.get(f"/user/usage-review/monthly?month={bad}", cookies={"session_token": "x"}).status_code == 422



def test_change_on_a_negative_previous_value_has_the_right_sign():
    assert gb._change(0.02, -0.01) == 300  # saving went from -$0.01 to +$0.02: up, not down
    assert gb._change(-0.02, 0.01) == -300
    assert gb._change(5, 0) is None



def test_requests_lottie_did_not_optimise_count_no_saving(monkeypatch):
    # Google's own automatic discount (80k cached) applied to the previous setup too
    day = date(2026, 12, 20)
    cost = (20_000 * 0.75 + 80_000 * 0.075 + 1000 * 3.75) / 1e6
    plain = Group("Lot21 AI draft", "gemini-3.8-flash", day, False, 5, 0, 100_000, 80_000, 1000, 0, 100_000,
                  Decimal(str(cost)))
    u = _review(monkeypatch, [plain])
    assert round(u["saved"], 9) == 0 and round(u["baseline"], 6) == round(cost, 6)


def test_current_month_compares_with_the_same_days_of_last_month(monkeypatch):
    now = datetime.now(timezone.utc)
    ranges = _fake_db(monkeypatch, [])
    m = gb.monthly_summary(now.strftime("%Y-%m"))
    (since, until), (p_since, p_until) = ranges
    assert m["partial"] and since.day == 1 and p_since.day == 1 and p_since < since
    assert p_until - p_since == min(until - since, since - p_since)  # same stretch, never past month end
    assert m["prev_label"].startswith("1–")


def test_nul_characters_are_dropped_from_the_prompt(monkeypatch):
    stored = _store(monkeypatch)
    with gb.usage_label("Lot21 AI draft", "solar\x00 farms"):
        gb.record_usage("gemini-3.8-flash", NS(usage_metadata=_usage(), candidates=[]))
    assert stored[0]["prompt"] == "solar farms"


def test_monthly_pdf_route_before_database_update():
    from unittest.mock import patch
    from fastapi.testclient import TestClient
    import main
    c = TestClient(main.app)
    user = (True, 200, "ok", {"email": "t@example.com"})
    with patch("auth_module.auth_utils.verify_session_auth", return_value=user), \
         patch("service_utils.usage_report.monthly_summary_pdf", side_effect=RuntimeError("column feature does not exist")):
        r = c.get("/user/usage-review/monthly?month=2026-12", cookies={"session_token": "x"})
    assert r.status_code == 503 and "alembic upgrade" in r.text
