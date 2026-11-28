#!/usr/bin/env python3
"""permission.py — Claude Code PermissionRequest hook: the permission dialog also goes to Telegram.

When Claude Code is about to ask for a permission, every admin of the consumer gets a DM from the
agent's bot with the request and buttons: ✅ yes (this once), ✅ always (also store a rule, shown in the
message, in .claude/settings.local.json), ❌ no (labels in strings.py, TELEGRAM_LANG). The rule is narrower than the one Claude Code suggests (a
prefix, `git push:*`): built like gate-permission.py's hints, program and subcommand for a harmless
command (`git log *`), the exact command where a `*` is a blank cheque (rm, curl, ssh, sed, systemctl…),
the exact file, the exact domain. The bridge (bot.py) writes the tap to <consumer>/perm/<id>.answer;
this hook waits for it and answers Claude Code, so the agent goes on with nobody at its pane.
The dialog stays in the pane meanwhile (Claude Code runs the hook alongside it, measured 2026-11-27), and
whichever answers first decides. Claude Code does not stop the hook when the pane answers, so the hook
watches the pane itself: dialog gone = decided there, the DM says so. No tap within TELEGRAM_PERM_WAIT
seconds (consumer .env, default 300), no admin, or no DM sent: the hook says nothing, the pane decides.

Wire it in the agent's .claude/settings.json; the timeout must outlast the wait:
    "PermissionRequest": [{"hooks": [{"type": "command", "timeout": 600,
        "command": "python3 /path/to/claude-tgbot/hooks/permission.py /path/to/consumer"}]}]
"""
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import strings  # noqa: E402

TG_SEND = ROOT / "bin" / "tg-send"
POLL = 1.0
SHOW = 1500  # characters of a command or an input shown in the DM
DIALOG = re.compile(r"Do you want to .*\?")  # Claude Code's permission dialog, at the bottom of the pane
GONE = 3  # polls without the dialog, once seen, before the pane counts as having decided


def main() -> None:
    consumer = Path(sys.argv[1]).expanduser().resolve()
    hook = json.load(sys.stdin)
    rules = always(hook)
    choice, by = ask(consumer, hook, [_rule(r) for r in rules], watch_pane=True, timeout_note="perm.note_pane")
    if choice is None:
        return  # no decision: the pane decides
    if choice == "n":
        decision = {"behavior": "deny", "message": texts(consumer)("perm.said_no", by=by)}
    else:
        decision = {"behavior": "allow"}
        if choice == "a" and rules:
            decision["updatedPermissions"] = [{"type": "addRules", "behavior": "allow",
                                               "destination": "localSettings", "rules": rules}]
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


def _admins(users: Path) -> list[str]:
    """The admins in the bridge's users.json, the only list of who reaches the agent."""
    try:
        return [uid for uid, u in json.loads(users.read_text()).items() if u.get("role") == "admin"]
    except (OSError, ValueError):
        return []


def texts(consumer: Path):
    """strings.py in the consumer's language: TELEGRAM_LANG in its .env, else in the environment."""
    return strings.using(_env(consumer / ".env").get("TELEGRAM_LANG") or os.environ.get("TELEGRAM_LANG"))


