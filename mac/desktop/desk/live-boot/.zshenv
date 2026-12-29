# The installer preserves the home bootstrap, including versions predating Live.
if [[ ${HDESK_BOOT:-} == live ]]; then
  [[ -n ${HERDR_SOCKET_PATH:-} && -n ${HERDR_PANE_ID:-} && -n ${HD_LIVE_FOR:-} && -n ${HD_LIVE_TID:-} ]] || exit 1
  _live_py="${ZDOTDIR:h}/live.py"
  unset HDESK_BOOT ZDOTDIR
  if [[ -n ${HD_LIVE_TICKET:-} ]]; then
    exec /opt/homebrew/bin/python3 -I -B "$_live_py" --pane "$HD_LIVE_FOR" --terminal "$HD_LIVE_TID" --ticket "$HD_LIVE_TICKET"
    exit 1
  fi
  exec /opt/homebrew/bin/python3 -I -B "$_live_py" --pane "$HD_LIVE_FOR"
  exit 1
fi
