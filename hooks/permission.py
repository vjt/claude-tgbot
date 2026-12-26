#!/usr/bin/env python3
"""permission.py — Claude Code PermissionRequest hook: the permission dialog also goes to Telegram.

When Claude Code is about to ask for a permission, every admin of the consumer gets a DM from the
agent's bot with the request and buttons: ✅ yes (this once), ✅ always (also store a rule, shown in the
message, in .claude/settings.local.json), ❌ no (labels in strings.py, TELEGRAM_LANG). The rule is narrower than the one Claude Code suggests (a
prefix, `git push:*`): gate-permission.py's hints, the exact command, with a `*` only for a program that is harmless
whatever it is given (`grep *`) and for a script's arguments, the exact file (ccrules.file_rule: Edit for a Write or a
NotebookEdit, the rule Claude Code checks them against), the exact domain. No «always» where no rule can say just that. The bridge (bot.py) writes the tap to <consumer>/perm/<id>.answer;
this hook waits for it and answers Claude Code, so the agent goes on with nobody at its pane.
The dialog stays in the pane meanwhile (Claude Code runs the hook alongside it, measured 2026-11-27), and
whichever answers first decides. Claude Code does not stop the hook when the pane answers, so the hook
watches the pane itself: dialog gone = decided there, the DM says so. No tap within TELEGRAM_PERM_WAIT
seconds (consumer .env, default 300), no admin, or no DM sent: the hook says nothing, the pane decides.

The message with the buttons fits one Telegram message and always says what is asked; when it is too long for that, the
whole of it goes first as a file and the message says how much it left out. The files of a request, shared with the
bridge and open to any other answerer, are permfiles.py's.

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
import ccrules  # noqa: E402
import permfiles  # noqa: E402
import strings  # noqa: E402

TG_SEND = ROOT / "bin" / "tg-send"
POLL = 1.0
MESSAGE = 4096  # what Telegram takes in a message, in UTF-16 units; what is asked gets what these leave of it
DESC, RULES, NOTE = 300, 600, 900  # the description (the agent's words), the rules, how it ended (written under it later)
VIA = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,31}")  # an answer's `via`, as the DM shows it
DIALOG = re.compile(r"Do you want to .*\?")  # Claude Code's permission dialog, at the bottom of the pane
GONE = 3  # polls without the dialog, once seen, before the pane counts as having decided


def main() -> None:
    consumer = Path(sys.argv[1]).expanduser().resolve()
    hook = json.load(sys.stdin)
    rules = always(hook)
    got: dict = {}
    choice, by = ask(consumer, hook, [_rule(r) for r in rules], watch_pane=True, timeout_note="perm.note_pane", answer=got)
    if choice is None:
        return  # no decision: the pane decides
    t = texts(consumer)
    if choice == "n":
        via = got.get("via")
        decision = {"behavior": "deny", "message": t("perm.said_no_via", by=by, via=via) if via else t("perm.said_no", by=by)}
    else:
        decision = {"behavior": "allow"}
        if choice == "a" and got.get("rules"):
            rules = [_unrule(r) for r in got["rules"]]  # edited where it was answered
        if choice == "a" and rules:
            decision["updatedPermissions"] = [{"type": "addRules", "behavior": "allow",
                                               "destination": "localSettings", "rules": rules}]
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": decision}}))


def _admins(users: Path) -> list[str]:
    """The admins in the bridge's users.json, the only list of who reaches the agent, without who is turned off."""
    try:
        return [uid for uid, u in json.loads(users.read_text()).items() if u.get("role") == "admin" and not u.get("off")]
    except (OSError, ValueError):
        return []


def texts(consumer: Path):
    """strings.py in the consumer's language: TELEGRAM_LANG in its .env, else in the environment."""
    return strings.using(_env(consumer / ".env").get("TELEGRAM_LANG") or os.environ.get("TELEGRAM_LANG"))


