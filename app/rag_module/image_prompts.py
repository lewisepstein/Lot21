import re

STYLE_PRESETS = {
    "photo": (
        "Professional, high-resolution environmental photography. "
        "Realistic lighting, natural materials, cinematic composition, "
        "human-scale context, climate-positive infrastructure."
    ),
    "aerial": (
        "Straight-down aerial photograph taken directly overhead (nadir, drone "
        "or satellite view). The camera points vertically at the ground: no "
        "horizon, no perspective, no oblique angle, no eye-level view. "
        "Like a satellite map: only roofs and the ground are visible, with no "
        "walls, facades or building sides showing. "
        "Realistic daylight, high resolution, photographic detail."
    ),
    "diagram": (
        "Clean technical diagram or infographic. "
        "Flat vector or isometric style, white or light background, "
        "clear labels, arrows, minimal color palette, engineering clarity."
    ),
    "editorial": (
        "Editorial illustration style. "
        "Soft textures, balanced composition, modern graphic design, "
        "subtle color gradients, publication-ready."
    )
}

# Applied to every image prompt: the client rejected galleries, title text,
# picture frames and invented source captions painted into the image.
IMAGE_RULES = (
    "Produce exactly ONE single image, not a collage, grid, gallery or set. "
    "Do not render any text, titles, captions, labels, URLs, watermarks or "
    "source lines inside the image: no readable words, letters, formulas or "
    "numbers anywhere, and any sign, board or package in the scene is blank. No picture frames, borders, mats, "
    "gallery walls or backgrounds around the image: the photograph fills the "
    "whole frame."
)

# Added when the user attaches reference images: page text sent as background
# was being drawn as objects (a fuel pump, bottles, a CO2 badge) that are not
# in the reference.
REFERENCE_RULES = (
    "Base the image on the attached reference image(s) and the topic above "
    "only. Do not add symbols, icons, signs, logos, badges, labels or objects "
    "that are not in the reference image or explicitly requested in the topic."
)

AERIAL_KEYWORDS = (
    "aerial", "overhead", "nadir", "bird's-eye", "birds-eye", "bird's eye",
    "top-down", "top down", "drone view", "satellite view", "from above",
)

DIAGRAM_KEYWORDS = (
    "diagram", "workflow", "process", "architecture",
    "how it works", "system", "flow", "chart", "schematic",
    "flowchart", "infographic",
)

ILLUSTRATION_KEYWORDS = (
    "illustration", "illustrated", "illustrate", "drawing", "painting",
    "watercolour", "watercolor", "sketch", "vector art", "line art",
    "flat colour", "flat color", "graphic style", "house style",
)


def _mentions(q: str, keywords) -> bool:
    """Whole-word match (plurals allowed): "flow" must not fire on "flowers"."""
    return any(re.search(rf"\b{re.escape(k)}(?:s|es)?\b", q) for k in keywords)


# ponytail: wording check, not understanding. An earlier prompt carries into
# the next image only when it reads as a rule ("images must be overhead") or
# the new prompt points back ("another one", "same style"). A plain new scene
# starts clean. Swap for a text-model check if the wording check misroutes.
_RULE_RE = re.compile(
    r"\b(must|always|never|from now on|going forward|all (?:the |my |future )?(?:images|pictures|photos)|"
    r"every (?:image|picture|photo)|each (?:image|picture|photo)|(?:images|pictures|photos) should)\b"
)
_POINTS_BACK_RE = re.compile(
    r"\b(another|same|similar|again|it|its|this|that|these|those|them|previous|earlier|"
    r"last|latest|instead|more|less|also|keep|but)\b"
)


def carried_prompts(query: str, conversation_history=None):
    """Earlier prompts in this session that still apply to this image request."""
    earlier = [
        (t.get("prompt") or "").strip() for t in (conversation_history or [])[-3:]
    ]
    earlier = [p for p in earlier if p]
    if _POINTS_BACK_RE.search((query or "").lower()):
        return earlier
    return [p for p in earlier if _RULE_RE.search(p.lower())]


def detect_visual_mode(query: str, conversation_history=None) -> str:
    """Decide between a diagram, an illustration, a straight-down aerial photo, or a photo."""
    q = (query or "").lower()
    if _mentions(q, DIAGRAM_KEYWORDS):
        return "diagram"
    if _mentions(q, ILLUSTRATION_KEYWORDS):
        return "editorial"
    if _mentions(q, AERIAL_KEYWORDS):
        return "aerial"
    # A style set earlier in the session ("images must be directly overhead")
    # still applies to a plain follow-up. Diagram words are not carried: text
    # prompts often say "system" or "process" without wanting a diagram.
    # The most recent style instruction wins.
    for earlier in reversed(carried_prompts(query, conversation_history)):
        earlier = earlier.lower()
        if _mentions(earlier, ILLUSTRATION_KEYWORDS):
            return "editorial"
        if _mentions(earlier, AERIAL_KEYWORDS):
            return "aerial"
    return "photo"


def build_image_prompt(
    query, context, style_key="photo", conversation_history=None, has_reference=False
):
    """
    Compact, image-optimized prompt: the user's request first, standing
    instructions from earlier prompts in this session, truncated page context,
    the style preset, and the fixed output rules. With reference images the
    page context is left out and the image must keep to the reference.
    """
    visual_context = (context or "")[:800]
    style_text = STYLE_PRESETS.get(style_key, STYLE_PRESETS["photo"])

    previous = ""
    earlier = carried_prompts(query, conversation_history)
    if earlier:
        previous = (
            "\n\nPREVIOUS INSTRUCTIONS IN THIS SESSION (still apply):\n"
            + "\n".join(f"- {p}" for p in earlier)
        )

    if has_reference:
        background = f"REFERENCE IMAGES:\n{REFERENCE_RULES}"
    else:
        background = (
            "BACKGROUND CONTEXT (subject background only; do not show any of it as "
            f"signs, banners, labels or writing in the image):\n{visual_context}"
        )

    return (
        f"Create a visual representation for the following topic.\n\n"
        f"TOPIC:\n{query}"
        f"{previous}\n\n"
        f"{background}\n\n"
        f"STYLE:\n{style_text}\n\n"
        f"OUTPUT RULES:\n{IMAGE_RULES}"
    )
