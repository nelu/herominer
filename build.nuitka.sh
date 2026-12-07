#!/usr/bin/env bash
set -e
#set -x  # Echo every command as it's executed

APP_VERSION="${APP_VERSION:-1.0.0}"
CERT_PASS="${CERT_PASS:-MyStrongPassword}"

RELEASE_DIR="./release"


# --mingw64 --show-progress \
#  --mingw64 --clang \
#  --static-libpython=yes \
#  --lto=yes \#
# --disable-console
# Windows specific controls:
#
#  --remove-output \

#  --include-data-dir=./data=data/ \
#  --include-module=hm.web \
#   --include-data-dir="${RELEASE_DIR}/cli/inputs.dist"=cli \
#  --onefile-tempdir-spec="z:\app" \

if [[ ! -f ./config/ca.crt || ! -f ./config/ca.key || ! -f ./config/myapp.pfx ]]; then
  ./scripts/generate-cert.sh
fi

echo "$(date '+%Y-%m-%d %H:%M:%S') - Building release: cli.exe"
python.exe -c 'import os, psutil; print(f"Build resources: CPUs={os.cpu_count()} | RAM={psutil.virtual_memory().total / 1024**3:.2f} GiB")'

python.exe -m nuitka --standalone \
  --msvc=latest \
  --onefile \
  --include-data-files=./config/app.env=.env \
  --include-data-dir=./src/hm/config=config \
  --include-data-dir=./src/hm/web/static=hm/web/static \
  --include-data-dir=./src/hm/web/templates=hm/web/templates \
  --noinclude-pytest-mode=nofollow \
  --company-name="AutoWeb LTD" \
  --file-version="${APP_VERSION}" \
  --product-version="${APP_VERSION}" \
  --file-description="HeroMiner bundle launcher" \
  --copyright="All rights reserved © TheNet" \
  --trademarks="AutoWeb TheNet" \
  --windows-console-mode=attach \
  --windows-icon-from-ico=./sources/herominer-icon.ico \
  --output-dir="$RELEASE_DIR" \
  --include-package=hm \
  --onefile-tempdir-spec="c:\hm\app" \
  ./src/cli.py

cp -rfp ./scripts/run*.cmd "${RELEASE_DIR}/"
./scripts/selfsign.ps1 -exeToSign "./release/cli.exe" \
  -certPfxPath ./config/myapp.pfx \
  -pfxPassword "$CERT_PASS"

echo "$(date '+%Y-%m-%d %H:%M:%S') - Done build ./release/cli.exe"
