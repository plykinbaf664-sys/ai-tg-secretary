#!/usr/bin/env bash
set -euo pipefail
if [[ $# != 1 ]]; then
  printf '%s\n' 'Usage: check-encrypted-storage.sh <existing-data-directory>' >&2
  exit 2
fi
directory=$(realpath -e -- "$1")
source=$(findmnt --target "$directory" --noheadings --output SOURCE)
device="${source%%\[*}"
kind=$(lsblk -nd -o TYPE -- "$device")
if [[ "$kind" != crypt ]]; then
  printf '%s\n' 'PostgreSQL directory is not on a mapped encrypted device.' >&2
  exit 1
fi
printf '%s\n' 'PostgreSQL directory is on a mapped encrypted device.'
