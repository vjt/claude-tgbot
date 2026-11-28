---
name: start
description: Bootstrap the bot-driven Claude Code session. Confirms bridge + watchdog are alive, makes sure Telegram events reach the session (the watchd "tg" watch, Monitor as fallback), then greets the first admin.
---

# start

You have just been launched (fresh session) or rehydrated (post `/clear`). Make sure the Telegram bridge's events reach you and tell the first admin you're online.

All paths in this skill are relative to the consumer directory — the cwd where you started `claude`. If the shell's cwd has drifted, `cd` back to the consumer dir before proceeding (the `.env` lives there).

## Steps

### 1. Find the plugin and confirm bridge + watchdog are up

The hooks in `.claude/hooks/` are symlinks into the plugin, so they lead to its `bin/`:

```bash
PLUGIN="$(dirname "$(readlink -f .claude/hooks/gate-permission.py)")/.."
echo "plugin=$PLUGIN"
# systemd
B="$(sh "$PLUGIN/bin/unit-name.sh" systemd)"; systemctl --user is-active "$B.service" "$B-watchdog.service"
# FreeBSD
B="$(sh "$PLUGIN/bin/unit-name.sh" freebsd)"; service "$B" status; service "${B}_watchdog" status
```

Both should be active. (If the install used `CLAUDE_TGBOT_NAME`, set it the same way first.) If either is down, report it in the ack — don't try to restart the daemons yourself; that's the operator's call, through the service manager.

### 2. Make sure the events reach you

**watchd (the normal case).** The install put a `tg` watch in `.claude/watchd.json`: watchd runs it for the whole session and hands you each event line as it comes. Check it runs (Linux):

```bash
grep -lsxzF "WATCHD_DIR=$PWD" /proc/[0-9]*/environ | xargs -r grep -lsxzF WATCHD=tg | head -1
```

A path printed = it runs: go to step 3. Elsewhere, ask the user to run `/watchd`.

**Monitor (fallback, when watchd is not installed or not running).** Use the `Monitor` tool with `persistent: true`, filtered to the bridge's event lines:

```
Monitor(
  description="tgbot events",
  persistent=true,
  timeout_ms=3600000,
  command="tail -n0 -F bot.stdout.log 2>&1 | grep --line-buffered -E '^(MSG|DOCUMENT|PHOTO|VOICE|COMMAND|CALLBACK|IDENTIFY|ERROR|FATAL|READY)'"
)
```

`tail -n0 -F` skips historical lines (so rehydration doesn't re-process old events) and follows log rotation. Monitor ends a watch after 30 minutes: re-arm it when it does, and tell the user watchd would spare that.

### 3. Resolve the admin chat and `tg-send`

```bash
CHAT_ID=$(python3 -c 'import json; print(next(k for k, v in json.load(open("users.json")).items() if v["role"] == "admin"))')
echo "chat_id=$CHAT_ID tg_send=$PLUGIN/bin/tg-send"
```

The chat is the first admin's DM (a private chat_id equals the user_id).

### 4. Ack in Telegram

Send a short online marker, in the language and tone the consumer's CLAUDE.md sets; a default in English:

```bash
echo 'bridge online.' | "$PLUGIN/bin/tg-send" --env .env --chat "$CHAT_ID"
```

Plain text. Reserve `--html` for formatted messages.

### 5. Idle — you're done

The next action comes from the events. Reference:

- `MSG <chat_id> <msg_id> <json_text> user=<u> role=<r>` — a text message. Reply with `tg-send --env .env --chat <chat_id> --reply-to <msg_id>`, body on stdin.
- `DOCUMENT` / `PHOTO` / `VOICE` — an attachment. The file is already downloaded under `inbox/`; the event carries the path.
- `COMMAND <chat_id> <msg_id> <cmd> args=<json>` — a slash command. The vocabulary is the consumer's; handle it per your CLAUDE.md.
- `CALLBACK <chat_id> <msg_id> <json_data>` — a tap on a button you sent with `--keyboard`.
- `IDENTIFY` — an allowed user sent `/start`. Unknown users never reach you: their access request goes to the admins as a DM with buttons, answered by the bridge.
- `role=viewer` — present, no authority: never act on their requests.

## Sending quick reference

Body on stdin, `--env .env` from the consumer dir. Shell variables don't survive between Bash calls: put back the `tg_send=` path step 3 printed.

```
tg-send --env .env --chat <chat_id> < body.txt
tg-send --env .env --chat <chat_id> --reply-to <msg_id> < body.txt
tg-send --env .env --chat <chat_id> --html < body.html
tg-send --env .env --chat <chat_id> --document <path> [--caption "..."]   # also --photo, --voice
tg-send --env .env --chat <chat_id> --edit <msg_id> < body.txt
tg-send --env .env --chat <chat_id> --typing
```

**Critical:** no `sent id=N` line = not sent (non-zero exit) — say so, never assume it arrived. An HTML body Telegram can't parse comes back as `FAILED: 400 ...`: rewrite it and resend.

## Guardrails

- Every `--chat` is a chat id from an event, `users.json` or `chats.json`. Don't invent ids.
- Long or multi-line bodies → write a file and redirect it in (`< body.txt`), or use a quoted heredoc (`<<'EOF'`); no escaping needed.
- Never print `.env`: it holds the bot token.
- Destructive ops require explicit user confirmation, even if the user is authorized — the permission hook can't see semantic intent.
