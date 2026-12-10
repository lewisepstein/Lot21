"""Gemini model update: Google's current library, every model a setting, backup model."""
import importlib
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parent.parent / "app"


def test_old_google_library_is_not_used_anywhere():
    hits = [
        str(p.relative_to(APP))
        for p in APP.rglob("*.py")
        if "__pycache__" not in p.parts and "google.generativeai" in p.read_text()
    ]
    assert hits == []
    assert "google-generativeai" not in (APP.parent / "requirements.txt").read_text()


def test_each_model_is_a_setting_with_a_default(monkeypatch):
    import dotenv
    import service_utils.ai_models as models

    names = ("TEXT_MODEL_ID", "TEXT_MODEL_FALLBACK_ID", "IMAGE_MODEL_ID")
    monkeypatch.setattr(dotenv, "load_dotenv", lambda *a, **k: None)
    try:
        for name in names:
            monkeypatch.delenv(name, raising=False)
        importlib.reload(models)
        text, backup, image = models.TEXT_MODEL_ID, models.TEXT_MODEL_FALLBACK_ID, models.IMAGE_MODEL_ID
        # the backup and image models are released versions, and the backup is a different model
        assert "preview" not in backup and "preview" not in image
        assert text and backup != text and backup != "gemini-2.5-flash"

        monkeypatch.setenv("TEXT_MODEL_ID", "some-newer-model")
        monkeypatch.setenv("IMAGE_MODEL_ID", "")  # an empty setting falls back to the default
        importlib.reload(models)
        assert models.TEXT_MODEL_ID == "some-newer-model"
        assert models.IMAGE_MODEL_ID == image
    finally:
        monkeypatch.undo()
        importlib.reload(models)


class _FakeModels:
    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def generate_content(self, model, contents, config):
        self.calls.append(SimpleNamespace(model=model, contents=contents, config=config))
        reply = self.replies[model]
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(text=reply)


@pytest.fixture
def fake_text(monkeypatch):
    import freeform_module.freeform_utils as fu

    def install(replies):
        fake = _FakeModels(replies)
        monkeypatch.setattr(fu, "text_client", SimpleNamespace(models=fake))
        monkeypatch.setattr(fu, "FREEFORM_MODEL_ID", "main")
        monkeypatch.setattr(fu, "FREEFORM_FALLBACK_MODEL_ID", "backup")
        return fu, fake

    return install


def test_freeform_sends_settings_instruction_and_files_to_the_main_model(fake_text):
    fu, fake = fake_text({"main": "hello"})
    out = fu.generate_with_model_fallback(
        ["Describe this", {"mime_type": "image/png", "data": b"\x89PNG"}],
        generation_config={"temperature": 0.9, "top_p": 0.95, "top_k": 40, "max_output_tokens": 100},
        system_instruction="Be brief.",
    )
    call = fake.calls[0]
    assert out.text == "hello" and call.model == "main" and len(fake.calls) == 1
    assert call.contents[0] == "Describe this"
    assert call.contents[1].inline_data.mime_type == "image/png"
    assert call.contents[1].inline_data.data == b"\x89PNG"
    assert call.config.system_instruction == "Be brief."
    assert (call.config.temperature, call.config.max_output_tokens) == (0.9, 100)


@pytest.mark.parametrize("main_reply", ["", None, RuntimeError("503")])
def test_freeform_backup_model_answers_when_the_main_one_fails_or_is_empty(fake_text, main_reply):
    fu, fake = fake_text({"main": main_reply, "backup": "from backup"})
    out = fu.generate_with_model_fallback("hi", generation_config={"temperature": 0})
    assert out.text == "from backup"
    assert [c.model for c in fake.calls] == ["main", "backup"]


def test_lot21_text_uses_the_configured_main_and_backup_models():
    import rag_module.rag as R

    fake = _FakeModels({"main": "a", "backup": "b"})
    obj = SimpleNamespace(
        text_client=SimpleNamespace(models=fake), text_model_id="main",
        fallback_model_id="backup", _TEXT_CONFIG=R.RagModule._TEXT_CONFIG,
    )
    assert R.RagModule._generate_text_content(obj, "p").text == "a"
    assert R.RagModule._generate_fallback_text_content(obj, "p").text == "b"
    assert [c.model for c in fake.calls] == ["main", "backup"]
    assert fake.calls[0].config.max_output_tokens == 32768
    assert R.RagModule._safe_response_text(SimpleNamespace(text=None)) == ""


def test_app_starts_without_the_old_library_installed():
    # the old package may still be in the environment; importing the app must not load it
    code = (
        "import sys; import freeform_module.freeform_utils, rag_module.rag; "
        "print('google.generativeai' in sys.modules)"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=APP, capture_output=True, text=True, timeout=120
    )
    assert out.stdout.strip().endswith("False"), out.stderr[-400:]
