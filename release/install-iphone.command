#!/bin/zsh -f
set -u
umask 077
cd "${0:A:h}"
export PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
if (( $# == 0 )); then
  set -- --install
fi
if [[ $1 == --status ]]; then
  exec /opt/homebrew/bin/python3 -I -B -u ./sign-iphone.py "$@"
fi
if [[ $1 != --install && $1 != --rollback && $1 != --when-near ]]; then
  print '可用 --status 查看签名，--when-near [小时] 等待安装，或用 --rollback 回到 1.2.0。'
  exit 2
fi
print 'Herdr Link · iPhone'
if [[ $1 != --when-near ]]; then
  print '请让原 iPhone 和这台 Mac 连同一个 Wi-Fi（也可用手机热点），或用数据线连接。'
  print '解锁并保持亮屏。先保存草稿，从多任务界面划掉 Herdr Link。'
fi
print '请保持连接，直到显示手机上的版本与启动结果。'
/opt/homebrew/bin/python3 -I -B -u ./sign-iphone.py "$@"
result=$?
print '本次操作已结束，可关闭此窗口。'
exit $result
