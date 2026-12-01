#!/bin/zsh
# Управление фоновым сервисом скринера (launchd).
#   ops/service.sh install | start | stop | restart | status | uninstall
set -e

LABEL="com.paidscreener.loop"
SRC="${0:A:h}/${LABEL}.plist"
DST="$HOME/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"

case "${1:-status}" in
  install)
    cp "$SRC" "$DST"
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$DST"
    echo "Установлен и запущен: $LABEL"
    ;;
  start)
    launchctl bootstrap "$DOMAIN" "$DST"
    ;;
  stop)
    launchctl bootout "$DOMAIN/$LABEL"
    ;;
  restart)
    launchctl kickstart -k "$DOMAIN/$LABEL"
    ;;
  uninstall)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$DST"
    echo "Удалён: $LABEL"
    ;;
  status)
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E "state =|pid =|last exit code" \
      || echo "Сервис не загружен"
    ;;
  *)
    echo "usage: $0 install|start|stop|restart|status|uninstall"; exit 1
    ;;
esac
