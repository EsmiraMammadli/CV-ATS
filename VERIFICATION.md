# Stage 10 verification update

Changes: corrected retention test to age the actual uniquely named backup; validate encryption/offsite configuration before creating plaintext; create temporary archive with mode 0600; remove partial local archives on failure; reject non-file database members on restore. Added tests for invalid encryption key and encrypted offsite copy/local retention. Added optional disposable PostgreSQL schema/parallel-read probe (not executed).

Executed on isolated local environment:
- 40 targeted tests passed (backup, ops, Stage 10 reliability, workhours, PostgreSQL SQL translation, hardening).
- 12 HTML pages passed Node syntax check; Python compileall and shell syntax checks passed.
- Local Uvicorn health load probe: 100 requests, 5 workers, 0 failures, median 5.0 ms, p95 10.3 ms. Not a CV workload benchmark.
- Chromium navigation blocked by environment administrator policy; browser workflow not verified.
- No PostgreSQL server or Docker executable available. Real migration, deployment and rollback not verified.
- Real SMTP, OAuth, Google/Outlook, Gemini, independent offsite storage and penetration audit not verified. SMTP ambiguous delivery still requires manual reconciliation. Local offsite test uses a temporary directory, not a remote server.
- Production untouched. Do not deploy until full regression and staging checks pass.

## Follow-up verification
- Full regression run: 236 passed, 8 warnings (65.93 seconds). A subsequent full run after the additional backup test timed out; no final result from that run.
- New offsite copy uses exclusive mode 0600, flush/fsync, atomic rename and partial cleanup. Restore test verifies CV bytes as well as SQLite rows. Four backup tests and 37 targeted tests passed after the change.
- All 12 JavaScript pages, Python compilation and shell syntax passed again.
- Chromium headless probe timed out; real browser flows remain unverified. PostgreSQL and Docker executables are absent. Real provider, external storage, full CV load, penetration audit and production rollback checks remain outstanding.

## Consolidated release verification
- Full local regression on the latest application code: 237 passed, 8 warnings in 62.76 seconds.
- All 12 HTML pages passed Node syntax checks again. Python compilation and new shell script syntax passed.
- Added isolated Docker staging configuration and a single staging verification script, plus optional public-page browser smoke script. These new integration scripts were not executed end-to-end here (Docker/PostgreSQL unavailable; Chromium probe timed out).
- Real SMTP, OAuth, Calendar, independent offsite storage, authenticated browser flows, actual PostgreSQL migration, full CV workload, penetration audit and production deploy/rollback remain unverified. No production access or changes.

## Integration follow-up
Added disposable SQLite-to-PostgreSQL migration probe (row counts, sample data, sequence), authenticated admin/HR browser smoke paths, and loopback SMTP wire test. Migration and browser scripts compile but were not executed successfully against real PostgreSQL/Chromium. Docker and PostgreSQL binaries are absent. Chromium headless probe timed out. Full regression rerun timed out after 69 progress dots; previous 237-pass result is historical. External SMTP/TLS/auth, OAuth, remote backup, CV workload, penetration audit and Docker rollback remain unverified. No production changes.
........                                                                 [100%]
8 passed in 0.65s
