# FastAPI Claude Template — Developer Guide

The team's production foundation for FastAPI projects built with Claude Code: a `.claude/` configuration pack that makes Claude generate consistent, secure, production-grade FastAPI code — plus audit tooling that works on any existing FastAPI codebase.

Read this once (~15 minutes). After that, `CLAUDE.md` is the daily reference.

---

## 1. What you get

| Piece | Count | What it does |
|---|---|---|
| `CLAUDE.md` | 1 | The contract — stack, feature architecture, working discipline, ship gate. Claude reads it every session |
| `.claude/rules/` | 12 | Auto-loaded standards (architecture, async, DI, SQLAlchemy, Pydantic, api-design, exceptions, security, logging, testing, code-style, config/tasks). Enforced |
| `.claude/commands/` | 14 | Slash commands (`/new-feature`, `/new-endpoint`, `/run-checks`, `/code-review`, `/audit-project`…) |
| `.claude/skills/` | 8 | Workflows Claude fires automatically (say "add auth" → `auth-scaffold`) |
| `.claude/agents/` | 10 | Specialist reviewers (security, async, SQLAlchemy, Pydantic, Alembic, performance, testing, deployment, api, architecture) |
| `.claude/hooks/` | 5 | Automatic guardrails — ruff format, mypy, migration reminder, bash firewall, quality gate |
| `.claude/scripts/` | 1 | `check_boundaries.py` — feature-boundary checker (auto-detects `src/<pkg>/` or `app/`) |

**Stack (locked):** FastAPI 0.139+ · Python 3.13 · Pydantic v2 · SQLAlchemy 2.0 async + asyncpg · Alembic · uv · ruff · mypy --strict + pydantic plugin · pytest-asyncio + httpx AsyncClient + polyfactory · PyJWT (never python-jose) · pwdlib argon2 (never passlib) · arq/taskiq · structlog + OTel + Sentry + Prometheus · uvicorn --workers. Rationale: `CLAUDE.md` → Stack; ADRs in `context/decisions.md`.

## 2. Prerequisites (once per machine)

```bash
npm install -g @anthropic-ai/claude-code          # or the desktop app
curl -LsSf https://astral.sh/uv/install.sh | sh   # uv
uv python install 3.13
docker --version                                  # Postgres/Redis locally
```
IDE: VS Code → Python + Ruff + Pylance, format-on-save via Ruff. PyCharm → Ruff plugin.

---

## 3. Path A — NEW project (greenfield)

### Day 0 bootstrap (~30 min)

```bash
mkdir myapi && cd myapi && git init
cp -r /path/to/fastapi_claude_template/{CLAUDE.md,CLAUDE.local.md,ONBOARDING.md,.claude} .
printf '.env\n.venv/\n__pycache__/\n.pytest_cache/\n.ruff_cache/\n.mypy_cache/\nhtmlcov/\n.coverage\nCLAUDE.local.md\n' > .gitignore

uv init --python 3.13
uv add "fastapi[standard]" "sqlalchemy[asyncio]" asyncpg alembic pydantic-settings pyjwt "pwdlib[argon2]" structlog redis orjson
uv add --dev pytest pytest-asyncio httpx respx polyfactory freezegun asgi-lifespan coverage ruff mypy pre-commit pip-audit
claude
```

### Inside Claude Code — in order

| Step | Say / run | You get |
|---|---|---|
| 1 | *"Set up the app factory with lifespan, settings (pydantic-settings), db session, and the src/<pkg> layout per CLAUDE.md"* | `main.py`, `core/config.py`, `db/session.py`, `core/logging.py` |
| 2 | *"Init Alembic async"* then `/new-feature users` | `alembic/` (async env) + first bounded-context feature |
| 3 | *"add auth"* | OAuth2 + JWT (PyJWT) + refresh rotation + pwdlib argon2 + RBAC deps |
| 4 | `/new-model users User` → `/new-endpoint users user` | model + migration + CRUD endpoint + tests |
| 5 | *"add docker"* / *"add CI"* / *"set up observability"* / *"production setup"* | Dockerfile+compose · GH Actions+precommit+PR template · structlog/OTel/Sentry/Prometheus · middleware+rate limit+cache |
| 6 | *"production setup"* | middleware + rate limit + cache + observability + `/health`+`/ready` |
| 7 | `/run-checks` | everything green = day 0 done |

