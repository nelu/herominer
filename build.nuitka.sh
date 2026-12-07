#!/usr/bin/env bash
set -euo pipefail

APP_VERSION="${APP_VERSION:-1.0.0}"
CERT_PASS="${CERT_PASS:-MyStrongPassword}"
PYTHON="${PYTHON:-python.exe}"

winpath() {
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -w -- "$1"
  else
    printf '%s' "$1"
  fi
}

APP_DIR="${APP_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)}"
RELEASE_DIR="${RELEASE_DIR:-$APP_DIR/release}"
CERT_DIR="${CERT_DIR:-$APP_DIR/config}"

APP_DIR_WIN=$(winpath "$APP_DIR")
RELEASE_DIR_WIN=$(winpath "$RELEASE_DIR")
NUITKA_BUILD_WIN=$(winpath "$APP_DIR/nuitka-build.py")

export APP_VERSION
if [[ -z "${NUITKA_CACHE_DIR:-}" ]]; then
  NUITKA_CACHE_DIR=$(winpath "$APP_DIR/.nuitka-cache")
  export NUITKA_CACHE_DIR
fi

mkdir -p -- "$RELEASE_DIR"

if [[ ! -f "$CERT_DIR/ca.crt" || ! -f "$CERT_DIR/ca.key" || ! -f "$CERT_DIR/myapp.pfx" ]]; then
  CERT_DIR="$CERT_DIR" CERT_PASS="$CERT_PASS" bash "$APP_DIR/scripts/generate-cert.sh"
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') - Building release: cli.exe"
"$PYTHON" -c 'import os, psutil; print(f"Build resources: CPUs={os.cpu_count()} | RAM={psutil.virtual_memory().total / 1024**3:.2f} GiB")'

"$PYTHON" "$NUITKA_BUILD_WIN" --build-app \
  --app-dir "$APP_DIR_WIN" \
  --output-dir "$RELEASE_DIR_WIN" \
  "$@"

cp -rfp "$APP_DIR"/scripts/run*.cmd "$RELEASE_DIR/"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(winpath "$APP_DIR/scripts/selfsign.ps1")" \
  -exeToSign "$(winpath "$RELEASE_DIR/cli.exe")" \
  -certPfxPath "$(winpath "$CERT_DIR/myapp.pfx")" \
  -pfxPassword "$CERT_PASS"

echo "$(date '+%Y-%m-%d %H:%M:%S') - Done build $RELEASE_DIR/cli.exe"
