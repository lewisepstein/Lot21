# Design Spec — Safe Hardening Batch (Lottie backend)

- **Date:** 2026-07-16
- **Status:** approved (design); pending spec review
- **Scope ceiling:** *Safe batch only* — zero client-visible response changes. Chosen deliberately because the API is live in production and existing client functionality must not break.
- **Source of findings:** `audit-report-2026-07-16.md` (full 6-agent audit). This spec implements only the subset that is provably safe.

## Goal

Apply the four lowest-risk audit fixes without changing any response that an existing client (the in-repo Jinja templates, or any external caller) consumes, and prove the absence of behavior change with characterization tests run before and after.

## Non-goals (explicitly deferred to a separate future plan)

Pagination, `response_model`, status-code changes (201/204), `extra="forbid"`, `get_db` DI / layering refactor, the 11 `@require_session_auth` page routes, the 7 agent `request.json()` routes, the 3 WordPress async routes, shared-clients/lifespan, removing secret defaults, migration changes, dependency pinning, CORS/TrustedHost/security-headers middleware. **None of these are in scope here.**

## Verified current-state facts (no assumptions)

- `main.py` was edited earlier this session: the `/prime-sperm/auth` route and its import are already removed. `grep` confirms `testing_module.prime_sperm` has no importer — the file is dead code.
- 82 `print()` calls remain in `app/` (excl. `alembic/`), including credential prints at `auth_module/auth_utils.py:129,157,161`.
- `auth_module/auth_utils.py:242` uses `except jwt.JWTError` — PyJWT does not define that name (correct form `jwt.PyJWTError` is used at `:223`).
- Route classification (AST-verified, incl. `await` / `async with` / `async for` / `yield` detection): 62 route functions → **41 convertible** to `def`, 10 excluded (async construct in body), 11 excluded (`@require_session_auth` wrapper `await`s the function).
- A Postgres DB is reachable and at migration head `b3f4e7a2c9d1` — but tests will NOT target it; a throwaway DB is used.

## The four changes

### Change 1 — Delete dead `prime_sperm.py`
- **File:** `app/testing_module/prime_sperm.py` (delete).
- **Rationale:** unreachable code containing hardcoded credentials + a client-derivable Fernet key (audit C1). No importer remains.
- **Client impact:** none (not routed).
- **Note:** leave `app/testing_module/__init__.py`; removing the package dir is optional and out of scope.

### Change 2 — Remove all 82 `print()` calls in `app/`
- **Files:** every `app/**/*.py` containing `print(` except `app/alembic/**`.
- **Method:** delete standalone `print(...)` statements. **Guardrail:** where a `print` is the *sole* statement of a block (`if/for/else/try`), remove the block or replace with a no-op so no empty suite / syntax error is introduced. Do not convert to `logger` calls (that would change logging output — out of scope).
- **Priority lines:** `auth_utils.py:129,157,161` (credential/PII leakage).
- **Client impact:** none (stdout only).

### Change 3 — Fix JWT exception name
- **File/line:** `app/auth_module/auth_utils.py:242`.
- **Edit:** `except jwt.JWTError:` → `except jwt.PyJWTError:`.
- **Client impact:** only the error path — a logout with an invalid/expired token currently raises `AttributeError` → 500; after the fix it returns the intended 401. Happy path unchanged.

### Change 4 — Convert 41 pure-sync routes `async def` → `def`
- **Why safe:** FastAPI runs plain `def` path operations in its threadpool, so the response is byte-identical; the only difference is the handler no longer blocks the event loop. This is the highest-leverage performance fix with no contract change.
- **Guardrails (all must hold per route):**
  1. Change **only** the `def` keyword — signature, decorators, parameters, body, and return statements stay identical.
  2. Never convert a function containing `await`, `async with`, `async for`, or `yield`.
  3. Never convert a function decorated with `@require_session_auth` (its wrapper `await`s the callee).
  4. Re-run the classifier (committed to the repo as `scripts/classify_routes.py`) as a gate; the convertible set must remain exactly these 41.
- **The 41 routes (verified):**

