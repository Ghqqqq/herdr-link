#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
mkdir -p _build
for mode in iphonesimulator iphoneos;do
  if [[ "$mode" = iphonesimulator ]]; then target=arm64-apple-ios17.0-simulator;extra=(-D DEBUG); else target=arm64-apple-ios17.0;extra=(-O);fi
  sdk=$(xcrun --sdk "$mode" --show-sdk-path)
  output="$PWD/_build/link-$mode"
  SDKROOT="$sdk" xcrun --sdk "$mode" swiftc -sdk "$sdk" -target "$target" -module-cache-path "$PWD/_build/SwiftCache" -swift-version 5 -warnings-as-errors -parse-as-library -module-name HerdrLink "${extra[@]}" Source/**/*.swift -emit-executable -o "$output"
  /usr/bin/file "$output"
  xcrun vtool -show-build "$output" |grep -E 'platform|minos|sdk'
done
