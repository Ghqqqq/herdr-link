#!/bin/zsh
set -eu
cd "${0:A:h}"
app="bin/Herdr Link.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp icon/HerdrLink.icns "$app/Contents/Resources/HerdrLink.icns"
mkdir -p "$app/Contents/Resources/Phone"
cp ../desk/*.py "$app/Contents/Resources/Phone/"
mkdir -p "$app/Contents/Resources/Bridge"
/usr/bin/rsync -a --delete --delete-excluded --exclude='tests/' --exclude='test_*.py' --exclude='*_test.py' \
  --exclude='__pycache__/' --exclude='*.pyc' ../bridge/ "$app/Contents/Resources/Bridge/"
cp swift/Info.plist "$app/Contents/Info.plist"
cp bin/HerdrPeer "$app/Contents/MacOS/HerdrPeer"
swiftc -module-cache-path "$PWD/../SwiftCache" -O swift/main.swift -o "$app/Contents/MacOS/HerdrLink"
codesign -s - --force "$app/Contents/MacOS/HerdrPeer"
codesign -s - --force "$app"
codesign --verify --strict --deep --verbose=1 "$app"
