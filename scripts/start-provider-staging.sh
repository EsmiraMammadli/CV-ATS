#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
: "${STAGE_DOMAIN:?Specify the separate staging DNS name}"
case "$STAGE_DOMAIN" in cvats-esmira.duckdns.org|*/*|*:*|*' '*) echo "Invalid staging domain"; exit 2;; esac
if [[ ! "$STAGE_DOMAIN" =~ ^[a-z0-9]([a-z0-9.-]*[a-z0-9])?$ ]]; then exit 2; fi
: "${STAGE_ENV_FILE:?Absolute path to private provider settings outside the source tree}"
[[ "$STAGE_ENV_FILE" = /* && -f "$STAGE_ENV_FILE" && "$(stat -c '%a' "$STAGE_ENV_FILE")" = 600 ]]
cmd=(docker compose --env-file "$STAGE_ENV_FILE" -p cvats-provider-staging -f scripts/provider-staging.yml)
"${cmd[@]}" config --quiet
"${cmd[@]}" up -d --build --wait
