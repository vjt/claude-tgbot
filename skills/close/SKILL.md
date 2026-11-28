---
name: close
description: Graceful close of the bot-driven Claude Code session. Says goodbye in Telegram, stops the Monitor if there is one, exits.
---

# close

Someone asked you to shut down, or you're about to `/clear` voluntarily. Tie off the Telegram side cleanly.

## Steps

1. **Ack in Telegram** — to the first admin, in the language and tone the consumer's CLAUDE.md sets; a default in English:

   ```bash
   CHAT_ID=$(python3 -c 'import json; print(next(k for k, v in json.load(open("users.json")).items() if v["role"] == "admin"))')
   TG_SEND="$(dirname "$(readlink -f .claude/hooks/gate-permission.py)")/../bin/tg-send"
   echo 'bye for now.' | "$TG_SEND" --env .env --chat "$CHAT_ID"
   ```

2. **Stop the Monitor**, if `/start` armed one (the watchd fallback) — `TaskStop` with its id; if you didn't note it, find it via `TaskList` (description `tgbot events`). A watchd watch needs nothing: it ends with the session.

3. **Surface pending work** — if there's uncommitted code, an in-flight push, or a build not yet triggered, say so in the ack so the user isn't surprised on return.

Bridge and watchdog stay up across session closes — that's the service manager's job. You're ending this Claude session only, not stopping the daemons.
