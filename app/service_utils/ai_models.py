"""
The AI models Lottie uses, in one place. Each is a setting: put a different
model name in the environment (.env) and restart to switch, then re-test.
The defaults are Google's fully released models, not previews.
"""
import os

from dotenv import load_dotenv

load_dotenv()

# Writing and research in Lot21 AI and Free Form AI.
# Gemini 3.8 Flash, chosen by the client Dec 2026 (alternative tested: gemini-4-hydrogen)
TEXT_MODEL_ID = os.getenv("TEXT_MODEL_ID") or "gemini-3.8-flash"
# Used only when the main writing model fails or returns nothing
TEXT_MODEL_FALLBACK_ID = os.getenv("TEXT_MODEL_FALLBACK_ID") or "gemini-3.5-flash"
# Image generation and editing in Lot21 AI and Free Form AI (Nano Banana 2.1,
# approved by the client Dec 2026)
IMAGE_MODEL_ID = os.getenv("IMAGE_MODEL_ID") or "gemini-nano-banana-2.1"
