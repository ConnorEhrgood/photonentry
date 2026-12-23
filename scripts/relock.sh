#!/usr/bin/env bash
# Rebuilds api/requirements.lock (every package the API image installs, by version and checksum) from api/requirements.txt, inside the Python image the API is
# built on, on LXC 800 (the runner has no Docker). Run it when requirements.txt changes, run the tests, and commit both. (As PhotonGuard's script of this name.)
set -euo pipefail
cd "$(dirname "$0")/.."
SSH=${ENTRY_BUILD_SSH:-lxc800}
PY=$(grep -m1 '^FROM python' api/Dockerfile | awk '{print $2}')
DIR=/root/photonentry-relock
trap 'ssh "$SSH" "rm -rf $DIR"' EXIT
ssh "$SSH" "rm -rf $DIR && mkdir -p $DIR"
scp -q api/requirements.txt "$SSH:$DIR/"
ssh "$SSH" "cd $DIR && docker run --rm --name photonentry-relock -v \$PWD:/w -w /w $PY sh -c 'pip install -q pip-tools==7.5.1 2>&1 | tail -1; pip-compile -q --generate-hashes --allow-unsafe --strip-extras --no-header --output-file requirements.lock requirements.txt'"
LOCK=$(ssh "$SSH" "cat $DIR/requirements.lock")
grep -q -- '--hash=sha256:' <<<"$LOCK" || { echo "no list came back; api/requirements.lock is unchanged" >&2; exit 1; }
{ echo "# Every package the API image installs, exact version and checksum (pip refuses anything else: --require-hashes). Made from requirements.txt by:"
  echo "#   scripts/relock.sh      (pip-compile in the same Python image the API is built on; commit the result)"
  echo "$LOCK"; } > api/requirements.lock
echo "api/requirements.lock updated ($(grep -c '^[a-z]' api/requirements.lock) packages)"
