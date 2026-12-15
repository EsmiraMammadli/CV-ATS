# Stage 10 consolidated release

Base: Stage 10.2 (includes Stage 9 automation, Stage 10.1 email reliability and user deletion). Production remains Stage 8 until deployment.

## New in this package
- Optional authenticated Fernet backup encryption with an independent key, encrypted offsite copy to a mounted directory, encrypted restore, SQLite integrity validation and rejection of archive links. Encryption uses memory proportional to archive size; large backups require adequate RAM. Existing plaintext backups remain readable and must be separately secured or removed under retention policy.
- Repeatable JavaScript syntax check, regression preflight and bounded staging health load probe.
- No production DB, uploads, secrets or environment files in the release.

## Deployment checklist (existing SQLite production)
1. On the existing server, run `cd ~/cv-ats-final && docker compose exec app python backup.py`. Download a copy securely; separately preserve .env and the existing SECRET_KEY. Stop writes during the final snapshot and migration. Preserve the previous source directory and image (`docker tag $(docker compose images -q app | head -1) cvats-stage8-rollback`). Never use `docker compose down -v`.
2. Extract the new ZIP into a separate staging directory. Run `docker compose config` using a staging configuration with isolated volumes, test credentials and no production mail/calendar access. Run the tests with `python -m pytest -q` in a disposable environment. Node is needed only for `python scripts/check_js.py`, not production.
3. Copy release source into the existing production directory without overwriting .env or data. Keep existing compose project name and volumes. Run `docker compose up -d --build`, `docker compose ps`, `docker compose logs app --tail 100`, and check `/healthz`. If migration fails, stop the app and restore the pre-upgrade DB and source/image together; do not run an older image against an incompatible migrated DB.
4. To enable encrypted backups, generate a key once with `docker compose exec app python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'`. Store securely outside the server; add BACKUP_ENCRYPTION_KEY to .env without duplicate entries. Recreate app, run backup, download .enc. For offsite, mount independently managed remote storage into the app and set BACKUP_OFFSITE_DIR to that container path. Do not mistake a local directory for offsite storage. Verify restore on an isolated instance, never the live database.
5. Admin email diagnostics: test existing SMTP, then a test candidate Offer, acceptance and rejection. Inspect outbox and logs; ambiguous delivery must be manually reconciled before resending. SMTP cannot guarantee exactly-once delivery.
6. Test registration, HR/admin browser workflows, Google OAuth/calendar create/reschedule/delete, Outlook if used, real Gemini, and restore. Verify company legal name/address/contact and obtain legal review. PostgreSQL and Redis remain optional; do not switch production until a separate migration rehearsal passes. Run `python scripts/load_health.py https://STAGING --requests 100 --workers 5` only on authorized staging. Health probe is not a full workload or penetration test.

## Verification boundaries
Real SMTP/OAuth/Calendar, external offsite storage, live PostgreSQL, full browser workflow and independent penetration audit require a configured environment. No production changes performed by this release preparation.

## Isolated staging automation
Run from the extracted source directory, not the production directory:

```sh
read -rsp 'Disposable staging admin password: ' STAGING_ADMIN_PASSWORD; echo
export STAGING_ADMIN_PASSWORD
bash scripts/staging_verify.sh
```

This uses a separate Compose project, separate volumes and loopback port 18080. It does not load production .env into the container. PostgreSQL probe checks schema and parallel reads only; it is not a migration rehearsal. Browser smoke (optional Playwright on a workstation with an SSH tunnel to staging): `python scripts/browser_smoke.py --base http://127.0.0.1:18080`. It checks public pages only. For real SMTP/OAuth use dedicated test accounts and explicit configuration. Do not copy production credentials into this disposable setup. Stop staging with `docker compose -p cvats-stage10-isolated -f scripts/staging_compose.yml down` (with the staging password still exported).
