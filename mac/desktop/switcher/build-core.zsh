#!/bin/zsh
set -eu
cd "${0:A:h}"
mkdir -p build
/usr/bin/swiftc -swift-version 6 -module-name SwitcherCore -parse-as-library -whole-module-optimization -Osize -module-cache-path "$PWD/../../SwiftCache" -emit-library -static -emit-module -emit-module-path build/SwitcherCore.swiftmodule src/Sources/SwitcherCore/*.swift -o build/libSwitcherCore.a
