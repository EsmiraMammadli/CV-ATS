#!/usr/bin/env bash
# 2-ci addım. MƏŞQ: canlı sistem dayandırılmır, canlı volume-lara yazılmır.
#   bash scripts/prod/rehearse.sh
# 1) Canlı SQLite-ın onlayn surəti (sqlite backup API) və uploads-ın surəti ayrıca drill volume-una
# 2) YENİ image qurulur (cvats-app:release-<vaxt>)
# 3) Yeni image şəbəkəsiz (--network none) drill_check.py ilə surət üzərində işlədilir:
#    miqrasiya, sətir sayları, CV faylları, /healthz, admin girişi, vakansiyaların görünməsi,
#    mövcud şifrəli backup-ın yeni dekoderlə oxunması, yeni backup yarat/deşifrə et.
# 4) Surət silinir (KEEP_DRILL=1 ilə saxlanılır). Keçən image deploy.sh tərəfindən olduğu kimi istifadə olunur.
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"
need_docker
live_container
using_postgres && die "PostgreSQL aktivdir; bu məşq yalnız SQLite üçündür"
live_running || die "Canlı app işləmir; onlayn surət üçün işləməlidir"
[ ! -e "$NEW_DIR/.env" ] || die "Yeni buraxılış qovluğunda .env olmamalıdır: $NEW_DIR/.env"

ts=$(date -u +%Y%m%d-%H%M%S)
state="$STATE_ROOT/drill-$ts"
mkdir -p "$state"; chmod 700 "$STATE_ROOT" "$state"
drill_vol="cvats-drill-$ts"
tag="cvats-app:release-$ts"
cleanup() {
  rm -f "$state/uploads.tar" "$state/ats.db"
  if [ "${KEEP_DRILL:-0}" != "1" ]; then docker volume rm -f "$drill_vol" >/dev/null 2>&1 || true; fi
  docker exec "$LIVE_CID" rm -f /tmp/cvats-drill.db >/dev/null 2>&1 || true
}
trap cleanup EXIT

say "Canlı məlumatın onlayn surəti (canlı sistem işləməyə davam edir)"
docker exec "$LIVE_CID" python -c "
import os, sqlite3
s = sqlite3.connect(os.environ.get('DB_PATH', '/data/ats.db'), timeout=60); d = sqlite3.connect('/tmp/cvats-drill.db')
s.backup(d); d.close(); s.close()"
docker cp "$LIVE_CID:/tmp/cvats-drill.db" "$state/ats.db" >/dev/null
docker exec "$LIVE_CID" tar -C /data --exclude=./ats.db --exclude=./ats.db-wal --exclude=./ats.db-shm -cf - . > "$state/uploads.tar"
ok "DB və /data faylları kopyalandı ($(du -sh "$state" | cut -f1))"

docker volume create "$drill_vol" >/dev/null
docker run --rm -i --network none -v "$drill_vol:/data" --entrypoint tar "$LIVE_IMAGE_ID" -C /data -xf - < "$state/uploads.tar"
docker run --rm -i --network none -v "$drill_vol:/data" --entrypoint sh "$LIVE_IMAGE_ID" -c 'cat > /data/ats.db' < "$state/ats.db"
ok "Ayrıca drill volume-u: $drill_vol (canlı $LIVE_DATA_VOL-a toxunulmadı)"

say "Yeni image qurulur: $tag"
docker build --pull -q -t "$tag" "$NEW_DIR" >/dev/null   # --pull: əsas image-in ən son təhlükəsizlik yeniləməsi
ok "Qurulub: $(docker image inspect --format '{{.Id}}' "$tag" | cut -c8-19)"

say "Yeni versiya surət üzərində (şəbəkəsiz) yoxlanılır"
bk_mount=()
[ -n "$LIVE_BACKUP_VOL" ] && bk_mount=(-v "$LIVE_BACKUP_VOL:/live-backups:ro")
set +e
docker run --rm --network none -v "$drill_vol:/data" "${bk_mount[@]}" -v "$LIVE_DIR/.env:/run/cvats.env:ro" \
  --entrypoint python "$tag" /app/scripts/prod/drill_check.py 2>&1 | grep -v '^{' | tee "$state/drill.log"
rc=${PIPESTATUS[0]}
set -e
{
  echo "RELEASE_IMAGE=$tag"
  echo "RELEASE_IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$tag")"
  echo "SOURCE_DIR=$NEW_DIR"
  echo "LIVE_IMAGE_ID=$LIVE_IMAGE_ID"
  echo "DRILL_EXIT=$rc"
  echo "DRILL_AT=$ts"
} > "$state/result.env"
if [ "$rc" -eq 0 ]; then
  cp "$state/result.env" "$STATE_ROOT/last-rehearsal.env"
  say "MƏŞQ KEÇDİ. Nəticə: $state/drill.log"
  echo "Növbəti addım (yalnız texniki qulluq pəncərəsində): bash scripts/prod/deploy.sh"
else
  rm -f "$STATE_ROOT/last-rehearsal.env"
  die "MƏŞQ UĞURSUZ OLDU (çıxış $rc). Deploy ETMƏYİN. Log: $state/drill.log"
fi
