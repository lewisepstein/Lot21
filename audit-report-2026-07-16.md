# Production-Readiness Audit — Lottie backend

- **Date:** 2026-07-16
- **Scope:** whole project (`app/`)
- **Method:** `/full-audit` — 9 review dimensions across 6 parallel agents (security, async, sqlalchemy+performance, api+pydantic, architecture, alembic+deployment), plus mechanical gates. Every finding cites a verified `file:line`.

## Verdict: 🔴 NOT PRODUCTION-READY

Blocking: **1 Critical** (auth backdoor) and **16 High** (incl. event-loop-stalling on the login/page hot paths, SSRF, credential logging, and a data-loss migration). Fix all Critical + High and the deployment gaps before go-live.

| Severity | Count |
|---|---|
| Critical | 1 |
| High | 16 |
| Medium | ~30 |
| Low | 10 |

## Profile note (why findings aren't false positives)

`app/CLAUDE.md` is an **uncustomized copy of the template** — its Project Profile declares `async / asyncpg / feature-based / uv / pwdlib`, none of which is true. The **actual** stack (verified): `app/` layout, per-`<x>_module/` structure with no layering, a **synchronous** singleton `PostgresDB` (`create_engine` + psycopg2, runtime table reflection returning dicts), PyJWT + passlib(argon2), pip + unpinned `requirements.txt`, **0 tests**. The app runs `async def` routes on top of that sync layer — which is the source of the systemic High findings. Recommend `/adopt-project` to make the Profile describe reality.

## Inventory

- Feature modules: 15 · Path operations: 66 · Migrations: 32 (single head `b3f4e7a2c9d1`, chain intact) · Tests: **0** · Coverage: **0%**
- Boundary checker: inert (layered/flat layout, no feature packages).

## Mechanical gates

| Gate | Result |
|---|---|
| `pytest` / coverage | ❌ not installed; **no tests exist** |
| `ruff check` / `ruff format` | ❌ ruff not installed; no config |
| `mypy` | ❌ not installed; no config |
| `pip-audit` | ❌ not installed |
| `alembic check` (drift) | ⚠️ unrunnable (no DB reachable in audit env) |
| `alembic heads` | ✅ single head `b3f4e7a2c9d1` |
| `check_boundaries.py` | ⚠️ skipped (not feature-based) |

The entire ship-gate is currently unrunnable — no `pyproject.toml`, no CI, toolchain absent.

---

## 🔴 Critical

**C1 · auth-bypass / hardcoded backdoor — `app/testing_module/prime_sperm.py:50` (route `app/main.py:56`)**
Unauthenticated `POST /prime-sperm/auth` returns a valid `success` token to anyone sending the in-source hardcoded creds `admin@yopmail.com` / `2222222222222222`. Worse, the Fernet key is derived from the client-supplied `product_key` itself (`prime_sperm.py:14,53`) — there is no server-only secret, so tokens are **forgeable by anyone who reads the source**. *(Also flagged by architecture + api agents as a test endpoint shipped to prod.)*
→ Delete the hardcoded branch and the route; if a machine-auth endpoint is needed, authenticate against the DB and sign with a server-only secret.

---

## 🟠 High

> Note on severity: the async agent labelled the two login-path blocking findings "Critical"; per this audit's scale, event-loop blocking is **High** ("blocking-loop under load"), so they appear here — but they are the most damaging Highs and behave as a self-inflicted DoS under concurrency.

**H1 · blocking event loop (SYSTEMIC ROOT CAUSE) — `app/service_utils/db_utils/pg_db.py:135,161,344`**
Every route is `async def`, but the whole data/LLM layer is synchronous and called directly on the loop (zero `run_in_threadpool`/`to_thread` anywhere). One blocking call stalls **all** concurrent requests on that worker. Worst hot paths:
- **Login** — argon2 `pwd_context.verify` (CPU, ~50–200 ms) + 3 sync DB round-trips on the loop: `auth.py:39-51,67,82,93` → `auth_utils.py:108,367,405`.
- **Session verify on every authenticated page load** — `auth_utils.py:488,503,508`.
- **Fake-async CRUD** whose bodies are 100% sync DB and await nothing: `agent_module/agent.py:55,89,117,150,181,214,245,278,305,338`; `content_module/prompt_history.py:37,79,101,134,193`; `category_module/category.py:70`; `freeform_module/freeform.py:68,101,132,160,194,224`.
→ Lowest-effort systemic fix: make blocking path ops plain `def` (FastAPI auto-offloads to its threadpool — the singleton pool is thread-safe, so this is safe) **or** wrap each blocking call in `run_in_threadpool`. No async-driver rewrite required to stop the stalls.

