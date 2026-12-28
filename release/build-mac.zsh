#!/bin/zsh -f
set -euo pipefail
umask 077
cd "${0:A:h}"
root=$PWD:h
export PATH="$root/.toolchain/go/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export GOWORK=off GOTOOLCHAIN=local GOFLAGS=-modcacherw
export GOPATH="$root/.toolchain/gopath" GOCACHE="$root/.toolchain/gocache"
[[ -x "$root/.toolchain/go/bin/go" ]] || { print -u2 '缺少项目的 Go 工具链。'; exit 1; }
exec /opt/homebrew/bin/python3 -I -B build_mac.py "$@"
