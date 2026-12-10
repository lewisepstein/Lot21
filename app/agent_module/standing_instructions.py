"""
Standing instructions: rules a user saves once (Settings > Content Style)
that Lottie applies to every text prompt in Lot21 AI and Free Form AI.
"""
import json
import re
from typing import Any, Dict, Optional

from service_utils.db_utils.pg_db import PostgresDB
from service_utils.log_management import get_logger

logger = get_logger(__name__)

MAX_STANDING_INSTRUCTIONS_CHARS = 4000


def get_standing_instructions(user_id: Optional[int]) -> str:
    """
    The user's saved instructions, or "" when none are saved. Never raises:
    a read problem (e.g. the column not migrated yet) must not block generation.
    """
    if not user_id:
        return ""
    try:
        rows = PostgresDB().read(
            "users", conditions={"id": user_id}, columns=["standing_instructions"]
        )
        return ((rows[0].get("standing_instructions") if rows else None) or "").strip()
    except Exception as e:
        logger.warning(f"Could not read standing instructions for user {user_id}: {e}")
        return ""


def save_standing_instructions(user_id: int, instructions: str) -> str:
    """Save (or clear, when empty) the user's instructions; returns what was stored."""
    instructions = (instructions or "").strip()
    if len(instructions) > MAX_STANDING_INSTRUCTIONS_CHARS:
        raise ValueError(
            f"Standing instructions are limited to {MAX_STANDING_INSTRUCTIONS_CHARS} characters."
        )
    PostgresDB().update(
        "users", {"standing_instructions": instructions or None}, {"id": user_id}
    )
    return instructions


# ---------- Content Preferences (Settings > Content Style) ----------

TONES = ("professional", "casual", "technical", "friendly", "formal", "conversational")
MAX_TONES = 2
AUDIENCES = {
    "general": "the general public",
    "technical": "technical experts",
    "business": "business professionals",
    "students": "students and educators",
    "policymakers": "policy makers",
}
LENGTHS = {
    "short": "100-300 words",
    "medium": "300-600 words",
    "long": "600-1000 words",
    "detailed": "1000 words or more",
}
MAX_WORDS = {"short": 300, "medium": 600, "long": 1000}
DEFAULT_PREFERENCES: Dict[str, Any] = {
    "writing_tones": [],
    "target_audience": "",
    "content_length": "",
    "include_images": True,
    "include_sources": True,
}


def get_content_preferences(user_id: Optional[int]) -> Dict[str, Any]:
    """The user's saved preferences over the defaults. Never raises, like the above."""
    prefs = dict(DEFAULT_PREFERENCES)
    if not user_id:
        return prefs
    try:
        rows = PostgresDB().read(
            "users", conditions={"id": user_id}, columns=["content_preferences"]
        )
        saved = json.loads((rows[0].get("content_preferences") if rows else None) or "{}")
        prefs.update({k: v for k, v in saved.items() if k in prefs})
    except Exception as e:
        logger.warning(f"Could not read content preferences for user {user_id}: {e}")
    return prefs


def save_content_preferences(user_id: int, prefs: Dict[str, Any]) -> Dict[str, Any]:
    """Validate and store the preferences; returns what was stored."""
    tones = list(dict.fromkeys(prefs.get("writing_tones") or []))
    if len(tones) > MAX_TONES or any(t not in TONES for t in tones):
        raise ValueError(f"Choose up to {MAX_TONES} writing tones from the list.")
    audience = prefs.get("target_audience") or ""
    length = prefs.get("content_length") or ""
    if (audience and audience not in AUDIENCES) or (length and length not in LENGTHS):
        raise ValueError("Unknown target audience or content length.")
    stored = {
        "writing_tones": tones,
        "target_audience": audience,
        "content_length": length,
        "include_images": bool(prefs.get("include_images", True)),
        "include_sources": bool(prefs.get("include_sources", True)),
    }
    PostgresDB().update("users", {"content_preferences": json.dumps(stored)}, {"id": user_id})
    return stored


def content_preferences_block(user_id: Optional[int]) -> str:
    """Prompt section for the saved tone, audience and length; "" when none are set."""
    prefs = get_content_preferences(user_id)
    lines = []
    if prefs["writing_tones"]:
        lines.append(f"- Writing tone: {' and '.join(prefs['writing_tones'])}.")
    if prefs["target_audience"] in AUDIENCES:
        lines.append(f"- Target audience: write for {AUDIENCES[prefs['target_audience']]}.")
    if prefs["content_length"] in LENGTHS:
        limit = MAX_WORDS.get(prefs["content_length"])
        lines.append(
            f"- Length: {LENGTHS[prefs['content_length']]} in total. "
            + (
                f"Hard limit: the whole response, with its headings and any footer, must "
                f"not go over {limit} words. "
                if limit
                else ""
            )
            + "Where a structure is required above, keep its headings and write as little "
            "or as much under each one as the total allows"
            + (
                " (one sentence only under each heading). "
                if prefs["content_length"] == "short"
                else ". "
            )
            + "This replaces any instruction above about how many "
            "paragraphs to write or how much detail to keep. A direct answer to a short "
            "question keeps its natural length."
        )
    if not prefs["include_sources"]:
        lines.append(
            "- Sources: do not add source citations, source links or a SOURCES section. "
            "This replaces any instruction above that makes sources mandatory."
        )
    if not lines:
        return ""
    return (
        "\n\nCONTENT PREFERENCES (saved by the user; they take priority over the "
        "format instructions above. Only the user's current request can override them):\n"
        + "\n".join(lines)
    )


_SOURCES_SECTION_RE = re.compile(
    r"(?msi)^[ \t]*[*#_ ]*sources?(?: used| and references)?[*_ ]*(?::|[ \t]*$)"
    r".*?(?=^[ \t]*-{5,}|^[ \t]*IMAGE_ALT_TEXT|\Z)"
)


def strip_sources_section(text: str) -> str:
    """Remove a "SOURCES" section the model wrote into the text anyway."""
    return _SOURCES_SECTION_RE.sub("", text or "").rstrip()


def standing_instructions_block(user_id: Optional[int]) -> str:
    """
    Prompt section carrying the user's saved content preferences and standing
    instructions; "" when there are none. Added to every text prompt in
    Lot21 AI and Free Form.
    """
    preferences = content_preferences_block(user_id)
    instructions = get_standing_instructions(user_id)
    if not instructions:
        return preferences
    return preferences + (
        "\n\nSTANDING INSTRUCTIONS (saved by the user; follow them in every response. "
        "If the current request explicitly asks for something different, the request wins):\n"
        f"{instructions}"
    )
