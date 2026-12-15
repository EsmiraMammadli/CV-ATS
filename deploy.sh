#!/usr/bin/env bash
# Serverdə işə salma: yoxlayır, qurur, qalxmasını gözləyir. Təkrar işlətmək yeniləmədir (məlumat /data və /backups volume-larında qalır).
set -euo pipefail
cd "$(dirname "$0")"

command -v docker >/dev/null || { echo "Docker qurulmayıb"; exit 1; }
[ -f .env ] || { echo ".env yoxdur: cp .env.example .env edib doldurun"; exit 1; }

get() { grep -E "^$1=" .env | tail -1 | cut -d= -f2- | tr -d '"' || true; }
DOMAIN=$(get DOMAIN); ADMIN_PASSWORD=$(get ADMIN_PASSWORD); BASE=$(get PUBLIC_BASE_URL)
[ -n "$DOMAIN" ] || { echo ".env-də DOMAIN= boşdur (məs. ats.sirket.az)"; exit 1; }
[ ${#ADMIN_PASSWORD} -ge 12 ] || { echo "XƏTA: ADMIN_PASSWORD boşdur və ya 12 simvoldan qısadır. Parolsuz sistem açıq qalır."; exit 1; }
[ "$BASE" = "https://$DOMAIN" ] || echo "DİQQƏT: PUBLIC_BASE_URL=https://$DOMAIN olmalıdır (email linkləri və təqvim redirect-i üçün)"

docker compose up -d --build
echo -n "Tətbiq gözlənilir"
for i in $(seq 1 40); do
  if [ "$(docker compose ps --format '{{.Health}}' app 2>/dev/null)" = "healthy" ]; then echo; echo "Hazırdır: https://$DOMAIN  (ilk HTTPS sertifikatı bir neçə saniyə çəkə bilər)"; exit 0; fi
  echo -n "."; sleep 3
done
echo; echo "Qalxmadı. Loqlar: docker compose logs app"; exit 1
