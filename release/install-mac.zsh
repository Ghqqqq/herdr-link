#!/bin/zsh -f
set -euo pipefail
umask 077
exec /opt/homebrew/bin/python3 -I -B "${0:A:h}/install_mac.py" "$@"
