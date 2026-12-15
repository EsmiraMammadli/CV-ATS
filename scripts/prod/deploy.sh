#!/usr/bin/env bash
# 3-cü addım. PRODUCTION YENİLƏMƏSİ — yalnız sahibin açıq təsdiqi ilə, texniki qulluq pəncərəsində.
#   bash scripts/prod/deploy.sh
# Şərt: rehearse.sh eyni buraxılış qovluğundan keçib (last-rehearsal.env).
# Ardıcıllıq:
#   1) Köhnə image tag-lanır və saxlanılır, köhnə mənbə + .env arxivlənir
#   2) App dayandırılır (Caddy açıq qalır), /data bütöv arxivlənir və SHA256 ilə yoxlanır
#   3) Yeni mənbə canlı qovluğa köçürülür (.env-ə toxunulmur), MƏŞQDƏN KEÇMİŞ eyni image işə salınır
#   4) Sağlamlıq, HTTPS və məlumat sayları yoxlanılır; uğursuz olarsa app avtomatik köhnə versiyaya qaytarılır
# Heç vaxt "docker compose down -v" işlətmir, volume silmir.
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"
need_docker
live_container
using_postgres && die "PostgreSQL aktivdir; bu skript yalnız SQLite üçündür"
[ ! -e "$NEW_DIR/.env" ] || die "Yeni buraxılış qovluğunda .env olmamalıdır"
live_running || die "Canlı app işləmir; deploydan əvvəl vəziyyəti yoxlayın"
[ "$NEW_DIR" != "$(cd "$LIVE_DIR" && pwd)" ] || die "Skripti canlı qovluqdan deyil, yeni buraxılış qovluğundan işlədin"

rehearsal="$STATE_ROOT/last-rehearsal.env"
[ -f "$rehearsal" ] || die "Uğurlu məşq tapılmadı. Əvvəlcə: bash scripts/prod/rehearse.sh"
RELEASE_IMAGE=$(env_get RELEASE_IMAGE "$rehearsal"); RELEASE_IMAGE_ID=$(env_get RELEASE_IMAGE_ID "$rehearsal")
[ "$(env_get SOURCE_DIR "$rehearsal")" = "$NEW_DIR" ] || die "Məşq başqa qovluqdan edilib. Bu qovluqdan rehearse.sh işlədin"
[ "$(env_get DRILL_EXIT "$rehearsal")" = "0" ] || die "Son məşq uğursuzdur"
[ "$(docker image inspect --format '{{.Id}}' "$RELEASE_IMAGE" 2>/dev/null)" = "$RELEASE_IMAGE_ID" ] || die "Məşq edilmiş image tapılmadı və ya dəyişib"
[ "$(env_get LIVE_IMAGE_ID "$rehearsal")" = "$LIVE_IMAGE_ID" ] || warn "Məşqdən sonra canlı image dəyişib"

domain=$(env_get DOMAIN)
say "Plan"
echo "  Canlı qovluq:     $LIVE_DIR (layihə $LIVE_PROJECT)"
echo "  Köhnə image:      $LIVE_IMAGE_NAME (${LIVE_IMAGE_ID:7:12})"
echo "  Yeni image:       $RELEASE_IMAGE (${RELEASE_IMAGE_ID:7:12}) — məşqdən keçib"
echo "  Domen:            ${domain:-?}"
echo "  Gözlənilən fasilə: app dayandığı andan yeni versiya sağlam olana qədər (adətən 1–3 dəqiqə)"
confirm DEPLOY

ts=$(date -u +%Y%m%d-%H%M%S)
snap="$STATE_ROOT/release-$ts"
mkdir -p "$snap"; chmod 700 "$STATE_ROOT" "$snap"
rollback_tag="cvats-rollback:$ts"

say "1) Köhnə versiyanın saxlanması"
docker image tag "$LIVE_IMAGE_ID" "$rollback_tag"
if [ "${SKIP_IMAGE_SAVE:-0}" != "1" ]; then
  docker image save "$LIVE_IMAGE_ID" | gzip -1 > "$snap/app-image.tar.gz"
fi
tar -C "$LIVE_DIR" --exclude='./.git' --exclude='./.venv*' --exclude='./uploads' --exclude='./backups' --exclude='./data' \
    -czf "$snap/previous-source.tgz" .
