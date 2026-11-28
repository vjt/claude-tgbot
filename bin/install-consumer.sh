#!/bin/sh
# Wire the consumer dir ($PWD) to this plugin: hooks, skills, settings, watchd watch, .gitignore.
# Idempotent; /tgbot-update reruns it to point the hook links at the plugin version now installed.
#
#   .claude/hooks/{gate-permission,permission,turn}.py  symlinks into $PLUGIN/hooks (always refreshed)
#   .claude/skills/{start,close}/SKILL.md               copied once, then the consumer's to edit
#   .claude/settings.json                               from rc-templates/settings.json.tmpl if missing;
#                                                       if present, the hooks it does not wire are listed
#   .claude/watchd.json                                 the "tg" watch, added if there is none
#   .gitignore                                          the bridge's runtime files, added if missing
#
# Usage: install-consumer.sh   (from the consumer dir)

set -eu
PLUGIN="$(cd "$(dirname "$0")/.." && pwd)"
CONSUMER="$PWD"

mkdir -p .claude/hooks .claude/skills/start .claude/skills/close
for h in gate-permission permission turn; do
  ln -sfn "$PLUGIN/hooks/$h.py" ".claude/hooks/$h.py"
done
echo "hooks linked: .claude/hooks/ -> $PLUGIN/hooks/"
for s in start close; do
  [ -e ".claude/skills/$s/SKILL.md" ] || { cp "$PLUGIN/skills/$s/SKILL.md" ".claude/skills/$s/SKILL.md"; echo "skill: $s"; }
done

if [ ! -e .claude/settings.json ]; then
  cp "$PLUGIN/rc-templates/settings.json.tmpl" .claude/settings.json
  echo "settings: .claude/settings.json from the template"
else
  for h in gate-permission permission turn; do
    grep -qF "hooks/$h.py" .claude/settings.json ||
      echo "NOT WIRED in .claude/settings.json: $h.py (see $PLUGIN/rc-templates/settings.json.tmpl)"
  done
fi

python3 - "$CONSUMER" <<'EOF'
import json, shlex, sys
from pathlib import Path

consumer = sys.argv[1]
path = Path(".claude/watchd.json")
cfg = json.loads(path.read_text()) if path.exists() else {}
if any(w.get("name") == "tg" for w in cfg.get("watches", [])):
    print("watchd: a 'tg' watch is already in .claude/watchd.json, left as it is")
    sys.exit()
log = shlex.quote(f"{consumer}/bot.stdout.log")
cfg.setdefault("watches", []).append({
    "name": "tg",
    "command": f"tail -F -n0 {log} | grep --line-buffered -E "
               "'^(MSG|DOCUMENT|PHOTO|VOICE|COMMAND|CALLBACK|IDENTIFY|ERROR|FATAL) '",
    "seen": ["python3", f"{consumer}/.claude/hooks/turn.py", "--seen", consumer],
})
tmp = path.with_suffix(".tmp")
tmp.write_text(json.dumps(cfg, indent=2) + "\n")
tmp.rename(path)
print("watchd: 'tg' watch added to .claude/watchd.json")
EOF

touch .gitignore
for p in .env users.json chats.json perm/ busy.json reacted.json inbox/ bot.log bot.stdout.log \
         aup_watchdog.log bot.pid aup_watchdog.pid; do
  grep -qxF "$p" .gitignore || { echo "$p" >> .gitignore; echo "gitignore: $p"; }
done
