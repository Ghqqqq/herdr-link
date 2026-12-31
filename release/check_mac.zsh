#!/bin/zsh -f
# Inventory only. Never run Herdr, an assistant, Homebrew or an installer here.
set -u
root=${0:A:h:h}
tools=/opt/homebrew
if [[ -n ${HERDR_TEST_ROOT:-} && -f $HERDR_TEST_ROOT/.herdr-release-test ]]; then
  tools=$HERDR_TEST_ROOT/tools
  developer=$tools/Xcode
else
  developer=${DEVELOPER_DIR:-$(/usr/bin/xcode-select -p 2>/dev/null)}
fi
missing=0
need() {
  print -r -- "· $1"
  missing=1
}

print 'Herdr Link · 只读检查'
[[ $(/usr/bin/uname -m) == arm64 ]] || need '请在 Apple 芯片 Mac 的原生终端中运行：arch -arm64 /bin/zsh'
os_version=$(/usr/bin/sw_vers -productVersion)
(( ${os_version%%.*} >= 14 )) || need '需要 macOS 14 或更新版本：open "x-apple.systempreferences:com.apple.Software-Update-Settings.extension"'
[[ ${SHELL:-} == */zsh ]] || need '请使用 zsh 登录 shell：chsh -s /bin/zsh'
[[ $developer == *.app ]] && developer=$developer/Contents/Developer
if [[ -z $developer || ! -x $developer/usr/bin/xcodebuild || ! -x $developer/Toolchains/XcodeDefault.xctoolchain/usr/bin/swiftc ]]; then
  need '安装并打开完整的 Xcode：open "macappstore://itunes.apple.com/app/id497799835"。在 Xcode 设置的 Locations 中选择命令行工具，用 xcode-select -p 核对。'
fi

python=$tools/bin/python3
version=''
if [[ -x $python ]]; then
  version=$("$python" -I -B -S --version 2>/dev/null)
fi
if [[ ! -x $tools/bin/brew && ( -z $version || ! -x $tools/bin/herdr ) ]]; then
  need '先按 Homebrew 官方说明安装到 /opt/homebrew：open https://brew.sh'
fi
if [[ ! $version =~ '^Python 3\.([0-9]+)\.' ]] || (( match[1] < 14 )); then
  need '需要 /opt/homebrew/bin/python3（3.14 或更新版本）：brew install python'
fi
herdr=$tools/bin/herdr
if [[ ! -x $herdr ]]; then
  need '需要 /opt/homebrew/bin/herdr（项目使用 0.9.5）：brew install herdr'
elif [[ ${herdr:A} == */Cellar/herdr/* && ${herdr:A} != */Cellar/herdr/0.9.5/* ]]; then
  print '· 项目使用 Herdr 0.9.5，当前版本不同。请用 brew info herdr 核对。'
fi
go=$root/.toolchain/go/bin/go
if [[ ! -x $go || $(GOTOOLCHAIN=local GOENV=off GOWORK=off GOTELEMETRY=off "$go" version 2>/dev/null) != 'go version go1.27.5 darwin/arm64' ]]; then
  need '缺少项目的 Go 1.27.5。下载 darwin-arm64 包：open https://go.dev/dl/#go1.27.5'
  print '  shasum -a 256 ~/Downloads/go1.27.5.darwin-arm64.tar.gz'
  print '  和官网的 SHA256 一致后，在项目根目录执行（请先移开旧的 .toolchain/go）：'
  print '  mkdir -p .toolchain && tar -xzf ~/Downloads/go1.27.5.darwin-arm64.tar.gz -C .toolchain'
fi

config=$HOME/.config/herdr
[[ -z ${HERDR_SOCKET_PATH:-} || $HERDR_SOCKET_PATH == $config/herdr.sock ]] || need '套接字路径不同，请在独立终端执行：unset HERDR_SOCKET_PATH'
[[ -z ${HERDR_CONFIG_PATH:-} || $HERDR_CONFIG_PATH == $config/config.toml ]] || need '配置路径不同，请在独立终端执行：unset HERDR_CONFIG_PATH'
[[ -z ${XDG_CONFIG_HOME:-} || $XDG_CONFIG_HOME == $HOME/.config ]] || need '配置目录不同，请在独立终端执行：unset XDG_CONFIG_HOME'
[[ -S $config/herdr.sock ]] || need '先运行 /opt/homebrew/bin/herdr，打开一个工作区。'
socket_bytes=$(LC_ALL=C /usr/bin/printf %s "$config/iphone-net/control.sock" | /usr/bin/wc -c)
(( socket_bytes < 104 )) || need '套接字路径过长，请使用较短的主目录。'

print '可选工具（只检查文件）'
optional() {
  if [[ -x $2 ]]; then
    print -r -- "· $1 已找到"
  else
    print -r -- "· $1 未找到。$3"
  fi
}
optional Codex "$tools/bin/codex" 'brew install --cask codex'
optional 'Claude Code' "$tools/bin/claude" 'brew install --cask claude-code'
optional Antigravity "$HOME/.local/bin/agy" 'open https://antigravity.google/docs/cli/'
optional 'XcodeGen（更新 iPhone）' "$tools/bin/xcodegen" 'brew install xcodegen'
if (( ! missing )); then
  print '已找到 Mac 构建工具和工作区套接字。下一步可运行 release/build-mac.zsh。'
fi
exit $missing
