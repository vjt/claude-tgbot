---
description: Interactive two-phase installer for claude-tgbot. Sets up a Telegram bridge + watchdog + hooks + watchd watch + memory seed for the current Claude Code session.
---

# /tgbot-install

Install the claude-tgbot bridge so this session can be driven from Telegram.

The install is **two-phase**: phase A starts a bot with only its token, so the user can DM it and learn their user_id; phase B writes `users.json` with that admin, wires the hooks, the watchd watch and the watchdog, and seeds the session's memory. Between phases, instruct the user clearly and wait for their input.

Consumer dir is **`$PWD`** (the cwd where `claude` was launched). Don't `cd` elsewhere during install — paths are consumer-relative.

The plugin's directory is `${CLAUDE_PLUGIN_ROOT}`: Claude Code fills it in in the commands below. If it reaches the shell empty, **stop** and ask the user where the plugin is (`/plugin` shows it) — never guess the path.

**The bot token never goes through this conversation**: not in a question, not in a command, not in output. Never `cat`, `grep -v` or otherwise print `.env`.

---

## Phase 0 — hard preflight

Any failure here = **stop**. Tell the user exactly what went wrong and how to fix.

### 0.1 tmux required

The watchdog, `/stop`, `/status` and the permission hook find the claude pane through tmux.

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/detect-tmux.sh"
```

If it fails, tell the user: "claude-tgbot requires running this Claude session inside tmux. Exit claude, `tmux new -s <name>`, run `claude` inside, then retry `/tgbot-install`."

### 0.2 watchd required

The session hears Telegram through [watchd](https://github.com/vjt/claude-watchd): it runs the bridge's event tail for the whole session and hands each line to the agent (the `Monitor` tool stops every 30 minutes). If `watchd:watch` is not among your skills, tell the user to install it and retry:

```
/plugin install watchd --marketplace vjt/claude-watchd
```

### 0.3 Existing install detection

```bash
ls -la .env users.json chats.json .claude/hooks/gate-permission.py 2>&1 | grep -v 'No such'
```

If any of those exist → this consumer may already be installed. Ask the user via `AskUserQuestion` whether to `[a] abort, [b] keep .env and users.json and redo the rest, [c] reinstall from scratch`. Respect their choice:
- abort → exit
- keep → skip the steps whose files exist
- reinstall → continue, warning that the services will be restarted and `users.json` rewritten

### 0.4 Platform detection

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/detect-platform.sh"
```

Outputs one of `systemd`, `freebsd`, `unsupported`. If unsupported, abort with clear message.

### 0.5 Platform-specific precondition

**systemd (Linux):** user-lingering must be on, so the services survive the user logging out:

```bash
loginctl show-user "$USER" --property=Linger
```

If output is `Linger=no`, **stop** and tell the user to run once (requires sudo), then retry: `sudo loginctl enable-linger $USER`. Offer to run it via `AskUserQuestion`; if the user declines, exit.

**freebsd:** rc.d lives at `/usr/local/etc/rc.d/` and needs root. The install steps run `install-freebsd.sh` via sudo; tell the user to expect the prompt.

### 0.6 Service names

