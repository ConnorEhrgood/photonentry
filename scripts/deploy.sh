#!/usr/bin/env bash
# Deploys PhotonEntry (photon-suite OPERATIONS.md §2.2). Run it on the machine that has the SSH alias:
#   scripts/deploy.sh <env> [<ref>]        env: prod or staging; ref: a commit or tag, default origin/main
#
#   1. refuses a dirty tree, and (prod) a commit that is not on origin/main;
#   2. asks the server for its name and refuses any other than PhotonEntry's own, before anything is copied (audit 2026-12-22, ENT-11);
#   3. exports exactly that commit (git archive), never the working tree, to /opt/photon/photonentry/releases/<sha>/ (.env stays outside releases);
#   4. builds there, runs the one-shot migrate service, starts the stack, waits for every health check;
#   5. checks /readyz on the public name reports this commit; only then points /opt/photon/photonentry/current at it and keeps the last three releases;
#   6. tags it deploy/<env>/<UTC date>-<n> and pushes the tag.
# When a step fails, it says what ran before and the exact command that brings it back.
#
# Nothing here prints a secret. The host needs Docker with Compose, /opt/photon/photonentry/.env (mode 600) and the entry-edge network.
set -euo pipefail
cd "$(dirname "$0")/.."

ENV=${1:?usage: scripts/deploy.sh <prod|staging> [<ref>]}
# HOST: the SSH alias, PhotonEntry's own (the alias `prod` is photon-infra-a, the shared server); no addresses in scripts (§2.2).
# NAME: what that server must call itself (`hostname -s`). OPEN: which server PhotonEntry runs on; the documents say the PhotonGuard VPS.
case "$ENV" in
  prod)    HOST=prod-entry;    NAME=photon-guard-n1-va ;;
  staging) HOST=staging-entry; NAME=${ENTRY_HOST_NAME:?for staging, set ENTRY_HOST_NAME to the name the server gives itself} ;;
  *) echo "env is prod or staging" >&2; exit 2 ;;
