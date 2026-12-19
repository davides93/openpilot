#!/usr/bin/env bash
set -eo pipefail

SUBMODULES="$(git submodule status --recursive)"
while read -r hash submodule ref; do
  if [ -z "$hash" ]; then
    continue
  fi
  if [ "$submodule" = "tinygrad_repo" ]; then
    echo "Skipping $submodule"
    continue
  fi

  git -C "$submodule" fetch --depth 100 origin master
  BRANCHES="$(git -C "$submodule" branch -r --contains "$hash")"
  if grep -q "origin/master" <<< "$BRANCHES"; then
    echo "$submodule ok"
  else
    echo "$submodule: $hash is not on master"
    exit 1
  fi
done <<< "$SUBMODULES"
