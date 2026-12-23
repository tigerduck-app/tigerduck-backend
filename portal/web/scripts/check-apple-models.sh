#!/usr/bin/env bash
# Fails when Apple's public device lists name a model src/lib/apple-models.json lacks.
set -euo pipefail
cd "$(dirname "$0")/.."
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
get() { curl -fsS --retry 3 --max-time 60 "$@"; }

# gdmf.apple.com's certificate is signed by Apple's own root, which Linux does not trust.
get -o "$tmp/root.cer" https://www.apple.com/appleca/AppleIncRootCertificate.cer
openssl x509 -inform der -in "$tmp/root.cer" -out "$tmp/root.pem"

# The devices each current iOS, iPadOS and watchOS runs on, then the Macs macOS has a restore image for.
get --cacert "$tmp/root.pem" https://gdmf.apple.com/v2/pmv | jq -r '.. | .SupportedDevices? | arrays | .[]' > "$tmp/devices"
get https://mesu.apple.com/assets/macos/com_apple_macOSIPSW/com_apple_macOSIPSW.xml \
  | grep -oE '<key>[A-Za-z]+[0-9]+,[0-9]+</key>' | sed -E 's/<[^>]+>//g' >> "$tmp/devices"
grep -E '^(iPhone|iPad|Watch|Mac|iMac)[A-Za-z]*[0-9]+,[0-9]+$' "$tmp/devices" | sort -u > "$tmp/models"

for family in iPhone iPad Watch Mac; do
  grep -q "^$family" "$tmp/models" || { echo "::error::Apple's lists name no $family: their format has changed"; exit 1; }
done
missing=$(jq -r 'keys[]' src/lib/apple-models.json | sort | comm -13 - "$tmp/models")
if [ -n "$missing" ]; then
  echo "::error::apple-models.json lacks $(echo $missing). On a Mac with the newest Xcode, run in portal/web: swift scripts/apple-models.swift"
  exit 1
fi
echo "All $(wc -l < "$tmp/models" | tr -d ' ') models Apple lists have a name."
