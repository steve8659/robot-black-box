#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
mode=${RBB_CONNECTION_MODE:-ssh}
host=${RBB_VM_HOST:?Set RBB_VM_HOST}
user=${RBB_SSH_USER:-}
port=${RBB_SSH_PORT:-22}
revision=${RBB_GIT_REVISION:?Set RBB_GIT_REVISION}
workers=${RBB_WORKER_COUNT:-2}
domain=${RBB_PUBLIC_DOMAIN:-}

if [[ ! $mode =~ ^(ssh|on_host)$ || ! $host =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ ||
      ( $mode == ssh && ! $user =~ ^[a-z_][a-z0-9_-]*$ ) ||
      ! $port =~ ^[1-9][0-9]{0,4}$ || $port -gt 65535 ||
      ! $revision =~ ^[a-f0-9]{40}$ || ! $workers =~ ^([1-9]|1[0-6])$ ||
      ( -n $domain && ! $domain =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$ ) ||
      ${#domain} -gt 253 ]]; then
  echo 'Invalid connection mode, deployment target, revision, worker count, or domain.' >&2
  exit 2
fi
if [[ $mode == on_host ]]; then
  if [[ $host != "$(hostname)" ]]; then
    echo 'On-host deployment requires RBB_VM_HOST to match the current VPS hostname.' >&2
    exit 2
  fi
  docker_socket=${DOCKER_HOST:-}
  if [[ -n ${DOCKER_CONTEXT:-} || -z $docker_socket ]]; then
    docker_socket=$(docker context inspect --format '{{.Endpoints.docker.Host}}')
  fi
  if [[ $docker_socket != unix:///* ]]; then
    echo 'On-host deployment requires a local Unix-socket Docker context.' >&2
    exit 2
  fi
fi

git -C "$repo_root" cat-file -e "${revision}^{commit}"
git -C "$repo_root" cat-file -e "$revision:infra/activate.sh"
target="${user}@${host}"
ssh_args=(-p "$port" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=12)
state_path='.local/state/robot-black-box'
local_state="$HOME/$state_path"
remote_state="\$HOME/$state_path"
archive=$(mktemp)
incoming=

cleanup() {
  rm -f -- "$archive"
  if [[ $incoming =~ ^incoming\.[A-Za-z0-9]{10}$ ]]; then
    if [[ $mode == on_host ]]; then
      rm -f -- "$local_state/$incoming/source.tar.gz"
      rmdir -- "$local_state/$incoming" 2>/dev/null || true
    else
      ssh "${ssh_args[@]}" "$target" \
        "rm -f -- \"$remote_state/$incoming/source.tar.gz\"; rmdir -- \"$remote_state/$incoming\"" \
        >/dev/null 2>&1 || true
    fi
  fi
}
trap cleanup EXIT

git -C "$repo_root" archive --format=tar.gz "$revision" > "$archive"
read -r archive_digest _ < <(openssl dgst -sha256 -r "$archive")
if [[ ! $archive_digest =~ ^[a-f0-9]{64}$ ]]; then
  echo 'Failed to compute the release archive checksum.' >&2
  exit 1
fi

if [[ $mode == on_host ]]; then
  incoming=$(umask 077; mkdir -p -- "$local_state"; basename "$(mktemp -d "$local_state/incoming.XXXXXXXXXX")")
else
  incoming=$(ssh "${ssh_args[@]}" "$target" \
    "set -e; umask 077; mkdir -p -- \"$remote_state\"; basename \"\$(mktemp -d \"$remote_state/incoming.XXXXXXXXXX\")\"")
fi
if [[ ! $incoming =~ ^incoming\.[A-Za-z0-9]{10}$ ]]; then
  echo 'Unexpected staging directory returned by the host.' >&2
  exit 1
fi
if [[ $mode == on_host ]]; then
  (umask 077; set -C; cat > "$local_state/$incoming/source.tar.gz") < "$archive"
  git -C "$repo_root" show "$revision:infra/activate.sh" \
    | bash -s -- "$revision" "$workers" "${domain:-private}" "$incoming" "$archive_digest"
else
  ssh "${ssh_args[@]}" "$target" \
    "umask 077; set -C; cat > \"$remote_state/$incoming/source.tar.gz\"" < "$archive"
  git -C "$repo_root" show "$revision:infra/activate.sh" \
    | ssh "${ssh_args[@]}" "$target" "bash -s -- $revision $workers ${domain:-private} $incoming $archive_digest"
fi
incoming=
