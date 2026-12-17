#!/usr/bin/env bash
set -euo pipefail

TMP_FILE="$(mktemp)"
trap 'rm -f "$TMP_FILE"' EXIT

LC_ALL=C find . -path './.git' -prune -o -path './SHA256SUMS' -prune -o -type f -print0 \
  | LC_ALL=C sed -z 's|^\./||' \
  | LC_ALL=C sort -z \
  | xargs -0 -r sha256sum -- > "$TMP_FILE"

chmod 0644 "$TMP_FILE"
mv -f "$TMP_FILE" SHA256SUMS
