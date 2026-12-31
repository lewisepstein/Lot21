# rag_engine.py
import base64
import os
import re
from concurrent.futures import ThreadPoolExecutor, TimeoutError, as_completed
from datetime import datetime
from functools import lru_cache

import requests
from dotenv import load_dotenv
from google import genai
from service_utils.gemini_billing import in_context, labelled, track_usage
from google.genai import types
from service_utils.ai_models import (
    IMAGE_MODEL_ID,
    TEXT_MODEL_FALLBACK_ID,
    TEXT_MODEL_ID,
)
from service_utils.db_utils.pg_db import PostgresDB
from service_utils.db_utils.weaviate_db import WeaviateDB
from sqlalchemy import text as sql_text
from weaviate_module.weaviate_utils import load_data_with_tracking

from agent_module.standing_instructions import (
    get_content_preferences,
    strip_sources_section,
    standing_instructions_block,
)
from rag_module.case_study_prompts import build_project_case_study_prompt
from rag_module.definition_prompt import build_definition_prompt
from rag_module.image_prompts import build_image_prompt, detect_visual_mode
from rag_module.intent_redirects import is_rewrite_intent
from rag_module.lots_prompts import build_lots_prompt
from rag_module.max_line_detector import (
    build_length_constraint,
    detect_max_lines_from_query,
    detect_sentence_limit,
    detect_word_limit,
)
from rag_module.newsletter_prompts import build_quarterly_newsletter_prompt
from rag_module.paragraph_rules import (
    build_paragraph_constraint,
    detect_target_paragraph,
    extract_paragraph_count,
)
from rag_module.policy_prompts import build_policy_prompt
from rag_module.prompt_rules import LottiePrompts
from rag_module.resource_prompts import build_resource_prompt
from rag_module.social_media_prompts import (
    build_social_media_campaign_prompt,
    build_social_media_post_prompt,
)
from rag_module.telemetry import Telemetry
from rag_module.understanding_prompts import build_full_understanding_prompt

load_dotenv()

# ---------------- CONFIG ----------------
TEXT_MODEL_TIMEOUT_SEC = 150  # newer models think before writing; a long article can take ~120 s
IMAGE_MODEL_TIMEOUT_SEC = 90  # Increased from 30 to 90 seconds
# Grounded research can run dozens of searches for a coverage question;
# it gets its own budget so results are not thrown away at 60 s
WEB_SEARCH_TIMEOUT_SEC = int(os.getenv("WEB_SEARCH_TIMEOUT_SEC", "120"))
# Checking the links in the search result, all in parallel, within this limit
LINK_CHECK_BUDGET_SEC = 20

# Context depth per generation — richer context improves draft quality;
# Gemini's context window is far larger than even the raised values
MAX_CONTEXT_CHUNKS = int(os.getenv("RAG_MAX_CONTEXT_CHUNKS", "12"))
MAX_CHARS_PER_CHUNK = int(os.getenv("RAG_MAX_CHARS_PER_CHUNK", "2000"))
CACHE_SIZE = 128

# Hybrid search weighting: 0 = pure keyword (BM25), 1 = pure semantic (vector)
HYBRID_ALPHA = float(os.getenv("HYBRID_SEARCH_ALPHA", "0.5"))

# Live web search (Gemini Google Search grounding) — always on for categories
# whose content goes stale fast, plus any query that asks for current data
WEB_SEARCH_ENABLED = os.getenv("WEB_SEARCH_ENABLED", "true").lower() in (
    "1",
    "true",
    "yes",
)
WEB_SEARCH_CATEGORY_IDS = {5, 7}  # 5 = policy, 7 = newsletter
WEB_SEARCH_TRIGGERS = (
    "latest",
    "current",
    "currently",
    "recent",
    "recently",
    "today",
    "this year",
    "this week",
    "news",
    "up to date",
    "up-to-date",
    # explicit research asks, any category
    "research",
    "search",
    "internet",
    "online",
    "web",
    "credible",
    "sources",
    "statistics",
    "data on",
    # verification of a specific project or claim
    "verify",
    "verified",
    "confirm",
    "status",
    "completed",
    "completion",
    # requests for external coverage or links
    "link",
    "url",
    "article",
    "journal",
    "publication",
    "coverage",
    "covered",
    "designed",
)
# A year in the prompt ("completed in 2026") is a request for dated facts
WEB_SEARCH_YEAR_RE = re.compile(r"\b20\d{2}\b")

# Deduplication: sections that list projects must not repeat ones the user
# has already seen on the same page (case studies and lots/initiatives only —
# newsletters/policy legitimately reuse the same organizations)
DEDUP_ENABLED = os.getenv("DEDUP_ENABLED", "true").lower() in ("1", "true", "yes")
DEDUP_CATEGORY_IDS = {3, 6}

WEB_SEARCH_RESEARCH_PROMPT = (
    "Use Google Search to find the most current data available on the topic below. "
    "Return a concise fact sheet of 5-12 bullet points with concrete figures and dates, "
    "stating the month and year each fact was reported. No commentary.\n\nTopic: {query}"
)

UNREACHABLE_TEXT = (
    "We're having trouble reaching the AI agent right now. "
    "Your request wasn't lost. Please try again in a moment."
)

NETWORK_ERROR_TEXT = (
    "Unable to connect to the AI service due to network issues. "
    "Please check your internet connection and try again."
)

OUT_OF_SCOPE_TEXT = "This question is outside the scope of the provided context."

NO_CONTENT_TO_REFINE_TEXT = (
    "There's no content to refine yet. Please generate content first (describe "
    'what you\'d like me to create), then use commands like "refine it" or '
    '"make it shorter" to improve it.'
)

# Page-configured climate pillar -> case study category id
SUB_CATEGORY_IDS = {"ADAPT": 1, "MITIGATE": 2, "RESTORE": 3}

SEASON_BY_MONTH = {
    12: "Winter",
    1: "Winter",
    2: "Winter",
    3: "Spring",
    4: "Spring",
    5: "Spring",
    6: "Summer",
    7: "Summer",
    8: "Summer",
    9: "Fall",
    10: "Fall",
    11: "Fall",
}


