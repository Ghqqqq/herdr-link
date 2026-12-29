#!/bin/bash
# No writes to the shared toolchain. The Swift target also builds without this step.
set -euo pipefail
cd "$(dirname "$0")"
tool=${HERDR_TOOLCHAIN:-}
if [[ -z "$tool" ]]; then
    root=$PWD
    while [[ "$root" != / && ! -x "$root/.toolchain/go/bin/go" ]]; do root=$(dirname "$root"); done
    tool=$root/.toolchain
fi
[[ -x "$tool/go/bin/go" ]] || { echo "Set HERDR_TOOLCHAIN to the project's .toolchain directory" >&2; exit 1; }
out=$(cd .. && pwd)/_build
export NODE_BUILD="$out/node-work"
export GOROOT="$tool/go" PATH="$tool/go/bin:$PATH" GOENV=off GOWORK=off GOTOOLCHAIN=local GOTELEMETRY=off
export GOPATH="$NODE_BUILD/gopath" GOPROXY="file://$tool/gopath/pkg/mod/cache/download" GOSUMDB=off
export GOMODCACHE="${NODE_MODCACHE:-$GOPATH/pkg/mod}" GOCACHE="${NODE_CACHE:-$NODE_BUILD/cache}" GOMAXPROCS=3
export TMPDIR="$NODE_BUILD/tmp" CLANG_MODULE_CACHE_PATH="$NODE_BUILD/clang"
mkdir -p "$TMPDIR" "$CLANG_MODULE_CACHE_PATH"
tags=ts_omit_peerapiserver,ts_omit_logtail,ts_omit_netlog,ts_omit_portmapper,ts_omit_captiveportal,ts_omit_webclient,ts_omit_acme,ts_omit_ssh,ts_omit_taildrop,ts_omit_drive
go mod download tailscale.com || {
    echo "Fill the local module cache with go mod download as shown in ios/README.md." >&2
    exit 1
}
python3 overlay.py
flags=(-mod=readonly -modfile="$NODE_BUILD/lab.mod" -trimpath -buildvcs=false -tags "$tags")
if [[ ${1:-} == fixture ]]; then
    if [[ -d "$tool/../.lab/embed/_build/gopath/pkg/mod/cache/download" ]]; then
        export GOPROXY="$GOPROXY,file://$tool/../.lab/embed/_build/gopath/pkg/mod/cache/download"
    fi
    # Keep the test-only DERP graph out of go mod verify on clean release builds.
    while IFS= read -r module; do
        go mod edit -modfile="$NODE_BUILD/lab.mod" -require="$module"
    done <fixture.modules
    go test "${flags[@]}" -tags "$tags,ts_omit_udptransport,nodefixture" -timeout=55s -count=1 -v .
    exit
fi
if [[ ${1:-} == test ]]; then
    go test "${flags[@]}" -count=1 .
    go vet "${flags[@]}" .
    exit
fi
build_slice() (
    sdk=$1
    target=$2
    export GOOS=$3 GOARCH=arm64 CGO_ENABLED=1
    export CC="$(xcrun --sdk "$sdk" --find clang)"
    export CGO_CFLAGS="-target $target -isysroot $(xcrun --sdk "$sdk" --show-sdk-path)"
    export CGO_LDFLAGS="$CGO_CFLAGS"
    dest="$NODE_BUILD/$sdk"
    mkdir -p "$dest/Headers"
    go build "${flags[@]}" -buildmode=c-archive -ldflags='-s -w' -o "$dest/libHerdrNode.a" .
    cp "$dest/libHerdrNode.h" "$dest/Headers/"
    cat > "$dest/Headers/module.modulemap" <<'MAP'
module HerdrNode [system] {
    header "libHerdrNode.h"
    link "HerdrNode"
    link "resolv"
    link framework "Security"
    link framework "SystemConfiguration"
    link framework "CoreFoundation"
    export *
}
MAP
)
if [[ ${1:-} == mac ]]; then
    build_slice macosx arm64-apple-macos14.0 darwin
    exit
fi
build_slice iphoneos arm64-apple-ios17.0 ios
build_slice iphonesimulator arm64-apple-ios17.0-simulator ios
stage=$(mktemp -d "$NODE_BUILD/artifact.XXXXXXXX")
xc="$stage/HerdrNode.xcframework"
if ! xcodebuild -create-xcframework \
    -library "$NODE_BUILD/iphoneos/libHerdrNode.a" -headers "$NODE_BUILD/iphoneos/Headers" \
    -library "$NODE_BUILD/iphonesimulator/libHerdrNode.a" -headers "$NODE_BUILD/iphonesimulator/Headers" \
    -output "$xc" >"$stage/build.log" 2>&1; then tail -30 "$stage/build.log"; exit 1; fi
GOOS=ios GOARCH=arm64 CGO_ENABLED=1 go list "${flags[@]}" -deps \
    -f '{{if .Module}}{{.Module.Path}} {{.Module.Version}}|{{.Module.Dir}}|{{.Dir}}{{else}}Go|{{.Root}}|{{.Dir}}{{end}}' . | sort -u | python3 notices.py >"$stage/notices.txt"
if [[ ${1:-} == notices ]]; then cp "$stage/notices.txt" ../Resources/Node-LICENSE.txt; fi
cmp "$stage/notices.txt" ../Resources/Node-LICENSE.txt || { echo "Review dependency notices and regenerate with build.sh notices"; exit 1; }
go mod verify
mkdir -p "$out/Node"
if [[ -d "$out/Node/HerdrNode.xcframework" ]]; then mv "$out/Node/HerdrNode.xcframework" "$stage/previous.xcframework"; fi
mv "$xc" "$out/Node/"
cp Node.xcconfig "$out/Node/"
echo "Embedded transport ready under ios/_build/Node"
