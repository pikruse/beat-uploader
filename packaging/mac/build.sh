#!/bin/bash
# packaging/mac/build.sh
# dist/Runout.app (from runout.spec) → dist/Runout-<chip>.pkg. Not signed with an Apple ID.
set -euo pipefail
cd "$(dirname "$0")/../.."
VERSION=$(python -c "from src.app import VERSION; print(VERSION)")
ARCH=$(uname -m)
CHIP=$([ "$ARCH" = arm64 ] && echo apple-silicon || echo intel)
ID=io.github.pikruse.runout
MIN_MACOS=${MIN_MACOS:-13.5}
codesign --verify --strict dist/Runout.app                     # sealed by pyinstaller, without a certificate

STAGE=$(mktemp -d)
mkdir "$STAGE/root"
cp -R dist/Runout.app "$STAGE/root/"
pkgbuild --analyze --root "$STAGE/root" "$STAGE/parts.plist"
plutil -replace 0.BundleIsRelocatable -bool NO "$STAGE/parts.plist"        # always into Applications
plutil -replace 0.BundleIsVersionChecked -bool NO "$STAGE/parts.plist"     # going back a version is fine
pkgbuild --root "$STAGE/root" --component-plist "$STAGE/parts.plist" --identifier "$ID" --version "$VERSION" \
  --install-location /Applications "$STAGE/app.pkg"
cat > "$STAGE/dist.xml" <<XML
<?xml version="1.0" encoding="utf-8"?>
<installer-gui-script minSpecVersion="2">
  <title>Runout</title>
  <options customize="never" require-scripts="false" hostArchitectures="$ARCH"/>
  <volume-check><allowed-os-versions><os-version min="$MIN_MACOS"/></allowed-os-versions></volume-check>
  <choices-outline><line choice="app"/></choices-outline>
  <choice id="app" title="Runout"><pkg-ref id="$ID"/></choice>
  <pkg-ref id="$ID" version="$VERSION">app.pkg</pkg-ref>
</installer-gui-script>
XML
productbuild --distribution "$STAGE/dist.xml" --package-path "$STAGE" "dist/Runout-$CHIP.pkg"
rm -rf "$STAGE"
ls -lh "dist/Runout-$CHIP.pkg"
