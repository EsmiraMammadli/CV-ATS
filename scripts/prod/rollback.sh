#!/usr/bin/env bash
# GERİ DÖNÜŞ. deploy.sh-in yaratdığı snapshot-dan.
#   bash scripts/prod/rollback.sh               # yalnız tətbiq: köhnə image + köhnə mənbə; cari məlumat saxlanılır
#   bash scripts/prod/rollback.sh --with-data   # + /data deploydan əvvəlki vəziyyətə qaytarılır
#                                               #   (deploydan sonra gələn CV/cavablar əvvəlcə ayrıca arxivlənir)
#   SNAP=/path/to/release-... bash scripts/prod/rollback.sh   # konkret snapshot
# Qeyd: köhnə tətbiq yeni AES-GCM backup fayllarını oxuya bilməz; onları bərpa etmək üçün bu buraxılışın
#       backup_crypto.py faylını saxlayın.
# shellcheck source=common.sh
source "$(dirname "$0")/common.sh"
need_docker
with_data=0; [ "${1:-}" = "--with-data" ] && with_data=1
SNAP=${SNAP:-$(env_get SNAP "$STATE_ROOT/last-release.env" 2>/dev/null)}
[ -n "$SNAP" ] && [ -f "$SNAP/state.env" ] || die "Snapshot tapılmadı (SNAP=... ilə göstərin)"
LIVE_DIR=$(env_get LIVE_DIR "$SNAP/state.env"); LIVE_PROJECT=$(env_get LIVE_PROJECT "$SNAP/state.env")
LIVE_IMAGE_NAME=$(env_get LIVE_IMAGE_NAME "$SNAP/state.env"); ROLLBACK_TAG=$(env_get ROLLBACK_TAG "$SNAP/state.env")
LIVE_IMAGE_ID=$(env_get LIVE_IMAGE_ID "$SNAP/state.env"); LIVE_DATA_VOL=$(env_get LIVE_DATA_VOL "$SNAP/state.env")

say "Snapshot bütövlüyü"
(cd "$SNAP" && sha256sum -c --quiet SHA256SUMS) || die "SHA256 uyğun gəlmir"
if ! docker image inspect "$ROLLBACK_TAG" >/dev/null 2>&1; then
  [ -f "$SNAP/app-image.tar.gz" ] || die "Köhnə image nə Docker-də, nə də snapshot-da var"
  gzip -dc "$SNAP/app-image.tar.gz" | docker image load >/dev/null
  docker image tag "$LIVE_IMAGE_ID" "$ROLLBACK_TAG"
fi
ok "Köhnə image hazırdır: $ROLLBACK_TAG"
echo "  Rejim: $([ $with_data = 1 ] && echo 'tətbiq + MƏLUMAT (deploydan əvvəlki vəziyyət)' || echo 'yalnız tətbiq (cari məlumat qalır)')"
confirm ROLLBACK

ts=$(date -u +%Y%m%d-%H%M%S)
(cd "$LIVE_DIR" && docker compose -p "$LIVE_PROJECT" stop app)
if [ "$with_data" = 1 ]; then
  say "Cari /data əvvəlcə ayrıca arxivlənir"
  docker run --rm --network none -v "$LIVE_DATA_VOL:/data:ro" --entrypoint tar "$ROLLBACK_TAG" -C /data -czf - . > "$SNAP/data-before-rollback-$ts.tgz"
  tar -tzf "$SNAP/data-before-rollback-$ts.tgz" >/dev/null
  ok "Saxlanıldı: $SNAP/data-before-rollback-$ts.tgz"
  docker run --rm -i --network none -v "$LIVE_DATA_VOL:/data" --entrypoint sh "$ROLLBACK_TAG" \
    -c 'find /data -mindepth 1 -maxdepth 1 -exec rm -rf {} + && tar -C /data -xzf -' < "$SNAP/data.tgz"
  ok "/data deploydan əvvəlki snapshot-dan bərpa olundu"
fi
tar -xzf "$SNAP/previous-source.tgz" -C "$LIVE_DIR"
docker image tag "$ROLLBACK_TAG" "$LIVE_IMAGE_NAME"
(cd "$LIVE_DIR" && docker compose -p "$LIVE_PROJECT" up -d --no-build --no-deps app)
cid=$(cd "$LIVE_DIR" && docker compose -p "$LIVE_PROJECT" ps -q app)
wait_healthy "$cid" 180 || die "Köhnə versiya sağlam olmadı: docker logs $cid"
say "GERİ DÖNÜŞ TAMAMLANDI. Brauzerdə giriş və vakansiyaları yoxlayın."
