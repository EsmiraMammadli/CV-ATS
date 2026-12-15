# shellcheck shell=bash
# shellcheck disable=SC2034  # bu fayl kitabxanadır; dəyişənlər digər skriptlərdə istifadə olunur
# Ortaq funksiyalar. Birbaşa işlədilmir: digər prod skriptləri "source" edir.
set -euo pipefail
umask 077

NEW_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
LIVE_DIR=${LIVE_DIR:-$HOME/cv-ats-final}
STATE_ROOT=${STATE_ROOT:-$HOME/cvats-release-state}

say()  { printf '\n==> %s\n' "$*"; }
ok()   { printf '  [OK]   %s\n' "$*"; }
warn() { printf '  [DİQQƏT] %s\n' "$*"; }
die()  { printf '\n  [DAYANDI] %s\n' "$*" >&2; exit 1; }

need_docker() {
  command -v docker >/dev/null || die "Docker tapılmadı"
  docker info >/dev/null 2>&1 || die "Docker-ə giriş yoxdur (istifadəçi docker qrupunda olmalıdır)"
}

live_container() {
  # Canlı app konteynerinin ID-si (işləyən və ya dayanmış)
  [ -d "$LIVE_DIR" ] || die "Canlı qovluq tapılmadı: $LIVE_DIR (LIVE_DIR=... ilə göstərin)"
  [ -f "$LIVE_DIR/.env" ] || die "Canlı .env tapılmadı: $LIVE_DIR/.env"
  LIVE_CID=$(cd "$LIVE_DIR" && docker compose ps -a -q app 2>/dev/null | head -1)
  [ -n "$LIVE_CID" ] || die "Canlı app konteyneri tapılmadı ($LIVE_DIR-də docker compose ps app boşdur)"
  LIVE_PROJECT=$(docker inspect --format '{{ index .Config.Labels "com.docker.compose.project" }}' "$LIVE_CID")
  LIVE_IMAGE_ID=$(docker inspect --format '{{.Image}}' "$LIVE_CID")
  LIVE_IMAGE_NAME=$(docker inspect --format '{{.Config.Image}}' "$LIVE_CID")
  LIVE_DATA_VOL=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}' "$LIVE_CID")
  LIVE_BACKUP_VOL=$(docker inspect --format '{{range .Mounts}}{{if eq .Destination "/backups"}}{{.Name}}{{end}}{{end}}' "$LIVE_CID")
  [ -n "$LIVE_PROJECT" ] && [ -n "$LIVE_DATA_VOL" ] || die "Canlı konteynerin layihə adı və ya /data volume-u oxunmadı"
  case "$LIVE_PROJECT" in *staging*) die "Bu staging layihəsidir ($LIVE_PROJECT). LIVE_DIR-i yoxlayın";; esac
}

live_running() { [ "$(docker inspect --format '{{.State.Running}}' "$LIVE_CID")" = "true" ]; }

env_get() {  # .env-dən bir dəyəri oxuyur (dırnaqsız, şərhsiz); çap etmir
  local key=$1 file=${2:-$LIVE_DIR/.env}
  grep -E "^${key}=" "$file" | tail -1 | cut -d= -f2- | sed -e 's/[[:space:]]#.*$//' -e 's/^["'"'"']//' -e 's/["'"'"']$//' || true
}

using_postgres() { [ -n "$(env_get DATABASE_URL)" ]; }

wait_healthy() {  # $1 = container id, $2 = saniyə
  local cid=$1 limit=${2:-180} i=0 st
  while [ "$i" -lt "$limit" ]; do
    st=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}' "$cid" 2>/dev/null || echo missing)
    [ "$st" = "healthy" ] && return 0
    sleep 3; i=$((i + 3))
  done
  return 1
}

confirm() {  # $1 = tələb olunan söz
  local answer
  printf '\n  Davam etmək üçün böyük hərflərlə %s yazın: ' "$1"
  read -r answer
  [ "$answer" = "$1" ] || die "Təsdiq verilmədi, heç nə dəyişdirilmədi"
}
