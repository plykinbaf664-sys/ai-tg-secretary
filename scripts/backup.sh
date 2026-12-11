#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ $# != 2 ]]; then
  printf '%s\n' 'Usage: backup.sh <age-public-recipient> <new-output.age>' >&2
  exit 2
fi
: "${PGSERVICE:?Select the backup PostgreSQL service via PGSERVICE}"
[[ ! -e "$2" ]]
temporary=$(mktemp -- "${2}.partial.XXXXXX")
trap 'rm -f -- "$temporary"' EXIT
pg_dump --format=custom --no-owner --no-privileges --exclude-schema=secretary_evidence | age -r "$1" > "$temporary"
ln -- "$temporary" "$2"
