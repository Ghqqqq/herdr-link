#!/bin/zsh
set -euo pipefail
cd "${0:A:h}/.."
for platform in Release-iphoneos Release-iphonesimulator; do
    app="$PWD/_build/Data/Build/Products/$platform/HerdrLink.app"
    if [[ "$platform" = Release-iphonesimulator ]]; then /usr/bin/codesign --remove-signature "$app" || true;fi
    xcrun strip -S "$app/HerdrLink"
    if [[ "$platform" = Release-iphonesimulator ]]; then
        /usr/bin/codesign --force --sign - "$app"
        /usr/bin/codesign --verify --deep --strict "$app"
    fi
    /usr/bin/python3 -I QA/policy.py "$app"
    /usr/bin/python3 -I - "$app" <<'PY'
from pathlib import Path
import sys
p=Path(sys.argv[1])
for file in p.rglob("*"):
    if file.is_file():
        data=file.read_bytes()
        assert str(Path.home()).encode()+b'/' not in data, file.name
        assert b'--fixture-port' not in data, file.name
PY
done
