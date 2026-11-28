#!/bin/bash
# Render + install user-systemd units for one claude-tgbot consumer.
# Consumer dir = $PWD. Templates live in $PLUGIN/rc-templates/systemd/.
# Unit names are per consumer (bin/unit-name.sh): claude-tgbot-<name>.service and
# claude-tgbot-<name>-watchdog.service, <name> = $CLAUDE_TGBOT_NAME or the dir's basename.
# Expects systemd user-lingering already enabled (/tgbot-install's preflight checks it).
#
# Usage:
#   install-systemd.sh [--render-only] <bot|watchdog|both> [bot|watchdog|both]...
#
#   --render-only   write unit files + daemon-reload + try-restart, don't enable.
#                   Used by /tgbot-update to point the units at the plugin version
#                   now installed (enable was already done at first install).

set -euo pipefail

PLUGIN="$(cd "$(dirname "$0")/.." && pwd)"
CONSUMER="$PWD"
VENV="${VENV:-$HOME/.venv-tgbot}"
UNIT_DIR="$HOME/.config/systemd/user"
BASE="$(sh "$PLUGIN/bin/unit-name.sh" systemd "$CONSUMER")"

render_only=0
targets=()
for arg in "$@"; do
  case "$arg" in
    --render-only) render_only=1 ;;
    bot|watchdog) targets+=("$arg") ;;
    both) targets+=(bot watchdog) ;;
    *) echo "unknown arg: $arg" >&2; exit 2 ;;
  esac
done

[ "${#targets[@]}" -gt 0 ] || { echo "no targets (bot|watchdog|both)" >&2; exit 2; }

mkdir -p "$UNIT_DIR"

unit_of() {
  case "$1" in
    bot) echo "$BASE.service" ;;
    watchdog) echo "$BASE-watchdog.service" ;;
  esac
}

render() {
  local svc="$1" src dest
  case "$svc" in
    bot) src="$PLUGIN/rc-templates/systemd/bot.service.tmpl" ;;
    watchdog) src="$PLUGIN/rc-templates/systemd/aup-watchdog.service.tmpl" ;;
  esac
  dest="$UNIT_DIR/$(unit_of "$svc")"
  [ -f "$src" ] || { echo "missing template: $src" >&2; return 1; }
  if [ -f "$dest" ] && ! grep -qxF "Environment=CLAUDE_TGBOT_CONSUMER_DIR=$CONSUMER" "$dest"; then
    echo "$dest belongs to another consumer: rerun with CLAUDE_TGBOT_NAME=<another name>" >&2
    return 1
  fi
  sed -e "s|@CONSUMER@|$CONSUMER|g" \
      -e "s|@PLUGIN@|$PLUGIN|g" \
      -e "s|@VENV@|$VENV|g" \
      "$src" > "$dest"
  echo "rendered: $dest"
}

for t in "${targets[@]}"; do render "$t"; done

systemctl --user daemon-reload

if [ "$render_only" -eq 1 ]; then
  for t in "${targets[@]}"; do
    u="$(unit_of "$t")"
    systemctl --user try-restart "$u" || true
    echo "try-restarted: $u"
  done
  exit 0
fi

for t in "${targets[@]}"; do
  u="$(unit_of "$t")"
  systemctl --user enable "$u"
  systemctl --user restart "$u"
done

sleep 1
for t in "${targets[@]}"; do
  u="$(unit_of "$t")"
  echo "$u: $(systemctl --user is-active "$u" || true)"
done