| File | Line | Function |
|---|---|---|
| agent_module/agent.py | 89 | get_api_credentials |
| agent_module/agent.py | 150 | get_schedule_settings |
| agent_module/agent.py | 214 | get_content_settings |
| agent_module/agent.py | 278 | get_model_settings |
| agent_module/agent.py | 338 | get_image_model_settings |
| agent_module/agent.py | 365 | get_training_history_endpoint |
| agent_module/agent.py | 456 | delete_training_record |
| agent_module/agent.py | 549 | get_training_record_versions |
| agent_module/agent.py | 597 | restore_training_record_version |
| auth_module/auth.py | 39 | login |
| auth_module/auth.py | 117 | logout |
| auth_module/auth.py | 154 | password_reset |
| auth_module/auth.py | 189 | password_change |
| category_module/category.py | 70 | create_category |
| content_module/content.py | 101 | create_content |
| content_module/content.py | 193 | add_draft_content |
| content_module/content.py | 300 | user_save_as_draft |
| content_module/prompt_history.py | 37 | get_prompt_history |
| content_module/prompt_history.py | 79 | get_content_history |
| content_module/prompt_history.py | 101 | restore_content_history_version |
| content_module/prompt_history.py | 134 | set_action_prompt_history |
| content_module/prompt_history.py | 193 | get_all_prompt_history |
| dashboard_module/dashboard.py | 83 | dashboard_data |
| download_module/download_routes.py | 63 | download_content |
| download_module/download_routes.py | 101 | download_freeform_message |
| download_module/download_routes.py | 128 | download_category |
| freeform_module/freeform.py | 68 | create_new_project |
| freeform_module/freeform.py | 101 | list_projects |
| freeform_module/freeform.py | 132 | get_project |
| freeform_module/freeform.py | 160 | update_existing_project |
| freeform_module/freeform.py | 194 | delete_existing_project |
| freeform_module/freeform.py | 224 | get_project_chat_history |
| freeform_module/freeform.py | 253 | send_chat_message |
| main.py | 27 | login_page |
| page_modules/page.py | 115 | create_page |
| page_modules/page.py | 229 | get_page |
| page_modules/page.py | 273 | update_page_endpoint |
| page_modules/page.py | 340 | delete_page_record |
| page_modules/page.py | 369 | delete_pages |
| wordpress_module/wordpress_routes.py | 199 | publish_status |
| wordpress_module/wordpress_routes.py | 229 | list_published |

- **Deferred (documented, not changed):** the 11 `@require_session_auth` page routes still block the loop via the decorator's sync session lookup; the 10 async-construct routes keep their real `await`s. Both are follow-up work.

## Verification strategy

1. **Characterization tests** — new `tests/` dir; `pytest` + `pytest-asyncio` + `httpx.AsyncClient(ASGITransport)` as **dev-only** deps (runtime `requirements.txt` untouched; add a `requirements-dev.txt` plus a `pytest.ini` with `asyncio_mode=auto`).
   - **Test DB:** a fresh throwaway Postgres (empty + `alembic upgrade head`, or restored from `lottie_backup.sql`), pointed at via a test env file. Never the shared/live DB.
   - **Auth:** mint a test JWT via `create_access_token` and/or seed a `sessions` row for the token routes; for the write paths, create then delete on the throwaway DB.
   - **Assertions:** capture status code + response body for the golden paths on the current baseline, then re-run after the changes and assert **identical** — `/auth/login`, `/auth/logout`, `/user/dashboard-data`, content list + prompt history, pages list + get, freeform projects + chat + history, the three downloads.
   - **Import/startup test:** importing `app.main` and mounting all routers raises no error — catches empty-block syntax slips from print removal and any bad conversion.
2. **Manual golden-path click-through** in a browser as the final gate (login → each page → create page/content/category → chat → download → logout).
3. **Classifier gate:** re-run the route classifier; convertible set must equal the 41 above.

## Delivery & rollback

- **Branch:** `chore/safe-hardening-batch` off the current branch. Never commit directly to `develop`/`main`.
- **Commit order (all held until final user approval — no incremental commits):**
  1. characterization test harness + baseline snapshots + classifier script
  2. delete `prime_sperm.py`
  3. remove `print()` calls
  4. jwt exception fix
  5. **41-route conversion (isolated, last commit)**
- **One PR** for review.
- **Rollback:** every change is independently revertible; the route conversion is isolated in the final commit, so a single `git revert` restores the prior async behavior without losing the other fixes.

## Success criteria

- Characterization tests: byte-identical responses before vs after.
- Import/startup test: green.
- Manual golden paths: unchanged behavior.
- Zero response-shape changes; no runtime dependency added.
