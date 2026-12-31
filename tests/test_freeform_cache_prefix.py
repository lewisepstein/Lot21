"""Long Free Form chats keep the start of each request identical between turns and
read it from a Gemini cache; short chats and any cache failure send in full."""
import hashlib
import types
from datetime import datetime, timedelta, timezone

import pytest


@pytest.fixture
def ff(monkeypatch):
    import freeform_module.freeform_utils as fu

    calls = []
    search = {"facts": ""}
    monkeypatch.setattr(fu, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(fu, "fetch_web_context", lambda msg: (search["facts"], []))
    from service_utils import gemini_billing as gb
    shares = []

    def fake(content, generation_config, system_instruction=None, cache_prefix=None, fallback_text=None, **_):
        shares.append(gb._baseline_share.get())
        calls.append((system_instruction, content, cache_prefix))
        fu.fallbacks.append(fallback_text)
        return types.SimpleNamespace(text="ok")
    monkeypatch.setattr(fu, "generate_with_model_fallback", fake)
    fu.shares = shares
    fu.fallbacks = []
    return fu, calls, search


def chat(n, size=10):
    return [
        {"role": "USER" if i % 2 == 0 else "ASSISTANT", "content": f"m{i} " + "x" * size}
        for i in range(n)
    ]


LONG = 3500  # 10 messages of this size pass the cache minimum


def history_part(prompt):
    return prompt.rsplit("\n\nUser: next", 1)[0]


def test_web_search_rule_stays_in_the_system_instruction(ff):
    # Same place and wording as before the cache change
    fu, calls, search = ff
    fu.generate_ai_response("next", chat(4), mode="text")
    search["facts"] = "- Fact A"
    fu.generate_ai_response("next", chat(4), mode="text")
    assert "do NOT have live internet" in calls[0][0]
    assert "do NOT have live internet" not in calls[1][0]
    assert "live internet" not in calls[0][1]


@pytest.mark.parametrize("n", [11, 12, 15, 18, 21, 25])
def test_long_chat_start_stays_the_same_on_the_next_turn(ff, n):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(n, LONG), mode="text")
    fu.generate_ai_response("next", chat(n + 1, LONG), mode="text")
    if (n + 1) % 10:  # the window only moves on to a new block every 10 messages
        assert history_part(calls[1][1]).startswith(history_part(calls[0][1]))
        assert calls[0][2] == calls[1][2]


@pytest.mark.parametrize("n", [10, 11, 19, 27])
def test_long_chat_caches_the_first_ten_messages_of_the_window(ff, n):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(n, LONG), mode="text")
    _, prompt, prefix = calls[0]
    start = (n - 10) // 10 * 10
    assert prefix.startswith(("User: " if start % 2 == 0 else "Assistant: ") + f"m{start} ")
    assert prefix.count(": m") == 10
    assert prompt.startswith(prefix + "\n\n")


@pytest.mark.parametrize("n", [3, 10, 11, 19, 20, 27, 40])
@pytest.mark.parametrize("size", [10, LONG])
def test_last_ten_messages_are_always_sent(ff, n, size):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(n, size), mode="text")
    prompt = calls[0][1]
    for i in range(max(0, n - 10), n):
        assert f"m{i} " in prompt
    assert prompt.count(": m") <= 19


@pytest.mark.parametrize("n", [11, 15, 19])
def test_short_chat_sends_only_the_last_ten_and_no_cache(ff, n):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(n), mode="text")
    _, prompt, prefix = calls[0]
    assert f"m{n - 10} " in prompt and f"m{n - 11} " not in prompt
    assert prefix is None


def test_stored_images_do_not_count_as_long_text(ff):
    fu, calls, _ = ff
    history = chat(15)
    history[3] = {"role": "ASSISTANT", "content": "data:image/png;base64," + "A" * 50_000}
    fu.generate_ai_response("next", history, mode="text")
    assert "m4 " not in calls[0][1]  # still the plain last 10
    assert calls[0][2] is None


def test_oversized_history_drops_oldest_not_newest(ff):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(10, size=55_000), mode="text")
    _, prompt, prefix = calls[0]
    assert "m9 " in prompt and "m8 " in prompt
    assert "m0 " not in prompt
    assert prefix is None  # a trimmed block is not cached


# --- the Gemini cache itself -------------------------------------------------

class FakeClient:
    def __init__(self, existing=(), fail_create=False):
        self.existing, self.fail_create = list(existing), fail_create
        self.created, self.sent = [], []
        self.caches = types.SimpleNamespace(list=lambda: self.existing, create=self._create)
        self.models = types.SimpleNamespace(generate_content=self._generate)

    def _create(self, model, config):
        if self.fail_create:
            raise RuntimeError("too small")
        self.created.append(config)
        return types.SimpleNamespace(
            name="cachedContents/new", usage_metadata=types.SimpleNamespace(total_token_count=5000)
        )

    def _generate(self, model, contents, config):
        self.sent.append((contents, config))
        return types.SimpleNamespace(text="reply")


