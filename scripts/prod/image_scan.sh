#!/usr/bin/env bash
# Docker image zəiflik skanı (Trivy). Production-a TOXUNMUR: yalnız image-i oxuyur.
# İstifadə (serverdə, yeni ZIP-in qovluğundan):
#   bash scripts/prod/image_scan.sh                # rehearse.sh-in qurduğu ən son cvats-app:release-* image-i
#   bash scripts/prod/image_scan.sh <image:tag>     # istənilən image
# Nəticə: HIGH/CRITICAL siyahısı + "IMAGE_SCAN=CLEAN" və ya "IMAGE_SCAN=FINDINGS n".
# Qeyd: Trivy öz konteynerində işləyir (aquasec/trivy), zəiflik bazasını internetdən yükləyir.
set -euo pipefail
command -v docker >/dev/null || { echo "Docker tapılmadı"; exit 1; }
img=${1:-}
if [ -z "$img" ]; then
  img=$(docker images --format '{{.Repository}}:{{.Tag}}' | grep -E '^cvats-app:release-' | head -1 || true)
  [ -n "$img" ] || { echo "Image göstərilməyib və cvats-app:release-* image-i tapılmadı (əvvəl rehearse.sh işlədin)"; exit 1; }
fi
echo "==> Skan edilir: $img"
cache="$HOME/.cache/trivy"; mkdir -p "$cache"
out=$(docker run --rm -v /var/run/docker.sock:/var/run/docker.sock:ro -v "$cache:/root/.cache/" aquasec/trivy:0.58.1 \
      image --quiet --scanners vuln --severity HIGH,CRITICAL --ignore-unfixed --format table "$img")
echo "$out"
n=$(printf '%s\n' "$out" | sed -nE 's/^Total: ([0-9]+).*/\1/p' | awk '{s+=$1} END {print s+0}')
if [ "$n" = "0" ]; then echo "IMAGE_SCAN=CLEAN (düzəlişi olan HIGH/CRITICAL yoxdur)"; else echo "IMAGE_SCAN=FINDINGS $n"; fi