esac
BASE=${ENTRY_BASE:-/opt/photon/photonentry}    # overridden by the test of this script only
PUBLIC=${PUBLIC_API:-$([ "$ENV" = prod ] && echo https://api.entry.photonind.com || echo https://api.entry.staging.photonind.com)}

[ -z "$(git status --porcelain)" ] || { echo "the working tree is not clean: commit or stash first" >&2; exit 1; }
git fetch -q origin main --tags
REF=${2:-origin/main}
SHA=$(git rev-parse --verify "$REF^{commit}")
if [ "$ENV" = prod ] && ! git merge-base --is-ancestor "$SHA" origin/main; then
  echo "$SHA is not on origin/main: production runs main only" >&2; exit 1
fi
# The vendored shell, sign-in and styles in that commit must be photon-ui's current copy (UI-6); fails when ../photon-ui is missing. Not asked of
# a release that already ran here: going back must not wait for photon-ui.
if [ -z "$(git tag --points-at "$SHA" "deploy/$ENV/*")" ]; then
  VT=$(mktemp -d); git archive "$SHA" web/src | tar -x -C "$VT"
  node ../photon-ui/scripts/sync-vendored.mjs "$VT/web/src" --css --base --auth --check >/dev/null \
    || { rm -rf "$VT"; echo "$SHA's web/src is out of date with photon-ui (or ../photon-ui is missing): node ../photon-ui/scripts/sync-vendored.mjs web/src --css --base --auth" >&2; exit 1; }
  rm -rf "$VT"
fi
echo "== deploying $SHA to $ENV"

echo "== checking the server"
IS=$(ssh "$HOST" hostname -s) || { echo "cannot reach $HOST: is the alias in ~/.ssh/config? (docs/OPERATIONS.md §2)" >&2; exit 1; }
[ "$IS" = "$NAME" ] || { echo "refusing: $HOST calls itself '$IS', and PhotonEntry ($ENV) runs on '$NAME'. Nothing was copied" >&2; exit 1; }
ssh "$HOST" "test -s $BASE/.env" || { echo "refusing: $HOST has no $BASE/.env (docs/OPERATIONS.md §2, first time on a host). Nothing was copied" >&2; exit 1; }
PREV=$(ssh "$HOST" "basename \"\$(readlink $BASE/current)\"" 2>/dev/null || true)

way_back() {
  [ $? -eq 0 ] && return
  echo "== FAILED: $SHA is not in service" >&2
  if [ -n "$PREV" ]; then
    was=$(git tag --points-at "$PREV" "deploy/$ENV/*" 2>/dev/null | tail -n 1)
    echo "   before it ran $PREV, and $BASE/current still points there. To go back:" >&2
    echo "     scripts/deploy.sh $ENV ${was:-$PREV}" >&2
    echo "   If this release dumped the database first (a DESTRUCTIVE migration), restore that dump before it: docs/OPERATIONS.md §4." >&2
  else
    echo "   nothing ran here before. To stop what was started:" >&2
    echo "     ssh $HOST 'cd $BASE/releases/$SHA && BUILD_SHA=$SHA docker compose --env-file $BASE/.env down'" >&2
  fi
}
trap way_back EXIT

echo "== shipping the commit"
git archive --format=tar.gz "$SHA" | ssh "$HOST" "set -e; d=$BASE/releases/$SHA; rm -rf \$d.tmp; mkdir -p \$d.tmp; tar -xzf - -C \$d.tmp; rm -rf \$d; mv \$d.tmp \$d; ln -sfn ../../.env \$d/.env"

echo "== building, migrating, starting (on $HOST)"
ssh "$HOST" "set -e; cd $BASE/releases/$SHA
  export BUILD_SHA=$SHA
  c() { docker compose --env-file $BASE/.env -f docker-compose.yml \"\$@\"; }
  c build --pull
  # A migration that drops or rewrites data says DESTRUCTIVE in its docstring (OPERATIONS.md): then the database is dumped first, into a
  # directory only the deploy user reads, keeping the newest three (audit ENT-B-11). No such migration, no dump.
  destructive=
  for m in api/alembic/versions/*.py; do
    [ -e $BASE/current/\$m ] || ! grep -q DESTRUCTIVE \$m || destructive=\"\$destructive \$m\"
  done
  if [ -n \"\$destructive\" ]; then
    docker inspect photonentry-db-1 >/dev/null 2>&1 || { echo 'a DESTRUCTIVE migration and no running database to dump first' >&2; exit 1; }
    install -d -m 700 $BASE/pre-migration
    f=$BASE/pre-migration/\$(date -u +%Y%m%dT%H%M%SZ)-$SHA.dump
    (umask 077; docker exec photonentry-db-1 sh -c 'pg_dump -U \"\$POSTGRES_USER\" -Fc \"\$POSTGRES_DB\"' > \$f)
    test -s \$f || { echo 'the pre-migration dump is empty: not migrating' >&2; exit 1; }
    echo \"   dumped the database to \$f before a DESTRUCTIVE migration\"
    ls -1t $BASE/pre-migration/*.dump | tail -n +4 | xargs -r rm -f
  fi
  c up -d --remove-orphans
  for s in api worker web; do
    for i in \$(seq 1 60); do
      st=\$(docker inspect -f '{{.State.Health.Status}}' photonentry-\$s-1 2>/dev/null || echo missing)
      [ \"\$st\" = healthy ] && break
      [ \$i = 60 ] && { echo \"photonentry-\$s-1 is \$st after 5 minutes\" >&2; c logs --tail 50 \$s >&2; exit 1; }
      sleep 5
    done
    echo \"   \$s healthy\"
  done"

echo "== smoke: $PUBLIC/readyz"
for i in $(seq 1 24); do
  body=$(curl -fsS --max-time 10 "$PUBLIC/readyz" 2>/dev/null || true)
  echo "$body" | grep -q "\"version\":\"$SHA\"" && echo "$body" | grep -q '"ok":true' && break
  [ "$i" = 24 ] && { echo "the public /readyz does not report $SHA as ready: $body" >&2; exit 1; }
  sleep 5
done
echo "   ready, version $SHA"

# In service: `current` moves now, not before. Keep the three newest releases, whatever current points at, and the one before it.
ssh "$HOST" "set -e; cd $BASE; ln -sfn releases/$SHA current.new && mv -Tf current.new current
  ls -1dt releases/*/ | tail -n +4 | while read -r old; do
    case \"\$(basename \$old)\" in $SHA|${PREV:-none}) ;; *) rm -rf \"\$old\" ;; esac
  done"
trap - EXIT

n=1; day=$(date -u +%Y%m%d)
while git rev-parse -q --verify "refs/tags/deploy/$ENV/$day-$n" >/dev/null; do n=$((n+1)); done
TAG="deploy/$ENV/$day-$n"
git tag "$TAG" "$SHA"
git push origin "$TAG"
echo "== deployed $SHA to $ENV as $TAG"
