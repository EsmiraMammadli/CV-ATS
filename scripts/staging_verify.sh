#!/usr/bin/env bash
# Disposable project per run; never use production credentials.
set -euo pipefail
cd "$(dirname "$0")/.."
export STAGING_ADMIN_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24)+"Aa1!")')"
export STAGING_POSTGRES_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_hex(24))')"
project="cvats-verify-$(date +%s)-$$"
compose=(docker compose --env-file /dev/null -p "$project" -f scripts/staging_compose.yml --profile postgres)
cleanup(){ rc=$?; if ((rc)); then "${compose[@]}" logs --tail 80 >&2 || true; fi; "${compose[@]}" down -v --remove-orphans || true; }
trap cleanup EXIT
"${compose[@]}" config --quiet
"${compose[@]}" up -d --build --wait app postgres
"${compose[@]}" run --rm --no-deps -T app sh -c 'unset DATABASE_URL ADMIN_PASSWORD PUBLIC_BASE_URL; export DB_PATH=/tmp/cvats-regression.db UPLOAD_DIR=/tmp/cvats-regression-uploads BACKUP_DIR=/tmp/cvats-regression-backups; python -m pytest -q'
python3 scripts/load_health.py http://127.0.0.1:18080 --requests 100 --workers 5
pgurl="postgresql://cvats_test:${STAGING_POSTGRES_PASSWORD}@postgres:5432/cvats_test"
"${compose[@]}" exec -T -e CVATS_TEST_POSTGRES_URL="$pgurl" app python scripts/verify_migration.py
"${compose[@]}" exec -T -e CVATS_TEST_POSTGRES_URL="$pgurl" app bash scripts/verify_postgres.sh
"${compose[@]}" restart app
"${compose[@]}" up -d --wait app
python3 scripts/load_health.py http://127.0.0.1:18080 --requests 20 --workers 2
# Browser dependencies are installed only inside a disposable container.
"${compose[@]}" run --rm --no-deps -T app sh -c 'apt-get update && apt-get install -y --no-install-recommends libatomic1 && pip install playwright==1.65.3 && python -m playwright install --with-deps chromium && python scripts/browser_smoke.py --base http://app:8000 --provision'
echo 'Isolated staging checks passed (not production provider certification).'
