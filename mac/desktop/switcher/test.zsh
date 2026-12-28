#!/bin/zsh
set -eu
cd "${0:A:h}"
test -f build/libSwitcherCore.a || /bin/zsh build-core.zsh
/usr/bin/swiftc -swift-version 6 -parse-as-library -I build -L build -lSwitcherCore -module-cache-path "$PWD/../../SwiftCache" Guard.swift Synthetic.swift -o build/MockSwitch
build/MockSwitch