@pytest.fixture
def wrapper(monkeypatch):
    import freeform_module.freeform_utils as fu

    costs = []
    monkeypatch.setattr(fu, "record_cache_cost", lambda *a: costs.append(a))

    def use(client):
        monkeypatch.setattr(fu, "text_client", client)
        return fu, costs
    return use


PREFIX, REST = "User: old", "User: new"


def cache_key(fu):
    return hashlib.sha256(f"{fu.FREEFORM_MODEL_ID}\nSYS\n{PREFIX}".encode()).hexdigest()[:64]


def test_cached_request_sends_only_the_rest(wrapper):
    client = FakeClient()
    fu, costs = wrapper(client)
    fu.generate_with_model_fallback(PREFIX + "\n\n" + REST, {"temperature": 0.9}, "SYS", cache_prefix=PREFIX)
    assert client.created[0].system_instruction == "SYS"
    assert client.created[0].contents == [PREFIX]
    contents, config = client.sent[0]
    assert contents == [REST]
    assert config.cached_content == "cachedContents/new" and config.system_instruction is None
    assert config.temperature == 0.9
    assert len(costs) == 1 and costs[0][1] == 5000


def test_live_cache_is_reused_not_recreated(wrapper):
    client = FakeClient()
    fu, costs = wrapper(client)
    client.existing = [types.SimpleNamespace(
        name="cachedContents/old", display_name=cache_key(fu),
        expire_time=datetime.now(timezone.utc) + timedelta(minutes=10),
    )]
    fu.generate_with_model_fallback(PREFIX + "\n\n" + REST, {}, "SYS", cache_prefix=PREFIX)
    assert not client.created and not costs
    assert client.sent[0][1].cached_content == "cachedContents/old"


def test_cache_about_to_expire_is_not_used(wrapper):
    client = FakeClient()
    fu, _ = wrapper(client)
    client.existing = [types.SimpleNamespace(
        name="cachedContents/old", display_name=cache_key(fu),
        expire_time=datetime.now(timezone.utc) + timedelta(seconds=10),
    )]
    fu.generate_with_model_fallback(PREFIX + "\n\n" + REST, {}, "SYS", cache_prefix=PREFIX)
    assert client.sent[0][1].cached_content == "cachedContents/new"


def test_cache_failure_sends_the_full_request(wrapper):
    client = FakeClient(fail_create=True)
    fu, costs = wrapper(client)
    full = PREFIX + "\n\n" + REST
    fu.generate_with_model_fallback(full, {}, "SYS", cache_prefix=PREFIX)
    contents, config = client.sent[0]
    assert contents == full and config.system_instruction == "SYS"
    assert not config.cached_content and not costs


def test_images_still_go_with_a_cached_request(wrapper):
    client = FakeClient()
    fu, _ = wrapper(client)
    image = {"mime_type": "image/png", "data": b"png"}
    fu.generate_with_model_fallback([PREFIX + "\n\n" + REST, image], {}, "SYS", cache_prefix=PREFIX)
    contents, _ = client.sent[0]
    assert contents[0] == REST and len(contents) == 2


def test_no_prefix_means_no_cache_calls(wrapper):
    client = FakeClient(fail_create=True)
    fu, _ = wrapper(client)
    fu.generate_with_model_fallback("User: hi", {}, "SYS")
    assert client.sent[0][0] == "User: hi" and not client.created


def test_huge_long_chat_falls_back_to_plain_last_ten(ff):
    # The longer window would not fit whole, so it could not be cached: no extra cost
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(15, size=45_000), mode="text")
    _, prompt, prefix = calls[0]
    assert "m5 " in prompt and "m14 " in prompt and "m4 " not in prompt
    assert prefix is None


@pytest.mark.parametrize("n", [10, 15, 19])
def test_long_chat_records_what_the_old_setup_would_have_sent(ff, n):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(n, LONG), mode="text")
    system, prompt, _ = calls[0]
    extra = len(range((n - 10) // 10 * 10, n)) - 10  # messages beyond the newest 10
    old_chars = len(prompt) + len(system) - extra * (len("User: m0 ") + LONG + 2)
    assert abs(fu.shares[0] - old_chars / (len(prompt) + len(system))) < 0.01
    if extra == 0:
        assert fu.shares[0] == 1


def test_short_chat_is_not_marked_optimised(ff):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(5), mode="text")
    assert fu.shares[0] is None


@pytest.mark.parametrize("n", [3, 7, 9])
def test_long_text_in_under_ten_messages_is_not_cached(ff, n):
    # The first block is still changing every turn: a cache would never be reused
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(n, 12_000), mode="text")
    assert calls[0][2] is None and fu.shares[0] is None