Several consumers fit on one host: each gets its own services, named after the consumer dir.

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/unit-name.sh" systemd   # or: freebsd
```

Tell the user the name (systemd: `<name>.service` and `<name>-watchdog.service`; FreeBSD: `<name>` and `<name>_watchdog`). If it is taken by another consumer, or they want another, they pick one and every install command below runs with `CLAUDE_TGBOT_NAME=<name>` in front (the `/start` skill needs it too).

---

## Phase A — token-only bootstrap

### 1. BotFather walkthrough, token into `.env`

Tell the user (tailor language to the session locale):

> **Create the bot:**
> 1. Open Telegram, DM `@BotFather`.
> 2. Send `/newbot` — pick a name (display) and username (must end in `bot`).
> 3. BotFather replies with a token like `12345:AAH...`.
> 4. Send `/setprivacy` → pick your bot → `Disable`. **Required** for group messages to reach the bridge; without it, the bot only sees messages that mention it.
> 5. **Put the token in `.env` yourself — don't paste it here** (it would land in this session's transcript). In a shell of your own in this directory (another tmux pane), either edit the file:
>
>        umask 077; $EDITOR .env        # one line: TELEGRAM_BOT_TOKEN=<token>
>
>    or type it without echo:
>
>        bash -c 'umask 077; read -rs -p "token: " t && printf "TELEGRAM_BOT_TOKEN=%s\n" "$t" > .env'
>
> 6. Tell me when it's done.

Wait. Then check, without printing it:

```bash
ls -l .env && grep -c '^TELEGRAM_BOT_TOKEN=..*' .env
```

Mode `-rw-------` and a count of `1`, else ask the user to fix it.

### 2. Options

Ask via `AskUserQuestion`:

1. "Language of the bridge's messages and buttons?" — `en` (default) / `it`.
2. "Enable the usage report (`/usage`, `/bolletta` in Italian, and budget warnings to admins)? It reads Claude Code's OAuth token from `~/.claude/.credentials.json` and calls an undocumented Anthropic endpoint." — `no` (default) / `yes`.

Append only what differs from the default (these lines carry no secret):

```bash
echo 'TELEGRAM_LANG=it' >> .env      # only for it
echo 'TELEGRAM_USAGE=1' >> .env      # only for yes
```

The other optional keys are in `${CLAUDE_PLUGIN_ROOT}/.env.example`: point the user at it.

### 3. venv + dependencies

```bash
python3 -m venv ~/.venv-tgbot
~/.venv-tgbot/bin/pip install --quiet --upgrade pip
~/.venv-tgbot/bin/pip install --quiet -r "${CLAUDE_PLUGIN_ROOT}/requirements.txt"
~/.venv-tgbot/bin/python -c 'import telegram; print(telegram.__version__)'
```

One venv per host, shared by every consumer. Another path: `VENV=<path>` in front of the install commands below.

### 4. Install + start the bridge service only (the watchdog comes in phase B)

**systemd:**

```bash
bash "${CLAUDE_PLUGIN_ROOT}/bin/install-systemd.sh" bot
```

**freebsd** (sudo):

```bash
env CLAUDE_TGBOT_CONSUMER="$PWD" sudo -E sh "${CLAUDE_PLUGIN_ROOT}/bin/install-freebsd.sh" bot
```

The script renders the unit for this consumer, enables it, starts it and prints whether it is active. Then:

```bash
tail -5 bot.stdout.log     # READY, and ERROR config "no admin in users.json" until phase B
```

No `users.json` yet = deny-all for everything but `/start`, which answers with the sender's ids. Safe default.

### 5. Hand off to the user for identity discovery

Tell the user:

> **The bot is running. Now:**
> 1. In Telegram, DM your new bot and send `/start`. It replies `your user_id is N, chat_id is M`. **N is your admin identity** — tell me N.
> 2. Other people come later, from Telegram: once you are admin, their `/start` in private sends you a DM with buttons (👤 publisher / 👁 viewer / ❌ no).
> 3. Groups too: add the bot to the group and type `/allow@<bot>` there.

Wait for the user's answer. Don't poll.

---

## Phase B — finalize

### 6. Admin id

The user's `user_id` from step 5. Validate it is an integer; re-ask otherwise.

### 7. Write users.json with the admin

```bash
umask 077; printf '{"%s": {"role": "admin", "name": "operator"}}\n' "$ADMIN_ID" > users.json
```

The only admin written by hand: the bridge never makes, changes or drops an admin. Publishers, viewers and groups come from Telegram (`/users`, the access-request buttons, `/allow@<bot>`, `/chats`) and land in `users.json` and `chats.json`, never in `.env`.

### 8. Wire the consumer: hooks, skills, settings, watchd watch, .gitignore

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/install-consumer.sh"
```

It links `.claude/hooks/{gate-permission,permission,turn}.py` to the plugin's `hooks/`, copies the `start` and `close` skills, writes `.claude/settings.json` from the template when there is none, adds the `tg` watch to `.claude/watchd.json`, and adds the bridge's runtime files (`.env`, `users.json`, `chats.json`, `perm/`, `busy.json`, `reacted.json`, `inbox/`, logs) to `.gitignore`.

The settings template allow-lists the bare tools the `/start` skill needs (see README "Bootstrap trap") and wires:
- `PreToolUse` `*` → `gate-permission.py`: a tool outside the allow-list is asked to the admins by DM, with buttons.
- `PermissionRequest` → `permission.py`: Claude Code's own permission dialog, also as a DM.
- `UserPromptSubmit` and `Stop` → `turn.py`: 👀 on the messages the agent has seen, "typing…" while it works.

If the script prints `NOT WIRED in .claude/settings.json: …`, the consumer already had a settings file: show the user the matching blocks of `${CLAUDE_PLUGIN_ROOT}/rc-templates/settings.json.tmpl` and, with their approval, merge them in (read-modify-write, keep every existing entry, validate with `python3 -m json.tool`). Consumer-specific allow rules belong in `.claude/settings.local.json`.

### 9. Seed memory

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/install-memory.sh" "$PWD"
```

Idempotent: only writes files that don't already exist in `~/.claude/projects/<encoded-cwd>/memory/`, and only adds index lines to `MEMORY.md`. More examples, not installed: `${CLAUDE_PLUGIN_ROOT}/examples/memory/`.

### 10. Install + start the watchdog

**systemd:** `bash "${CLAUDE_PLUGIN_ROOT}/bin/install-systemd.sh" watchdog`

**freebsd** (sudo): `env CLAUDE_TGBOT_CONSUMER="$PWD" sudo -E sh "${CLAUDE_PLUGIN_ROOT}/bin/install-freebsd.sh" watchdog`

### 11. Restart the bridge to pick up users.json

```bash
B="$(sh "${CLAUDE_PLUGIN_ROOT}/bin/unit-name.sh" systemd)"; systemctl --user restart "$B.service"; systemctl --user is-active "$B.service"
# freebsd:
B="$(sh "${CLAUDE_PLUGIN_ROOT}/bin/unit-name.sh" freebsd)"; sudo service "$B" restart; service "$B" status
```

### 12. Final handoff

Tell the user:

> Done: bridge + watchdog running, hooks wired, watchd watch in place, memory seeded.
>
> Next: exit this Claude session and start `claude` again here, inside tmux, so Claude Code loads the new hooks; then run `/start`. It checks the services, makes sure the `tg` watch runs, and greets you on Telegram.
>
> **Always start the session from this directory** — the `.env`, `users.json`, the hooks and the memory are all resolved against it.

Stop. The user takes over from here.
