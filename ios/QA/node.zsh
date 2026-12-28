#!/bin/zsh
# From the repository root use nice -n 10 /bin/zsh ios/QA/node.zsh build (or unit).
set -euo pipefail
cd "$0:A:h/.."
kind="${1:-build}"
case "$kind" in
    build|unit|device) ;;
    *) print -u2 'Expected build, device or unit'; exit 2 ;;
esac
/bin/bash NodeBridge/build.sh
xcodegen generate
case "$kind" in
    build) exec /bin/zsh QA/build.zsh sim ;;
    device) exec /bin/zsh QA/build.zsh device ;;
    unit)
        devices=$(xcrun simctl list devices available --json)
        udid=$(python3 -c '
import json,sys
hits=[d["udid"] for runtime,group in json.load(sys.stdin)["devices"].items()
      if ".iOS-" in runtime for d in group
      if d["name"]=="HL-Core2-exyDCL" and d.get("isAvailable")]
if len(hits)!=1: sys.exit("Need exactly one available HL-Core2-exyDCL")
print(hits[0])' <<<"$devices")
        xcrun simctl bootstatus "$udid" -b
        exec /bin/zsh QA/test.zsh "$udid" unit ;;
esac
