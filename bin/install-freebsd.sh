#!/bin/sh
# Render + install the FreeBSD rc.d service script for one claude-tgbot consumer.
# MUST be run as root (rc.d lives in /usr/local/etc/rc.d/).
# Consumer dir = $CLAUDE_TGBOT_CONSUMER (captured BEFORE sudo-elevation), else $PWD.
# The service name is per consumer (bin/unit-name.sh): claude_tgbot_<name>,
# <name> = $CLAUDE_TGBOT_NAME or the dir's basename.
#
# Usage (via sudo):
#   env CLAUDE_TGBOT_CONSUMER="$PWD" sudo -E sh install-freebsd.sh [--render-only] bot

set -eu

if [ "$(id -u)" -ne 0 ]; then
  echo "must run as root (sudo). Example:" >&2
  echo "  env CLAUDE_TGBOT_CONSUMER=\"\$PWD\" sudo -E sh $0 bot" >&2
  exit 1
fi

PLUGIN="$(cd "$(dirname "$0")/.." && pwd)"
CONSUMER="${CLAUDE_TGBOT_CONSUMER:-$PWD}"
SERVICE_USER="${SUDO_USER:-${USER:-root}}"
# The service user's home, not root's: rc.subr runs the service with `su -m`, which keeps root's HOME,
# and the bridge finds ~/.claude through it.
USER_HOME="$(getent passwd "$SERVICE_USER" | cut -d: -f6)"
[ -n "$USER_HOME" ] || { echo "no home for $SERVICE_USER" >&2; exit 1; }
VENV="${VENV:-$USER_HOME/.venv-tgbot}"
SVC="$(sh "$PLUGIN/bin/unit-name.sh" freebsd "$CONSUMER")"
RC_DIR="/usr/local/etc/rc.d"

render_only=0
target=0
for arg in "$@"; do
  case "$arg" in
    --render-only) render_only=1 ;;
    bot) target=1 ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

[ "$target" -eq 1 ] || { echo "no target (bot)" >&2; exit 2; }

src="$PLUGIN/rc-templates/freebsd/claude-tgbot-bot.tmpl"
dest="$RC_DIR/$SVC"
[ -f "$src" ] || { echo "missing template: $src" >&2; exit 1; }
if [ -f "$dest" ] && ! grep -qF ":=$CONSUMER}" "$dest"; then
  echo "$dest belongs to another consumer: rerun with CLAUDE_TGBOT_NAME=<another name>" >&2
  exit 1
fi
tmp="$(mktemp)"
sed -e "s|@NAME@|$SVC|g" \
    -e "s|@CONSUMER@|$CONSUMER|g" \
    -e "s|@PLUGIN@|$PLUGIN|g" \
    -e "s|@VENV@|$VENV|g" \
    -e "s|@USER@|$SERVICE_USER|g" \
    -e "s|@HOME@|$USER_HOME|g" \
    "$src" > "$tmp"
install -m 755 "$tmp" "$dest"
rm -f "$tmp"
echo "installed: $dest"

if [ "$render_only" -eq 1 ]; then
  if service "$SVC" status >/dev/null 2>&1; then service "$SVC" restart || true; fi
else
  sysrc "${SVC}_enable=YES"
  service "$SVC" restart || service "$SVC" start || true
fi
service "$SVC" status 2>&1 | head -3 || true
