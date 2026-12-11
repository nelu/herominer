#!/usr/bin/env bash
set -euo pipefail

# Set defaults
CERT_NAME="${CERT_NAME:-HeroMiner Signing Cert}"
CERT_DIR="${CERT_DIR:-$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd -P)/data/certs}"
export CERT_PASS="${CERT_PASS:-MyStrongPassword}"

pfx_name="${1:-myapp.pfx}"
case "$pfx_name" in
  */*|*\\*|.|..) echo "Expected a PFX filename, not a path: $pfx_name" >&2; exit 1 ;;
esac
PFX_PATH="$CERT_DIR/$pfx_name"

if [[ -f "$PFX_PATH" ]]; then
  echo "[+] Reusing signing certificate: $PFX_PATH"
  exit 0
fi

# Stage the bundle under a lock so concurrent generators cannot replace it.
umask 077
mkdir -p -- "$CERT_DIR"
staging_dir="$CERT_DIR/.generate-cert.lock"
if ! mkdir -- "$staging_dir"; then
  echo "Cannot lock $CERT_DIR for certificate generation. Check for another generator or a stale $staging_dir directory." >&2
  exit 1
fi
trap 'rm -rf -- "$staging_dir"' EXIT

if [[ -f "$PFX_PATH" ]]; then
  echo "[+] Reusing signing certificate: $PFX_PATH"
  exit 0
fi
for file in "$pfx_name" myapp.pfx ca.key ca.crt cert.pem; do
  if [[ -e "$CERT_DIR/$file" || -L "$CERT_DIR/$file" ]]; then
    echo "Incomplete signing bundle in $CERT_DIR: found $file but no usable $pfx_name. Restore the PFX or use an empty CERT_DIR." >&2
    exit 1
  fi
done

KEY_PATH="$staging_dir/ca.key"
CRT_PATH="$staging_dir/ca.crt"
PEM_PATH="$staging_dir/cert.pem"

echo "[+] Generating private key..."
openssl genrsa -out "$KEY_PATH" 2048

echo "[+] Creating self-signed certificate..."
MSYS2_ARG_CONV_EXCL='/CN=' openssl req -new -x509 \
  -key "$KEY_PATH" \
  -out "$PEM_PATH" \
  -days 730 \
  -subj "/CN=${CERT_NAME}" \
  -addext "basicConstraints=CA:FALSE" \
  -addext "keyUsage=digitalSignature" \
  -addext "extendedKeyUsage=codeSigning"

echo "[+] Exporting certificate to PFX..."
openssl pkcs12 -export \
  -out "$staging_dir/$pfx_name" \
  -inkey "$KEY_PATH" \
  -in "$PEM_PATH" \
  -passout env:CERT_PASS

echo "[+] Extracting certificate (.crt) from PFX..."
openssl pkcs12 -in "$staging_dir/$pfx_name" \
  -clcerts -nokeys \
  -passin env:CERT_PASS \
  -out "$CRT_PATH"

# Publish the PFX last; its presence tells callers the signing bundle is ready.
mv -- "$KEY_PATH" "$PEM_PATH" "$CRT_PATH" "$CERT_DIR/"
mv -- "$staging_dir/$pfx_name" "$PFX_PATH"

echo "[*] Certificate generation complete."
echo "    - PFX: $PFX_PATH"
echo "    - CRT: $CERT_DIR/ca.crt"
echo "    - KEY: $CERT_DIR/ca.key"
