#!/usr/bin/env bash
set -e

ARTIFACT_DIR="${1:-/c/artifacts}"

for artifact in cli.exe run.cmd; do
  if [[ ! -s "$ARTIFACT_DIR/$artifact" ]]; then
    echo "Missing or empty release artifact: $ARTIFACT_DIR/$artifact" >&2
    exit 1
  fi
done

echo "Testing cli.exe startup..."
"$ARTIFACT_DIR/cli.exe" --help >/dev/null

echo "Release executable smoke tests passed."
