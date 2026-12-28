#!/bin/zsh
set -eu
cd "${0:A:h}"
mkdir -p bin
export GOWORK=off
cd source
go mod verify
go test -tags ts_omit_peerapiserver -mod=readonly -trimpath .
go build -tags ts_omit_peerapiserver -mod=readonly -trimpath -ldflags="-s -w" -o ../bin/HerdrPeer .
if [[ "${1:-}" == "--with-qa" ]]; then
  go test -tags ts_omit_peerapiserver -mod=readonly -trimpath -c -o ../bin/bridge.test .
fi
cd ..
/bin/zsh build-app.zsh
