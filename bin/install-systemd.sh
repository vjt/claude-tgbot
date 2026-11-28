#!/bin/bash
# Render + install the user-systemd unit for one claude-tgbot consumer.
# Consumer dir = $PWD. Template: $PLUGIN/rc-templates/systemd/bot.service.tmpl.
# The unit name is per consumer (bin/unit-name.sh): claude-tgbot-<name>.service,
# <name> = $CLAUDE_TGBOT_NAME or the dir's basename.
# Expects systemd user-lingering already enabled (/tgbot-install's preflight checks it).
#
# Usage:
#   install-systemd.sh [--render-only] bot
#
#   --render-only   write the unit file + daemon-reload + try-restart, don't enable.
#                   Used by /tgbot-update to point the unit at the plugin version
#                   now installed (enable was already done at first install).

set -euo pipefail

PLUGIN="$(cd "$(dirname "$0")/.." && pwd)"
CONSUMER="$PWD"
VENV="${VENV:-$HOME/.venv-tgbot}"
UNIT_DIR="$HOME/.config/systemd/user"
UNIT="$(sh "$PLUGIN/bin/unit-name.sh" systemd "$CONSUMER").service"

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

src="$PLUGIN/rc-templates/systemd/bot.service.tmpl"
dest="$UNIT_DIR/$UNIT"
[ -f "$src" ] || { echo "missing template: $src" >&2; exit 1; }
if [ -f "$dest" ] && ! grep -qxF "Environment=CLAUDE_TGBOT_CONSUMER_DIR=$CONSUMER" "$dest"; then
  echo "$dest belongs to another consumer: rerun with CLAUDE_TGBOT_NAME=<another name>" >&2
  exit 1
fi
mkdir -p "$UNIT_DIR"
sed -e "s|@CONSUMER@|$CONSUMER|g" \
    -e "s|@PLUGIN@|$PLUGIN|g" \
    -e "s|@VENV@|$VENV|g" \
    "$src" > "$dest"
echo "rendered: $dest"

systemctl --user daemon-reload

if [ "$render_only" -eq 1 ]; then
  systemctl --user try-restart "$UNIT" || true
  echo "try-restarted: $UNIT"
  exit 0
fi

systemctl --user enable "$UNIT"
systemctl --user restart "$UNIT"
sleep 1
echo "$UNIT: $(systemctl --user is-active "$UNIT" || true)"
