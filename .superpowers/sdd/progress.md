# Progress Ledger — Safe Hardening Batch

Branch: chore/safe-hardening-batch (off piyush_bug_fix)
Mode: no commits until Task 8 after user approval; per-task review via git write-tree snapshots.
Scope: 40 routes (login_page excluded to keep main.py untouched).

Task 1: complete — branch + throwaway DB (rev 3110dc4c039d; users/content/pages present; sessions/freeform absent due to broken migration c72612262c72) + scaffolding staged. Classifier: 41 convertible. No commit.
Task 2: BLOCKED — env issue, NOT my changes. venv has fastapi 0.139.0 + starlette 1.3.1; include_router adds only 1 route/router (verified with a trivial 3-route router). main.app mounts 0 feature routes. Characterization harness cannot run (no endpoints). Pre-existing; matches audit M25 (unpinned deps). No app code changed; only test scaffolding staged. Awaiting user decision on dep versions.
Task 2: complete — safety-net tests (OpenAPI-based enumeration; flat app.routes was the false-blocker). Baseline=54 paths. BLOCKER RESOLVED: app works fine; fastapi 0.139 _IncludedRouter wrapping fooled flat enumeration. venv restored to starlette 1.3.1. No commit.
Task 3: complete — prime_sperm.py deleted (staged). Task 4: complete — 67 executable prints removed (15 docstring examples correctly kept); compileall OK; import+inventory green. Task 5: complete — jwt.JWTError->jwt.PyJWTError (auth_utils.py:239); RED(500)->GREEN(401) verified via test_auth_smoke. No commits.
Task 6: complete — 40 routes async def->def (login_page skipped, main.py untouched). classifier: convertible=1(login_page), plain def=40. Full suite 6/6 green; route inventory unchanged. No commits.
