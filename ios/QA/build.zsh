#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
mkdir -p _build
kind="${1:-sim}"
if [[ "$kind" = device ]]; then
  target="generic/platform=iOS"
  config=Release
else
  target="generic/platform=iOS Simulator"
  config=Debug
fi
log="$PWD/_build/build-$kind.log"
if ! /usr/bin/xcodebuild -project HerdrLink.xcodeproj -scheme HerdrLink -configuration "$config" -destination "$target" -derivedDataPath "$PWD/_build/Data" CODE_SIGNING_ALLOWED=NO -disableAutomaticPackageResolution build >"$log" 2>&1; then
    /usr/bin/grep -n 'error:\|warning:' "$log" |head -30; exit 1
fi
tail -3 "$log"
