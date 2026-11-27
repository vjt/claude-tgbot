#!/usr/bin/env python3
"""permission.py — Claude Code PermissionRequest hook: the permission dialog also goes to Telegram.

When Claude Code is about to ask for a permission, every admin of the consumer gets a DM from the
agent's bot with the request and buttons: ✅ sì (this once), ✅ sempre (also store the rule Claude Code
suggests, shown in the message), ❌ no. The bridge (bot.py) writes the tap to <consumer>/perm/<id>.answer;
this hook waits for it and answers Claude Code, so the agent goes on with nobody at its pane.
The dialog stays in the pane meanwhile (Claude Code runs the hook alongside it, measured 2026-11-27), and
whichever answers first decides. Claude Code does not stop the hook when the pane answers, so the hook
watches the pane itself: dialog gone = decided there, the DM says so. No tap within TELEGRAM_PERM_WAIT
seconds (consumer .env, default 300), no admin, or no DM sent: the hook says nothing, the pane decides.

Wire it in the agent's .claude/settings.json; the timeout must outlast the wait:
    "PermissionRequest": [{"hooks": [{"type": "command", "timeout": 600,
        "command": "python3 ~/code/claude-tgbot/hooks/permission.py /path/to/consumer"}]}]
"""
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

TG_SEND = Path(__file__).resolve().parent.parent / "bin" / "tg-send"
POLL = 1.0
SHOW = 1500  # characters of a command or an input shown in the DM
DIALOG = re.compile(r"Do you want to .*\?")  # Claude Code's permission dialog, at the bottom of the pane
GONE = 3  # polls without the dialog, once seen, before the pane counts as having decided


def main() -> None:
    consumer = Path(sys.argv[1]).expanduser().resolve()
    hook = json.load(sys.stdin)
    env = _env(consumer / ".env")
    admins = [a.strip() for a in env.get("TELEGRAM_ADMIN_USER_IDS", "").split(",") if a.strip()]
    if not admins:
        return
    suggestions = hook.get("permission_suggestions") or []
    pid = secrets.token_hex(8)
    perm = consumer / "perm"
    perm.mkdir(mode=0o700, exist_ok=True)
    pending, answer = perm / f"{pid}.json", perm / f"{pid}.answer"
    pending.write_text(json.dumps({"tool": hook.get("tool_name"), "at": time.time()}))
    text = describe(hook, suggestions)
    row = [{"text": "✅ sì", "callback_data": f"perm:{pid}:y"}]
    if suggestions:
        row.append({"text": "✅ sempre", "callback_data": f"perm:{pid}:a"})
    row.append({"text": "❌ no", "callback_data": f"perm:{pid}:n"})
    sent = {a: m for a in admins if (m := _send(consumer, a, text, "--keyboard", json.dumps([row])))}
    deadline = time.time() + float(env.get("TELEGRAM_PERM_WAIT") or 300)
    pane = _pane(Path(os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd") or "."))
    seen = gone = 0
    while sent and not answer.exists() and time.time() < deadline and gone < GONE:
        time.sleep(POLL)
        if pane:
            up = _dialog(pane)
            seen, gone = (1, 0) if up else (seen, gone + seen)
    pending.unlink(missing_ok=True)  # from here a late tap is told the request has expired
    if not answer.exists():
        note = "🖥 deciso nel pane" if gone >= GONE else "⌛ nessuna risposta: si decide nel pane"
        for a, m in sent.items():
            _send(consumer, a, f"{text}\n\n→ {note}", "--edit", m)
        return
    got = json.loads(answer.read_text())
    answer.unlink()
    choice, by = got.get("choice"), got.get("by") or "?"
    label = {"y": "✅ sì", "a": "✅ sempre", "n": "❌ no"}.get(choice, "?")
    for a, m in sent.items():
        if a != str(got.get("chat")):  # the bridge already marked the copy that was tapped
            _send(consumer, a, f"{text}\n\n→ {label} ({by})", "--edit", m)
    if choice == "n":
        decision = {"behavior": "deny", "message": f"{by} ha detto no su Telegram"}
    else:
        decision = {"behavior": "allow"}
        if choice == "a" and suggestions:
            decision["updatedPermissions"] = suggestions
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


def describe(hook: dict, suggestions: list) -> str:
    """The DM: who asks, what, and what 'sempre' would store."""
    agent = Path(hook.get("cwd") or ".").resolve().name
    tool = hook.get("tool_name") or "?"
    inp = hook.get("tool_input") or {}
    if tool == "Bash":
        what = _cut(inp.get("command") or "") + (f"\n({inp['description']})" if inp.get("description") else "")
    elif inp.get("file_path"):
        what = inp["file_path"]
    elif inp.get("url"):
        what = inp["url"]
    else:
        what = _cut(json.dumps(inp, ensure_ascii=False))
    lines = [f"🔐 {agent} chiede il permesso: {tool}", what]
    rules = [_rule(r) for s in suggestions if s.get("type") == "addRules" for r in s.get("rules") or []]
    if rules:
        lines.append("sempre = " + ", ".join(rules) + f" in {suggestions[0].get('destination', '?')}")
    elif suggestions:
        lines.append("sempre = " + _cut(json.dumps(suggestions, ensure_ascii=False), 300))
    return "\n".join(lines)


def _rule(r: dict) -> str:
    return f"{r.get('toolName')}({r['ruleContent']})" if r.get("ruleContent") else str(r.get("toolName"))


def _cut(s: str, n: int = SHOW) -> str:
    return s if len(s) <= n else s[:n] + "…"


def _send(consumer: Path, chat: str, text: str, *extra: str) -> str | None:
    """The message id of what tg-send sent or edited, None if nothing left."""
    try:
        r = subprocess.run([sys.executable, str(TG_SEND), "--env", str(consumer / ".env"), "--chat", chat, *extra],
                           input=text, text=True, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    ids = [ln.split("=", 1)[1] for ln in r.stdout.split() if ln.startswith("id=")]
    return ids[-1] if ids else None


def _pane(project: Path) -> str | None:
    """The tmux pane running this claude: exact project dir, like the bridge's /stop."""
    try:
        out = subprocess.run(["tmux", "list-panes", "-a", "-F",
                              "#{pane_id}\t#{pane_current_command}\t#{pane_current_path}"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        pane, cmd, cwd = (line.split("\t") + ["", ""])[:3]
        if cmd == "claude" and cwd and Path(cwd).resolve() == project.resolve():
            return pane
    return None


def _dialog(pane: str) -> bool:
    try:
        screen = subprocess.run(["tmux", "capture-pane", "-p", "-t", pane],
                                capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return True  # unreadable: never conclude the pane decided
    return bool(DIALOG.search("\n".join(screen.rstrip().splitlines()[-30:])))


def _env(path: Path) -> dict:
    out = {}
    try:
        for raw in path.read_text().splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass  # no decision: the dialog stays to the pane
