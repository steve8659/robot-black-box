#!/usr/bin/env bash
set -euo pipefail
umask 077

revision=$1
workers=$2
domain=$3
incoming=$4
archive_digest=$5
if [[ ! $revision =~ ^[a-f0-9]{40}$ || ! $workers =~ ^([1-9]|1[0-6])$ ||
      ! $incoming =~ ^incoming\.[A-Za-z0-9]{10}$ || ! $archive_digest =~ ^[a-f0-9]{64}$ ]]; then
  echo 'Invalid deployment archive, revision, or worker count.' >&2
  exit 2
fi
state="$HOME/.local/state/robot-black-box"
release="$state/releases/$revision"
archive="$state/$incoming/source.tar.gz"
environment="$state/environment"
staging=

cleanup() {
  rm -f -- "$archive"
  rmdir -- "$state/$incoming" || true
  if [[ -n $staging ]]; then
    rm -rf -- "$staging"
  fi
}
trap cleanup EXIT

mkdir -p -- "$state/releases"
exec 9>"$state/deploy.lock"
flock -w 90 9

read -r actual_digest _ < <(openssl dgst -sha256 -r "$archive")
if [[ $actual_digest != "$archive_digest" ]]; then
  echo 'The uploaded release archive did not match the controller checksum.' >&2
  exit 1
fi

if [[ ! -d $release ]]; then
  staging=$(mktemp -d "$state/releases/.partial.XXXXXXXX")
  tar -xzf "$archive" -C "$staging"
  mv -- "$staging" "$release"
  staging=
fi

if [[ ! -e $environment ]]; then
  password=$(openssl rand -hex 32)
  printf 'POSTGRES_PASSWORD=%s\n' "$password" > "$environment"
  unset password
fi
if ! grep -Eqx '^POSTGRES_PASSWORD=[a-f0-9]{64}$' "$environment"; then
  echo 'The host database credential file is invalid. Restore the original credential before proceeding.' >&2
  exit 1
fi
chmod 600 -- "$environment"

# Compose gives process variables precedence over --env-file variables.
unset POSTGRES_PASSWORD COMPOSE_PROFILES
export ENABLE_INGEST=true
export ROBOT_PUBLIC_DOMAIN=localhost
if [[ $domain != private ]]; then
  export ROBOT_PUBLIC_DOMAIN="$domain"
  export COMPOSE_PROFILES=public
fi

cd -- "$release"
compose=(docker compose --project-name robot-black-box-cloud --env-file "$environment"
  -f compose.yml -f compose.platform.yml -f infra/compose.cloud.yml)
"${compose[@]}" config --quiet

if [[ $domain == private ]]; then
  "${compose[@]}" --profile public stop gateway
fi

"${compose[@]}" up -d --build --wait --wait-timeout 300 --scale "worker=$workers"
curl --fail --silent --show-error --noproxy '*' --max-time 10 http://127.0.0.1:8000/api/health >/dev/null
curl --fail --silent --show-error --noproxy '*' --max-time 10 http://127.0.0.1:9090/-/ready >/dev/null
running_workers=$("${compose[@]}" ps --status running -q worker)
if [[ $(printf '%s\n' "$running_workers" | grep -c .) -ne $workers ]]; then
  echo 'The number of running simulation workers did not match the requested scale.' >&2
  exit 1
fi
"${compose[@]}" exec -T worker python - < scripts/verify_queued_replay.py

if [[ $domain != private ]]; then
  public_curl=(curl --silent --show-error --noproxy '*' --connect-timeout 4 --max-time 8
    --resolve "$domain:443:127.0.0.1")
  # Certificate issuance is asynchronous on a new domain.
  "${public_curl[@]}" --fail --retry 12 --retry-delay 5 --retry-all-errors \
    "https://$domain/api/runs" >/dev/null
  write_status=$("${public_curl[@]}" -o /dev/null -w '%{http_code}' -X POST "https://$domain/api/runs")
  metrics_status=$("${public_curl[@]}" -o /dev/null -w '%{http_code}' "https://$domain/internal/metrics")
  if [[ $write_status != 405 || $metrics_status != 404 ]]; then
    echo 'Public routes did not return the expected write and metrics restrictions.' >&2
    exit 1
  fi
fi

ln -sfn -- "$release" "$state/current"
printf 'Deployed %s with %s worker containers. A fresh queued run and cited replay passed.\n' "$revision" "$workers"