**H2 · blocking HTTP in async — `app/page_modules/page_utils.py:198` (also `:546`) → `data_ingestion_module/scrapper.py:140`**
`create_page`/`update_page` call `requests.get(url, timeout=30)` on the loop — up to 30 s of full-worker stall per page create. → httpx async or threadpool.

**H3 · blocking CPU in async — `app/download_module/download_routes.py:63,90`**
`build_docx`/`build_pdf`/`build_png` (python-docx/reportlab/PIL, `document_builder.py:164,256,448`) run synchronously; large docs peg CPU and stall the loop. → `run_in_threadpool` or `def` route.

**H4 · per-request LLM/RAG client construction + thread leak — `app/rag_module/rag.py:305-327`**
`RagModule.__init__` builds a new Weaviate client, two genai models, a genai client **and** a `ThreadPoolExecutor(max_workers=4)` on every request (`content_module/content.py:101,151,193`; `freeform_module/freeform_utils.py:123`), never shutting the executor down → thread + connection leak under load, plus blocking generation on the loop. → build once at startup, share via `app.state`.

**H5 · SSRF — `app/page_modules/page_utils.py:198` → `scrapper.py:140`, guard `service_utils/helpers.py:79-87`**
User-supplied `source_url` is fetched after only a format check that **explicitly permits** `localhost`/private IPs → access to internal services and cloud metadata (169.254.169.254). → resolve host, reject private/loopback/link-local, block redirects, allowlist.

**H6 · credential disclosure via `print` — `app/auth_module/auth_utils.py:157`** (also `:129` prints the user row incl. `passwd`; `auth.py:56`)
Plaintext login password written to stdout/logs on every attempt. *(1 of 82 `print()` calls in app code.)* → delete; never log secrets. *(Cross-agent: security + architecture.)*

**H7 · JWT exception bug — `app/auth_module/auth_utils.py:242`**
`except jwt.JWTError` — PyJWT does not define that name, so logout on any invalid/expired token raises `AttributeError` (unhandled 500) and expired tokens are never blacklisted. → `except jwt.PyJWTError` (as done correctly at `:223`).

**H8 · non-durable token revocation — `app/auth_module/auth_utils.py:40`**
In-memory `token_blacklist = set()` is per-worker and cleared on restart → logout does not reliably revoke JWTs under `--workers N`. → Redis/DB keyed by `jti`, TTL = token exp.

**H9 · unbounded queries — `app/service_utils/db_utils/pg_db.py:483,488`**
`read()` default `limit=None` → `SELECT` with no `LIMIT`, whole table into a Python list (the 30 s statement timeout just turns big tables into hard failures). Reached unbounded by list endpoints `freeform_module/freeform.py:100-122`, `content_module/prompt_history.py:36-69`, and dashboard full-table loads `dashboard_module/dashboard_utils.py:26,74-75,150`. → default cap + explicit pagination; count in SQL, don't materialize tables. *(Cross-agent: sqlalchemy + api.)*

**H10 · N+1 query loops**
- `app/page_modules/page_utils.py:882-889` — nested per-row read→delete→update on page delete (O(content×prompts), each `delete()` re-reflects, see M-perf).
- `app/content_module/prompt_history_utils.py:540-546` — one attachment read per history row.
- `app/page_modules/page_utils.py:359-366` — one `weaviate_data` read per page_id in the dashboard list.
→ set-based statements / `IN (...)` batch fetch + group in memory.