def detect_season_and_year(query: str):
    """
    Season/year for newsletters: env override first (NEWSLETTER_SEASON /
    NEWSLETTER_YEAR), then whatever the query states, then the current date.
    """
    q = (query or "").lower()
    today = datetime.now()

    # A prompt naming several seasons or years ("between Fall/2023 and
    # Spring/2026") describes a range, not the issue to write, so only a
    # single unambiguous mention is taken from the query.
    season = os.getenv("NEWSLETTER_SEASON")
    if not season:
        found = [
            "Fall" if name in ("autumn", "fall") else name.title()
            for name in ("winter", "spring", "summer", "autumn", "fall")
            if re.search(rf"\b{name}\b", q)
        ]
        if len(set(found)) == 1:
            season = found[0]
    if not season:
        season = SEASON_BY_MONTH[today.month]

    year = os.getenv("NEWSLETTER_YEAR")
    if not year:
        years = set(re.findall(r"\b(20\d{2})\b", query or ""))
        year = years.pop() if len(years) == 1 else str(today.year)

    return season, year


def detect_policy_scope(query: str) -> str:
    """
    Policy scope: env override (POLICY_SCOPE), else International when the
    query clearly points abroad, else National (the previous default).
    """
    env_scope = os.getenv("POLICY_SCOPE")
    if env_scope:
        return env_scope
    q = (query or "").lower()
    international_terms = (
        "international",
        "global",
        "worldwide",
        "ndc",
        "united nations",
        "paris agreement",
        "cop2",
        "cop3",
        "treaty",
    )
    if any(t in q for t in international_terms):
        return "International"
    return "National"


def detect_case_study_category(query: str, context_str: str = None) -> int:
    """
    Detects the specific Case Study category (Adapt/Mitigate/Restore)
    based on keywords in the user query; when the query gives no signal,
    the retrieved page context is scored before defaulting to Adapt.
    1: Adapt (Default)
    2: Mitigate
    3: Restore
    """
    if query:
        q = query.lower()

        # 3: Restore
        if any(
            k in q
            for k in [
                "restore",
                "restor",
                "nature",
                "biodiversity",
                "ecological",
                "rewild",
            ]
        ):
            return 3

        # 1: Adapt, named in the query (flood-resilience projects were being
        # labelled Mitigate, QA LW-07)
        if any(k in q for k in ["adapt", "resilien", "flood", "sponge"]):
            return 1

        # 2: Mitigate
        if any(
            k in q
            for k in [
                "mitigate",
                "mitigat",
                "carbon",
                "reduction",
                "emission",
                "energy",
            ]
        ):
            return 2

    # Query gave no signal — let the page content decide before falling back
    if context_str:
        c = context_str.lower()
        scores = {
            3: sum(c.count(k) for k in ["restore", "restor", "biodiversity", "rewild"]),
            2: sum(
                c.count(k)
                for k in ["mitigat", "carbon reduction", "emission", "decarbon"]
            ),
            1: sum(c.count(k) for k in ["adapt", "resilien", "flood"]),
        }
        best = max(scores, key=scores.get)
        if scores[best] > 0:
            return best

    # 1: Adapt (Default fallback)
    return 1


_QUESTION_OPENERS = re.compile(
    # optional polite lead-in: "please", "can you", "could you tell me", "I want to know"
    r"^\s*(?:(?:please|kindly|hi|hello)[,\s]+)?"
    r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+)?)?"
    r"(?:(?:tell|show|let)\s+(?:me|us)\s+(?:please\s+)?|i(?:'d| would)? (?:want|need|like) to know\s+)?"
    r"(which|when|where|who|whom|whose|how many|how much|how often|"
    r"is there|are there|was there|were there|did|does|"
    r"list|find|search|identify|locate)\b",
    re.IGNORECASE,
)


# Lookups: the user wants a fact, a link or a verification, not new content
_LOOKUP_TERMS = re.compile(
    r"\b(links?|urls?|articles?|journals?|publications?|covered|coverage|status|"
    r"completed|completion|verify|confirm|sources?|who designed|designed by)\b",
    re.IGNORECASE,
)
# Content requests: even when phrased with lookup words they must still generate
_GENERATION_TERMS = re.compile(
    r"\b(write|generate|create|draft|compose|produce|rewrite|summari[sz]e|"
    r"case stud(?:y|ies)|same format|images?|photos?|photographs?|pictures?|"
    r"\d+\s+(?:\w+\s+){0,3}?(?:projects|companies|examples|"
    r"organi[sz]ations|firms|initiatives|lots|items|resources)|"
    r"(?:new|more|additional|other)\s+(?:\w+\s+){0,2}?(?:projects|companies|examples|"
    r"organi[sz]ations|firms|initiatives|lots))\b",
    re.IGNORECASE,
)


def is_question_query(query: str) -> bool:
    """
    A lookup ("Which issue mentioned X?", "Only provide the link to…",
    "Was the project completed in 2026?") as opposed to a content request
    ("Provide 5 more companies…", "What is circularity?", which the category
    templates must still generate as page content).
    """
    q = (query or "").strip()
    if not q or is_rewrite_intent(q):
        return False
    if _GENERATION_TERMS.search(q):
        return False
    if _QUESTION_OPENERS.match(q) or _LOOKUP_TERMS.search(q):
        return True
    # A bare question mark counts, except the explanatory openers the
    # Understanding template answers as content
    return q.endswith("?") and not re.match(r"\s*(what|how|why|explain|describe)\b", q, re.I)


def is_follow_up_query(query: str) -> bool:
    """
    Lightweight intent check for multi-turn sessions: does this prompt build
    on the previous AI response (follow-up) or start something fresh?
    Only consulted when the session already has earlier exchanges, so a
    false positive merely includes harmless extra context.
    """
    if not query:
        return False
    q = f" {query.lower().strip()} "
    if is_rewrite_intent(query):
        return True
    # References to numbered items of a previous answer: "project 3", "item 7"
    if re.search(r"\b(project|item|point|entry|number|no\.?|#)\s*\d+\b", q):
        return True
    cues = (
        "this list",
        "the list",
        "that list",
        "the above",
        "above list",
        "previous response",
        "last response",
        "add ",
        "remove ",
        "replace ",
        "delete ",
        "drop ",
        "swap ",
        "instead",
        "another",
        "one more",
        " more ",
        " also ",
        " again ",
        " it ",
        " them ",
        " these ",
        " those ",
    )
    # Whole words only: "the listings" must not read as "the list"
    return any(re.search(rf"\b{re.escape(c.strip())}\b", q) for c in cues)