### Verify before first commit
```bash
docker compose up -d db redis && uv run alembic upgrade head
uv run pytest -q && uv run ruff check . && uv run mypy .
uv run python .claude/scripts/check_boundaries.py
uv run fastapi dev src/<pkg>/main.py   # open /docs in a browser
pre-commit install
```

**Key convention: features live under `src/<pkg>/<feature>/`, cross-feature calls go through `<feature>.service` only.** The boundary checker enforces it.

---

## 4. Path B — EXISTING project (any structure)

Layered instead of feature-based? SQLModel instead of SQLAlchemy? python-jose still in place? Sync DB? All supported — **declare the shape, don't restructure to fit the template.**

### Step 1 — copy in, audit (zero risk)
```bash
cd existing-api
cp -r /path/to/fastapi_claude_template/.claude . && cp /path/to/fastapi_claude_template/CLAUDE.md .
claude
```
`/audit-project` — read-only, any layout. Report at `audit-report-<date>.md`. Fix Criticals.

### Step 2 — `/adopt-project` (the critical step)
One command: investigates the codebase (versions, layout, ORM, JWT lib, test runner, real coverage — all evidence-backed, no guessing), fills the Project Profile in `CLAUDE.md`, populates `architecture.md`/`api.md` from real code, flags legacy to schedule (python-jose→PyJWT, passlib→pwdlib, `on_event`→lifespan, sync→async), prints an adoption report.

### Steps 3–5 — phased adoption
- **Now (layout-agnostic)**: hooks, permissions, rules `code-style`/`security`/`logging`/`testing`/`async`/`pydantic`.
- **New code only**: `architecture`, `api-design`, `dependencies`, `sqlalchemy`. Legacy grandfathered; strangler pattern.
- **Declared deltas win**: layered project → boundary checker skipped; legacy python-jose → flagged for scheduled replacement, not rewritten mid-feature.

**Never**: restructure a working layout, one-PR layer refactors, retrofit the coverage gate (ratchet up per-PR).

---

## 5. Your first feature (either path) — the full loop

```text
/new-feature billing            # bounded context: router, service, repository, models, schemas, deps, tests
/new-model billing Invoice      # SQLAlchemy 2.0 model + repository + Alembic migration (autogenerate + guided review) + tests
/new-endpoint billing invoice   # schemas + router op + service + query + full test matrix
/new-task billing send_invoice  # arq job: retry, idempotency, own session, enqueue-after-commit
/gen-tests billing              # coverage-gap-driven tests
/run-checks billing             # full quality pipeline
/code-review                    # parallel reviewers on the diff
```
Open the PR — the template's PR checklist mirrors the ship gate. CI re-runs everything.

## 6. Ship gate (memorize)

| Stage | Gate |
|---|---|
| Before push | `/run-checks` green + pre-commit |
| Before merge | `/code-review` — zero Criticals; `security-auditor` auto-joins on auth/JWT/SQL/upload/CORS/settings diffs |
| Before go-live | `/audit-project` clean of Critical/High + deployment checklist |
| Demo | `/seed-data`, smoke the golden path, `/docs` renders, dashboards live |

Security findings fix at the gate — never shipped with a ticket. And `CLAUDE.md` → "Working discipline" makes Claude investigate before coding (read real code, reproduce bugs, regression test first, root cause in one sentence). See it guessing? Point at that section.

## 7. Command reference

