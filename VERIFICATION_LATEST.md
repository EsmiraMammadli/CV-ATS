# Latest verification

Input: cv-ats-stage10-integration(1).zip.
Full suite on input: 237 passed, 1 failed (SMTP wire test used a globally mocked function). Fixed the wire test to load the real implementation independently. Targeted SMTP wire and concurrent queue tests: 2 passed after fix. Earlier targeted reliability/SMTP/queue run: 13 passed. Full rerun after fix did not finish within execution limit; do not treat as passed.
JavaScript: 12 HTML files passed node --check. New scripts compile; shell syntax checked.

Staging runner now uses a fresh Compose project, disposable random credentials, no production env file, migration and concurrent PostgreSQL writes, restart and authenticated browser provisioning. Docker and PostgreSQL server are unavailable in this environment; runner has not been executed end to end. Real SMTP provider, OAuth, offsite storage, full CV load, penetration audit and production rollback remain unverified. No production changes made.
