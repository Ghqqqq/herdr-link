#!/bin/zsh
set -eu
cd "${0:A:h}/.."
base="$PWD"
mkdir -p "$PWD/work" "$PWD/preview"
export XDG_CONFIG_HOME="$(mktemp -d "$PWD/work/lab.XXXX")" TERM="xterm-256color"
# Darwin sockaddr_un has a short name limit. Keep every test file under
# work/ and use a private, short-lived alias for long checkout paths.
real_lab="$XDG_CONFIG_HOME"
alias_dir=""
if (( ${#XDG_CONFIG_HOME} > 63 )); then
  alias_dir=$(/usr/bin/mktemp -d /tmp/herdr-qa.XXXXXXXX)
  /bin/ln -s "$PWD/work" "$alias_dir/work"
  export XDG_CONFIG_HOME="$alias_dir/work/${real_lab:t}"
fi
export HERDR_CONFIG_PATH="$XDG_CONFIG_HOME/test.toml" HD_TOUCH_LAB="$XDG_CONFIG_HOME"
unset HERDR_SOCKET_PATH HERDR_ENV HERDR_PANE_ID HERDR_TAB_ID CODEX_THREAD_ID HERDR_WORKSPACE_ID
sock="$XDG_CONFIG_HOME/herdr/herdr.sock"
cp "$base/qa/echo-only" "$XDG_CONFIG_HOME/echo-only"
chmod 700 "$XDG_CONFIG_HOME/echo-only"
export SHELL="$XDG_CONFIG_HOME/echo-only"
/opt/homebrew/bin/python3 -I "$base/qa/fixtures.py"
cat > "$HERDR_CONFIG_PATH" <<TOML
[terminal]
default_shell = "$XDG_CONFIG_HOME/echo-only"
shell_mode = "login"
[update]
version_check = false
manifest_check = false
TOML
function stop_web_lab {
  if [[ -S "$sock" && "$real_lab" == "$PWD"/work/lab.* && "${XDG_CONFIG_HOME:A}" == "${real_lab:A}" ]]; then
    HERDR_SOCKET_PATH="$sock" /opt/homebrew/bin/herdr server stop >/dev/null 2>&1 || :
  fi
  if [[ -n "$alias_dir" && "$alias_dir" == /tmp/herdr-qa.* && -L "$alias_dir/work" ]]; then
    /bin/rm "$alias_dir/work"
    /bin/rmdir "$alias_dir"
  fi
}
trap 'stop_web_lab' EXIT
export HOME="$XDG_CONFIG_HOME"
mkdir -p "$XDG_CONFIG_HOME/.config/herdr/desk" "$XDG_CONFIG_HOME/Projects/Orbit"
export HERDR_SOCKET_PATH="$sock"
echo "$real_lab" >"$base/preview/web-test-lab"
/opt/homebrew/bin/herdr server > "$XDG_CONFIG_HOME/lab.log" 2>&1 &
for i in {1..90}; do test -S "$sock" && break; sleep .1; done
test -S "$sock"
/opt/homebrew/bin/python3 -I "$base/qa/web-seed.py"
(cd "$base/phone/source"; ../bin/bridge.test -test.run '^TestInteractiveFixture$' -test.v -test.timeout 65m)
