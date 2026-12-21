#!/usr/bin/env bash
set -euo pipefail

repo_root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)
host=${RBB_VM_HOST:?Set RBB_VM_HOST}
user=${RBB_SSH_USER:?Set RBB_SSH_USER}
port=${RBB_SSH_PORT:-22}
revision=${RBB_GIT_REVISION:?Set RBB_GIT_REVISION}
workers=${RBB_WORKER_COUNT:-2}
domain=${RBB_PUBLIC_DOMAIN:-}

if [[ ! $host =~ ^[A-Za-z0-9][A-Za-z0-9.-]*$ || ! $user =~ ^[a-z_][a-z0-9_-]*$ ||
      ! $port =~ ^[1-9][0-9]{0,4}$ || $port -gt 65535 ||
      ! $revision =~ ^[a-f0-9]{40}$ || ! $workers =~ ^([1-9]|1[0-6])$ ||
      ( -n $domain && ! $domain =~ ^([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$ ) ||
      ${#domain} -gt 253 ]]; then
  echo 'Invalid deployment target, revision, worker count, or domain.' >&2
  exit 2
fi

git -C "$repo_root" cat-file -e "${revision}^{commit}"
git -C "$repo_root" cat-file -e "$revision:infra/activate.sh"
target="${user}@${host}"
ssh_args=(-p "$port" -o BatchMode=yes -o StrictHostKeyChecking=yes -o ConnectTimeout=12)
remote_state='$HOME/.local/state/robot-black-box'
archive=$(mktemp)
incoming=

cleanup() {
  rm -f -- "$archive"
  if [[ $incoming =~ ^incoming\.[A-Za-z0-9]{10}$ ]]; then
    ssh "${ssh_args[@]}" "$target" \
      "rm -f -- \"$remote_state/$incoming/source.tar.gz\"; rmdir -- \"$remote_state/$incoming\"" \
      >/dev/null 2>&1 || true
  fi
}
trap cleanup EXIT

git -C "$repo_root" archive --format=tar.gz "$revision" > "$archive"
read -r archive_digest _ < <(openssl dgst -sha256 -r "$archive")
if [[ ! $archive_digest =~ ^[a-f0-9]{64}$ ]]; then
  echo 'Failed to compute the release archive checksum.' >&2
  exit 1
fi

incoming=$(ssh "${ssh_args[@]}" "$target" \
  "set -e; umask 077; mkdir -p -- \"$remote_state\"; basename \"\$(mktemp -d \"$remote_state/incoming.XXXXXXXXXX\")\"")
if [[ ! $incoming =~ ^incoming\.[A-Za-z0-9]{10}$ ]]; then
  echo 'Unexpected staging directory returned by the host.' >&2
  exit 1
fi
ssh "${ssh_args[@]}" "$target" \
  "umask 077; set -C; cat > \"$remote_state/$incoming/source.tar.gz\"" < "$archive"

git -C "$repo_root" show "$revision:infra/activate.sh" \
  | ssh "${ssh_args[@]}" "$target" "bash -s -- $revision $workers ${domain:-private} $incoming $archive_digest"
incoming=