# Verbs that, on their own, only make sense as edits of existing content
_EDIT_VERBS = {
    "refine",
    "refi",
    "rewrite",
    "rephrase",
    "reword",
    "revise",
    "edit",
    "polish",
    "improve",
    "enhance",
    "fix",
    "correct",
    "redo",
    "shorten",
    "condense",
    "simplify",
    "expand",
    "elaborate",
    "tighten",
    "reformat",
}
# Filler + quality adjectives that may accompany an edit verb without adding
# a topic of their own
_EDIT_FILLERS = {
    "it",
    "this",
    "that",
    "them",
    "these",
    "those",
    "the",
    "a",
    "an",
    "please",
    "again",
    "more",
    "less",
    "bit",
    "little",
    "up",
    "and",
    "by",
    "for",
    "me",
    "make",
    "keep",
    "content",
    "text",
    "response",
    "draft",
    "version",
    "one",
    "now",
    "some",
    # quality adjectives ("make it <adj>")
    "better",
    "concise",
    "shorter",
    "longer",
    "clearer",
    "clear",
    "formal",
    "informal",
    "professional",
    "simpler",
    "simple",
    "engaging",
    "readable",
    "brief",
    "detailed",
    "stronger",
    "smoother",
    "tighter",
    "cleaner",
    "punchy",
}


def is_contentless_edit_command(query: str) -> bool:
    """
    True when the prompt is a bare edit command with no subject matter of its
    own ("refine it", "make it better", "refi it better") — it can only be
    fulfilled against existing content. "write more about coastal adaptation"
    and "make it about renewable energy" are NOT contentless (they carry a
    topic), so they stay normal generations.
    """
    if not query:
        return False
    q = query.lower().strip()
    words = re.findall(r"[a-z]+", q)
    if not words or len(words) > 6:
        return False
    has_edit_signal = any(w in _EDIT_VERBS for w in words) or q.startswith(
        ("make it", "make this", "keep it")
    )
    if not has_edit_signal:
        return False
    return all(w in _EDIT_VERBS or w in _EDIT_FILLERS for w in words)


_GOOGLE_REDIRECT_RE = re.compile(
    r"https://vertexaisearch\.cloud\.google\.com/grounding-api-redirect/[\w-]+"
)


def _final_url(uri: str) -> str:
    """
    Google returns each web source as a long temporary redirect link. Follow it
    once to get the real page address; keep the redirect link if that fails.
    """
    try:
        resp = requests.head(uri, allow_redirects=False, timeout=4)
        return resp.headers.get("Location") or uri
    except Exception:
        return uri


# Forums, stock-photo and social sites Google sometimes cites (QA LW-04, LW-07):
# not sources Lot21 should publish
WEAK_SOURCE_DOMAINS = (
    "reddit.com", "quora.com", "shutterstock.com", "gettyimages.com",
    "istockphoto.com", "alamy.com", "pinterest.com", "facebook.com",
    "instagram.com", "tiktok.com", "x.com", "twitter.com",
)


def _is_weak_source(url: str) -> bool:
    host = (url or "").split("//", 1)[-1].split("/", 1)[0].lower()
    return any(host == d or host.endswith("." + d) for d in WEAK_SOURCE_DOMAINS)


def fetch_live_web_data(search_client, model_id, query):
    """
    Research step: grounded Gemini call that returns a current-data fact
    sheet, plus the web sources it cited. Shared by Lot21 AI and Free Form AI.
    """
    # Google sometimes answers from memory without searching, which leaves no
    # sources to show: ask once more when that happens.
    for attempt in range(2):
        resp = search_client.models.generate_content(
            model=model_id,
            contents=RagModule._research_prompt(query),
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.5,
                # The model's thinking counts against this limit: at 2048 a
                # newer model could spend it all thinking and return nothing
                max_output_tokens=8192,
            ),
        )
        gm = (
            resp.candidates[0].grounding_metadata
            if getattr(resp, "candidates", None)
            else None
        )
        searches = getattr(gm, "web_search_queries", None) or []
        print(f"Live web research ran {len(searches)} searches")
        if getattr(gm, "grounding_chunks", None):
            break

    web_sources = []
    seen = set()
    for grounding_chunk in getattr(gm, "grounding_chunks", None) or []:
        web = getattr(grounding_chunk, "web", None)
        uri = getattr(web, "uri", None) if web else None
        if not uri:
            continue
        title = getattr(web, "title", None) or uri
        # grounding redirect URIs are unique per chunk, so dedupe on the
        # displayed title (usually the domain) as well
        key = title.lower()
        if key not in seen:
            seen.add(key)
            web_sources.append({"title": f"Web: {title}", "url": uri})

    with ThreadPoolExecutor(max_workers=8) as pool:
        for source, url in zip(web_sources, pool.map(_final_url, [s["url"] for s in web_sources])):
            source["url"] = url
    web_sources = [s for s in web_sources if not _is_weak_source(s["url"])]

    # The research text carries Google redirect links too, and the writing
    # model copies them into its reply: swap them for the real addresses
    live_text = (resp.text or "").strip()
    redirects = sorted(set(_GOOGLE_REDIRECT_RE.findall(live_text)))
    if redirects:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for uri, url in zip(redirects, pool.map(_final_url, redirects)):
                live_text = live_text.replace(uri, url)
    live_text = RagModule._strip_unverified_urls(live_text)
    return live_text, web_sources


IMAGE_LIMIT_TEXT = (
    "The image service has reached its usage limit right now. Please try again later."
)


class ImageLimitReached(Exception):
    """The image service refused the request for quota or spending-cap reasons (HTTP 429)."""


def _raise_if_image_limit(e):
    if isinstance(e, ImageLimitReached):
        raise e
    if getattr(e, "code", None) == 429 or "RESOURCE_EXHAUSTED" in str(e):
        raise ImageLimitReached(str(e)) from e


