#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
MACOS_DIR="$ROOT/macos"
EMBLEM="$ROOT/web/tv/brand-emblem.webp"
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

APP_DIR="$TMP/Spectre TV.app"
mkdir -p "$APP_DIR/Contents/MacOS" "$APP_DIR/Contents/Resources"

# 1. Render master icons and generate macOS .icns
ICON_1024="$TMP/icon-1024.png"
PWA_512="$TMP/tv-icon-512.png"
PWA_MASKABLE="$TMP/tv-icon-maskable-512.png"
swift "$MACOS_DIR/render_icon.swift" "$EMBLEM" "$ICON_1024" "$PWA_512" "$PWA_MASKABLE"

ICONSET="$TMP/AppIcon.iconset"
mkdir -p "$ICONSET"
for sz in 16 32 128 256 512; do
  sips -z "$sz" "$sz" "$ICON_1024" --out "$ICONSET/icon_${sz}x${sz}.png" >/dev/null
  sz2=$((sz * 2))
  sips -z "$sz2" "$sz2" "$ICON_1024" --out "$ICONSET/icon_${sz}x${sz}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP_DIR/Contents/Resources/AppIcon.icns"

# 2. Compile native macOS Swift binary
cp "$MACOS_DIR/Info.plist" "$APP_DIR/Contents/Info.plist"
swiftc -O -warnings-as-errors -target "$(uname -m)"-apple-macos13.3 \
  -framework AppKit -framework WebKit -framework IOKit \
  "$MACOS_DIR/Sources/"*.swift \
  -o "$APP_DIR/Contents/MacOS/SpectreTV"

# Ad-hoc signing works without a developer account.
codesign --force --sign "${CODESIGN_ID:--}" "$APP_DIR"
codesign --verify --strict "$APP_DIR"

OUT_DIR="${OUT_DIR:-$MACOS_DIR/build}"
mkdir -p "$OUT_DIR"
rm -rf "$OUT_DIR/Spectre TV.app"
ditto "$APP_DIR" "$OUT_DIR/Spectre TV.app"
echo "Built $OUT_DIR/Spectre TV.app"
