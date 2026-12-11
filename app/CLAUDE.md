# CLAUDE.md — FastAPI Project

**This is the only always-loaded doc. Everything else is pull-on-demand — use the Routing map below and read only the 1–2 files a task needs. Do NOT preemptively read rules/context/skills; they don't auto-load (except `rules/architecture.md`, which auto-attaches on `src/**`/`app/**` edits).**

Three use modes: **Bootstrap** new project · **Audit** any existing one (`/audit-project`, read-only) · **Brownfield adopt** (`/adopt-project`).

---

## Stack

- **FastAPI 0.127+** (0.139+ preferred), **Python 3.13** (3.12 floor), Starlette (1.0+ where supported), Pydantic ≥2.9
- **SQLAlchemy 2.0 async** (`Mapped`) + **asyncpg** · **Alembic** (async env) · SQLModel allowed (declare it)
- **uv** (pyproject + uv.lock) · **ruff** (only formatter/linter) · **mypy --strict** + `pydantic.mypy`
- **pytest** + pytest-asyncio (`asyncio_mode=auto`) + **httpx.AsyncClient**+`ASGITransport` · **polyfactory**
- **PyJWT** (never python-jose) · **pwdlib[argon2]** (never passlib) · Authlib for OAuth2/OIDC
- **arq**/**taskiq** async jobs (Celery for heavy) · `BackgroundTasks` for <1s fire-and-forget
- structlog + OpenTelemetry + Sentry + Prometheus · Redis (cache + rate limit) · pip-audit
- Deploy: `uvicorn --workers N`, `python:3.13-slim` + uv, `/health` + `/ready`

---

## Architecture: feature-based (default)

Business logic groups into **feature packages** under `src/<pkg>/<feature>/` — `router.py` (thin HTTP) · `service.py` (business logic, the feature's PUBLIC surface) · `repository.py` (queries, PRIVATE) · `models.py` (ORM, PRIVATE) · `schemas.py` (Pydantic I/O) · `dependencies.py` (PRIVATE) · `exceptions.py` · `tasks.py`. Global infra in `core/` (config, security, logging, exceptions), `db/` (engine, `get_db`), `shared/`. App factory + lifespan + middleware in `main.py`.

- **Cross-feature calls only via `<feature>.service`/`.schemas`** — never another feature's `models`/`repository`/`router`/`dependencies`/`tasks`. Enforced by `check_boundaries.py`.
- **Layering**: router → service (owns transactions) → repository. Routers never touch the ORM; repositories never hold business rules.
- **DI is the backbone**: `Annotated[T, Depends()]`, `yield` deps for the session, `dependency_overrides` in tests.
- **Async all the way down** — never block the event loop.

Other structures are declared per project (`layered`, `fullstack-official`, `flat`) — see Project Profile + `context/fullstack-official.md`. Scaffold a feature with `/new-feature`.

---

## Routing map — read the ONE file the task needs

**Writing/reviewing code — read the matching rule (`.claude/rules/…`):**
| Task touches | Read |
|---|---|
| feature layout, cross-feature imports, DI structure | `architecture.md` (auto-loads on src edits) |
| async routes, blocking calls, concurrency | `async.md` |
| `Depends`, yield deps, overrides | `dependencies.md` |
| models, queries, migrations, N+1, transactions | `sqlalchemy.md` |
| request/response models, validators, ConfigDict | `pydantic.md` |
| routers, response_model, status, versioning, pagination | `api-design.md` |
| exception handlers, error envelope | `exceptions.md` |
| auth, JWT, secrets, CORS, uploads, SSRF, rate limit | `security.md` |
| logging, correlation id, PII | `logging.md` |
| tests | `testing.md` |
| ruff/mypy/pyproject/typing | `code-style.md` |
| settings, lifespan, background tasks | `config-and-tasks.md` |

**Project knowledge — read the matching context (`.claude/context/…`):** `architecture.md` (feature map) · `api.md` (endpoints + auth flows) · `patterns.md` (DI/service/repository/events/overrides — copy-paste reference) · `deployment.md` (env, Docker, migration safety) · `operations.md` (observability, SLOs, **reliability**, **caching**) · `integrations.md` (vendors/payments/storage) · `decisions.md` (ADRs) · `domain_glossary.md` · `onboarding.md` · `fullstack-official.md` (only if that structure) · `features/<name>.md`.

**Commands (`/name`, loaded on invoke):** `/new-feature` `/new-endpoint` `/new-model` `/new-dependency` `/new-task` `/check-boundaries` `/gen-tests` `/seed-data` `/run-checks` `/code-review` `/adopt-project` `/audit-project`.

**Skills (auto-fire on their description; body loads on use):** `full-audit` · `auth-scaffold` · `docker-scaffold` · `ci-cd` (+OpenAPI) · `production-setup` (middleware/rate-limit/cache/observability/health) · `troubleshooting`. Just say the intent ("add auth", "dockerize", "set up observability").

**Agents (dispatched by name in `/code-review`, `/audit-project`, `/gen-tests`):** architecture-reviewer · api-architect · async-specialist · sqlalchemy-expert · pydantic-expert · alembic-specialist · security-auditor · performance-reviewer · testing-specialist · deployment-reviewer.

---

## Hooks (automatic — enforced, not model context)

`auto-format.sh` (ruff format+import-fix on `.py`) · `type-check.sh` (mypy, informational) · `migration-reminder.sh` (after a model edit) · `bash-firewall.sh` (blocks `rm -rf`, force-push, `alembic downgrade base`, raw DROP/DELETE/TRUNCATE, FLUSHALL, `dropdb`, `curl|sh`, sudo, secret printing) · `block-env-reads.sh` / `block-env-edits.sh` (block reading/editing `.env` — defense-in-depth with the `Read(./.env)` permission deny) · `enforce-quality.sh` Stop-gate (blocks debug prints, ruff syntax errors, mypy errors on routers/services/deps/models, hardcoded secrets; warns on blocking-in-async + Alembic drift).

---

## Project Profile (read FIRST on existing projects; declared values override template defaults)

```yaml
layout: src/<pkg>/          # src/<pkg>/ | app/ | flat (single-file main.py — boundary checker inert)
structure: feature-based    # feature-based | layered | fullstack-official | flat
orm: sqlalchemy-2-async     # sqlalchemy-2-async | sqlmodel | none
db_style: async             # async (AsyncSession, async def) | sync (Session, def)
driver: asyncpg             # asyncpg | psycopg3-async | psycopg (sync)
migrations: alembic         # alembic | none
deps: uv                    # uv | pip-tools | pip+requirements.txt (don't force-migrate)
jwt_lib: pyjwt              # pyjwt | authlib | (legacy python-jose — flag for replacement)
password_hash: pwdlib       # pwdlib (argon2) | bcrypt | (legacy passlib — flag)
tasks: arq                  # arq | taskiq | celery | fastapi-background-only | none
server: uvicorn             # uvicorn --workers | gunicorn+uvicorn-worker | granian
test_command: pytest
test_client: asyncclient    # asyncclient (AsyncClient+ASGITransport) | testclient (sync/SQLModel)
coverage_gate: 90           # existing projects: current % — ratchet up, never down
database: postgresql-17     # postgresql-<v> | mysql-<v> | sqlite (tests)
python: "3.13"
fastapi: "0.139"
```
`structure: fullstack-official` implies `orm: sqlmodel`, `db_style: sync`, `test_client: testclient` — read `context/fullstack-official.md` before working in one.

---

## Working discipline — no assumptions, ever (overrides speed)

**Feature code:** read the ACTUAL code + every call site (`grep`) before changing — code is truth over docs (fix the doc same PR). Never assume a route/dep/field/column/setting exists; never invent an import. On existing projects read the Project Profile first (empty → `/adopt-project`). Confirm a green test baseline before touching anything.

**Bug fix:** reproduce first (failing test/traced request) — no repro → investigation only. Read the traceback to the ROOT frame + `git log -p`. State the root cause in one sentence before fixing (can't → keep investigating). Write the regression test BEFORE the fix. `grep` the anti-pattern and sweep all occurrences.

**Always:** ambiguous requirement → ask, never guess. Every review/audit claim carries file:line evidence.

---

## Ship gate

| Stage | Gate |
|---|---|
| Before push | `/run-checks` green (pytest, coverage, ruff, mypy, alembic check, boundaries, pip-audit) + pre-commit |
| Before merge | `/code-review` — zero Critical; `security-auditor` auto-joins on auth/JWT/SQL/upload/CORS/settings diffs |
| Before go-live | `/audit-project` clean of Critical/High + deployment checklist |
| Demo | `/seed-data`, smoke the golden path, `/docs` renders, dashboards live |

Security findings fix at the gate — never shipped with a ticket.

---

## Non-negotiables (always-must-know; full detail in the matching rule)

- **Never block the event loop** — no `requests`/`time.sleep`/sync-DB/heavy-CPU in `async def`; use httpx/asyncio/async-driver/`run_in_threadpool`, or make it a plain `def` route. (`async.md`)
- **One `AsyncSession` per request** via a `yield` dep; **service owns the transaction**, commits once; repositories never commit. (`sqlalchemy.md`)
- **`response_model` on every path op**; separate `Create`/`Update`/`Public`; never return ORM objects raw. (`api-design.md`, `pydantic.md`)
- **Cross-feature only via `<feature>.service`.** (`architecture.md`)
- **Settings via `pydantic-settings` + cached `get_settings()`**; never scattered `os.environ`; `.env` blocked from Claude reads. (`config-and-tasks.md`)
- **JWT = PyJWT with explicit `algorithms=[...]`**; passwords = pwdlib argon2. Never python-jose/passlib in new code. (`security.md`)
- **`lifespan`, never `@app.on_event`.** Alembic autogenerate is a draft — review every migration. Wrong-owner → **404** not 403. No `print()` in app code. Tests use `AsyncClient(transport=ASGITransport(app=app))`.

---

## Commits & PRs

`<type>(<scope>): <summary>` (`feat fix refactor test docs chore perf ci sec`). Rebase on `develop`, squash-merge, <400 lines. Update `context/decisions.md` for non-obvious choices. CI must pass the full `/run-checks` set. `.gitignore`: `.env`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`, `.mypy_cache/`, `htmlcov/`, `.coverage`, `CLAUDE.local.md`.
