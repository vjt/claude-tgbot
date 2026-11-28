---
description: Point an installed claude-tgbot consumer at the plugin version now installed — units, hook links, dependencies, memory seed — and restart its services.
---

# /tgbot-update

Run this **after** updating the plugin itself with Claude Code: `/plugin update claude-tgbot` (or from the `/plugin` menu). Never `git pull` inside the plugin's directory: Claude Code manages it, and each version lives in its own directory, so the consumer's units and hook links must be moved to the new one — that is what this command does.

The plugin's directory is `${CLAUDE_PLUGIN_ROOT}`: Claude Code fills it in in the commands below. If it reaches the shell empty, **stop** and ask the user where the plugin is — never guess the path. If the consumer was installed with `CLAUDE_TGBOT_NAME=<name>`, put it in front of every command below too.

## Steps

### 1. Verify consumer shape

```bash
test -f .env && test -f users.json && test -L .claude/hooks/gate-permission.py || echo "no consumer here: run /tgbot-install first"
readlink .claude/hooks/gate-permission.py
```

Abort if the first line printed. The link shows the plugin version the consumer uses now; if it already points into `${CLAUDE_PLUGIN_ROOT}`, ask the user whether they ran `/plugin update` first.

### 2. Dependencies

```bash
~/.venv-tgbot/bin/pip install --quiet -r "${CLAUDE_PLUGIN_ROOT}/requirements.txt"
```

### 3. Re-render the units against this version, restart them

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/detect-platform.sh"
```

- **systemd:** `bash "${CLAUDE_PLUGIN_ROOT}/bin/install-systemd.sh" --render-only bot watchdog`
- **freebsd:** `env CLAUDE_TGBOT_CONSUMER="$PWD" sudo -E sh "${CLAUDE_PLUGIN_ROOT}/bin/install-freebsd.sh" --render-only bot watchdog`

`--render-only` rewrites the unit files and restarts the services that are running, without enabling anything (that was done at install).

### 4. Hook links, skills, watch, .gitignore

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/install-consumer.sh"
```

Re-points `.claude/hooks/*.py` at this version. It never overwrites the consumer's skills, settings or watchd watch; if it prints `NOT WIRED …`, offer to merge the missing hook blocks from `${CLAUDE_PLUGIN_ROOT}/rc-templates/settings.json.tmpl` as in `/tgbot-install` step 8. A new version of the `start` / `close` skills is in `${CLAUDE_PLUGIN_ROOT}/skills/`: offer the user a diff against `.claude/skills/`.

### 5. Memory seed refresh

```bash
sh "${CLAUDE_PLUGIN_ROOT}/bin/install-memory.sh" "$PWD"
```

Idempotent — adds any new seed files the update introduced, never overwrites existing memories.

### 6. Verify

```bash
B="$(sh "${CLAUDE_PLUGIN_ROOT}/bin/unit-name.sh" systemd)"; systemctl --user is-active "$B.service" "$B-watchdog.service"
# freebsd:
B="$(sh "${CLAUDE_PLUGIN_ROOT}/bin/unit-name.sh" freebsd)"; service "$B" status; service "${B}_watchdog" status
tail -5 bot.stdout.log
```

Both active, `READY` and no fresh `ERROR` / `FATAL` in the log → done. Tell the user that hook changes take effect in a new Claude session.
