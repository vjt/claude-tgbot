---
name: start
description: Bootstrap the bot-driven Claude Code session. Confirms bot + watchdog are alive, attaches Monitor to bot.stdout.log so Telegram events arrive as notifications, then greets the allowed chat.
---

# start

You have just been launched (fresh session) or rehydrated (post `/clear`). Wire the Telegram bridge to your event stream and tell the allowed chat you're online.

All paths in this skill are relative to the consumer directory — the cwd where you started `claude`. If the shell's cwd has drifted, `cd` back to the consumer dir before proceeding (the `.env` lives there).

## Steps

### 1. Confirm bot + watchdog are up

```bash
ps -p "$(cat bot.pid 2>/dev/null)" 2>/dev/null | tail -1
ps -p "$(cat aup_watchdog.pid 2>/dev/null)" 2>/dev/null | tail -1
```

Both should be live. If either is missing, report it in the ack — don't try to restart the daemons yourself; that's the service manager's job (systemctl / rc.d) and requires privileges you don't have.

### 2. Start the Monitor tailing `bot.stdout.log`

Use the `Monitor` tool with `persistent: true`. Filter to the bot's structured event lines so unrelated noise (Python warnings, DEBUG logs) doesn't page you.

```
Monitor(
  description="tgbot events",
  persistent=true,
  timeout_ms=3600000,
  command="tail -n0 -F bot.stdout.log 2>&1 | grep --line-buffered -E '^(MSG|DOCUMENT|PHOTO|VOICE|COMMAND|CALLBACK|IDENTIFY|ERROR|READY)'"
)
```

`tail -n0 -F` skips historical lines (so rehydration doesn't re-process old events) and follows log rotation.

### 3. Resolve the allowed chat id and `tg-send`

```bash
CHAT_ID=$(grep -m1 '^TELEGRAM_ALLOWED_CHAT_IDS=' .env | cut -d= -f2 | tr -d '\r' | cut -d, -f1)
TG_SEND="$(dirname "$(readlink -f .claude/hooks/gate-permission.py)")/../bin/tg-send"
echo "chat_id=$CHAT_ID tg_send=$TG_SEND"
```

The chat is the first id in the list — the primary chat (usually the group, sometimes an operator DM). `tg-send` is found through the hook symlink, which points into the bridge checkout.

### 4. Ack in Telegram

Send a short online marker. Keep the tone whatever the consumer's CLAUDE.md dictates for this session; a default in English:

```bash
echo 'bridge online.' | "$TG_SEND" --env .env --chat "$CHAT_ID"
```

Plain text. Reserve `--html` for formatted messages.

### 5. Idle — you're done

Next action comes from the Monitor. Event reference:

- `MSG <chat_id> <msg_id> <json_text> user=<u> role=<r>` — a text message. Reply with `"$TG_SEND" --env .env --chat <chat_id> --reply-to <msg_id>`, body on stdin.
- `DOCUMENT` / `PHOTO` — an attachment. The file is already downloaded under `inbox/`; the event carries the path.
- `COMMAND <chat_id> <msg_id> <cmd> args=<json>` — a slash command from the user. Vocabulary is consumer-defined; handle per your CLAUDE.md.
- `IDENTIFY` — someone DMed `/start` to the bot. DM the user_id/chat_id to an admin (`--chat <admin_user_id>`) so they can decide whether to authorize.

## Sending quick reference

Body on stdin, `--env .env` from the consumer dir. Shell variables don't survive between Bash calls: put back the `tg_send=` path step 3 printed.

```
"$TG_SEND" --env .env --chat <chat_id> < body.txt
"$TG_SEND" --env .env --chat <chat_id> --reply-to <msg_id> < body.txt
"$TG_SEND" --env .env --chat <chat_id> --html < body.html
"$TG_SEND" --env .env --chat <chat_id> --document <path> [--caption "..."]   # also --photo, --voice
"$TG_SEND" --env .env --chat <chat_id> --edit <msg_id> < body.txt
"$TG_SEND" --env .env --chat <chat_id> --typing
```

**Critical:** no `sent id=N` line = not sent (non-zero exit) — say so, never assume it arrived. An HTML body Telegram can't parse comes back as `FAILED: 400 ...`: rewrite it and resend.

## Guardrails

- Every `--chat` is a chat id from `.env`. Don't invent ids.
- Long or multi-line bodies → write a file and redirect it in (`< body.txt`), or use a quoted heredoc (`<<'EOF'`); no escaping needed.
- Destructive ops require explicit user confirmation, even if the user is authorized — the permission hook can't see semantic intent.
