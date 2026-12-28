#!/bin/zsh -f
# 回到 3.0 之前的 Mac 版。每次安装都有一份备份，这里从新到旧依次回滚。
# --list 只显示会用到哪些备份，不做任何修改。
set -u
umask 077
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
typeset -a folders
for folder in "$HOME"/.config/herdr/backups/[0-9]*-v3(N/On); do
  [[ -e $folder/begun && ! -e $folder/restored ]] && folders+=("$folder")
done
if (( ! $#folders )); then print '没有可以回滚的安装。'; exit 0; fi
print "会依次回滚 $#folders 次安装："
print -l -- "  "${^folders:t}
[[ ${1:-} == --list ]] && exit 0
print '菜单栏服务会短暂离线。已经在跑的会话和 Herdr 本身不受影响。'
read -q '?按 y 开始，其他键取消：' || { print; exit 0; }
print
for folder in $folders; do
  ./install-mac.zsh --rollback "$folder" || { print "停在 ${folder:t}，请看上面的提示。"; exit 1; }
done
print '已回到原来的版本。'