@pytest.mark.parametrize("n", [11, 15, 19])
def test_fallback_is_the_previous_setups_request(ff, n):
    fu, calls, _ = ff
    fu.generate_ai_response("next", chat(n, LONG), mode="text")
    plain = fu.fallbacks[0]
    for i in range(n - 10, n):
        assert f"m{i} " in plain
    assert f"m{n - 11} " not in plain  # only the last 10, as before
    assert calls[0][1].endswith(plain)


def test_cache_unavailable_sends_the_plain_request_with_no_saving(wrapper):
    from service_utils import gemini_billing as gb
    client = FakeClient(fail_create=True)
    seen = []
    orig = client._generate

    def generate(model, contents, config):
        seen.append(gb._baseline_share.get())
        return orig(model, contents, config)
    client.models.generate_content = generate
    fu, _ = wrapper(client)
    with gb.optimised(0.6):
        fu.generate_with_model_fallback(PREFIX + "\n\n" + REST, {}, "SYS", cache_prefix=PREFIX, fallback_text=REST)
    contents, config = client.sent[0]
    assert contents == REST and config.system_instruction == "SYS"
    assert seen == [1.0]  # previous setup's request: costs the same, no saving recorded


def test_failed_cached_request_falls_back_to_plain(wrapper):
    client = FakeClient()
    calls = {"n": 0}
    orig = client._generate

    def generate(model, contents, config):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("cache expired")
        return orig(model, contents, config)
    client.models.generate_content = generate
    fu, _ = wrapper(client)
    fu.generate_with_model_fallback(PREFIX + "\n\n" + REST, {}, "SYS", cache_prefix=PREFIX, fallback_text=REST)
    assert client.sent[-1][0] == REST


# --- only when it is cheaper than the previous setup ---------------------------

DOC = "User: " + "report " * 6000  # a long document pasted at the start
SMALL = "Assistant: short answer"


def test_cache_not_made_when_the_old_request_was_much_smaller(wrapper):
    # Pasted report already outside the old last 10: caching it would cost more
    client = FakeClient()
    fu, costs = wrapper(client)
    full = DOC + "\n\n" + REST
    fu.generate_with_model_fallback(full, {}, "SYS", cache_prefix=DOC, fallback_text=SMALL, cache_turns=5)
    assert not client.created and not costs
    assert client.sent[0][0] == SMALL  # the previous setup's request, unchanged


def test_cache_made_when_the_old_request_sent_the_same_text(wrapper):
    client = FakeClient()
    fu, costs = wrapper(client)
    full = DOC + "\n\n" + REST
    fu.generate_with_model_fallback(full, {}, "SYS", cache_prefix=DOC, fallback_text=full, cache_turns=5)
    assert client.created and client.sent[0][1].cached_content == "cachedContents/new"


def test_last_turn_reuses_a_live_cache_but_does_not_make_one(wrapper):
    # Reading is cheaper than the old request, a new cache for one turn is not
    client = FakeClient()
    fu, _ = wrapper(client)
    full = DOC + "\n\n" + REST
    fu.generate_with_model_fallback(full, {}, "SYS", cache_prefix=DOC, fallback_text=full, cache_turns=1)
    assert not client.created and client.sent[0][0] == full
    client.existing = [types.SimpleNamespace(
        name="cachedContents/old", display_name=hashlib.sha256(
            f"{fu.FREEFORM_MODEL_ID}\nSYS\n{DOC}".encode()).hexdigest()[:64],
        expire_time=datetime.now(timezone.utc) + timedelta(minutes=10),
    )]
    fu.generate_with_model_fallback(full, {}, "SYS", cache_prefix=DOC, fallback_text=full, cache_turns=1)
    assert client.sent[1][1].cached_content == "cachedContents/old"


@pytest.mark.parametrize("n,turns", [(11, 5), (13, 4), (19, 1), (21, 5), (29, 1)])
def test_turns_left_before_the_window_moves(ff, monkeypatch, n, turns):
    fu, calls, _ = ff
    seen = []
    monkeypatch.setattr(fu, "generate_with_model_fallback",
                        lambda *a, cache_turns=1, **k: (seen.append(cache_turns), types.SimpleNamespace(text="ok"))[1])
    fu.generate_ai_response("next", chat(n, LONG), mode="text")
    assert seen == [turns]