def ask(consumer: Path, hook: dict, shown: list[str], watch_pane: bool, timeout_note: str) -> tuple[str | None, str]:
    """DM every admin the request with the buttons and wait for a tap: ("y" | "a" | "n", who) or (None, why)
    with why "nodm" (no admin, or nothing left), "pane" (decided in the pane) or "timeout". timeout_note is
    the strings.py key of what a timeout means. Shared with gate-permission.py, which has no dialog to
    watch: watch_pane=False."""
    env = _env(consumer / ".env")
    t = texts(consumer)
    admins = _admins(consumer / "users.json")
    if not admins:
        return None, "nodm"
    pid = secrets.token_hex(8)
    perm = consumer / "perm"
    perm.mkdir(mode=0o700, exist_ok=True)
    pending, answer = perm / f"{pid}.json", perm / f"{pid}.answer"
    pending.write_text(json.dumps({"tool": hook.get("tool_name"), "at": time.time()}))
    text = describe(hook, shown, t)
    row = [{"text": t("perm.y"), "callback_data": f"perm:{pid}:y"}]
    if shown:
        row.append({"text": t("perm.a"), "callback_data": f"perm:{pid}:a"})
    row.append({"text": t("perm.n"), "callback_data": f"perm:{pid}:n"})
    sent = {a: m for a in admins if (m := _send(consumer, a, text, "--keyboard", json.dumps([row])))}
    deadline = time.time() + float(env.get("TELEGRAM_PERM_WAIT") or 300)
    pane = _pane(Path(os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd") or ".")) if watch_pane else None
    seen = gone = 0
    while sent and not answer.exists() and time.time() < deadline and gone < GONE:
        time.sleep(POLL)
        if pane:
            up = _dialog(pane)
            seen, gone = (1, 0) if up else (seen, gone + seen)
    pending.unlink(missing_ok=True)  # from here a late tap is told the request has expired
    if not sent:
        return None, "nodm"
    if not answer.exists():
        why = "pane" if gone >= GONE else "timeout"
        note = t("perm.pane_decided") if why == "pane" else t("perm.no_answer", note=t(timeout_note))
        for a, m in sent.items():
            _send(consumer, a, f"{text}\n\n→ {note}", "--edit", m)
        return None, why
    got = json.loads(answer.read_text())
    answer.unlink()
    choice, by = got.get("choice"), got.get("by") or "?"
    label = t(f"perm.{choice}") if choice in ("y", "a", "n") else "?"
    for a, m in sent.items():
        if a != str(got.get("chat")):  # the bridge already marked the copy that was tapped
            _send(consumer, a, f"{text}\n\n→ {label} ({by})", "--edit", m)
    return choice, by


def always(hook: dict) -> list[dict]:
    """The rules 'always' stores, as Claude Code's {toolName, ruleContent}. Claude Code's own suggestions only
    for a tool this does not know (MCP, Skill…)."""
    tool = hook.get("tool_name") or ""
    inp = hook.get("tool_input") or {}
    if tool == "Bash" and inp.get("command"):
        gate = _gate()
        cmd = inp["command"]
        segs = gate.split_command(cmd)
        if segs is None:  # the lexer cannot follow it: only the exact string
            return [{"toolName": "Bash", "ruleContent": cmd}]
        texts = [p[0] for p in map(gate._simple, segs) if p and p[0]]
        return [{"toolName": "Bash", "ruleContent": r} for r in dict.fromkeys(map(gate.bash_hint, texts))]
    if tool == "WebFetch" and inp.get("url"):
        from urllib.parse import urlparse
        host = urlparse(inp["url"]).hostname
        return [{"toolName": "WebFetch", "ruleContent": f"domain:{host}"}] if host else []
    if tool in ("Read", "Edit", "Write", "NotebookEdit") and inp.get("file_path", "").startswith("/"):
        return [{"toolName": tool, "ruleContent": "/" + inp["file_path"]}]  # //abs: a single / is relative to the settings file
    if tool == "Skill" and inp.get("skill"):
        return [{"toolName": "Skill", "ruleContent": inp["skill"]}]
    return [r for s in hook.get("permission_suggestions") or [] if s.get("type") == "addRules"
            and s.get("behavior") == "allow" for r in s.get("rules") or []]


def _gate():
    spec = importlib.util.spec_from_file_location("gate_permission", Path(__file__).resolve().parent / "gate-permission.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def describe(hook: dict, shown: list[str], t) -> str:
    """The DM: who asks, what, and what 'always' would store."""
    agent = Path(os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd") or ".").resolve().name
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
    lines = [t("perm.asks", agent=agent, tool=tool), what]
    if shown:
        lines.append(t("perm.always_is", rules=_cut(" + ".join(shown), 600)))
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
