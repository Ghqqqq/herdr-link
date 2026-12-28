#!/bin/zsh
set -eu
cd "${0:A:h}"
/usr/bin/swiftc -swift-version 6 -Osize -parse-as-library -I build -L build -lSwitcherCore -module-cache-path "$PWD/../../SwiftCache" src/Sources/CodexAccountSwitcher/DesktopController.swift Guard.swift LocalSwitch.swift -o build/AccountBridge
/usr/bin/codesign --force --sign - build/AccountBridge
/usr/bin/codesign --verify --strict build/AccountBridge
