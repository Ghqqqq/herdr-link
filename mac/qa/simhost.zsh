#!/bin/zsh
set -eu
here=${0:A:h}
root=${here:h:h}
lab=$root/.lab
run=$(mktemp -d "$root/.lab/tmp/XXXXXX")
export TMPDIR="$run" GOWORK=off GOTOOLCHAIN=local GOFLAGS=-modcacherw
export PATH="$root/.toolchain/go/bin:$PATH" GOPATH="$root/.toolchain/gopath" GOCACHE="$root/.toolchain/gocache"
sourceDir=$root/mac/phone/source
if [[ ${1:-} == --check-build ]]; then
  # Match phone/build.zsh without packaging, signing or starting an app.
  ( cd "$sourceDir" && go build -tags ts_omit_peerapiserver -mod=readonly -trimpath -ldflags="-s -w" -o "$run/HerdrPeer" . )
  exec /opt/homebrew/bin/python3 -I -B - "$run/HerdrPeer" <<'PY'
from pathlib import Path
import sys

binary = Path(sys.argv[1]).read_bytes()
for marker in (b"HERDR_QA_SIMHOST_LOOPBACK_V2", b"main.simListen", b"main.(*simLink)",
               b"HERDR_QA_LATE_INBOX", b"second device ledger in the same isolated home",
               b"main.TestSimHost", b"loopback TCP port (0 chooses a free port)",
               b"--simhost", b"Herdr preview fixture", b"private worker home and ledger"):
    if marker in binary:
        sys.exit(f"unexpected simulator code in HerdrPeer: {marker!r}")
print("HerdrPeer passed simulator flag and listener checks")
PY
fi
( cd "$sourceDir" && go test -c -tags ts_omit_peerapiserver -mod=readonly -trimpath -o "$run/simhost.test" . )
args=(--bridge "$root/mac/bridge" --herdr "$lab/x/herdr/herdr.sock" --state "$run/state")
export HERDR_QA_SIMHOST_LOOPBACK_V2=1
if [[ ${1:-} == --exercise ]]; then
  shift
  ( cd "$sourceDir" && go build -tags ts_omit_peerapiserver -mod=readonly -trimpath -o "$run/client" "$here/simhost/client.go" "$here/simhost/proxy.go" )
  exec "$run/client" --binary "$run/simhost.test" "${args[@]}" "$@"
fi
exec "$run/simhost.test" -test.run='^TestSimHost$' -- "${args[@]}" "$@"
