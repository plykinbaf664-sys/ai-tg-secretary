#!/usr/bin/env bash
set -euo pipefail
umask 077
if [[ $# != 3 ]]; then
  printf '%s\n' 'Usage: restore.sh <age-key-file> <archive.age> <encrypted-staging-directory>' >&2
  exit 2
fi
: "${DATABASE_URL:?Select the empty isolated restore database via DATABASE_URL}"
: "${MIGRATION_DATABASE_URL:?Set the migration role DSN for the same database}"
if [[ "${ENABLE_NETWORK:-false}" != false ]]; then
  printf '%s\n' 'Disable network before restoring.' >&2
  exit 1
fi
bash "$(dirname -- "$0")/check-encrypted-storage.sh" "$3"
temporary=$(mktemp -- "$3/secretary-restore.XXXXXX")
trap 'rm -f -- "$temporary"' EXIT
age -d -i "$1" "$2" > "$temporary"
python -m tg_secretary.app restore-archive "$temporary" --isolated
