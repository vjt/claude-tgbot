#!/bin/sh
# Render + install FreeBSD rc.d service scripts for one claude-tgbot consumer.
# MUST be run as root (rc.d lives in /usr/local/etc/rc.d/).
# Consumer dir = $CLAUDE_TGBOT_CONSUMER (captured BEFORE sudo-elevation), else $PWD.
# Service names are per consumer (bin/unit-name.sh): claude_tgbot_<name> and
# claude_tgbot_<name>_watchdog, <name> = $CLAUDE_TGBOT_NAME or the dir's basename.
#
# Usage (via sudo):
#   env CLAUDE_TGBOT_CONSUMER="$PWD" sudo -E sh install-freebsd.sh [--render-only] <bot|watchdog|both>...

set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "must run as root (sudo). Example:" >&2
  echo "  env CLAUDE_TGBOT_CONSUMER=\"\$PWD\" sudo -E sh $0 bot watchdog" >&2
  exit 1
fi

PLUGIN="$(cd "$(dirname "$0")/.." && pwd)"
CONSUMER="${CLAUDE_TGBOT_CONSUMER:-$PWD}"
SERVICE_USER="${SUDO_USER:-${USER:-root}}"
# The service user's home, not root's: rc.subr runs the service with `su -m`, which keeps root's HOME,
# and the bridge and the watchdog find ~/.claude through it.
USER_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
[ -n "$USER_HOME" ] || { echo "no home for $SERVICE_USER" >&2; exit 1; }
VENV="${VENV:-$USER_HOME/.venv-tgbot}"
BASE="$(sh "$PLUGIN/bin/unit-name.sh" freebsd "$CONSUMER")"
RC_DIR="/usr/local/etc/rc.d"

render_only=0
targets=""
for arg in "$@"; do
  case "$arg" in
    --render-only) render_only=1 ;;
    bot|watchdog) targets="$targets $arg" ;;
    both) targets="$targets bot watchdog" ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

[ -n "$targets" ] || { echo "no targets (bot|watchdog|both)" >&2; exit 2; }

svc_of() {
  case "$1" in
    bot) echo "$BASE" ;;
    watchdog) echo "${BASE}_watchdog" ;;
  esac
}

render() {
  case "$1" in
    bot) src="$PLUGIN/rc-templates/freebsd/claude-tgbot-bot.tmpl" ;;
    watchdog) src="$PLUGIN/rc-templates/freebsd/claude-tgbot-aup-watchdog.tmpl" ;;
  esac
  dest="$RC_DIR/$(svc_of "$1")"
  [ -f "$src" ] || { echo "missing template: $src" >&2; return 1; }
  if [ -f "$dest" ] && ! grep -qF ":=$CONSUMER}" "$dest"; then
    echo "$dest belongs to another consumer: rerun with CLAUDE_TGBOT_NAME=<another name>" >&2
    return 1
  fi
  tmp="$(mktemp)"
  sed -e "s|@NAME@|$BASE|g" \
      -e "s|@CONSUMER@|$CONSUMER|g" \
      -e "s|@PLUGIN@|$PLUGIN|g" \
      -e "s|@VENV@|$VENV|g" \
      -e "s|@USER@|$SERVICE_USER|g" \
      -e "s|@HOME@|$USER_HOME|g" \
      "$src" > "$tmp"
  install -m 755 "$tmp" "$dest"
  rm -f "$tmp"
  echo "installed: $dest"
}

for t in $targets; do render "$t"; done

for t in $targets; do
  svc="$(svc_of "$t")"
  if [ "$render_only" -eq 1 ]; then
    if service "$svc" status >/dev/null 2>&1; then service "$svc" restart || true; fi
  else
    sysrc "${svc}_enable=YES"
    service "$svc" restart || service "$svc" start || true
  fi
  service "$svc" status 2>&1 | head -3 || true
done
