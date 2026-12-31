"""
Approved Nov 2026 work (Lew's 11.26 feedback): image follow-ups on the most
recent image, reference-image prompts, overhead preset, downloads on image
replies, Content Preferences and deleting a Free Form reply.
"""
import base64
import json
import types
from pathlib import Path

import pytest

TEMPLATES = Path(__file__).resolve().parent.parent / "app" / "templates"
OLD = "data:image/png;base64," + base64.b64encode(b"old").decode()
ATTACHED = "data:image/jpeg;base64," + base64.b64encode(b"mine").decode()
GENERATED = [
    {"role": "USER", "content": "a park", "content_type": "TEXT"},
    {"role": "ASSISTANT", "content": OLD, "content_type": "IMAGE"},
]


@pytest.fixture
def ff(monkeypatch):
    import freeform_module.freeform_utils as fu

    calls = {"generate": [], "edit": [], "text": [], "web": []}
    monkeypatch.setattr(fu, "GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(fu, "image_client", object(), raising=False)
    monkeypatch.setattr(
        fu, "generate_with_model_fallback",
        lambda content, generation_config, system_instruction=None, **_: calls["text"].append(content)
        or types.SimpleNamespace(text="Some text."),
    )
    monkeypatch.setattr(
        fu, "fetch_web_context",
        lambda msg: calls["web"].append(msg) or ("facts", [{"title": "Web: x", "url": "https://x.org"}]),
    )
    monkeypatch.setattr(fu, "generate_image", lambda prompt, ctx: calls["generate"].append(prompt) or "NEWIMG")
    monkeypatch.setattr(fu, "edit_image", lambda prompt, data, mime: calls["edit"].append(data) or "EDITED")
    return fu, calls


# ---------- 1. image follow-ups ----------

@pytest.mark.parametrize("prompt", [
    "This duotone is too warm, make it cool-toned",
    "Use the most recent image and convert to a cool-toned B&W duotone",
    "Reload image and add 15% grain",
    "Show the same image with less red",
    "Use your most recent image",
    "Reduce the red tint by 30%",
])
def test_image_mode_follow_up_works_on_latest_image(ff, prompt):
    fu, calls = ff
    _, image, kind = fu.generate_ai_response(prompt, chat_history=GENERATED, mode="image")
    assert (image, kind) == ("EDITED", "IMAGE")
    assert calls["edit"] == [b"old"] and not calls["generate"] and not calls["web"]


def test_follow_up_uses_an_image_the_user_attached_earlier(ff):
    fu, calls = ff
    history = GENERATED + [
        {"role": "USER", "content": "convert to duotone", "content_type": "MULTIMODAL",
         "attachments": json.dumps([{"name": "a.jpg", "type": "image/jpeg", "size": 4, "data": ATTACHED}])},
        {"role": "ASSISTANT", "content": "A text answer", "content_type": "TEXT"},
    ]
    fu.generate_ai_response("Take the previously attached image and add grain", chat_history=history, mode="image")
    assert calls["edit"] == [b"mine"]


@pytest.mark.parametrize("prompt", ["Create a new image of a wind farm", "Create an image of a sunset over a harbour"])
def test_asking_for_a_new_image_starts_fresh(ff, prompt):
    fu, calls = ff
    _, image, _ = fu.generate_ai_response(prompt, chat_history=GENERATED, mode="image")
    assert image == "NEWIMG" and not calls["edit"]


def test_text_and_image_follow_up_edits_and_writes(ff):
    fu, calls = ff
    text, image, kind = fu.generate_ai_response("Show the same image at night", chat_history=GENERATED, mode="text_and_image")
    assert (text, image, kind) == ("Some text.", "EDITED", "MULTIMODAL") and not calls["web"]


def test_text_mode_is_unchanged_by_an_earlier_image(ff):
    fu, calls = ff
    _, image, kind = fu.generate_ai_response("Describe the most recent image", chat_history=GENERATED, mode="text")
    assert (image, kind) == (None, "TEXT") and not calls["edit"]


def test_failed_image_gives_one_line_and_no_web_search(ff, monkeypatch):
    fu, calls = ff
    monkeypatch.setattr(fu, "generate_image", lambda prompt, ctx: None)
    text, image, kind = fu.generate_ai_response("Most recent news photo of a storm", mode="image")
    assert (text, image, kind) == (fu.IMAGE_FAILED_TEXT, None, "ERROR")
    assert not calls["web"] and not calls["text"]


def test_attached_image_is_stored_for_later_prompts(monkeypatch):
    import freeform_module.freeform_utils as fu

    saved = []
    monkeypatch.setattr(fu, "save_chat_message", lambda **kw: saved.append(kw) or {"id": len(saved)})
    monkeypatch.setattr(fu, "get_chat_history", lambda pid: ([], 0))
    monkeypatch.setattr(fu, "generate_ai_response", lambda *a, **k: ("ok", None, "TEXT"))
    monkeypatch.setattr(fu, "standing_instructions_block", lambda uid: "")
    monkeypatch.setattr(fu, "get_content_preferences", lambda uid: {"include_sources": True})
    fu.chat_completion(1, "hi", attachments=[
        {"name": "a.jpg", "type": "image/jpeg", "size": 4, "data": "bWluZQ=="},
        {"name": "b.pdf", "type": "application/pdf", "size": 9, "data": "JVBERg=="},
    ])
    stored = json.loads(saved[0]["attachments"])
    assert stored[0]["data"] == "data:image/jpeg;base64,bWluZQ==" and "data" not in stored[1]
    assert fu.find_last_generated_image([{"role": "USER", "attachments": saved[0]["attachments"]}]) == stored[0]["data"]


# ---------- 2 + 3. Lot21 AI image prompt ----------

def test_reference_images_drop_page_text_and_forbid_extras():
    from rag_module.image_prompts import build_image_prompt

    page = "CO2 is turned into fuel, plastics, cosmetics, food and beverages."
    with_ref = build_image_prompt("A boat on the river", page, has_reference=True)
    assert page not in with_ref and "BACKGROUND CONTEXT" not in with_ref
    assert "Do not add symbols, icons, signs" in with_ref
    assert page in build_image_prompt("A boat on the river", page)


def test_generate_visual_marks_reference_prompts(monkeypatch):
    import rag_module.rag as rag

    seen = {}
    monkeypatch.setattr(rag, "build_image_prompt", lambda **kw: seen.update(kw) or "p")
    self = types.SimpleNamespace(_generate_image_content=lambda p: "img", image_client=None)
    rag.RagModule.generate_visual(self, "a boat", context="page")
    assert seen["has_reference"] is False
    rag.RagModule.generate_visual(self, "a boat", context="page", ref_images_b64=[OLD])
    assert seen["has_reference"] is True


def test_overhead_preset_rules_out_walls():
    from rag_module.image_prompts import STYLE_PRESETS

    assert "no walls, facades or building sides" in " ".join(STYLE_PRESETS["aerial"].split())


# ---------- 4 + 6. download and delete buttons ----------

def test_image_only_replies_get_download_and_delete_buttons():
    html = (TEMPLATES / "freeform.htm").read_text()
    assert html.count("msg.role === 'ASSISTANT' && (hasText || hasImage) ? downloadButtonsHtml(msg.id)") == 2
    assert "deleteFreeformMessage(${messageId}, this)" in html


def test_image_only_message_exports(monkeypatch):
    from download_module import download_utils as du

    tables = {
        "freeform_chat": [{"id": 9, "project_id": 1, "content": OLD, "attachments": None, "created_on": None}],
        "freeform_projects": [{"project_name": "QA"}],
    }
    monkeypatch.setattr(du, "PostgresDB", lambda: types.SimpleNamespace(read=lambda table, **kw: tables[table]))
    item = du.get_freeform_message_item(9)
    assert item["images"] == [OLD]


class ChatDB:
    def __init__(self, owner):
        self.owner, self.updated = owner, None

    def read(self, table, conditions=None, **kw):
        if table == "freeform_chat":
            return [{"project_id": 3}] if conditions["id"] == 7 else []
        return [{"id": 3, "created_by": self.owner}]

    def update(self, table, data, conditions):
        self.updated = (table, conditions)


def test_delete_reply_only_in_own_project(monkeypatch):
    import freeform_module.freeform_utils as fu

    db = ChatDB(owner=5)
    monkeypatch.setattr(fu, "PostgresDB", lambda: db)
    assert fu.delete_chat_message(7, user_id=6) is False and db.updated is None
    assert fu.delete_chat_message(99, user_id=5) is False
    assert fu.delete_chat_message(7, user_id=5) is True
    assert db.updated == ("freeform_chat", {"id": 7})


@pytest.mark.asyncio
async def test_new_endpoints_require_login(client):
    assert (await client.delete("/user/freeform/chat/1")).status_code in (401, 403)
    assert (await client.get("/user/settings/content")).status_code in (401, 403)
    assert (await client.post("/user/settings/content", json={})).status_code in (401, 403)


# ---------- 5. Content Preferences ----------

class UserDB:
    def __init__(self, row=None):
        self.row = row or {}

    def read(self, table, conditions=None, columns=None):
        return [{c: self.row.get(c) for c in columns}]

    def update(self, table, data, conditions):
        self.row.update(data)


def test_preferences_save_load_and_reach_the_prompt(monkeypatch):
    import agent_module.standing_instructions as si

    db = UserDB({"standing_instructions": "No emojis."})
    monkeypatch.setattr(si, "PostgresDB", lambda: db)
    assert si.get_content_preferences(5) == si.DEFAULT_PREFERENCES
    assert si.standing_instructions_block(5).startswith("\n\nSTANDING INSTRUCTIONS")

    si.save_content_preferences(5, {
        "writing_tones": ["professional", "conversational"], "target_audience": "business",
        "content_length": "medium", "include_images": True, "include_sources": False,
    })
    assert si.get_content_preferences(5)["include_sources"] is False
    block = si.standing_instructions_block(5)
    assert "Writing tone: professional and conversational." in block
    assert "business professionals" in block and "300-600 words" in block
    assert block.index("CONTENT PREFERENCES") < block.index("STANDING INSTRUCTIONS")


def test_preferences_reject_three_tones_and_unknown_values(monkeypatch):
    import agent_module.standing_instructions as si

    monkeypatch.setattr(si, "PostgresDB", lambda: UserDB())
    for bad in ({"writing_tones": ["formal", "casual", "friendly"]}, {"writing_tones": ["angry"]},
                {"target_audience": "robots"}, {"content_length": "epic"}):
        with pytest.raises(ValueError):
            si.save_content_preferences(5, bad)


def test_unmigrated_column_falls_back_to_defaults(monkeypatch):
    import agent_module.standing_instructions as si

    def boom():
        raise RuntimeError("column content_preferences does not exist")

    monkeypatch.setattr(si, "PostgresDB", boom)
    assert si.get_content_preferences(5) == si.DEFAULT_PREFERENCES
    assert si.content_preferences_block(5) == ""


def test_sources_list_follows_the_tick_box(ff):
    fu, calls = ff
    text, _, _ = fu.generate_ai_response("Latest news on CO2 capture", mode="text")
    assert "Sources:" in text
    text, _, _ = fu.generate_ai_response("Latest news on CO2 capture", mode="text", include_sources=False)
    assert "Sources:" not in text


def test_settings_page_loads_and_sends_two_tones():
    html = (TEMPLATES / "agent.htm").read_text()
    assert html.count('data-tone="') == 6
    assert "writing_tones: selectedTones" in html and "await loadContentSettings();" in html


# ---------- usage limit and error replies ----------

class Limit(Exception):
    code = 429


def test_usage_limit_gets_its_own_message(ff, monkeypatch):
    fu, calls = ff

    class Models:
        def generate_content(self, **kw):
            raise Limit("429 RESOURCE_EXHAUSTED. monthly spending cap")

    monkeypatch.undo()  # real edit_image / generate_image
    monkeypatch.setattr(fu, "image_client", types.SimpleNamespace(models=Models()), raising=False)
    monkeypatch.setattr(fu, "IMAGE_MODEL_ID", "img-model")
    assert fu.generate_ai_response("Add grain", chat_history=GENERATED, mode="image") == (fu.IMAGE_LIMIT_TEXT, None, "ERROR")
    assert fu.generate_ai_response("Create a new image of a park", mode="image") == (fu.IMAGE_LIMIT_TEXT, None, "ERROR")


def test_ordinary_edit_failure_keeps_its_message(ff, monkeypatch):
    fu, calls = ff
    monkeypatch.setattr(fu, "edit_image", lambda prompt, data, mime: None)
    text, _, kind = fu.generate_ai_response("Add grain", chat_history=GENERATED, mode="image")
    assert "couldn't edit the image" in text and kind == "ERROR"


def test_error_replies_are_not_saved(monkeypatch):
    import freeform_module.freeform_utils as fu
    from freeform_module.freeform_responses import ChatMessageResponse

    saved = []
    monkeypatch.setattr(fu, "save_chat_message", lambda **kw: saved.append(kw) or {"id": 1})
    monkeypatch.setattr(fu, "get_chat_history", lambda pid: ([], 0))
    monkeypatch.setattr(fu, "generate_ai_response", lambda *a, **k: (fu.IMAGE_LIMIT_TEXT, None, "ERROR"))
    monkeypatch.setattr(fu, "standing_instructions_block", lambda uid: "")
    monkeypatch.setattr(fu, "get_content_preferences", lambda uid: {"include_sources": True})
    _, ai = fu.chat_completion(1, "Add grain")
    assert [m["role"] for m in saved] == ["USER"]
    reply = ChatMessageResponse(**ai)
    assert reply.id is None and reply.content == fu.IMAGE_LIMIT_TEXT and reply.content_type == "TEXT"


def test_lot21_ai_sources_follow_the_tick_box(monkeypatch):
    import rag_module.rag as rag
    from test_client_feedback_fixes import _bare_rag

    monkeypatch.setattr(rag, "WEB_SEARCH_ENABLED", False)
    monkeypatch.setattr(rag, "load_data_with_tracking", lambda **kw: None)
    monkeypatch.setattr(rag, "standing_instructions_block", lambda uid: "\n\nCONTENT PREFERENCES:\n- Writing tone: formal.")
    captured = {}
    obj = _bare_rag(rag, captured)
    obj._resolve_source_labels = lambda doc_ids: [{"title": "Doc", "url": "https://lot21.org/x"}]

    for ticked, expected in ((True, 1), (False, 0)):
        monkeypatch.setattr(rag, "get_content_preferences", lambda uid, t=ticked: {"include_sources": t})
        text, _, sources, _ = obj.generate_content(query="Write about concrete", category_id=7, context="ctx", user_id=7)
        assert text == "ANSWER" and len(sources) == expected
    assert captured["prompt"].endswith("Writing tone: formal.")


# ---------- new image or edit: the text model decides, wording is the fallback ----------

def _answering(fu, monkeypatch, answer):
    monkeypatch.setattr(
        fu, "generate_with_model_fallback",
        lambda content, generation_config, system_instruction=None, **_: types.SimpleNamespace(text=answer),
    )


def test_model_says_new_so_a_fresh_image_is_made(ff, monkeypatch):
    fu, calls = ff
    _answering(fu, monkeypatch, "NEW")
    _, image, _ = fu.generate_ai_response("Can you create an image of a wind turbine", chat_history=GENERATED, mode="image")
    assert image == "NEWIMG" and not calls["edit"]


def test_model_says_edit_even_when_the_wording_says_new(ff, monkeypatch):
    fu, calls = ff
    _answering(fu, monkeypatch, "EDIT")
    _, image, _ = fu.generate_ai_response("Add another photo on the wall", chat_history=GENERATED, mode="image")
    assert image == "EDITED" and calls["edit"] == [b"old"] and not calls["generate"]


def test_new_or_edit_falls_back_to_wording_when_the_model_fails(ff, monkeypatch):
    fu, calls = ff

    def boom(*a, **k):
        raise RuntimeError("model down")

    monkeypatch.setattr(fu, "generate_with_model_fallback", boom)
    assert fu.starts_new_image("Create a new image of a wind farm", GENERATED) is True
    assert fu.starts_new_image("Make the sky more dramatic", GENERATED) is False


def test_no_earlier_image_means_no_new_or_edit_question(ff):
    fu, calls = ff
    _, image, _ = fu.generate_ai_response("A wind farm at dawn", chat_history=[], mode="image")
    assert image == "NEWIMG" and not calls["text"]


# ---------- only the owner can read or add to a project's chat ----------

def test_chat_is_closed_to_other_users(monkeypatch):
    import freeform_module.freeform as ff_routes
    from fastapi import HTTPException

    monkeypatch.setattr(ff_routes, "get_project_by_id", lambda pid: {"id": pid, "created_by": 7} if pid == 1 else None)
    ff_routes._require_own_project(1, {"user_id": 7})
    for pid, uid in ((1, 8), (2, 7)):
        with pytest.raises(HTTPException) as e:
            ff_routes._require_own_project(pid, {"user_id": uid})
        assert e.value.status_code == 404


def test_unticked_sources_are_also_told_to_the_model(monkeypatch):
    import agent_module.standing_instructions as si

    monkeypatch.setattr(si, "get_content_preferences", lambda uid: {**si.DEFAULT_PREFERENCES, "include_sources": False})
    assert "do not add source citations" in si.content_preferences_block(1)
    monkeypatch.setattr(si, "get_content_preferences", lambda uid: dict(si.DEFAULT_PREFERENCES))
    assert si.content_preferences_block(1) == ""


# ---------- Lot21 AI: usage limit gets the same message as Free Form ----------

def test_lot21_ai_image_usage_limit_message(monkeypatch):
    import rag_module.rag as rag

    class Limit(Exception):
        code = 429

    class Models:
        def generate_content(self, **kw):
            raise Limit("RESOURCE_EXHAUSTED: monthly spending cap")

    module = rag.RagModule.__new__(rag.RagModule)
    module.image_client = types.SimpleNamespace(models=Models())
    result = module.rag_entry_point("An image of a harbour", image_attachment_mode="image_only")
    assert result["text"] == rag.IMAGE_LIMIT_TEXT and result["images"] == []
    assert rag.IMAGE_LIMIT_TEXT in (TEMPLATES / "content.htm").read_text()

    class Broken:
        def generate_content(self, **kw):
            raise RuntimeError("boom")

    module.image_client = types.SimpleNamespace(models=Broken())
    assert module.rag_entry_point("An image of a harbour", image_attachment_mode="image_only")["text"] == ""


def test_only_readable_image_types_are_kept_for_follow_ups(monkeypatch):
    import freeform_module.freeform_utils as fu

    saved = []
    monkeypatch.setattr(fu, "save_chat_message", lambda **kw: saved.append(kw) or {"id": len(saved)})
    monkeypatch.setattr(fu, "get_chat_history", lambda pid: ([], 0))
    monkeypatch.setattr(fu, "generate_ai_response", lambda *a, **k: ("ok", None, "TEXT"))
    monkeypatch.setattr(fu, "standing_instructions_block", lambda uid: "")
    monkeypatch.setattr(fu, "get_content_preferences", lambda uid: {"include_sources": True})
    fu.chat_completion(1, "look", attachments=[
        {"name": "a.svg", "type": "image/svg+xml", "size": 3, "data": "QUJD"},
        {"name": "b.webp", "type": "image/webp", "size": 3, "data": "QUJD"},
    ], user_id=1)
    stored = json.loads(saved[0]["attachments"])
    assert "data" not in stored[0] and stored[1]["data"] == "data:image/webp;base64,QUJD"


def test_images_tick_box_is_hidden():
    page = (TEMPLATES / "agent.htm").read_text()
    assert 'style="display: none;">\n                <div class="checkbox-group">\n                    <input type="checkbox" class="form-checkbox" id="includeImages"' in page


# ---------- QA feedback, 2 Dec ----------

def test_plain_new_scene_does_not_inherit_earlier_image_prompts():
    # OV-04 and image carry-over: a one-off "aerial view of ..." is not a rule
    from rag_module.image_prompts import build_image_prompt, detect_visual_mode

    history = [
        {"prompt": "Overhead view of a warehouse with solar panels on the roof", "response": ""},
        {"prompt": "Aerial view of a housing estate beside a canal", "response": ""},
    ]
    assert detect_visual_mode("A street market at dusk", history) == "photo"
    assert "canal" not in build_image_prompt("A street market at dusk", "", "photo", history)
    # Pointing back still carries the earlier prompts
    assert detect_visual_mode("Provide another image of a rooftop farm", history) == "aerial"
    assert "canal" in build_image_prompt("Same view but at night", "", "aerial", history)
    # A rule stated once still applies to a plain new scene
    rule = [{"prompt": "Images must be taken directly overhead, no words.", "response": ""}]
    assert detect_visual_mode("A street market at dusk", rule) == "aerial"
    assert "directly overhead" in build_image_prompt("A street market at dusk", "", "aerial", rule)


def test_sources_section_is_removed_from_text_when_sources_are_off():
    # CP-19: the social post format prints its own SOURCES section
    from agent_module.standing_instructions import strip_sources_section

    post = "Hook\n\n#Tag1 #Tag2\n\nSOURCES\n\nA: https://a.org\nB: https://b.org\n\nIMAGE_ALT_TEXT: a city"
    out = strip_sources_section(post)
    assert "https://" not in out and "SOURCES" not in out
    assert "#Tag1" in out and "IMAGE_ALT_TEXT: a city" in out
    assert strip_sources_section("Our sources of energy are changing.") == "Our sources of energy are changing."
    assert "https://" not in strip_sources_section("Post\n\nSOURCES:\nA: https://a.org")


def test_sources_section_is_removed_however_the_heading_is_written():
    from agent_module.standing_instructions import strip_sources_section

    for heading in ("Sources", "**SOURCES**", "Sources:", "## Sources", "SOURCES USED:"):
        out = strip_sources_section(f"Post body\n\n#Tag\n\n{heading}\nA: https://a.org")
        assert out == "Post body\n\n#Tag", heading


def test_sources_written_on_the_heading_line_are_removed_too():
    from agent_module.standing_instructions import strip_sources_section

    out = strip_sources_section("Post body\n\n#Tag\n\nSOURCES: Carbon180 https://carbon180.org")
    assert out == "Post body\n\n#Tag"
    kept = "Sources of energy are changing.\nOur sources include wind."
    assert strip_sources_section(kept) == kept


def test_google_redirect_links_in_the_research_text_become_real_addresses(monkeypatch):
    import rag_module.rag as R

    redirect = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AbC123"
    chunk = types.SimpleNamespace(web=types.SimpleNamespace(uri=redirect, title="example.com"))
    gm = types.SimpleNamespace(web_search_queries=["q"], grounding_chunks=[chunk])
    resp = types.SimpleNamespace(
        candidates=[types.SimpleNamespace(grounding_metadata=gm)],
        text=f"Fact. Source: Example News\n{redirect}",
    )
    client = types.SimpleNamespace(models=types.SimpleNamespace(generate_content=lambda **k: resp))
    monkeypatch.setattr(R, "_final_url", lambda u: "https://example.com/story")
    monkeypatch.setattr(R.RagModule, "_url_is_live", staticmethod(lambda u, timeout=8: True))

    text, sources = R.fetch_live_web_data(client, "m", "q")

    assert "vertexaisearch" not in text
    assert "https://example.com/story" in text
    assert sources[0]["url"] == "https://example.com/story"


def test_a_word_count_in_the_prompt_is_detected():
    from rag_module.max_line_detector import detect_word_limit

    assert detect_word_limit("Describe carbon capture in 100 words.") == 100
    assert detect_word_limit("Write a 300-word post") == 300
    assert detect_word_limit("Keep it to 200-250 words") == 250
    assert detect_word_limit("Write an article about carbon capture") is None
    assert detect_word_limit("Use 3 words for the title") is None
    assert detect_word_limit("Write a short introduction with an image") == 150
    assert detect_word_limit("Write a short article about wetlands") is None


def test_short_wording_does_not_override_line_or_sentence_limits():
    from rag_module.max_line_detector import detect_word_limit
    assert detect_word_limit("Give me a short summary of wetlands") is None  # stays 3 lines
    assert detect_word_limit("Write a short description in 3 lines") is None
    assert detect_word_limit("Write a short paragraph in 2 sentences") is None
    assert detect_word_limit("Write a brief overview of sponge cities") == 150