**H11 · connection-pool exhaustion risk — `app/service_utils/db_utils/pg_db.py:138-140`**
`pool_size=20 + max_overflow=30 = 50` conns per process; × `uvicorn --workers N` exceeds Postgres default `max_connections=100` quickly (3 workers = 150). Latent today (single-process `main.py:71`) but blocks horizontal scaling. → size to `max_connections/workers` with headroom; PgBouncer.

**H12 · no lifespan, no readiness/liveness — `app/main.py:19` (+ `56-66`)**
No `lifespan=` (DB/Weaviate singletons never opened/closed on start/stop) and no `GET /health` / `GET /ready` — orchestrators have no health signal (the only candidate is the backdoor POST, mislabelled "Health check"). → add `lifespan` + `/health` (process) + `/ready` (DB + Weaviate ping). *(Cross-agent: deployment + architecture + async — 3 agree.)*

**H13 · migration data-loss risk**
- `app/alembic/versions/dc918bb72e5f_..._task_runs.py:24-29` — adds `task_runs.prompt_history_id` then drops `prompt_history.task_run_id` with **no backfill** → existing linkages lost on migrate.
- `app/alembic/versions/98226d85ddb9_..._contentactionenum.py:24` — `ALTER TYPE ... ADD VALUE 'NEW'` inside Alembic's txn, no `IF NOT EXISTS` → hard-fails on PG<12 / re-run; downgrade is `pass`.
- `app/alembic/versions/1382f70120a9_...py:24` and `d9003d3b3a73_set_to_null.py:23` — named for schema changes but `upgrade`/`downgrade` are empty `pass` → history no longer describes the DB (drift).
→ backfill before drop; `ADD VALUE IF NOT EXISTS` in autocommit; fill or delete the dead revisions; run `alembic check` in CI. *(Meets the "data loss" bar — treat as a release blocker if not yet applied to prod.)*

**H14 · untyped request bodies bypassing validation**
- `app/main.py:56-66` — `/prime-sperm/auth` does `await request.json()` then indexes keys → `KeyError`/500, no OpenAPI schema.
- `app/agent_module/agent.py:70,132,196,260,320,420,518` — 7 POSTs read raw `request.json()` (mass-assignment, no schema).
- `app/page_modules/page.py:370` — `body: dict = Body(...)` hand-checked.
→ typed Pydantic body models. *(Cross-agent: api + security.)*

**H15 · bidirectional package import — `app/content_module/content.py:8` ↔ `app/page_modules/page_utils.py:25`**
`content` imports `page_utils.get_page_by_id` while `page_utils` imports `content_utils.create_content_record` — neither module can change/move in isolation (the one genuinely change-blocking coupling). → extract shared ops behind one public surface; make the dependency one-way.

**H16 · weak login validation + dead validator — `app/auth_module/auth.py:39`**
Route binds `auth_responses.LoginRequest` (`auth_responses.py:5`: `email: str`, `passwd: str` — no `EmailStr`, no length rules) while the stronger `validations/auth.py:5 LoginRequestValidation` exists but is never imported. → bind the route to the strong validator; delete the weak duplicate.

---

## 🟡 Medium

