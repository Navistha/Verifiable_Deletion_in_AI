#!/usr/bin/env bash
# Ground-truth scanner for the reference app (stand-in until ml1's scanners cover it).
#
#   ./refapp-scan.sh before <run folder>          writes ground-truth.csv (+ fingerprints)
#   ./refapp-scan.sh after  <run folder> <tool>   writes after-<tool>.csv
#
# Needs the infra/base.yml containers running (project name in $COMPOSE_PROJECT, default "java1")
# (the pgsty/silo MinIO image ships the "mc" client; checked). Reads only; never changes data.
# Tested: the SQL parts against pgvector/pgvector:pg16. Not yet run end to end on a live stack.
set -euo pipefail

mode=${1:?before or after}
run=${2:?run folder}
tool=${3:-}
project=${COMPOSE_PROJECT:-java1}
bucket=${REFAPP_BUCKET:-ref-uploads}
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$run"

dc() { docker compose -p "$project" -f "$here/../../../infra/base.yml" exec -T "$@"; }
psql_() { dc postgres psql -U postgres -v ON_ERROR_STOP=1 -q "$@"; }

if [[ $mode == before ]]; then
  [[ ! -e "$run/ground-truth.csv" && ! -e "$run/fingerprints.csv" ]] || { echo "Use a fresh run folder" >&2; exit 1; }
  psql_ -v bucket="$bucket" -f - < "$here/refapp-before.sql" > "$run/fingerprints.csv"
  # ground-truth.csv = the same rows without the fingerprint column
  awk -F, 'NF != 5 || /"/ { exit 1 }' "$run/fingerprints.csv" || { echo "Use simple synthetic IDs without quotes or commas" >&2; exit 1; }
  cut -d, -f1-4 "$run/fingerprints.csv" > "$run/ground-truth.csv"
  psql_ -f - < "$here/refapp-orphans.sql" > "$run/orphans.csv"
  echo "ground truth: $(($(wc -l < "$run/ground-truth.csv") - 1)) pieces; orphans: $(($(wc -l < "$run/orphans.csv") - 1))"
  exit 0
fi

[[ $mode == after && -n $tool ]] || { echo "usage: $0 after <run folder> <tool>"; exit 2; }
[[ $tool =~ ^[a-zA-Z0-9_-]+$ ]] || { echo "invalid tool name" >&2; exit 2; }
out="$run/after-$tool.csv"
[[ ! -e $out ]] || { echo "Use a new run folder or archive the old scan first" >&2; exit 1; }
tmp=$(mktemp "$run/.scan.XXXXXX")
trap 'rm -f -- "$tmp"' EXIT
{
  # PostgreSQL pieces: present and unchanged
  { echo "create temp table gt (subject text, store text, kind text, locator text, fingerprint text);"
    echo "\\copy gt from stdin with (format csv, header true)"
    cat "$run/fingerprints.csv"
    echo "\\."
    cat "$here/refapp-after.sql"
  } | psql_ -f -
  # MinIO and Redis pieces: present at all. (</dev/null: "exec" would otherwise eat the loop's input.)
  dc minio mc alias set local http://localhost:9000 "${MINIO_ROOT_USER:-minioadmin}" "${MINIO_ROOT_PASSWORD:-minioadmin}" \
    </dev/null >/dev/null
  tail -n +2 "$run/ground-truth.csv" | while IFS=, read -r subject store kind locator; do
    case $store in
      minio)
        # Only an explicit missing key counts as absent. Any other failure invalidates the scan.
        if report=$(dc minio mc stat --json "local/$locator" </dev/null 2>&1); then
          echo "minio,$locator"
        elif ! grep -Eq '"Code"[[:space:]]*:[[:space:]]*"NoSuchKey"' <<<"$report"; then
          echo "MinIO scan inconclusive for $locator" >&2
          exit 1
        fi ;;
      redis)
        present=$(dc redis redis-cli --raw EXISTS "$locator" </dev/null | tr -d '\r')
        case "$present" in
          1) echo "redis,$locator" ;;
          0) : ;;
          *) echo "Redis scan inconclusive for $locator" >&2; exit 1 ;;
        esac ;;
      postgres|pgvector) : ;;
      *) echo "Unexpected store in ground truth" >&2; exit 1 ;;
    esac
  done | sort -u
} > "$tmp"
mv -- "$tmp" "$out"
echo "$out: $(($(grep -c . "$out") - 1)) pieces still present"
