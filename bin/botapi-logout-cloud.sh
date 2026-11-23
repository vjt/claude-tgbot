#!/bin/sh
# One-time move of a bot from the cloud Bot API to a local server
# (TELEGRAM_BOT_API_URL in the consumer .env). The cloud must release the bot
# first, otherwise updates may keep going there. After logOut the bot cannot
# use the cloud API again for 10 minutes.
#
# Order: stop the bot service, run this, set TELEGRAM_BOT_API_URL, start the
# local server, start the bot.
set -eu
env_file="${1:?usage: $0 /path/to/consumer/.env}"
token=$(sed -n 's/^TELEGRAM_BOT_TOKEN=//p' "$env_file" | tr -d "\"'")
[ -n "$token" ] || { echo "no TELEGRAM_BOT_TOKEN in $env_file" >&2; exit 2; }
curl -fsS "https://api.telegram.org/bot${token}/logOut"
echo