class RagModule:
    # ---------------- INIT ----------------
    def __init__(self):

        self.client = WeaviateDB().client
        self.collection = self.client.collections.get("training_data")

        self.executor = ThreadPoolExecutor(max_workers=4)

        # Configure text model
        text_api_key = os.getenv("GEMINI_TEXT_API_KEY")
        if not text_api_key:
            print("WARNING: GEMINI_TEXT_API_KEY not set in environment")
        # One client serves writing, the backup model and web-grounded research
        self.text_client = track_usage(genai.Client(api_key=text_api_key))
        self.search_client = self.text_client
        self.text_model_id = TEXT_MODEL_ID
        # Backup model — used only when the primary fails or returns empty
        self.fallback_model_id = TEXT_MODEL_FALLBACK_ID
        print(f"Text model: {self.text_model_id} (backup: {self.fallback_model_id})")

        # Configure image model
        image_api_key = os.getenv("GEMINI_IMAGE_API_KEY")
        if not image_api_key:
            print("WARNING: GEMINI_IMAGE_API_KEY not set in environment")
        print(f"Image model: {IMAGE_MODEL_ID}")
        self.image_client = track_usage(genai.Client(
            api_key=image_api_key, http_options={"api_version": "v1beta"}
        ))

    # ---------------- CONTEXT ----------------
    @lru_cache(maxsize=CACHE_SIZE)
    def _retrieve_chunks(self, query: str):
        """Hybrid retrieval returning (joined_text, doc_ids of the chunks used)."""
        try:
            res = self.collection.query.hybrid(
                query=query,
                alpha=HYBRID_ALPHA,
                limit=MAX_CONTEXT_CHUNKS,
                return_properties=["text", "doc_id"],
            )
        except Exception as e:
            # Hybrid needs the vectorizer (Ollama); keyword search works without it
            print(f"WARNING: hybrid search failed ({e}), falling back to BM25")
            res = self.collection.query.bm25(
                query=query,
                limit=MAX_CONTEXT_CHUNKS,
                return_properties=["text", "doc_id"],
            )
        joined = " ".join(
            o.properties["text"][:MAX_CHARS_PER_CHUNK] for o in res.objects
        )
        doc_ids = tuple(
            dict.fromkeys(
                o.properties.get("doc_id")
                for o in res.objects
                if o.properties.get("doc_id")
            )
        )
        return joined, doc_ids

    def retrieve_context(self, query: str):
        return self._retrieve_chunks(query)[0]

    @staticmethod
    def _resolve_source_labels(doc_ids):
        """
        Map retrieval doc_ids to human-readable citations. Citations are
        best-effort: any failure returns what was resolved so far.
        """
        sources = []
        seen = set()
        try:
            db = PostgresDB()
            lookup = sql_text(
                "SELECT data_details->>'source_url' FROM weaviate_data "
                "WHERE data_details->>'doc_id' = :doc_id AND deleted_at IS NULL LIMIT 1"
            )
            for doc_id in doc_ids or ():
                if str(doc_id).startswith("approved_prompt_"):
                    title, url = "User-approved content", None
                else:
                    with db.engine.connect() as conn:
                        source_url = conn.execute(lookup, {"doc_id": doc_id}).scalar()
                    if source_url and source_url.startswith(("http://", "https://")):
                        title, url = source_url, source_url
                    else:
                        title, url = "Internal training data", None
                key = (title, url)
                if key not in seen:
                    seen.add(key)
                    sources.append({"title": title, "url": url})
        except Exception as e:
            print(f"Source label resolution failed (citations skipped): {e}")
        return sources

    # ---------------- TEXT ----------------
    # The model's thinking counts against max_output_tokens: at 8096 a long
    # follow-up could think for ~7,700 tokens and cut the answer short
    _TEXT_CONFIG = types.GenerateContentConfig(
        temperature=0.9, max_output_tokens=32768, candidate_count=1
    )

    def _generate_text_content(self, prompt):
        """Generate text content without caching - each request gets a fresh response"""
        return self.text_client.models.generate_content(
            model=self.text_model_id, contents=prompt, config=self._TEXT_CONFIG
        )

    def _generate_fallback_text_content(self, prompt):
        """Same generation settings as the primary, on the backup model."""
        return self.text_client.models.generate_content(
            model=self.fallback_model_id, contents=prompt, config=self._TEXT_CONFIG
        )

    @staticmethod
    def _safe_response_text(resp):
        """The reply's text, or "" for an empty or blocked reply."""
        try:
            return (resp.text or "") if resp else ""
        except Exception:
            return ""

    @staticmethod
    def _should_use_web_search(query, category_id):
        """Live search is on for fast-staling categories and 'current data' queries."""
        if not WEB_SEARCH_ENABLED:
            return False
        if category_id in WEB_SEARCH_CATEGORY_IDS:
            return True
        q = (query or "").lower()
        if WEB_SEARCH_YEAR_RE.search(q):
            return True
        # Whole words plus simple endings: "searches", "linked" match;
        # "website", "LinkedIn", "newsletter" do not
        return any(re.search(rf"\b{re.escape(t)}(?:s|es|ed|ing)?\b", q) for t in WEB_SEARCH_TRIGGERS)

    # Which kind of live research the prompt needs
    _RESEARCH_SOURCES_RE = re.compile(
        r"\b(links?|urls?|articles?|journals?|publications?|covered|coverage|press|sources?)\b",
        re.IGNORECASE,
    )
    _RESEARCH_STATUS_RE = re.compile(
        r"\b(status|completed|completion|verify|confirm|finished|under construction|phases?)\b",
        re.IGNORECASE,
    )

    @staticmethod
    def _research_prompt(query):
        """
        The grounded search prompt is shaped to the question: a list of
        publications and article links when coverage is asked for, a status
        summary when completion is asked for, otherwise the dated fact sheet
        used for newsletters and policy.
        """
        if RagModule._RESEARCH_SOURCES_RE.search(query or ""):
            return (
                "Use Google Search (at most 6 searches) to find publications and articles that cover the topic below. "
                "Return up to 10 entries, one per line, each with: publication name, article title, "
                "month and year published, and the full article URL exactly as found. Only include "
                "pages you actually found; if none, say so. No commentary.\n\nTopic: {query}"
            ).format(query=query)
        if RagModule._RESEARCH_STATUS_RE.search(query or ""):
            return (
                "Use Google Search (at most 6 searches) to establish the current status of the project or subject below. "
                "Report: completed phases with dates, work still in development, projected completion "
                "dates, the design firm(s) and client, and the most recent reporting date for each fact. "
                "State clearly when something could not be verified. No commentary.\n\nTopic: {query}"
            ).format(query=query)
        return WEB_SEARCH_RESEARCH_PROMPT.format(query=query)

    @staticmethod
    def _build_research_topic(query, category_id):
        """
        What the live research should actually search for. Short edit
        instructions ("refine it", "polish this") carry no subject matter —
        searched verbatim they return junk (ore-refining, oil re-refining) —
        so fall back to the category's standing topic, or skip live search
        when there is none.
        """
        q = (query or "").strip()
        if q and not (is_rewrite_intent(q) and len(q.split()) <= 5):
            return q
        season, year = detect_season_and_year(q)
        if category_id == 7:
            return f"climate action, decarbonization and sustainable design news {season} {year}"
        if category_id == 5:
            scope = detect_policy_scope(q)
            return f"{scope} climate and environmental policy developments {year}"
        return None

    _URL_RE = re.compile(r"https?://[^\s<>()\"'\]]+")

    @staticmethod
    def _url_is_live(url, timeout=8):
        """True when the address answers with a non-error status."""
        import requests as _requests

        # A browser User-Agent: many publishers refuse the default python-requests one
        from data_ingestion_module.scrapper import HEADERS

        try:
            resp = _requests.head(url, headers=HEADERS, allow_redirects=True, timeout=timeout)
            if resp.status_code in (405, 403):  # HEAD not allowed: try GET
                with _requests.get(url, headers=HEADERS, allow_redirects=True, timeout=timeout, stream=True) as resp:
                    return resp.status_code < 400
            return resp.status_code < 400
        except Exception:
            return False

    @classmethod
    def _strip_unverified_urls(cls, text, checker=None):
        """
        Grounded answers sometimes contain constructed addresses that do not
        exist. Every URL in the research text is checked, and dead ones are
        replaced so they can never be presented to the user as a source.
        """
        checker = checker or cls._url_is_live
        urls = {m.group(0).rstrip(".,;") for m in cls._URL_RE.finditer(text or "")}
        seen = dict.fromkeys(urls, False)
        # All addresses are checked in parallel within one time limit; any
        # not confirmed in time count as unverified
        if urls:
            pool = ThreadPoolExecutor(max_workers=min(len(urls), 10))
            futures = {pool.submit(checker, url): url for url in urls}
            try:
                for future in as_completed(futures, timeout=LINK_CHECK_BUDGET_SEC):
                    seen[futures[future]] = bool(future.result())
            except TimeoutError:
                pass
            pool.shutdown(wait=False, cancel_futures=True)

        def swap(m):
            url = m.group(0).rstrip(".,;")
            tail = m.group(0)[len(url):]  # keep sentence punctuation after the address
            keep = seen[url] and not _is_weak_source(url)
            return (url if keep else "[link could not be verified and was removed]") + tail

        return cls._URL_RE.sub(swap, text or "")

    @labelled("Lot21 AI web search")
    def _fetch_live_web_data(self, query):
        return fetch_live_web_data(self.search_client, self.text_model_id, query)

    def generate_content(
        self,
        query=None,
        category_id=None,
        subpage=None,
        context=None,
        user_id=None,
        rejected_feedback=None,
        sub_category=None,
        conversation_history=None,
        seen_items=None,
    ):
        telemetry = Telemetry()
        telemetry.mark("weaviate_ms")

        # A bare edit command ("refine it", "make it better") can only act on
        # existing content. With nothing to refine — no draft passed as context
        # and no prior exchange in this session — treating the command as a
        # topic makes the model invent a project named after the command
        # (e.g. a case study titled "REFI IT BETTER"). Refuse gracefully.
        if is_contentless_edit_command(query) and not (context or conversation_history):
            telemetry.mark("no_content_to_refine")
            print(
                "Edit command with no content to refine; asking user to generate first"
            )
            return NO_CONTENT_TO_REFINE_TEXT, telemetry.export(), [], 0

        sources = []
        # Page context (the page's formatted data) and the knowledge base are
        # combined: on thin pages such as the newsletter archive index the page
        # text alone is just a list of issue names, so retrieval must run too.
        # base_context stays page-only because it is re-ingested below.
        try:
            retrieved, retrieved_doc_ids = self._retrieve_chunks(query)
        except Exception as retrieval_error:
            print(f"Knowledge base retrieval failed, continuing without it: {retrieval_error}")
            retrieved, retrieved_doc_ids = "", ()
        sources.extend(self._resolve_source_labels(retrieved_doc_ids))
        if context:
            base_context = context
            context_str = (
                base_context + "\n\nRELATED KNOWLEDGE BASE CONTENT:\n" + retrieved
                if retrieved
                else base_context
            )
        else:
            base_context = retrieved
            context_str = base_context

        # Live web search: fetch current facts and fold them into the context —
        # prompt builders treat context as internal research, so even prompts
        # that say "use ONLY the internal research" will use the live data
        research_topic = (
            self._build_research_topic(query, category_id)
            if self._should_use_web_search(query, category_id)
            else None
        )
        if research_topic:
            try:
                future = self.executor.submit(in_context(self._fetch_live_web_data), research_topic)
                live_facts, web_sources = future.result(timeout=WEB_SEARCH_TIMEOUT_SEC)
                if live_facts:
                    sources.extend(web_sources)
                    context_str = (
                        context_str
                        + "\n\nLIVE WEB DATA (current figures fetched via Google Search"
                        + " — prefer these for statistics and recent events, and state"
                        + " their dates):\n"
                        + live_facts
                    )
                    telemetry.mark("websearch_ms")
                    print("Live web search ENABLED — current facts added to context")
            except Exception as web_error:
                print(
                    "Live web research failed, continuing with training data only: "
                    f"{type(web_error).__name__}: {web_error}"
                )

        # Detect limits
        max_lines = detect_max_lines_from_query(query)
        sentence_limit = detect_sentence_limit(query)

        # Build the constraint string (prioritizes sentences if both exist)
        # Note: line_rule_str in the prompt calls below will now carry the strict message
        # We can pass this single string to prompts that accept 'line_rule' or similar.
        length_constraint_str = build_length_constraint(max_lines, sentence_limit)

        # Keep backward compatibility for prompt functions expecting line_rule_str
        line_rule_str = length_constraint_str

        is_rewrite = is_rewrite_intent(query)

        print("generate_content called with:")
        print(f"  - category_id: {category_id}")
        print(f"  - query: {query[:100] if query else 'None'}...")
        print(f"  - context length: {len(context_str)} chars")
        print(
            f"  - context preview: {context_str[:100] if context_str else 'EMPTY'}..."
        )

        prompt = None

        # Prioritize specific paragraph targeting
        target_paragraph = detect_target_paragraph(query)
        if target_paragraph:
            paragraphs = target_paragraph
        else:
            paragraphs = extract_paragraph_count(query)

        paragraph_rule = build_paragraph_constraint(paragraphs)

        has_line_constraint = max_lines is not None
        has_sentence_constraint = sentence_limit is not None

        # Multi-turn: a follow-up updates the previous response in this session
        # directly — category templates would reshape it into a fresh single
        # document or refuse it as out of scope. Focused paragraph rewrites
        # keep their existing dedicated path below.
        is_focused_rewrite = is_rewrite and (
            target_paragraph or "only" in (query or "").lower()
        )
        is_follow_up = bool(conversation_history) and is_follow_up_query(query)

        # A bare edit command ("refine it", "make it better") with content but
        # no session history: refine that content directly. Without this it
        # would fall to category generation, which treats the command as a
        # topic and produces a different project instead of refining.
        is_bare_refine = (
            is_contentless_edit_command(query) and bool(context) and not is_follow_up
        )

        # ---- ROUTING (category templates unchanged) ----
        # A lookup question ("Which issue mentioned X?") is answered from the
        # context instead of being reshaped into a fresh page or newsletter.
        if is_question_query(query) and not is_follow_up and not is_rewrite:
            prompt = LottiePrompts.build_answer_prompt(query=query, context_str=context_str)
            telemetry.mark("question_answer")
            print("Lookup question: answering from context instead of generating")

        elif is_follow_up and not is_focused_rewrite:
            prompt = LottiePrompts.build_multi_turn_prompt(
                query=query,
                conversation_history=conversation_history,
                context_str=context_str,
                length_constraint=length_constraint_str,
            )
            telemetry.mark("multi_turn")
            print(
                f"Multi-turn follow-up: building on {len(conversation_history)} prior exchange(s)"
            )

        elif is_bare_refine:
            # Treat the existing content as a one-turn conversation so the
            # multi-turn prompt refines it in place — keeping the same
            # structure/format (title, year, source, narrative). The focused
            # rewrite prompt would strip that structure.
            synthetic_history = [
                {"prompt": "(the current content)", "response": base_context}
            ]
            prompt = LottiePrompts.build_multi_turn_prompt(
                query=query,
                conversation_history=synthetic_history,
                context_str="",
                length_constraint=length_constraint_str,
            )
            telemetry.mark("bare_refine")
            print(
                "Bare refine command with content: refining in place, structure preserved"
            )

        elif category_id == 2:
            if has_sentence_constraint:
                prompt = build_definition_prompt(
                    query=query, context_str=context_str, sentence_limit=sentence_limit
                )

            elif has_line_constraint:
                prompt = build_full_understanding_prompt(
                    query=query,
                    context_str=context_str,
                    topic=subpage,
                    max_lines=max_lines,
                    line_rule=line_rule_str,
                )

            elif is_rewrite and (target_paragraph or "only" in query.lower()):
                # Partial / Focused Rewrite (e.g. "Update paragraph 1", "Explain only financeability")
                prompt = LottiePrompts.build_focused_rewrite_prompt(
                    query=query,
                    target_section="CONTENT",
                    relevant_context=context_str,
                    paragraph_constraint=paragraph_rule,
                )

            else:
                # Global Update or New Generation -> ALWAYS Force Structure
                prompt = build_full_understanding_prompt(
                    query=query,
                    context_str=context_str,
                    topic=subpage,
                    max_lines=max_lines,
                    line_rule=line_rule_str,
                )

        elif category_id == 3:
            if is_rewrite and (target_paragraph or "only" in query.lower()):
                prompt = LottiePrompts.build_focused_rewrite_prompt(
                    query=query,
                    target_section="CONTENT",
                    relevant_context=context_str,
                    paragraph_constraint=paragraph_rule,
                )
            else:
                # The page's configured pillar wins; keyword/context detection
                # is only the fallback for unconfigured pages
                detected_cat = SUB_CATEGORY_IDS.get((sub_category or "").upper())
                if detected_cat:
                    print(f"Using page-configured sub-category: {sub_category}")
                else:
                    detected_cat = detect_case_study_category(query, context_str)
                prompt = build_project_case_study_prompt(
                    query=query,
                    context_str=context_str,
                    project_sources={},
                    category_id=detected_cat,
                    line_rule=line_rule_str,
                )

        elif category_id == 4:
            if is_rewrite and (target_paragraph or "only" in query.lower()):
                prompt = LottiePrompts.build_focused_rewrite_prompt(
                    query=query,
                    target_section="CONTENT",
                    relevant_context=context_str,
                    paragraph_constraint=paragraph_rule,
                )
            else:
                prompt = build_resource_prompt(
                    query=query,
                    context_str=context_str,
                    resource_type="",
                    sources="",
                    line_rule=line_rule_str,
                )

        elif category_id == 5:
            if is_rewrite and (target_paragraph or "only" in query.lower()):
                prompt = LottiePrompts.build_focused_rewrite_prompt(
                    query=query,
                    target_section="CONTENT",
                    relevant_context=context_str,
                    paragraph_constraint=paragraph_rule,
                )
            else:
                prompt = build_policy_prompt(
                    query=query,
                    context_str=context_str,
                    scope=detect_policy_scope(query),
                    sources="",
                    line_rule=line_rule_str,
                )

        elif category_id == 7:
            if is_rewrite and (target_paragraph or "only" in query.lower()):
                prompt = LottiePrompts.build_focused_rewrite_prompt(
                    query=query,
                    target_section="CONTENT",
                    relevant_context=context_str,
                    paragraph_constraint=paragraph_rule,
                )
            else:
                newsletter_season, newsletter_year = detect_season_and_year(query)
                prompt = build_quarterly_newsletter_prompt(
                    query=query,
                    context_str=context_str,
                    season=newsletter_season,
                    year=newsletter_year,
                    line_rule=line_rule_str,
                )

        # LOTS (new initiatives / projects / cards)
        elif category_id == 6:
            if is_rewrite and (target_paragraph or "only" in query.lower()):
                # Partial / Focused Rewrite
                prompt = LottiePrompts.build_focused_rewrite_prompt(
                    query=query,
                    target_section="CONTENT",
                    relevant_context=context_str,
                    paragraph_constraint=paragraph_rule,
                )
            else:
                # Global Update -> Force Structure
                prompt = build_lots_prompt(
                    query=query,
                    context_str=context_str,
                    topic=subpage,
                    max_lines=max_lines,
                    line_rule=line_rule_str,
                )

        # Social media content generation
        elif category_id == 8:
            if is_rewrite and (target_paragraph or "only" in query.lower()):
                prompt = LottiePrompts.build_focused_rewrite_prompt(
                    query=query,
                    target_section="CONTENT",
                    relevant_context=context_str,
                    paragraph_constraint=paragraph_rule,
                )
            else:
                platform = subpage if subpage else "x"
                prompt = build_social_media_post_prompt(
                    topic=query,
                    context_str=context_str,
                    platform=platform,
                    tone="informative",
                    length="short",
                )
                telemetry.mark("social_ms")

        # If we didn't build a prompt (unknown category or routing), return out-of-scope text
        if not prompt:
            print(
                "No prompt was constructed for this request; returning out-of-scope message."
            )
            telemetry.mark("llm_skipped")
            return OUT_OF_SCOPE_TEXT, telemetry.export(), [], 0

        # Rejection is a training signal: show recent rejected drafts of this
        # content so the model produces something meaningfully different
        if rejected_feedback:
            avoid_block = (
                "\n\nPREVIOUSLY REJECTED DRAFTS: The user rejected the following earlier "
                "draft(s) of this content. Generate a meaningfully different and better "
                "version; do not repeat their structure, phrasing, or weaknesses."
            )
            for i, item in enumerate(rejected_feedback, 1):
                avoid_block += f"\n\nRejected draft {i}"
                if item.get("note"):
                    avoid_block += f" (user note: {item['note']})"
                avoid_block += f":\n{item['text']}"
            prompt += avoid_block
            print(
                f"Added {len(rejected_feedback)} rejected draft(s) as avoidance signal"
            )

        # Dedup: projects the user has already seen on this page must not come
        # back as new items in project-list sections (case studies, lots).
        # Skipped on follow-ups — there the conversation history governs what to
        # keep/extend, and a "don't reintroduce these" rule would contradict it
        # (e.g. "add KPF to project 3" / "give me 5 more" need the existing list).
        excluded_seen = 0
        if DEDUP_ENABLED and seen_items and category_id in DEDUP_CATEGORY_IDS and not is_follow_up:
            excluded_seen = len(seen_items)
            prompt += (
                "\n\nPREVIOUSLY GENERATED PROJECTS (already shown to the user on "
                "this page in earlier generations):\n"
                + "; ".join(seen_items)
                + "\nSTRICT RULE: Do NOT introduce any of the projects above as new "
                "projects, case studies, or examples — pick different ones instead. "
                "They may only remain if the user's request edits existing content "
                "that already contains them."
            )
            telemetry.mark("dedup_filter")
            print(f"Dedup: excluding {excluded_seen} previously generated project(s)")

        # Asking for new/more/other projects means "not already on Lot21":
        # the loaded Lot21 pages are in the knowledge context, so name them
        # as off-limits instead of leaving the model to guess.
        if (
            category_id in DEDUP_CATEGORY_IDS
            and not is_follow_up
            and re.search(
                r"\b(new|more|additional|other|not (?:already|currently) (?:on|in|listed)|excluding|exclude)\b",
                (query or "").lower(),
            )
        ):
            prompt += (
                "\n\nEXISTING LOT21 LISTINGS: The knowledge context above may include "
                "projects and initiatives already published on lot21.org. Treat every "
                "project named in the knowledge context as already listed. STRICT RULE: "
                "do NOT propose any of them as new; choose projects that are not yet on "
                "Lot21, and say so if you cannot find enough."
            )
            telemetry.mark("exclude_existing")

        # The user's saved content preferences and standing instructions apply
        # to every text prompt
        prompt += standing_instructions_block(user_id)
        # A word count in the request beats the page's fixed headings, which the
        # model otherwise keeps (asked for 100 words, it wrote 400-700)
        word_limit = detect_word_limit(query)
        if word_limit:
            prompt += (
                f"\n\nLENGTH ASKED FOR IN THIS REQUEST (overrides every length, structure "
                f"and heading rule above, including saved preferences): write about "
                f"{word_limit} words in total: no fewer than {round(word_limit * 0.9)} and "
                f"no more than {round(word_limit * 1.1)}. "
                "If that is too short for the required headings, leave the headings out "
                "and write plain paragraphs."
            )
        hide_sources = not get_content_preferences(user_id)["include_sources"]
        if hide_sources:
            sources = []

        telemetry.add_text_cost(prompt)

        print(
            f"Starting text generation for query: {query[:100]}..."
        )  # Log first 100 chars

        resp = None
        try:
            future = self.executor.submit(in_context(self._generate_text_content), prompt)
            resp = future.result(timeout=TEXT_MODEL_TIMEOUT_SEC)
            print("Text generation completed successfully")
        except Exception as e:
            print(f"Error during text generation: {str(e)}")

        # Automatic model fallback: one silent retry on the backup model when
        # the primary failed, timed out, or returned an empty/blocked response
        if not self._safe_response_text(resp).strip():
            print(
                f"Primary model gave no usable response; retrying with {self.fallback_model_id}"
            )
            try:
                future = self.executor.submit(
                    in_context(self._generate_fallback_text_content), prompt
                )
                resp = future.result(timeout=TEXT_MODEL_TIMEOUT_SEC)
                telemetry.mark("llm_fallback_model")
                print("Fallback model generation completed")
            except Exception as fallback_error:
                telemetry.mark("llm_error")
                print(f"Fallback model also failed: {str(fallback_error)}")

        # Re-ingest only the original context — web facts age fast, so they
        # should not be written into permanent training data. Best-effort:
        # a training-data write failure must never destroy the generated
        # response the user is waiting for.
        if resp and base_context and not max_lines:
            try:
                load_data_with_tracking(
                    scraped_content=base_context,
                    collection_name="training_data",
                    user_id=user_id,
                    source_url="RAG_GENERATION",
                )
            except Exception as ingest_error:
                telemetry.mark("reingest_failed")
                print(
                    f"Context re-ingestion failed (response still returned): {ingest_error}"
                )

        telemetry.mark("llm_ms")

        # Log full response length and content
        response_text = self._safe_response_text(resp)
        # If the model returned an empty body, surface a friendly error message
        if not response_text or not response_text.strip():
            telemetry.mark("llm_empty_response")
            print("AI returned an empty response; substituting UNREACHABLE_TEXT")
            response_text = UNREACHABLE_TEXT
        elif hide_sources:
            response_text = strip_sources_section(response_text)

        response_length = len(response_text)
        print(f"\n{'=' * 80}")
        print(f"RESPONSE GENERATED - Length: {response_length} chars")
        print(f"{'=' * 80}")
        print(f"FULL RESPONSE TEXT:\n{response_text}")
        print(f"{'=' * 80}\n")

        return response_text, telemetry.export(), sources, excluded_seen

    # ---------------- IMAGE ----------------
    def _generate_image_content(self, final_prompt):
        """Generate image content without aggressive caching"""
        try:
            parts = [types.Part.from_text(text=final_prompt)]
            resp = self.image_client.models.generate_content(
                model=IMAGE_MODEL_ID,
                contents=[types.Content(role="user", parts=parts)],
                config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
            )

            if not resp or not getattr(resp, "candidates", None):
                print("Image generation: No candidates in response")
                return None

            for part in resp.candidates[0].content.parts:
                if hasattr(part, "inline_data") and part.inline_data:
                    return base64.b64encode(part.inline_data.data).decode("utf-8")
                if hasattr(part, "image") and part.image:
                    return base64.b64encode(part.image.image_bytes).decode("utf-8")

            print("Image generation: No image data found in response parts")
            return None
        except Exception as e:
            print(f"Image generation error in _generate_image_content: {str(e)}")
            _raise_if_image_limit(e)
            return None

    @labelled("Lot21 AI image")
    def generate_visual(
        self,
        prompt,
        context=None,
        ref_images_b64=None,
        force_style=None,
        conversation_history=None,
    ):
        telemetry = Telemetry()
        telemetry.mark("image_ms")

        visual_mode = force_style or detect_visual_mode(prompt, conversation_history)
        final_prompt = build_image_prompt(
            query=prompt,
            context=context,
            style_key=visual_mode,
            conversation_history=conversation_history,
            has_reference=bool(ref_images_b64),
        )

        try:
            if ref_images_b64:
                parts = [types.Part.from_text(text=final_prompt)]
                for img in ref_images_b64:
                    # The page sends data URLs ("data:image/jpeg;base64,..."):
                    # decoding the prefix too corrupts the image
                    header, _, data = img.rpartition(",")
                    mime = header[5:].split(";")[0] if header.startswith("data:") else "image/png"
                    parts.append(
                        types.Part.from_bytes(data=base64.b64decode(data), mime_type=mime)
                    )

                resp = self.image_client.models.generate_content(
                    model=IMAGE_MODEL_ID,
                    contents=[types.Content(role="user", parts=parts)],
                    config=types.GenerateContentConfig(response_modalities=["IMAGE"]),
                )

                if resp and getattr(resp, "candidates", None):
                    for part in resp.candidates[0].content.parts:
                        if hasattr(part, "inline_data") and part.inline_data:
                            return base64.b64encode(part.inline_data.data).decode(
                                "utf-8"
                            )
                        if hasattr(part, "image") and part.image:
                            return base64.b64encode(part.image.image_bytes).decode(
                                "utf-8"
                            )
                return None
            else:
                return self._generate_image_content(final_prompt)

        except TimeoutError as e:
            telemetry.mark("image_timeout")
            print(f"Image generation timeout: {str(e)}")
            return None
        except OSError as e:
            telemetry.mark("image_network_error")
            print(f"Image generation network error (DNS/connection): {str(e)}")
            print("  - Check internet connectivity")
            print(f"  - Check IMAGE_MODEL_ID endpoint: {IMAGE_MODEL_ID}")
            return None
        except Exception as e:
            telemetry.mark("image_error")
            print(f"Image generation error: {type(e).__name__}: {str(e)}")
            _raise_if_image_limit(e)
            return None

    # ---------------- ENTRY POINT ----------------
    def rag_entry_point(
        self,
        query,
        subpage=None,
        context_override=False,
        user_id=None,
        image_base_64=None,
        image_attachment_mode="text_only",
        category_id=None,
        context=None,
        prompt_session_id=None,
        rejected_feedback=None,
        sub_category=None,
        conversation_history=None,
        seen_items=None,
    ):
        if image_attachment_mode == "text_only":
            text, telemetry, sources, excluded_seen = self.generate_content(
                query=query,
                category_id=category_id,
                subpage=subpage,
                context=context,
                user_id=user_id,
                rejected_feedback=rejected_feedback,
                sub_category=sub_category,
                conversation_history=conversation_history,
                seen_items=seen_items,
            )
            return {
                "text": text,
                "images": [],
                "telemetry": telemetry,
                "sources": sources,
                "excluded_seen": excluded_seen,
            }

        if image_attachment_mode == "image_only":
            limit_text = ""
            try:
                image = self.generate_visual(
                    prompt=query,
                    context=context,
                    ref_images_b64=image_base_64,
                    conversation_history=conversation_history,
                )
            except ImageLimitReached:
                image, limit_text = None, IMAGE_LIMIT_TEXT
            return {
                "text": limit_text,
                "images": [image] if image else [],
                "telemetry": None,
                "sources": [],
                "excluded_seen": 0,
            }

        if image_attachment_mode == "image_and_text":
            futures = {
                "text": self.executor.submit(
                    in_context(self.generate_content),
                    query=query,
                    category_id=category_id,
                    subpage=subpage,
                    context=context,
                    user_id=user_id,
                    rejected_feedback=rejected_feedback,
                    sub_category=sub_category,
                    conversation_history=conversation_history,
                    seen_items=seen_items,
                ),
                "image": self.executor.submit(
                    in_context(self.generate_visual),
                    prompt=query,
                    context=context,
                    ref_images_b64=image_base_64,
                    conversation_history=conversation_history,
                ),
            }

            telemetry = None
            text = None
            sources = []
            excluded_seen = 0

            try:
                text, telemetry, sources, excluded_seen = futures["text"].result(
                    timeout=TEXT_MODEL_TIMEOUT_SEC
                )
            except Exception as e:
                print(f"Error during text generation in image_and_text mode: {str(e)}")

            image = None
            try:
                image = futures["image"].result(timeout=IMAGE_MODEL_TIMEOUT_SEC)
            except ImageLimitReached:
                # Keep the text; say why there is no image only when there is nothing else to show
                text = text or IMAGE_LIMIT_TEXT
            except Exception as e:
                print(f"Error during image generation in image_and_text mode: {str(e)}")

            print("Completed image_and_text generation")
            print(f"  - Generated text length: {len(text) if text else 0} chars")
            print(f"  - Generated image present: {'Yes' if image else 'No'} ")

            return {
                "text": text,
                "images": [image] if image else [],
                "telemetry": telemetry,
                "sources": sources,
                "excluded_seen": excluded_seen,
            }

        return {
            "text": UNREACHABLE_TEXT,
            "images": [],
            "telemetry": None,
            "sources": [],
            "excluded_seen": 0,
        }
