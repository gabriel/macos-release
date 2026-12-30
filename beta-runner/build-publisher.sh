#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
app="$HOME/Applications/Tart CI Beta Publisher.app"
mkdir -p "$app/Contents/MacOS"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>local.tart-ci.beta-publisher</string>
<key>CFBundleName</key><string>Tart CI Beta Publisher</string>
<key>CFBundleExecutable</key><string>Tart CI Beta Publisher</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleVersion</key><string>1</string>
<key>LSUIElement</key><true/>
<key>NSRemovableVolumesUsageDescription</key>
<string>Use the build caches on External for approved main beta releases.</string>
</dict></plist>
PLIST
/usr/bin/swiftc Publisher.swift -o "$app/Contents/MacOS/Tart CI Beta Publisher"
/usr/bin/codesign --force --sign - "$app"
/usr/bin/codesign --verify --strict "$app"
