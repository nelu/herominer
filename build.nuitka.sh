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

mixpath() {
  if command -v cygpath >/dev/null 2>&1; then
    cygpath -m -- "$1"
  else
    printf '%s' "$1"
  fi
}

APP_DIR="${APP_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)}"
RELEASE_DIR="${RELEASE_DIR:-$APP_DIR/release}"
CERT_DIR="${CERT_DIR:-$APP_DIR/data/certs}"

RELEASE_DIR_MIX=$(mixpath "$RELEASE_DIR")
SOURCE_MIX=$(mixpath "$APP_DIR/src/cli.py")

export APP_VERSION
if [[ -z "${NUITKA_CACHE_DIR:-}" ]]; then
  NUITKA_CACHE_DIR=$(winpath "$APP_DIR/.nuitka-cache")
  export NUITKA_CACHE_DIR
fi

RUN_TESTS=0
EXTRA=()
for arg in "$@"; do
  case "$arg" in
    --tests) RUN_TESTS=1 ;;
    *) EXTRA+=("$arg") ;;
  esac
done

mkdir -p -- "$RELEASE_DIR"

if [[ ! -f "$CERT_DIR/myapp.pfx" ]]; then
  CERT_DIR="$CERT_DIR" CERT_PASS="$CERT_PASS" bash "$APP_DIR/scripts/generate-cert.sh"
fi

if [[ "$RUN_TESTS" -eq 1 ]]; then
  echo "$(date '+%Y-%m-%d %H:%M:%S') - Running unit tests"
  (cd -- "$APP_DIR" && "$PYTHON" -m unittest discover -s tests -v)
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') - Building release: cli.exe"
"$PYTHON" -c 'import os, psutil; print(f"Build resources: CPUs={os.cpu_count()} | RAM={psutil.virtual_memory().total / 1024**3:.2f} GiB")'

NUITKA_ARGS=(
  --onefile
  --msvc=latest
  --assume-yes-for-downloads
  "--include-data-dir=config/default=hm/_defaults"
  "--include-data-dir=src/hm/web/static=hm/web/static"
  "--include-data-dir=src/hm/web/templates=hm/web/templates"
  --noinclude-pytest-mode=nofollow
  --nofollow-import-to=setuptools
  "--company-name=AutoWeb LTD"
  "--file-version=$APP_VERSION"
  "--product-version=$APP_VERSION"
  "--file-description=HeroMiner bundle launcher"
  "--copyright=All rights reserved © TheNet"
  "--trademarks=AutoWeb TheNet"
  --windows-console-mode=attach
  --windows-icon-from-ico=sources/herominer-icon.ico
  "--output-dir=$RELEASE_DIR_MIX"
  --include-package=hm
  --include-package=oslo_service
  --include-package=oslo_config
  --include-package=oslo_log
  --include-package=apscheduler
  --include-package=tzlocal
  --include-package=tzdata
  --include-distribution-metadata=oslo.service
  --include-distribution-metadata=oslo.config
  --include-distribution-metadata=oslo.log
  --include-distribution-metadata=APScheduler
  --include-distribution-metadata=tzlocal
  --onefile-tempdir-spec='c:\hm\app'
)

(
  cd -- "$APP_DIR"
  "$PYTHON" -m nuitka "${NUITKA_ARGS[@]}" ${EXTRA[@]+"${EXTRA[@]}"} "$SOURCE_MIX"
)

cp -rfp "$APP_DIR"/scripts/run*.cmd "$RELEASE_DIR/"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "$(winpath "$APP_DIR/scripts/selfsign.ps1")" \
  -exeToSign "$(winpath "$RELEASE_DIR/cli.exe")" \
  -certPfxPath "$(winpath "$CERT_DIR/myapp.pfx")" \
  -pfxPassword "$CERT_PASS"

echo "$(date '+%Y-%m-%d %H:%M:%S') - Done build $RELEASE_DIR/cli.exe"
