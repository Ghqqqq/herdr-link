#!/bin/zsh -f
set -u
umask 077
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
print 'Herdr Link · iPhone'
mode=--install
if (( $# )); then
  [[ $# == 1 && ( $1 == --rollback || $1 == --status ) ]] || { print '可用 --status 查看签名，或用 --rollback 回到 1.2.0。'; exit 2; }
  mode=$1
fi
if [[ $mode != --status ]]; then
  print '请用数据线连接原 iPhone，解锁并保持亮屏。先保存草稿，完全退出手机上的 Herdr Link。'
  print '正在核对设备和签名。请保持连接，直到显示手机上的版本与启动结果。'
fi
/opt/homebrew/bin/python3 -I -B -u ./sign-iphone.py "$mode"
result=$?
print '本次操作已结束，可关闭此窗口。'
exit $result
