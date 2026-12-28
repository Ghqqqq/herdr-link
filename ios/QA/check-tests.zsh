#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
sdk=$(xcrun --sdk iphonesimulator --show-sdk-path)
tools=$(xcrun --sdk iphonesimulator --show-sdk-platform-path)
opts=(-sdk "$sdk" -target arm64-apple-ios17.0-simulator -module-cache-path "$PWD/_build/SwiftCache" -swift-version 5 -warnings-as-errors -parse-as-library -D DEBUG)
xcrun swiftc "${opts[@]}" -enable-testing -emit-module -emit-module-path _build/HerdrLink.swiftmodule -module-name HerdrLink Source/**/*.swift
xcrun swiftc "${opts[@]}" -F "$tools/Developer/Library/Frameworks" -I "$tools/Developer/usr/lib" -I _build -typecheck Tests/*.swift
xcrun swiftc "${opts[@]}" -F "$tools/Developer/Library/Frameworks" -I "$tools/Developer/usr/lib" -I _build -typecheck UITests/*.swift
