#!/bin/sh
# Print the service name of a consumer, so several fit on one host:
#   systemd: claude-tgbot-<name>   (units <base>.service and <base>-watchdog.service)
#   freebsd: claude_tgbot_<name>   (rc.d scripts <base> and <base>_watchdog)
# <name> is $CLAUDE_TGBOT_NAME, else the consumer dir's basename; lowercased, every
# character but [a-z0-9] turned into the separator.
#
# Usage: unit-name.sh <systemd|freebsd> [consumer-dir]   (default: $PWD)

set -eu
flavor="${1:?usage: $0 <systemd|freebsd> [consumer-dir]}"
dir="${2:-$PWD}"
case "$flavor" in
  systemd) sep=- ;;
  freebsd) sep=_ ;;
  *) echo "unknown flavor: $flavor (systemd|freebsd)" >&2; exit 2 ;;
esac
name="${CLAUDE_TGBOT_NAME:-$(basename "$dir")}"
name="$(printf '%s' "$name" | tr 'A-Z' 'a-z' | tr -c 'a-z0-9' "$sep")"
[ -n "$name" ] || { echo "empty name for $dir: set CLAUDE_TGBOT_NAME" >&2; exit 2; }
echo "claude${sep}tgbot${sep}${name}"
