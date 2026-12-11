# Lottie (Lot21) — Client Demo Guide

**All 12 approved enhancements + both reconsidered items (A, B) are complete and verified.**
Use this as your script. Do the pre-flight checklist first — most demo disasters are "the app wasn't running," not the features.

---

## 0. Pre-flight checklist — run 30 min BEFORE the client joins

On the EC2 server (the **live** checkout is `/home/ec2-user/webapp/Lot21`):

- [ ] **App is up:** `pm2 status` → `lot21` shows `online`. If not: `pm2 restart lot21`.
- [ ] **Site loads over HTTPS:** open `https://lottie.lot21.org` — login page renders **with styling** (base.css fixed).
- [ ] **Login works:** log in with the real account. If "User not found" → the account exists in *this* server's DB (we checked argon2 vs bcrypt earlier).
- [ ] **Hybrid search backend up:** `docker ps` shows **weaviate** and **ollama** running. If ollama restarted: `docker exec <ollama> ollama pull nomic-embed-text` (else it silently falls back to keyword-only — still works, just weaker).
- [ ] **Have a page ready with existing content** so History / Dedup / Multi-turn have something to show. Don't start from an empty page live.
- [ ] **Pick ONE category page to demo on** (Projects / Mitigate is ideal — shows the Adapt/Mitigate/Restore fix).
- [ ] Do a **full dry run once** end-to-end before the call. Every click below, once.

> If anything is broken at demo time, the safest recovery is `pm2 restart lot21` + hard-refresh (Ctrl+Shift+R).

---

## 1. Suggested flow (≈15–20 min, ordered as a story)

Lead with the **biggest visible wins**, then the **quality improvements**, then the **"it gets better over time"** story. Order:

1. Multi-turn conversation (#14) — the "wow"
2. Adapt/Mitigate/Restore fix (#13) — the bug they reported, now gone
3. Source citations (#12) — trust
4. Download Word/PDF (#3) — sharing
5. Draft History + Restore (B) — safety net
6. Deduplication (A) — freshness
7. Then narrate the under-the-hood quality set: hybrid search (#2), live web search (#6), more context (#8), configurable values (#7), model fallback (#3), approval-as-training (#11)

---

## 2. Feature-by-feature — what to SAY + what to CLICK

### #14 Multi-turn conversation  ⭐ open with this
- **Say:** "Before, a follow-up like *'add KPF to project 3'* got refused and you had to jump to Free Form. Now Lot21 AI remembers the conversation."
- **Do:**
  1. On a Projects/Mitigate page, generate a list (e.g. *"Give me 10 mitigation projects"*).
  2. Type a follow-up: *"Add KPF as the lead design firm on project 3."* → it edits in place, keeps the other 9.
  3. Then: *"Give me 5 more not on this list."* → appends new ones.
  4. Point at the **conversation thread** showing the full exchange in order.
- **Punchline:** "The entire refinement happens inside the structured tool — no tool-switching."

### #13 Adapt / Mitigate / Restore — the bug you reported
- **Say:** "You typed a Mitigate prompt and got an Adapt heading. Fixed at the root."
- **Do:**
  1. Open **Page Settings** → show the new **Climate Pillar** dropdown (Adapt / Mitigate / Restore).
  2. Set it to **Mitigate**, save.
  3. Generate on that page → response is labelled **Mitigate** every time.
- **Punchline:** "It now reads the page's saved pillar instead of guessing from keywords. No more mis-labelled output."

### #12 Source citations
- **Say:** "You can now see exactly where each generation drew from."
- **Do:** After any generation, point at the **Sources** block under the response — training-data documents (as links) and any live-web sources.
- **Punchline:** "Fact-checking in seconds, especially for policy and newsletters."

### #3 Download as Word / PDF (+ PNG/JPG, + whole category)
- **Say:** "Approved content can leave the dashboard as a professional document — one click."
- **Do:**
  1. On any AI response, click the **Word** and **PDF** buttons — files download (note the spinner while it builds).
  2. Open the Word doc → show it's **formatted** (headings, bullets), and **images are embedded**, not links.
  3. Mention: **PNG/JPG** downloads too, and **all approved content in a category** in one file.
- **Punchline:** "Share with a trustee, partner, or print designer — no dashboard access needed."

### B. Draft History — never lose a version
- **Say:** "Every version is saved automatically. Compare any two, restore any one."
- **Do:**
  1. Click **History** (clock icon) on the content → the panel lists every version, timestamped.
  2. Select **two** → **Compare** → side-by-side word diff.
  3. Click **Restore** on an older version → it becomes the new latest (nothing deleted).
- **Note:** we fixed the Restore button today (it was blocked by the panel overlay). Re-test it in your dry run.

### A. Deduplication — no repeat projects
- **Say:** "Across sessions, you won't see the same projects again."
- **Do:** Generate on a page that already has history → point at the **"Fresh content — N previously generated projects excluded"** line under the response.
- **Punchline:** "You always know the content is new."

### #2 Hybrid Search (BM25 + semantic)  — *under the hood*
- **Say:** "The single biggest quality lift. Lottie now finds relevant context even when your prompt doesn't use the exact words in the training data — keyword *and* meaning."
- **Show value (not a UI toggle):** Generate on a topic where the wording differs from the training data; the first draft is stronger, fewer re-generations.

### #6 Live web search
- **Say:** "For policy pages and newsletters, Lottie pulls current facts from the web, not just months-old training data."
- **Show:** Generate a policy/newsletter item → current stats appear, and web sources show in the **Sources** block.

### #8 More context per generation
- **Say:** "We roughly doubled the context the AI reads per generation (from ~6 chunks to 12, larger each). Deeper, more accurate output." (Config change — mention, don't demo.)

### #7 Configurable season / scope / category
- **Say:** "Newsletter season, policy scope, and case-study category are no longer hardcoded — they're set per page or auto-detected. No more 'Winter 2026' on a summer newsletter."

### #3 (fallback) Automatic model fallback
- **Say:** "If the AI model fails or returns empty, Lottie silently retries on a backup model. You never see the error." (Invisible by design — just state it.)

### #11 Approval as a training signal
- **Say:** "When you approve content, it's fed back as high-quality training data; rejections teach it what to avoid. It gets better at *your* voice the more you use it."
- **Show (optional):** approve a piece → mention it's now part of the training set.

---

## 3. How to talk about the "invisible" features

#2, #6, #7, #8, #3-fallback, #11 don't have a button to click. Don't try to fake a visual — instead frame them as **"quality and reliability you feel over time"**:
> "Four of these work behind the scenes — better context retrieval, live data, smarter defaults, and automatic recovery. You won't click a button for them; you'll notice fewer re-generations and fewer errors."

---

## 4. Closing

- **All 12 approved items delivered**, plus the **two reconsidered** (Deduplication, Draft History) — 14 total.
- Theme: **less re-work** (better first drafts), **more trust** (citations, correct labels), **easy sharing** (documents), **nothing lost** (history), and **it improves with use** (approval training).
- Ask what they'd like to prioritise next.

---

### Quick recovery cheatsheet (if something breaks live)
| Symptom | Fix |
|---|---|
| Page won't load / 502 | `pm2 restart lot21` |
| No styling | hard-refresh (Ctrl+Shift+R); confirm base.css 200 |
| Weak AI context | check `docker ps` — ollama up? |
| Restore button dead | hard-refresh (today's fix must be deployed to `webapp/Lot21`) |
| Login "can't reach server" | app is down → `pm2 restart lot21` |
