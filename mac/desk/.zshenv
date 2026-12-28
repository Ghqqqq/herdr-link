# 只给 Herdr 的「首页」标签页使用。其余窗格沿用原有的 zsh 配置。
if [[ -n ${HERDR_SOCKET_PATH:-} && -n ${HERDR_PANE_ID:-} && ${HDESK_BOOT:-} == 1 ]]; then
  unset HDESK_BOOT
  _desk_py="$ZDOTDIR/desk.py"
  unset ZDOTDIR
  exec /opt/homebrew/bin/python3 -I "$_desk_py" page
fi

# 远控入口仅传递固定操作名称和经验证的 SSH 目标，不执行用户输入的 shell 片段。
if [[ -n ${HERDR_SOCKET_PATH:-} && -n ${HERDR_PANE_ID:-} && ${HDESK_BOOT:-} == link ]]; then
  unset HDESK_BOOT
  _desk_py="$ZDOTDIR/desk.py"
  unset ZDOTDIR
  exec /opt/homebrew/bin/python3 -I "$_desk_py" link
fi
