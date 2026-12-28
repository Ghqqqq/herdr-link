#!/bin/zsh
set -eu
cd "${0:A:h}"
app=build/HerdrPanel.app
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp Info.plist "$app/Contents/Info.plist"
cache="$PWD/../../SwiftCache"
/usr/bin/swiftc -module-cache-path "$cache" API.swift Panel.swift main.swift -D QA -o build/panel-check
/usr/bin/swiftc -module-cache-path "$cache" API.swift Panel.swift main.swift -O -o "$app/Contents/MacOS/HerdrPanel"
/usr/bin/codesign --force -s - "$app"
/usr/bin/codesign --verify --strict --verbose=1 "$app"