def ask(consumer: Path, hook: dict, shown: list[str], watch_pane: bool, timeout_note: str,
        answer: dict | None = None, no_always: tuple[str, dict] = ("perm.no_always", {})) -> tuple[str | None, str]:
    """DM every admin the request with the buttons and wait for a tap: ("y" | "a" | "n", who) or (None, why)
    with why "nodm" (no admin, or nothing left), "pane" (decided in the pane) or "timeout". timeout_note is
    the strings.py key of what a timeout means. Shared with gate-permission.py, which has no dialog to
    watch: watch_pane=False. `answer`, a dict when given, gets the answer's checked extras: `via` (answered
    elsewhere than Telegram) and `rules` (the «always» rules, edited there). no_always: the strings.py key, and its
    fields, of why there is no rule to store, when `shown` is empty."""
    env = _env(consumer / ".env")
    t = texts(consumer)
    admins = _admins(consumer / "users.json")
    if not admins:
        return None, "nodm"
    pid = secrets.token_hex(8)
    perm = consumer / "perm"
    perm.mkdir(mode=0o700, exist_ok=True)
    permfiles.sweep(perm)
    deadline = time.time() + float(env.get("TELEGRAM_PERM_WAIT") or 300)
    what, desc = _what(hook)
    held = permfiles.ask(perm, pid, {"tool": hook.get("tool_name"), "at": time.time(), "agent": _agent(hook), "what": what, "desc": desc,
                                     "rules": shown, "kind": "dialog" if watch_pane else "gate", "until": int(deadline)})
    text, whole = describe(hook, shown, t, no_always)
    row = [{"text": t("perm.y"), "callback_data": f"perm:{pid}:y"}]
    if shown:
        row.append({"text": t("perm.a"), "callback_data": f"perm:{pid}:a"})
    row.append({"text": t("perm.n"), "callback_data": f"perm:{pid}:n"})
    full = perm / f"{pid}.txt"
    if whole:
        full.write_text(whole, errors="replace")
    # not without the file: nobody is asked to approve what they are not shown
    sent = {a: m for a in admins if (not whole or _send(consumer, a, "", "--document", str(full)))
            and (m := _send(consumer, a, text, "--keyboard", json.dumps([row])))}
    full.unlink(missing_ok=True)
    pane = _pane(Path(os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd") or ".")) if watch_pane else None
    seen = gone = 0
    while sent and not permfiles.answered(perm, pid) and time.time() < deadline and gone < GONE:
        time.sleep(POLL)
        if pane:
            up = _dialog(pane)
            seen, gone = (1, 0) if up else (seen, gone + seen)
    # from here a late tap is told the request has expired; one that came in just now still counts
    got = permfiles.answer(perm, pid, {"choice": None})
    (perm / f"{pid}.json").unlink()
    os.close(held)
    if not sent:
        return None, "nodm"
    if not got:
        why = "pane" if gone >= GONE else "timeout"
        note = t("perm.pane_decided") if why == "pane" else t("perm.no_answer", note=t(timeout_note))
        permfiles.done(perm, pid, {"choice": None, "by": None, "where": why, "rules": None, "at": time.time()})
        for a, m in sent.items():
            _send(consumer, a, f"{text}\n\n→ {note}", "--edit", m)
        return None, why
    choice, by = got.get("choice"), got.get("by") or "?"
    via = got.get("via") if isinstance(got.get("via"), str) and VIA.fullmatch(got["via"]) else None
    rules = got.get("rules") if choice == "a" and _rules_ok(got.get("rules")) else None
    if answer is not None:
        answer.update(via=via, rules=rules)
    permfiles.done(perm, pid, {"choice": choice, "by": by, "where": via or "telegram", "rules": rules or (shown if choice == "a" else None),
                               "at": time.time()})
    label = t(f"perm.{choice}") if choice in ("y", "a", "n") else "?"
    note = f"{label} ({t('perm.by_via', by=by, via=via) if via else by})"
    if rules and rules != shown:
        note += f" · {t('perm.always_is', rules=_cut(' + '.join(rules), RULES))}"
    for a, m in sent.items():
        if a != str(got.get("chat")):  # the bridge already marked the copy that was tapped
            _send(consumer, a, f"{text}\n\n→ {note}", "--edit", m)
    return choice, by


def tell(consumer: Path, key: str, **fields) -> None:
    """A line to every admin."""
    for a in _admins(consumer / "users.json"):
        _send(consumer, a, texts(consumer)(key, **fields))


def _rules_ok(rules) -> bool:
    return (isinstance(rules, list) and 0 < len(rules) <= 10
            and all(isinstance(r, str) and r.strip() and len(r) <= 1000 and "\n" not in r for r in rules))


def always(hook: dict) -> list[dict]:
    """The rules 'always' stores, as Claude Code's {toolName, ruleContent}. Claude Code's own suggestions only
    for a tool this does not know (MCP, Skill…)."""
    tool = hook.get("tool_name") or ""
    inp = hook.get("tool_input") or {}
    if tool == "Bash" and inp.get("command"):
        gate = _gate()
        return [_unrule(r) for r in gate.hints(tool, inp, gate.bash_missing([], inp["command"], hook.get("cwd")))]
    if tool == "WebFetch" and inp.get("url"):
        from urllib.parse import urlparse
        host = urlparse(inp["url"]).hostname
        return [{"toolName": "WebFetch", "ruleContent": f"domain:{host}"}] if host else []
    if tool in ccrules.PATH_KEY and (r := ccrules.file_rule(tool, inp.get(ccrules.PATH_KEY[tool]))):
        return [_unrule(r)]  # Read(//path), or Edit(//path) for Write and NotebookEdit: the rule Claude Code checks (ccrules)
    if tool == "Skill" and inp.get("skill"):
        return [{"toolName": "Skill", "ruleContent": inp["skill"]}]
    return [r for s in hook.get("permission_suggestions") or [] if s.get("type") == "addRules"
            and s.get("behavior") == "allow" for r in s.get("rules") or []]


def _gate():
    spec = importlib.util.spec_from_file_location("gate_permission", Path(__file__).resolve().parent / "gate-permission.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def describe(hook: dict, shown: list[str], t, no_always: tuple[str, dict]) -> tuple[str, str | None]:
    """The DM: who asks, what, and what 'always' would store; and the whole of it when the DM leaves some out, else None."""
    head = t("perm.asks", agent=_agent(hook), tool=hook.get("tool_name") or "?")
    what, desc = _what(hook)
    rules = " + ".join(shown)
    always = lambda r: t("perm.always_is", rules=r) if shown else t(no_always[0], **no_always[1])  # noqa: E731
    lines = [f"({_cut(desc, DESC)})"] if desc else []
    lines.append(always(_cut(rules, RULES)))
    room = MESSAGE - NOTE - _units("\n".join([head, "", *lines]))
    text = "\n".join([head, _cut(what, room), *lines])
    whole = "\n".join([head, what, *([f"({desc})"] if desc else []), always(rules)])
    if text == whole:
        return text, None
    note = t("perm.cut")
    return "\n".join([head, _cut(what, room - _units(note) - 1), *lines, note]), whole


def _agent(hook: dict) -> str:
    return Path(os.environ.get("CLAUDE_PROJECT_DIR") or hook.get("cwd") or ".").resolve().name


def _what(hook: dict) -> tuple[str, str]:
    """What is asked, all of it: a command (and its description), a path and what is written there, a URL, else the input."""
    tool = hook.get("tool_name") or "?"
    inp = hook.get("tool_input") or {}
    if tool == "Bash":
        return inp.get("command") or "", inp.get("description") or ""
    key = ccrules.PATH_KEY.get(tool, "url")
    if not inp.get(key):
        return json.dumps(inp, ensure_ascii=False, indent=1), ""
    return "\n".join([inp[key], *(f"{k}:\n{v}" if isinstance(v, str) else f"{k}: {json.dumps(v, ensure_ascii=False)}"
                                  for k, v in inp.items() if k != key)]), ""


def _rule(r: dict) -> str:
    return f"{r.get('toolName')}({r['ruleContent']})" if r.get("ruleContent") else str(r.get("toolName"))


def _unrule(s: str) -> dict:
    """A rule as written, Tool or Tool(content), as Claude Code's {toolName, ruleContent}."""
    i = s.find("(")
    if i > 0 and s.endswith(")"):
        return {"toolName": s[:i], "ruleContent": s[i + 1:-1]}
    return {"toolName": s}


def _units(s: str) -> int:
    """The length of a text as Telegram counts it."""
    return len(s.encode("utf-16-le", "replace")) // 2


def _cut(s: str, n: int) -> str:
    """The text in at most `n` units; a cut says how many characters are missing."""
    if _units(s) <= n:
        return s
    keep = s.encode("utf-16-le", "replace")[:2 * (n - 20)].decode("utf-16-le", "ignore")
    return f"{keep}… (+{len(s) - len(keep)})"


def _send(consumer: Path, chat: str, text: str, *extra: str) -> str | None:
    """The message id of what tg-send sent or edited, None if nothing left."""
    try:
        r = subprocess.run([sys.executable, str(TG_SEND), "--env", str(consumer / ".env"), "--chat", chat, *extra],
                           input=text.encode(errors="replace"), capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    ids = [ln.split("=", 1)[1] for ln in r.stdout.decode().split() if ln.startswith("id=")]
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