| You want to | Do |
|---|---|
| New bounded-context feature | `/new-feature billing` |
| New endpoint (all layers) | `/new-endpoint billing invoice` |
| New model + migration | `/new-model billing Invoice` |
| New model + migration (review-guided) | `/new-model billing Invoice` |
| New DI dependency | `/new-dependency billing require_paid` |
| Background job | `/new-task billing send_invoice` |
| Generate missing tests | `/gen-tests billing` |
| Boundary health | `/check-boundaries` |
| Health endpoints (`/health`+`/ready`) | say *"production setup"* (production-setup skill) |
| Dev seed data | `/seed-data billing` |
| Pre-merge review | `/code-review` |
| Full quality suite | `/run-checks [feature]` |
| Onboard template on existing repo | `/adopt-project` |
| Production-readiness audit | `/audit-project [security\|performance\|deployment\|<feature>]` |
| Add auth / docker / CI / observability / caching / rate-limit / OpenAPI tuning | Say it — the matching skill fires |
| Debug / profile / latency | Describe it — `troubleshooting` fires |

## 8. Guardrails that will fight you (on purpose)

- **Auto-format**: every `.py` gets `ruff format` + import sort.
- **Bash firewall blocks**: `rm -rf`, force-push, `alembic downgrade base`, raw DROP/DELETE/TRUNCATE, FLUSHALL, `dropdb`, `curl|sh`, sudo, secret printing.
- **Quality gate**: Claude can't finish with debug prints, ruff syntax errors, mypy errors on routers/services/deps/models, or hardcoded secrets; warns on blocking-in-async + Alembic drift.
- **Claude can't read** `.env`, keys, `secrets/`.

## 9. Non-negotiables (the ones people trip on)

1. **Never block the event loop** — no `requests`/`time.sleep`/sync-DB in `async def`; use httpx/asyncio/AsyncSession/`run_in_threadpool`, or make the route plain `def`.
2. One `AsyncSession` per request (yield dependency); **service owns the transaction**, repositories never commit.
3. **`response_model` on every path op**; separate `Create`/`Update`/`Public` schemas; never return ORM objects raw.
4. Cross-feature only via `<feature>.service`; never import another feature's `models`/`repository`.
5. **Eager-load every relationship** you touch (async lazy-load crashes + N+1).
6. Settings via pydantic-settings + `get_settings()` dependency; never scattered `os.environ`.
7. **JWT = PyJWT with `algorithms=[...]` allowlist; passwords = pwdlib argon2.** Never python-jose/passlib in new code.
8. `lifespan`, never `@app.on_event`. Alembic autogenerate is a draft — review it. Wrong-owner → 404.

## 10. Troubleshooting the template itself

| Symptom | Fix |
|---|---|
| VS Code "unable to open" a `.claude` file | stale tab — `Ctrl+Shift+P` → Reload Window |
| skill name not a `/command` | skills auto-fire on description match; commands are `/name`. Say the intent in words |
| boundary script "could not locate app package" | run from repo root; flat/layered projects skip it (declare in Profile) |
| hook blocked a legit command | read the block reason; genuinely wrong → adjust `.claude/settings.json` via team PR |
| Claude enforces a rule that doesn't fit | Project Profile wrong/empty — fix the declaration, not the rule |
| personal prefs | `CLAUDE.local.md` (gitignored) — never edit team rules for taste |

## 11. Where answers live

| Question | File |
|---|---|
| "Why this way?" | `CLAUDE.md` + `context/decisions.md` |
| "How do I implement X pattern?" | `context/patterns.md` (session, unit-of-work, repository, events, overrides) |
| "Security rules?" | `rules/security.md` |
| "Deploy / migrations / env?" | `context/deployment.md` |
| "Production on fire?" | `context/operations.md` |
| "Auth setup?" | `skills/auth-scaffold` + `context/api.md` |
| "Day-1 setup?" | `context/onboarding.md` |

Questions this doc doesn't answer → #engineering, and if the answer matters, PR it into the relevant context file. Docs update in the same PR as the change.
