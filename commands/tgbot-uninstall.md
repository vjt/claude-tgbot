---
description: Remove a claude-tgbot consumer's services, hook links, skills and watch. Preserves .env, users, groups and memory unless the user opts to wipe.
---

# /tgbot-uninstall

Tear down a claude-tgbot install for the current consumer at `$PWD`. Leaves data (`.env`, `users.json`, `chats.json`, attachments in `inbox/`, memory, logs) intact by default — the user can wipe explicitly.

The plugin's directory is `${CLAUDE_PLUGIN_ROOT}`: Claude Code fills it in in the commands below. If the consumer was installed with `CLAUDE_TGBOT_NAME=<name>`, put it in front of the `unit-name.sh` calls too.

## Steps

### 1. Confirm

Use `AskUserQuestion`:

- "Uninstall claude-tgbot from `$PWD`? This stops and removes its services, the hook links, the skills and the `tg` watch."
- Options: `yes, proceed` / `no, abort`

Abort on no.

### 2. Stop and remove the services

**systemd:**

```bash
B="$(sh "${CLAUDE_PLUGIN_ROOT}/bin/unit-name.sh" systemd)"
systemctl --user disable --now "$B.service" "$B-watchdog.service"
rm -f ~/.config/systemd/user/"$B.service" ~/.config/systemd/user/"$B-watchdog.service"
systemctl --user daemon-reload
```

**freebsd** (sudo):

```bash
B="$(sh "${CLAUDE_PLUGIN_ROOT}/bin/unit-name.sh" freebsd)"
sudo service "$B" stop; sudo service "${B}_watchdog" stop
sudo sysrc -x "${B}_enable" "${B}_watchdog_enable"
sudo rm -f "/usr/local/etc/rc.d/$B" "/usr/local/etc/rc.d/${B}_watchdog"
```

### 3. Remove the consumer's .claude/ bits

```bash
rm -f .claude/hooks/gate-permission.py .claude/hooks/permission.py .claude/hooks/turn.py
rm -f .claude/skills/start/SKILL.md .claude/skills/close/SKILL.md
rmdir .claude/skills/start .claude/skills/close .claude/skills .claude/hooks 2>/dev/null || true
python3 - <<'EOF'
import json
from pathlib import Path
p = Path(".claude/watchd.json")
if p.exists():
    cfg = json.loads(p.read_text())
    cfg["watches"] = [w for w in cfg.get("watches", []) if w.get("name") != "tg"]
    p.write_text(json.dumps(cfg, indent=2) + "\n")
    print("removed the tg watch")
EOF
```

Leaves `.claude/settings.json`: its hook entries now point at missing files, and **a missing hook file fails every tool call**. Tell the user to remove the `gate-permission.py`, `permission.py` and `turn.py` entries from it (offer to do it, read-modify-write) before the next Claude session in this directory.

### 4. Ask about data wipe

Use `AskUserQuestion`:

- "Also wipe the bridge's data here: `.env` (bot token), `users.json`, `chats.json`, `perm/`, `busy.json`, `reacted.json`, `inbox/`, the logs and pidfiles?"
- Options: `yes, wipe` / `no, keep`

If yes:

```bash
rm -f .env users.json chats.json busy.json reacted.json bot.log bot.stdout.log aup_watchdog.log bot.pid aup_watchdog.pid
rm -rf inbox/ perm/
```

`scrub_prompt.txt`, if there is one, is the user's: leave it.

### 5. Ask about memory wipe

Use `AskUserQuestion`:

- "Also wipe the seeded memory at `~/.claude/projects/<encoded-cwd>/memory/`? User-written memories will be lost."
- Options: `yes, wipe seed files only` / `yes, wipe entire memory dir` / `no, keep`

Behavior:
- wipe seed files only → delete the files listed in `${CLAUDE_PLUGIN_ROOT}/memory-seed/` (not `MEMORY.md`) and their index lines in `MEMORY.md`, leave anything else
- wipe entire memory dir → `rm -rf` the whole dir
- keep → no-op

### 6. venv

Don't touch `~/.venv-tgbot` — other consumers on this host may share it. Tell the user they can `rm -rf ~/.venv-tgbot` if no other consumer uses it.

### 7. Done

Tell the user:

> Uninstalled. Services stopped and removed, hook links and `tg` watch gone.
> Kept (unless you opted to wipe): `.env`, `users.json`, `chats.json`, logs, `inbox/`, memory.
> To remove the plugin itself: `/plugin uninstall claude-tgbot`.
