# Safe Hardening Batch — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Apply four provably-safe audit fixes (delete dead backdoor file, remove all `print()`s, fix a JWT exception name, convert 41 pure-sync routes `async def`→`def`) without changing any client-visible response, proven by a characterization/smoke test suite run before and after.

**Architecture:** Add a dev-only `pytest` suite that (a) proves the app imports and mounts all routes, (b) snapshots the route inventory, (c) asserts which route endpoints are sync vs async, and (d) smoke-tests the deterministic auth paths. Establish these as GREEN (or intentionally RED for the two behavior gates) on the current code, apply the four changes, then require the suite GREEN again. All work on one branch; **no commits until the final task, after explicit user approval.**

**Tech Stack:** Python 3.12, FastAPI 0.139, SQLAlchemy 2.0 (sync), Alembic, PyJWT, passlib; tests via `pytest` + `pytest-asyncio` + `httpx.AsyncClient`/`ASGITransport`; a throwaway Postgres 17.

## Global Constraints

- **No commits/pushes during execution.** Use `git add` to stage only. All commits happen in Task 8, in the specified order, ONLY after the user approves. (User instruction — overrides the skill's per-task commit step.)
- **Runtime `requirements.txt` must not change.** Test deps go in a new `requirements-dev.txt`.
- **No response-shape changes.** No pagination, `response_model`, status-code, `extra="forbid"`, DI/layering, or middleware changes — those are explicitly out of scope (see spec Non-goals).
- **Route conversion rule:** change ONLY the `def` keyword for the exact 41 functions in the spec table. Never touch signature/body/decorators. Never convert a function containing `await`, `async with`, `async for`, or `yield`, and never one decorated with `@require_session_auth`.
- **Branch:** `chore/safe-hardening-batch`, off the current branch. Never work on `develop`/`main` directly.
- Spec of record: `docs/superpowers/specs/2026-07-16-safe-fixes-design.md`.

---

## File Structure

- Create: `scripts/classify_routes.py` — the AST route classifier (gate; must report exactly 41 convertible).
- Create: `requirements-dev.txt` — `pytest`, `pytest-asyncio`, `httpx`.
- Create: `pytest.ini` — `pythonpath=app`, `asyncio_mode=auto`, `testpaths=tests`.
- Create: `tests/conftest.py` — sets env + cwd, builds the `AsyncClient` fixture.
- Create: `tests/test_import_startup.py` — import/mount safety net.
- Create: `tests/test_route_inventory.py` — route-set snapshot (characterization).
- Create: `tests/baseline/route_inventory.json` — golden route inventory (generated on current code).
- Create: `tests/test_route_async.py` — asserts the 41 are sync, sampled others async (behavior gate for Change 4).
- Create: `tests/test_auth_smoke.py` — deterministic auth smoke (login bad-cred 401; logout malformed-token 401 — behavior gate for Change 3).
- Modify: 41 route files (async→def), all `app/**` files containing `print(`, `app/auth_module/auth_utils.py:242`.
- Delete: `app/testing_module/prime_sperm.py`.

---

## Task 1: Branch, throwaway DB, and test scaffolding

**Files:**
- Create: `requirements-dev.txt`, `pytest.ini`, `tests/conftest.py`, `scripts/classify_routes.py`

**Interfaces:**
- Produces: `client` async fixture (`httpx.AsyncClient` bound to the app); env pre-set so `app.main` imports cleanly; `scripts/classify_routes.py` prints the convertible set.

- [ ] **Step 1: Create the branch**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
git checkout -b chore/safe-hardening-batch
```
Expected: `Switched to a new branch 'chore/safe-hardening-batch'`

- [ ] **Step 2: Start a throwaway Postgres and migrate it**

```bash
docker run -d --name lottie-test-db -e POSTGRES_PASSWORD=test -e POSTGRES_DB=lottie_test -p 5433:5432 postgres:17
# wait ~3s for it to accept connections, then migrate:
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend/app"
POSTGRES_HOST=localhost POSTGRES_PORT=5433 POSTGRES_USER=postgres POSTGRES_PASSWORD=test POSTGRES_DB=lottie_test \
  ../venv/bin/alembic -c alembic.ini upgrade head
```
Expected: alembic logs ending at `b3f4e7a2c9d1`.
(No docker? Use any local Postgres, create an empty `lottie_test` DB, and run the same `alembic upgrade head` with matching env vars.)

- [ ] **Step 3: Create `requirements-dev.txt`**

```
pytest
pytest-asyncio
httpx
```

- [ ] **Step 4: Install dev deps into the venv**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
./venv/bin/pip install -r requirements-dev.txt
```
Expected: pytest, pytest-asyncio, httpx installed.

- [ ] **Step 5: Create `pytest.ini`** (repo root)

```ini
[pytest]
pythonpath = app
asyncio_mode = auto
testpaths = tests
addopts = -q
```

- [ ] **Step 6: Create `tests/conftest.py`**

Env vars MUST be set before importing `app.main`, because `postgres_db_conf.py` and `auth_utils.py` read them at import time (`int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES"))` would crash on `None`). `python-dotenv`'s `load_dotenv()` does not override already-set vars, so these win. We also `chdir` into `app/` so the relative `StaticFiles(directory="static")` / `Jinja2Templates(directory="templates")` in `main.py` resolve.

```python
import os
import sys
from pathlib import Path

import pytest
import pytest_asyncio

APP_DIR = Path(__file__).resolve().parent.parent / "app"

# --- must run before importing app.main ---
os.environ.setdefault("POSTGRES_HOST", "localhost")
os.environ.setdefault("POSTGRES_PORT", "5433")
os.environ.setdefault("POSTGRES_USER", "postgres")
os.environ.setdefault("POSTGRES_PASSWORD", "test")
os.environ.setdefault("POSTGRES_DB", "lottie_test")
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-prod")
os.environ.setdefault("ALGORITHM", "HS256")
os.environ.setdefault("ACCESS_TOKEN_EXPIRE_MINUTES", "15")
os.environ.setdefault("SESSION_EXPIRE_MINS", "60")

os.chdir(APP_DIR)
sys.path.insert(0, str(APP_DIR))


@pytest.fixture(scope="session")
def app():
    from main import app as fastapi_app
    return fastapi_app


@pytest_asyncio.fixture
async def client(app):
    from httpx import ASGITransport, AsyncClient
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
```

- [ ] **Step 7: Copy the verified classifier to `scripts/classify_routes.py`**

Copy the script from the scratchpad (`scratchpad/classify_routes.py`, the enhanced version that detects `await`/`async with`/`async for`/`yield` and `@require_session_auth`) to `scripts/classify_routes.py`. Update its `APP` constant to a path resolved relative to the file:

```python
APP = str((__import__("pathlib").Path(__file__).resolve().parent.parent / "app"))
```

- [ ] **Step 8: Verify the classifier reports exactly 41 convertible**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
./venv/bin/python scripts/classify_routes.py | head -5
```
Expected: `CONVERTIBLE (...): 41`, `EXCLUDED - has await/...: 10`, `EXCLUDED - @require_session_auth ...: 11`.

- [ ] **Step 9: Stage (do NOT commit)**

```bash
git add requirements-dev.txt pytest.ini tests/conftest.py scripts/classify_routes.py
```

---

## Task 2: Import/startup + route-inventory safety net (baseline GREEN)

**Files:**
- Create: `tests/test_import_startup.py`, `tests/test_route_inventory.py`, `tests/baseline/route_inventory.json`

**Interfaces:**
- Consumes: `app` fixture from `conftest.py`.
- Produces: `tests/baseline/route_inventory.json` (golden inventory of `{path: [methods]}`).

- [ ] **Step 1: Write `tests/test_import_startup.py`**

```python
def test_app_imports_and_has_routes(app):
    # Importing app.main mounts every router; a syntax/import error anywhere fails here.
    paths = [getattr(r, "path", None) for r in app.router.routes]
    assert "/auth/login" in paths
    assert len([p for p in paths if p]) > 50
```

- [ ] **Step 2: Run it — must PASS on current code**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
./venv/bin/pytest tests/test_import_startup.py -v
```
Expected: PASS. (If it errors on import, the throwaway DB/env from Task 1 is not set — fix before continuing.)

- [ ] **Step 3: Write `tests/test_route_inventory.py`** (generates the golden on first run, asserts equality after)

```python
import json
from pathlib import Path

BASELINE = Path(__file__).parent / "baseline" / "route_inventory.json"


def _inventory(app):
    inv = {}
    for r in app.router.routes:
        path = getattr(r, "path", None)
        methods = getattr(r, "methods", None)
        if path and methods:
            inv[path] = sorted(methods)
    return inv


def test_route_inventory_unchanged(app):
    current = _inventory(app)
    if not BASELINE.exists():
        BASELINE.parent.mkdir(parents=True, exist_ok=True)
        BASELINE.write_text(json.dumps(current, indent=2, sort_keys=True))
    expected = json.loads(BASELINE.read_text())
    assert current == expected, "Route set (paths/methods) changed — investigate."
```

- [ ] **Step 4: Run to generate the golden, then again to confirm stability**

```bash
./venv/bin/pytest tests/test_route_inventory.py -v   # 1st run writes baseline
./venv/bin/pytest tests/test_route_inventory.py -v   # 2nd run asserts equal
```
Expected: PASS both times; `tests/baseline/route_inventory.json` now exists.

- [ ] **Step 5: Stage (do NOT commit)**

```bash
git add tests/test_import_startup.py tests/test_route_inventory.py tests/baseline/route_inventory.json
```

---

## Task 3: Delete the dead backdoor file

**Files:**
- Delete: `app/testing_module/prime_sperm.py`

- [ ] **Step 1: Confirm there is still no importer**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
grep -rn "prime_sperm" app --include=*.py | grep -v "app/testing_module/prime_sperm.py"
```
Expected: no output (nothing imports it).

- [ ] **Step 2: Delete the file**

```bash
git rm app/testing_module/prime_sperm.py
```

- [ ] **Step 3: Run the safety net — app still imports, routes unchanged**

```bash
./venv/bin/pytest tests/test_import_startup.py tests/test_route_inventory.py -v
```
Expected: PASS (the file was never routed, so the inventory is unchanged).

- [ ] **Step 4: Stage (do NOT commit)** — `git rm` already staged the deletion; nothing else to add.

---

## Task 4: Remove all `print()` calls in `app/`

**Files:**
- Modify: every `app/**/*.py` (excl. `app/alembic/**`) containing `print(`

- [ ] **Step 1: List them**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
grep -rn "print(" app --include=*.py | grep -v "app/alembic/"
```
Expected: ~82 lines. Priority: `auth_module/auth_utils.py:129,157,161` (credential/PII leakage).

- [ ] **Step 2: Remove each `print(...)` statement**

Delete each standalone `print(...)` line. **Guardrail:** if a `print` is the ONLY statement in a block (`if:`/`for:`/`else:`/`try:`), do not leave an empty suite — remove the enclosing block if it becomes empty, or replace the `print` line with `pass`. Do NOT convert prints to `logger` calls (that changes logging output — out of scope). Multi-line `print( ... )` calls: remove all their lines.

- [ ] **Step 3: Confirm none remain**

```bash
grep -rn "print(" app --include=*.py | grep -v "app/alembic/"
```
Expected: no output.

- [ ] **Step 4: Byte-compile every file (catches empty-suite / syntax errors)**

```bash
./venv/bin/python -m compileall -q app && echo COMPILE_OK
```
Expected: `COMPILE_OK` (no `SyntaxError`).

- [ ] **Step 5: Run the safety net**

```bash
./venv/bin/pytest tests/test_import_startup.py tests/test_route_inventory.py -v
```
Expected: PASS.

- [ ] **Step 6: Stage (do NOT commit)**

```bash
git add -A app
```

---

## Task 5: Fix the JWT exception name (Change 3)

**Files:**
- Create: `tests/test_auth_smoke.py`
- Modify: `app/auth_module/auth_utils.py:242`

**Interfaces:**
- Consumes: `client` fixture.

- [ ] **Step 1: Write the failing test in `tests/test_auth_smoke.py`**

```python
import pytest


@pytest.mark.asyncio
async def test_logout_with_malformed_token_returns_401(client):
    # A garbage bearer token passes HTTPBearer, then blacklist_token()'s jwt.decode raises.
    # Current code catches jwt.JWTError (undefined in PyJWT) -> AttributeError -> 500.
    r = await client.post(
        "/auth/logout",
        headers={"Authorization": "Bearer not-a-real-jwt"},
    )
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_login_unknown_user_returns_401(client):
    # Empty throwaway DB -> user not found -> 401 (deterministic, no seed needed).
    r = await client.post(
        "/auth/login",
        json={"email": "nobody@example.com", "passwd": "whatever12"},
    )
    assert r.status_code == 401
```

- [ ] **Step 2: Run — the malformed-token test must FAIL (500), login test PASS**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
./venv/bin/pytest tests/test_auth_smoke.py -v
```
Expected: `test_logout_with_malformed_token_returns_401` FAILS (returns 500); `test_login_unknown_user_returns_401` PASSES.

- [ ] **Step 3: Apply the one-line fix** in `app/auth_module/auth_utils.py:242`

```python
    # before:  except jwt.JWTError:
    except jwt.PyJWTError:
        return False, 401, "Invalid token"
```

- [ ] **Step 4: Run — both pass now**

```bash
./venv/bin/pytest tests/test_auth_smoke.py -v
```
Expected: both PASS.

- [ ] **Step 5: Stage (do NOT commit)**

```bash
git add app/auth_module/auth_utils.py tests/test_auth_smoke.py
```

---

## Task 6: Convert 41 pure-sync routes `async def` → `def` (Change 4)

**Files:**
- Create: `tests/test_route_async.py`
- Modify: the 41 route functions in the spec table (async→def)

**Interfaces:**
- Consumes: `app` fixture.

- [ ] **Step 1: Write the behavior gate `tests/test_route_async.py`**

Identifies endpoints by function `__name__` on the mounted routes. The 41 target names must become sync; a sample of excluded ones must stay async.

```python
import inspect

CONVERTED = {
    "get_api_credentials", "get_schedule_settings", "get_content_settings",
    "get_model_settings", "get_image_model_settings", "get_training_history_endpoint",
    "delete_training_record", "get_training_record_versions",
    "restore_training_record_version", "login", "logout", "password_reset",
    "password_change", "create_category", "create_content", "add_draft_content",
    "user_save_as_draft", "get_prompt_history", "get_content_history",
    "restore_content_history_version", "set_action_prompt_history",
    "get_all_prompt_history", "dashboard_data", "download_content",
    "download_freeform_message", "download_category", "create_new_project",
    "list_projects", "get_project", "update_existing_project",
    "delete_existing_project", "get_project_chat_history", "send_chat_message",
    "login_page", "create_page", "get_page", "update_page_endpoint",
    "delete_page_record", "delete_pages", "publish_status", "list_published",
}
# Must STAY async (real awaits) — never convert these:
STILL_ASYNC = {"publish_content", "unpublish_content", "test_wp_connection",
               "save_api_credentials", "dashboard_page", "page_content"}


def _endpoints_by_name(app):
    out = {}
    for r in app.router.routes:
        ep = getattr(r, "endpoint", None)
        if ep is not None:
            out.setdefault(getattr(ep, "__name__", ""), ep)
    return out


def test_target_routes_are_sync(app):
    eps = _endpoints_by_name(app)
    for name in CONVERTED:
        assert name in eps, f"route {name} not found"
        assert not inspect.iscoroutinefunction(eps[name]), f"{name} should be sync (def)"


def test_excluded_routes_stay_async(app):
    eps = _endpoints_by_name(app)
    for name in STILL_ASYNC:
        assert name in eps, f"route {name} not found"
        assert inspect.iscoroutinefunction(eps[name]), f"{name} must stay async"
```

- [ ] **Step 2: Run — `test_target_routes_are_sync` FAILS, `test_excluded_routes_stay_async` PASSES**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
./venv/bin/pytest tests/test_route_async.py -v
```
Expected: sync test FAILS (they're still async), excluded test PASSES.

- [ ] **Step 3: Convert the 41 functions**

For each row in the spec table, change only the definition keyword: `async def <name>(` → `def <name>(`. Leave decorators, parameters, body, and returns untouched. The 41 function names are exactly the `CONVERTED` set above. Files touched: `agent_module/agent.py` (9), `auth_module/auth.py` (4), `category_module/category.py` (1), `content_module/content.py` (3), `content_module/prompt_history.py` (5), `dashboard_module/dashboard.py` (1), `download_module/download_routes.py` (3), `freeform_module/freeform.py` (7), `main.py` (1), `page_modules/page.py` (5), `wordpress_module/wordpress_routes.py` (2).

- [ ] **Step 4: Re-run the classifier gate — convertible set must now be 0 async targets left**

```bash
./venv/bin/python scripts/classify_routes.py | head -5
```
Expected: `CONVERTIBLE (...): 0` (all 41 are now `def`; the "already plain def" count rises by 41). The two EXCLUDED counts stay 10 and 11.

- [ ] **Step 5: Byte-compile + run the full suite**

```bash
./venv/bin/python -m compileall -q app && echo COMPILE_OK
./venv/bin/pytest -v
```
Expected: `COMPILE_OK`; ALL tests PASS — `test_route_async.py` (both), `test_auth_smoke.py` (both), import/startup, and route-inventory unchanged.

- [ ] **Step 6: Stage (do NOT commit)**

```bash
git add -A app tests/test_route_async.py
```

---

## Task 7: Full verification + manual golden-path gate

- [ ] **Step 1: Full automated suite green**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"
./venv/bin/pytest -v
```
Expected: all PASS. Record the count.

- [ ] **Step 2: Route inventory unchanged (no route added/removed/re-pathed)**

```bash
./venv/bin/pytest tests/test_route_inventory.py -v
```
Expected: PASS (proves the four changes didn't alter the API surface).

- [ ] **Step 3: Manual golden-path click-through** (run the app against the throwaway DB, seed a user via the app's own hashing, exercise each path)

Start the app bound to localhost with the test env, then in a browser confirm identical behavior for: login → each page loads → create page → create content → create category → freeform chat → each download → logout. Confirm no visible change and no 500s. Note any anomaly here before proceeding.

- [ ] **Step 4: Update the audit report note** (optional, no commit yet): mark C1 as resolved (file deleted) in `audit-report-2026-07-16.md`.

---

## Task 8: Commit batch — ONLY after explicit user approval

**Do not run this task until the user says "go".** Then commit in this order (this produces the isolated-revert history from the spec):

- [ ] **Step 1: Confirm the user approved committing.**

- [ ] **Step 2: Commit in order**

```bash
cd "/home/saurabh/Desktop/Lot21_backend 4/Lot21_backend"

# 1) test harness + baseline + classifier + spec/plan/audit docs
git add tests/ pytest.ini requirements-dev.txt scripts/classify_routes.py docs/ audit-report-2026-07-16.md
git commit -m "test: add characterization + route-classification safety net

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"

# 2) delete dead backdoor file
git commit -m "sec: remove dead prime_sperm backdoor module

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>" -- app/testing_module/prime_sperm.py

# 3) remove print() calls
git add app && git commit -m "chore: remove debug print() calls (incl. credential logging)

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"

# 4) jwt exception fix
git commit -m "fix: catch jwt.PyJWTError (not undefined jwt.JWTError) in blacklist_token

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>" -- app/auth_module/auth_utils.py

# 5) isolated route conversion (single-revert safety)
git add app && git commit -m "perf: run 41 pure-sync routes as def to stop event-loop blocking

Co-Authored-By: Claude Opus 4.8 (1M context) <noreply@anthropic.com>"
```

Note: Steps 3–5 assume staging was cleared between changes; if all app changes are staged together, instead reset and `git add` the specific files per commit. Verify each commit's contents with `git show --stat` before pushing.

- [ ] **Step 3: Push and open PR only if the user asks.**

- [ ] **Step 4: Tear down the throwaway DB**

```bash
docker rm -f lottie-test-db
```

---

## Self-Review (run against the spec)

**Spec coverage:** Change 1 (delete file)→Task 3 ✓; Change 2 (prints)→Task 4 ✓; Change 3 (jwt)→Task 5 ✓; Change 4 (41 routes)→Task 6 ✓; characterization tests + throwaway DB + import test + classifier gate→Tasks 1,2,6,7 ✓; manual gate→Task 7 ✓; branch + isolated-commit delivery + no-commit-until-approval→Global Constraints + Task 8 ✓. No spec requirement left unimplemented.

**Placeholder scan:** No TBD/TODO; every code step shows real code; the print-removal task is mechanical-by-nature but bounded by a `grep`-returns-nothing check + `compileall` + import test rather than a vague "handle it."

**Type/name consistency:** The `CONVERTED` set in Task 6 equals the 41 spec-table function names; `STILL_ASYNC` names are drawn from the verified excluded lists (`publish_content`, `unpublish_content`, `test_wp_connection`, `save_api_credentials` = async-construct; `dashboard_page`, `page_content` = `@require_session_auth`). Fixture names (`app`, `client`) are consistent across test files.

**Known limitation (documented, not a gap):** responses containing tokens/ids/timestamps aren't byte-comparable, so automated coverage asserts status + route-inventory + sync/async state + deterministic auth paths; field-level "looks identical" is covered by the Task 7 manual gate — consistent with the spec's "smoke tests + manual" decision.
