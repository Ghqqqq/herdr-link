#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
for mode in iphonesimulator iphoneos; do
  if [[ "$mode" = iphonesimulator ]]; then host=arm64-apple-ios17.0-simulator; extra=(-D DEBUG); else host=arm64-apple-ios17.0; extra=(); fi
  SDK=$(xcrun --sdk "$mode" --show-sdk-path)
  log="_build/typecheck-$mode.log"
  xcrun swiftc -sdk "$SDK" -target "$host" -module-cache-path "$PWD/_build/SwiftCache" -swift-version 5 -warnings-as-errors -parse-as-library "${extra[@]}" -typecheck Source/**/*.swift > "$log" 2>&1 || { head -n 45 "$log"; exit 1; }
  echo "$mode Swift type check clean"
done
