#!/usr/bin/env bash
# 1-ci addım. YALNIZ OXUYUR: canlı sistemə heç nə yazmır, heç nəyi dayandırmır.
#   bash scripts/prod/preflight.sh
# Yoxlayır: canlı konteyner, layihə/volume adları, disk sahəsi, .env (yalnız adlar), aktiv HR hesabı,
# vakansiya/namizəd sayları və docker-compose.yml/Caddyfile fərqləri.
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"
need_docker
live_container

say "Canlı sistem"
ok "Qovluq: $LIVE_DIR"
ok "Compose layihəsi: $LIVE_PROJECT"
ok "Image: $LIVE_IMAGE_NAME (${LIVE_IMAGE_ID:7:12})"
ok "Volume-lar: /data=$LIVE_DATA_VOL  /backups=${LIVE_BACKUP_VOL:-yoxdur}"
if live_running; then ok "App işləyir"; else warn "App hazırda dayanıb"; fi
using_postgres && warn "DATABASE_URL doludur (PostgreSQL). Bu skriptlər yalnız SQLite üçün sınaqdan keçib — dayanın və xəbər verin."

say "Məlumat sayları (canlı DB, read-only)"
if live_running; then
  docker exec -i "$LIVE_CID" python - <<'PY' || warn "Saylar oxunmadı"
import os, sqlite3
db = sqlite3.connect("file:" + os.environ.get("DB_PATH", "/data/ats.db") + "?mode=ro", uri=True)
for t in ("users", "vacancies", "candidates", "schedules"):
    try: print(f"  {t}: {db.execute(f'SELECT COUNT(*) FROM {t}').fetchone()[0]}")
    except sqlite3.Error: print(f"  {t}: cədvəl yoxdur")
hr = (os.environ.get("AUTO_HR_USERNAME") or "hr").strip()
row = db.execute("SELECT role, active FROM users WHERE lower(username)=lower(?)", (hr,)).fetchone()
print(f"  AUTO_HR_USERNAME ({hr}): " + (f"rol={row[0]}, aktiv={row[1]}" if row else "canlı bazada YOXDUR"))
PY
fi

say "Disk sahəsi"
data_bytes=0
if live_running; then data_bytes=$(docker exec "$LIVE_CID" du -sb /data | cut -f1); fi
avail=$(df -B1 --output=avail "$HOME" | tail -1 | tr -d ' ')
need=$((data_bytes * 3 + 3 * 1024 * 1024 * 1024))
ok "/data ölçüsü: $((data_bytes / 1024 / 1024)) MiB; boş yer: $((avail / 1024 / 1024)) MiB; tələb (≈3×data + image üçün 3 GiB): $((need / 1024 / 1024)) MiB"
[ "$avail" -ge "$need" ] || warn "Boş yer azdır. Snapshot, image və məşq üçün yer çatmaya bilər"

say ".env yoxlaması (yalnız parametr adları)"
docker run --rm --network none \
  -v "$LIVE_DIR/.env:/run/cvats.env:ro" -v "$NEW_DIR/scripts/check_config.py:/tmp/check_config.py:ro" \
  --entrypoint python "$LIVE_IMAGE_ID" /tmp/check_config.py /run/cvats.env || warn ".env-də düzəldilməli parametrlər var (yuxarıda XƏTA bölməsi)"

say "Konfiqurasiya fayllarının fərqi (canlı ↔ yeni)"
for f in docker-compose.yml Caddyfile Dockerfile; do
  if [ ! -f "$LIVE_DIR/$f" ]; then warn "$f canlıda yoxdur"
  elif cmp -s "$LIVE_DIR/$f" "$NEW_DIR/$f"; then ok "$f eynidir"
  else warn "$f fərqlidir ($(diff "$LIVE_DIR/$f" "$NEW_DIR/$f" | grep -c '^[<>]') sətir). Bax: diff $LIVE_DIR/$f $NEW_DIR/$f"
  fi
done
[ ! -e "$NEW_DIR/.env" ] || warn "Yeni buraxılış qovluğunda .env var — deploy zamanı canlı .env-in üstünə yazılmaması üçün onu silin"

say "Preflight bitdi. Canlı sistemdə heç nə dəyişdirilmədi."
echo "Növbəti addım: bash scripts/prod/rehearse.sh"