docker inspect --format '{{range .Mounts}}{{println .Destination .Name}}{{end}}' "$LIVE_CID" > "$snap/mounts"
before_counts=$(docker exec "$LIVE_CID" python -c "
import os,sqlite3;d=sqlite3.connect('file:'+os.environ.get('DB_PATH','/data/ats.db')+'?mode=ro',uri=True)
print(' '.join(f'{t}={d.execute(f\"SELECT COUNT(*) FROM {t}\").fetchone()[0]}' for t in ('users','vacancies','candidates')))")
{
  echo "LIVE_DIR=$LIVE_DIR"; echo "LIVE_PROJECT=$LIVE_PROJECT"; echo "LIVE_IMAGE_ID=$LIVE_IMAGE_ID"
  echo "LIVE_IMAGE_NAME=$LIVE_IMAGE_NAME"; echo "ROLLBACK_TAG=$rollback_tag"; echo "LIVE_DATA_VOL=$LIVE_DATA_VOL"
  echo "RELEASE_IMAGE=$RELEASE_IMAGE"; echo "BEFORE_COUNTS='$before_counts'"
} > "$snap/state.env"
ok "Köhnə image: $rollback_tag; mənbə və .env: previous-source.tgz; saylar: $before_counts"

say "2) App dayandırılır və /data arxivlənir"
(cd "$LIVE_DIR" && docker compose -p "$LIVE_PROJECT" stop app)
docker run --rm --network none -v "$LIVE_DATA_VOL:/data:ro" --entrypoint tar "$LIVE_IMAGE_ID" -C /data -czf - . > "$snap/data.tgz"
tar -tzf "$snap/data.tgz" >/dev/null
(cd "$snap" && files=(previous-source.tgz data.tgz) && { [ ! -f app-image.tar.gz ] || files+=(app-image.tar.gz); } \
   && sha256sum "${files[@]}" > SHA256SUMS && sha256sum -c --quiet SHA256SUMS)
ok "Snapshot: $snap ($(du -sh "$snap" | cut -f1))"

restore_old_app() {
  warn "Köhnə app versiyası bərpa olunur"
  tar -xzf "$snap/previous-source.tgz" -C "$LIVE_DIR"
  docker image tag "$rollback_tag" "$LIVE_IMAGE_NAME"
  (cd "$LIVE_DIR" && docker compose -p "$LIVE_PROJECT" up -d --no-build --no-deps app)
}

say "3) Yeni versiya quraşdırılır"
cp -a "$NEW_DIR/." "$LIVE_DIR/"
docker image tag "$RELEASE_IMAGE" "$LIVE_IMAGE_NAME"
if ! (cd "$LIVE_DIR" && docker compose -p "$LIVE_PROJECT" config --quiet && docker compose -p "$LIVE_PROJECT" up -d --no-build --no-deps app); then
  restore_old_app; die "Yeni versiya başlamadı. Köhnə versiya qaytarıldı. Snapshot: $snap"
fi
new_cid=$(cd "$LIVE_DIR" && docker compose -p "$LIVE_PROJECT" ps -q app)

say "4) Yoxlamalar"
if ! wait_healthy "$new_cid" 180; then
  docker logs --tail 40 "$new_cid" 2>&1 | grep -v -i -E 'password|secret|token' || true
  restore_old_app; die "Yeni versiya sağlam olmadı. Köhnə versiya qaytarıldı. Snapshot: $snap"
fi
ok "Konteyner sağlamdır"
after_counts=$(docker exec "$new_cid" python -c "
import os,sqlite3;d=sqlite3.connect('file:'+os.environ.get('DB_PATH','/data/ats.db')+'?mode=ro',uri=True)
print(' '.join(f'{t}={d.execute(f\"SELECT COUNT(*) FROM {t}\").fetchone()[0]}' for t in ('users','vacancies','candidates')))")
[ "$after_counts" = "$before_counts" ] && ok "Məlumat sayları eynidir: $after_counts" || warn "Saylar fərqlidir: əvvəl [$before_counts] sonra [$after_counts]"
if [ -n "$domain" ] && command -v curl >/dev/null; then
  code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 15 "https://$domain/healthz" || true)
  [ "$code" = "200" ] && ok "https://$domain/healthz → 200" || warn "https://$domain/healthz → ${code:-cavab yoxdur}"
fi
echo "SNAP=$snap" > "$STATE_ROOT/last-release.env"
say "DEPLOY TAMAMLANDI"
echo "  Brauzerdə yoxlayın: admin və HR girişi, mövcud vakansiyalar, bir CV-nin açılması, Backup paneli."
echo "  Problem olarsa: bash scripts/prod/rollback.sh            (yalnız tətbiq, məlumat saxlanılır)"
echo "                  bash scripts/prod/rollback.sh --with-data (məlumat da deploydan əvvəlki vəziyyətə)"
