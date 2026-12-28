#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
mkdir -p _build
log="$PWD/_build/release-sim.log"
/usr/bin/xcodebuild -project HerdrLink.xcodeproj -scheme HerdrLink -configuration Release \
    -destination "generic/platform=iOS Simulator" -derivedDataPath "$PWD/_build/Data" \
    -disableAutomaticPackageResolution CODE_SIGNING_ALLOWED=NO build >"$log" 2>&1 || { grep -n 'error:\|warning:' "$log" |head -20;exit 1; }
app="$PWD/_build/Data/Build/Products/Release-iphonesimulator/HerdrLink.app"
/usr/bin/codesign --force --sign - "$app"
/usr/bin/codesign --verify --deep --strict "$app"
/usr/bin/python3 -I QA/policy.py "$app"
if /usr/bin/strings "$app/HerdrLink" | /usr/bin/grep -E '(fixture-port|127.0.0.1:)' >/dev/null; then print 'Unexpected debug-only fixture in release';exit 1;fi
tail -3 "$log"