**Security / config**
- M1 · hardcoded fallback secrets `"1234"` — `service_utils/db_utils/conf/postgres_db_conf.py:10`, `redis_conf.py:9`. → no defaults; fail fast.
- M2 · no rate limiting on auth endpoints — `auth_module/auth.py:38` (login/logout/password-reset/password-change). → Redis limiter (slowapi), 429 + `Retry-After`.
- M3 · middleware gaps — `main.py:19-31`: CORS, TrustedHost, HTTPS-redirect, security headers, body-size limit all absent.
- M4 · `/docs`,`/redoc`,`/openapi.json` public & unauthenticated — `main.py:19`. *(Cross-agent: security + deployment.)*
- M5 · broken/stub password-change — `auth_module/auth.py:236` returns 200 without verifying old password or updating; reads `payload.get("sub")` (`auth.py:222`) never set (`:83`). → implement or return 501.
- M6 · SQLi sink / validation bypass — `pg_db.py:698` (`truncate_and_reset_identity` f-strings `table_name`, no `isidentifier()`), `pg_db.py:654` (`delete()` bypasses `_get_table`'s check). *(Cross-agent: security + sqlalchemy.)*
- M7 · internal error text leaked to client — `auth_module/auth_utils.py:198,327,621` surfaced via `auth.py:90`. → generic message, log detail server-side.

**API / Pydantic**
- M8 · no API versioning — `service_utils/routers.py:29-40`, `main.py:31`; no `/api/v1`, ad-hoc per-router prefixes.
- M9 · missing `response_model` on ~25 JSON ops — 16 in `agent_module/agent.py` (lines 54,88,116,149,180,213,244,277,304,337,364,396,455,494,548,596); `page_modules/page.py:228,272,339,368`; `content_module/prompt_history.py:78,100`; `freeform_module/freeform.py:193,252`; `main.py:56`. *(22/66 currently declare one; `wordpress_routes.py:230` is the correct paged pattern to copy.)*
- M10 · Pydantic v1 inner `class Config` — `validations/tasks.py:124`, `schedulers.py:114`, `categories.py:135`. → `model_config = ConfigDict(...)`.
- M11 · no `extra="forbid"` on any request model (mass-assignment) — all `validations/*` + `auth_responses.py`.
- M12 · raw dict returns instead of schemas — e.g. `freeform_module/freeform.py:278`, `page_modules/page.py:358,392`, `agent_module/agent.py:76,104`.
- M13 · untyped nested field `LoginResponse.user: dict` — `auth_responses.py:32`. → `UserPublic` schema.

**Architecture / DI**
- M14 · no `get_db` yield dependency — `PostgresDB()` built ad-hoc in ~60 sites (`content_utils.py:16`, `page_utils.py:51`, `agent_utils.py:70`, …); `pg_db.py:983 get_db()` just returns the singleton, not a FastAPI dep.
- M15 · auth via `**kwargs`-reflection decorator + manual `verify_token` in ~30 endpoints — `auth_utils.py:44-88` (e.g. `agent.py:64,97,126`). → `Depends(get_current_user)`.
- M16 · `_utils` mix HTTP status + business rules + raw DB + external calls — `auth_utils.py:154-174`, `page_utils.py:50-92`, `weaviate_utils.py:34,467`.
- M17 · tuple `(success, status_code, message, data)` protocol rebuilt into `HTTPException` in ~40 routes, inconsistent arity (2- vs 4-tuple) — `auth.py:51,59`, `content.py:119,123`, `page.py:134,137`, `page_utils.py:71,88,92`. → domain exceptions + one handler.
- M18 · global handler covers only `HTTPException`; util exceptions swallowed to `None`/tuples → failures surface as empty 200s — `main.py:46-53`, `page_utils.py:90-92`.
- M19 · no factory / import-time side effects — `main.py:16,31` (`logger.info`, `register_routers` at import).

**Performance / SQLAlchemy**
- M20 · `delete()` re-reflects the table (`autoload_with`) on every call, bypassing `_table_cache` — `pg_db.py:654` (metadata round-trip per delete).
- M21 · RedisDB fully implemented but **never instantiated**; expensive dashboard aggregations recomputed every request with no caching — `service_utils/db_utils/redis_db.py`, `dashboard_utils.py:23-39,66-75,142-158`.
- M22 · missing indexes on hot FK columns — `models/content.py:50-52,64` (`task_run_id`,`category_id`,`page_id`,`created_by`), `models/prompt_history.py:44`, `models/attachments.py:8`, `models/task_runs.py:35` (exactly the N+1 filter keys).
- M23 · Python-side `default=`/`onupdate=` never fire (writes bypass the ORM via raw SQL) → NULLs land, `updated_on` never bumped — `models/content.py:57-63`, `models/pages.py:33`. → `server_default`/triggers or set explicitly in payloads.
- M24 · `read_in_chunks` mis-indented → parsed as a nested fn inside `close_global_connection`, unreachable as a method — `pg_db.py:1007` (the only unbounded-read safeguard is dead). → dedent into the class.

**Supply chain / gates / hygiene**
- M25 · unpinned `requirements.txt` (169 deps, no `==`, no lock/hashes) — non-reproducible builds. → pin + lockfile.
- M26 · banned/legacy `passlib` (`:116`) + `python-jose` (`:127`) present (python-jose has CVEs). → remove both.
- M27 · Alembic env is sync (`env.py:3,71,96`) — consistent with the (undeclared) sync runtime, but conflicts with the Profile's async claim. → reconcile Profile or driver.
- M28 · no `pyproject.toml`/CI, toolchain (mypy/pytest/pip-audit/coverage/uv) not installed, **0 tests** — ship-gate unrunnable.
- M29 · `app/logs/*.log` committed to VCS (6 files, one 553 KB) — carry request paths / session traces (no credentials seen). `.gitignore` now lists `app/logs/` but doesn't untrack. → `git rm --cached app/logs/*`.
- M30 · relative `Jinja2Templates(directory="templates")` / `StaticFiles(directory="static")` — app only starts from `app/` cwd — `main.py:22,24-28`. → resolve from `Path(__file__).parent`.

---

## 🟢 Low

- L1 · user enumeration — distinct "User not found" vs "Incorrect password" — `auth_utils.py:164,172`.
- L2 · create ops return 200 not 201 / deletes 200 not 204 — `page.py:114`, `content.py:100,192,299`, `category.py:69`, `freeform.py:67`, `wordpress_routes.py:53`; deletes `page.py:339,368`, `freeform.py:193`, `agent.py:455`.
- L3 · legacy 1.x model style (`Column()` + `declarative_base()`) — `models/base.py` and all `models/*` (Alembic-only; style debt).
- L4 · hardcoded bind IP `192.168.9.198` — `main.py:71`. → `0.0.0.0`/env, run via process manager.
- L5 · `CLAUDE.local.md` not gitignored (`.gitignore`) — `git add .` would commit personal overrides.
- L6 · dummy revision id `'abc123def456'` — `alembic/versions/create_sessions_table.py:16` (chain intact but a trap for next `revision`).
- L7 · stale `requirements_old.txt` tracked — ambiguous source of truth. → delete.
- L8 · leftover `app/freeform_module/NEWFILE.PY` tracked — `git rm`.
- L9 · cargo-cult deferred in-function imports (no real cycle) — `auth_module/auth.py:66,141`.
- L10 · naming inconsistency — `page_modules` (plural) vs `<x>_module`; `*_routes.py` vs `*.py`.

---

## Corrections to initial assumptions (verified via git)

- `.env` **is** gitignored and untracked — no VCS exposure (present only in the working tree).
- `lottie_backup.sql` (53 MB) and `ektimo.ds25…` (12 MB) **are** gitignored and **not committed** — the "large blobs in VCS" risk does not materialize; still ~65 MB of dumps/binaries in the working tree, recommend deleting.
- `FastAPI(debug=...)` is unset → defaults `False` — not a finding.

## Deployment readiness checklist

| Item | Status |
|---|---|
| Health/readiness probes | ❌ none (H12) |
| Lifespan resource management | ❌ none (H12) |
| CORS / TrustedHost / HTTPS / headers / body-limit | ❌ none (M3) |
| Rate limiting on auth | ❌ none (M2) |
| Secrets externalized (no code defaults) | ❌ `"1234"` fallbacks (M1) |
| Docs gated in prod | ❌ open (M4) |
| Pinned deps / lockfile | ❌ unpinned (M25) |
| Tests + coverage gate | ❌ 0 tests (M28) |
| CI running the ship-gate | ❌ none (M28) |
| Migrations reversible + non-destructive | ❌ data-loss + empty revs (H13) |

## Recommended sequence

1. **C1** — remove the backdoor endpoint (one-line-ish, highest risk).
2. **H1–H4, H6, H7** — kill credential prints, fix the JWT exception name, and de-block the login/page/download hot paths (make them `def` or offload). Small, high-leverage diffs.
3. **H5** SSRF guard, **H8** durable revocation, **H9/H10/H11** query bounds + pooling.
4. Deployment gaps (lifespan, health, middleware, rate-limit, docs), then pinning + tests + CI.
5. Run `/adopt-project` to make `app/CLAUDE.md`'s Profile match reality so future audits measure the right contract.
