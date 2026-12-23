#!/usr/bin/env python3
"""PreToolUse gate — project-agnostic, symlinkable.

Fires on every tool (matcher `*` wired in the consuming project's
`.claude/settings.json`). Allow-list is the union of `permissions.allow` from
that project's `.claude/settings.json` (generic rules) and
`.claude/settings.local.json` (host-specific paths + WebFetch domains). No
match → every admin gets the request as a DM with buttons ✅ yes / ✅ always /
❌ no (permission.py's ask(), the bridge takes the tap), and the hook waits
for it: yes allows this call, always also appends the narrowest rule (shown in
the DM) to .claude/settings.local.json, no denies. No tap within
TELEGRAM_PERM_WAIT seconds: denied, the DM says so. No admin or no DM sent:
"ask", Claude Code's own prompt in the pane.

Optional argument: the consumer dir (its .env and perm/), when it is not the
project dir (default).

The hook lives in the bridge repo but is symlinkable into any consumer
project's `.claude/hooks/`. Project resolution via `$CLAUDE_PROJECT_DIR`
(set by Claude Code to the current session's cwd) — settings files come from
*there*, not from the symlink target, and so does the admin .env (unless
the consumer dir is given).

Rules: Claude Code's own, read and matched by ccrules.py, the one implementation (the hooks build their rules with it
too): what Claude Code would do, as measured, and never more. A rule whose meaning was not measured allows nothing.
Bash: each simple command of tool_input.command (as bashline.py reads it) must be covered, and every `> target` by an Edit
rule.
The deny and ask lists count too, the user's and the managed ones included: when one of their rules may apply, the gate
decides nothing and Claude Code applies its own (which it does over a hook's allow as well: measured on 2.1.357).
"""
import importlib.util
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

# Everything consumer-scoped lives in the consumer repo: settings, .env.
# Bridge ships only generic code. Project resolution via
# $CLAUDE_PROJECT_DIR (Claude Code sets it to the session cwd); fallback
# walks up from __file__ WITHOUT .resolve() so a symlinked hook still
# reports the consumer dir as its project.
_cpd = os.environ.get("CLAUDE_PROJECT_DIR")
PROJECT = Path(_cpd) if _cpd else Path(__file__).parent.parent.parent
HERE = PROJECT / ".claude"
SETTINGS_FILES = [HERE / "settings.json", HERE / "settings.local.json"]
USER_SETTINGS = Path(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude").expanduser() / "settings.json"
MANAGED = [Path(d) / "managed-settings.json" for d in ("/etc/claude-code", "/Library/Application Support/ClaudeCode")]
CONSUMER = Path(sys.argv[1]).expanduser().resolve() if len(sys.argv) > 1 else PROJECT
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bashline  # noqa: E402
import ccrules  # noqa: E402


def load_rules():
    """(allow, deny and ask, the first file that is not settings or None). Allow rules from the project's two files only;
    deny and ask also from the user's settings and the managed ones. A list that is not one of strings is skipped, as
    Claude Code skips it; a file that does not parse may deny anything, so the caller lets no rule allow."""
    allow, stop, broken = [], [], None
    for p in (*SETTINGS_FILES, USER_SETTINGS, *MANAGED, *(f for d in MANAGED for f in sorted(d.with_suffix(".d").glob("*.json")))):
        try:
            cfg = json.loads(p.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            cfg = None
        perm = cfg.get("permissions", {}) if isinstance(cfg, dict) else None
        if not isinstance(perm, dict):
            broken = broken or p
            continue
        for key, out in (("allow", allow), ("deny", stop), ("ask", stop)):
            v = perm.get(key)
            if isinstance(v, list) and (key != "allow" or p in SETTINGS_FILES):
                out.extend(r for r in v if isinstance(r, str))
                if p not in SETTINGS_FILES:  # there /x is from the file's own directory
                    out.extend(f"{m[1]}(/{p.parent}/{m[2]}" for r in v if isinstance(r, str) and (m := re.match(r"(\w+)\(/(?!/)(.*)", r)))
    return allow, stop, broken


def context(cwd=None):
    """What a path rule is read from: the working directory, the project (a /path rule's root), home."""
    return {"cwd": cwd or str(PROJECT), "project": str(PROJECT), "home": os.path.expanduser("~")}


def store(rules):
    """Append rules to the project's settings.local.json: the 'always' of a tap. -> None, or why it was not written."""
    def add(old):
        cfg = json.loads(old) if old is not None else {}
        allow = cfg.setdefault("permissions", {}).setdefault("allow", [])
        allow += [r for r in rules if r not in allow]
        return json.dumps(cfg, indent=2, ensure_ascii=False) + "\n"
    try:
        ccrules.rewrite(HERE / "settings.local.json", add)
    except (OSError, ValueError, AttributeError, TypeError) as e:  # not JSON or not settings: never start from an empty one
        return f"settings.local.json: {e}"


def _permission():
    spec = importlib.util.spec_from_file_location("permission", Path(__file__).resolve().parent / "permission.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- Bash: every simple command must be allowed -------------------------------------------------------------
# A rule's `*` matches anything, so on the raw string `Bash(git status *)` would also pass `git status; curl x | sh`.
# bashline.py reads the line: the commands it runs, substitutions included, and the files its redirections write. A line
# outside the subset it reads exactly matches nothing but an exact rule: the operator is asked.
SINKS = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"}


def _covered(rules, text, ctx):
    return ccrules.allows(rules, "Bash", {"command": text}, ctx) is not None


def _write_ok(rules, paths, ctx):
    """Whether an Edit rule covers the file, in every directory it may be in."""
    return bool(paths) and all(p in SINKS or p.startswith("/dev/fd/") or ccrules.allows(rules, "Write", {"file_path": p}, ctx)
                               for p in paths)


def bash_missing(rules, cmd, cwd=None):
    """What no rule covers: [] when the command is allowed, else a list of (the simple command, or `> target` for a write
    with no Edit rule; the narrowest rule that would cover it, or the whole line, None where neither can be written)."""
    ctx, cmd = context(cwd), cmd.strip()
    if any(ccrules.parse(r) == ("Bash", cmd) for r in rules):  # an exact rule for the whole line (Claude Code matches it whole)
        return []
    try:
        pieces = bashline.pieces(cmd, ctx["cwd"])
    except bashline.CannotFollow:
        return [(cmd, exact(cmd))]
    missing = []
    for p in pieces:
        if p.writes and ccrules.allows([r for r in rules if ">" in r], "Bash", {"command": p.full}, ctx):
            continue  # the rule names the command and where it writes
        if p.text and not _covered(rules, p.text, ctx) and not (p.inner and _covered(rules, p.inner, ctx)):
            missing.append((p.text, bash_hint(p)))
        missing += [(f"> {text}", ccrules.file_rule("Write", paths[0]) if paths and len(paths) == 1 else None)
                    for text, paths in p.writes if not _write_ok(rules, paths, ctx)]
    if any(r is None for _, r in missing):  # no rule says one of them by itself: the whole line does, unless it is that one
        r = None if any(cmd in (p.text, p.full, p.inner) for p in pieces) else exact(cmd)
        missing = [(text, r) for text, _ in missing]
    return missing


def bash_stopped(stop, cmd, cwd=None):
    """Whether a deny or ask rule may apply to the command: to the whole line, to any part of it (as written and as the
    program gets it, behind whatever runs it: sudo, xargs, an assignment), to a file it writes or names. A line
    bashline cannot follow: may, when there is any rule that could."""
    ctx = context(cwd)
    kinds = {(ccrules.parse(r) or ("",))[0] for r in stop}
    files = not kinds.isdisjoint(ccrules.FILE_TOOLS)
    if "Bash" not in kinds and not files:
        return False
    try:
        pieces = bashline.pieces(cmd, ctx["cwd"])
    except bashline.CannotFollow:
        return True
    may = lambda tool, inp: ccrules.stops(stop, tool, inp, ctx)  # noqa: E731
    if "Bash" in kinds:
        texts = {cmd}
        for p in pieces:
            if p.values and p.values[0] is None:
                return True  # it may run any program
            given = [v if v is not None else w for v, w in zip(p.values, p.words[len(p.words) - len(p.values):])]
            texts |= {p.text, p.full, *(" ".join(ws[k:]) for ws in (p.words, given) for k in range(len(ws)))}
        if any(may("Bash", {"command": t}) for t in texts if t):
            return True
    return files and any(paths is None or any(may("Write", {"file_path": f}) for f in paths)
                         for p in pieces for paths in (p.reads, *(w for _, w in p.writes)))


# What «always» may open with a `*`: programs that, whatever their arguments, only read, print or compute: no file
# written, no other program run, nothing sent. Missing here, each for an option of its own: sort (-o), uniq (its second
# operand), find (-exec), sed (w), awk (system), rg (--pre), xxd and tree (-o), file (-C), date (-s), git log, diff and
# show (--output). Any other command is stored as it is; the operator can still widen a rule by hand.
READS = {"ls", "cat", "head", "tail", "wc", "stat", "readlink", "realpath", "basename", "dirname", "echo", "printf", "cut", "tr",
         "nl", "od", "tac", "rev", "paste", "join", "comm", "cmp", "diff", "cksum", "md5sum", "sha1sum", "sha256sum", "sha512sum",
         "base64", "seq", "sleep", "df", "du", "ps", "pgrep", "uptime", "free", "id", "uname", "nproc", "jq", "grep", "egrep",
         "fgrep", "which", "command -v", "git status", "git rev-parse", "git ls-files", "git ls-tree", "git show-ref",
         "git describe", "git merge-base"}
INTERPRETERS = {"bash", "sh", "zsh", "dash", "python", "python3", "node", "perl", "ruby"}


def exact(command):
    """The rule for this command and no other; None where a rule cannot say it: a `*` in it would match anything, and with
    a backslash or a line break Claude Code was not seen to match."""
    r = f"Bash({command})"
    return r if not re.search(r"[*\\\n]", command) and ccrules.parse(r) == ("Bash", command) else None


def bash_hint(p):
    """The narrowest reasonable rule for one simple command: a `*` for the arguments of a program in READS, and for those
    of a script an interpreter runs (python3 script.py *); else the command itself, or None when what it runs is not all
    in its text ($x, *.txt, code on the standard input). A wrapper (timeout, nice…) is left out: the rule is of what it runs."""
    words, fixed = p.words[p.wrapped:], p.fixed[p.wrapped:]
    for n in (1, 2):
        head = " ".join(words[:n])
        if len(words) >= n and all(fixed[:n]) and (head in READS or n == 2 and words[0] in INTERPRETERS and words[1][0] != "-"):
            return exact(head) and f"Bash({head} *)"
    if words[0] in INTERPRETERS and all(w[0] == "-" and w not in ("-V", "--version") for w in words[1:]) or words[0] == "xargs":
        return None  # what it runs comes from elsewhere
    return exact(" ".join(words)) if all(fixed) else None


def hints(tool, tool_input, missing=()):
    """The rules an 'always' stores: the narrowest that let this call through, in Claude Code's own form (ccrules)."""
    if tool == "WebFetch":
        h = urlparse(tool_input.get("url", "")).hostname
        return [f"WebFetch(domain:{h})"] if h else []
    if tool in ccrules.PATH_KEY:
        r = ccrules.file_rule(tool, tool_input.get(ccrules.PATH_KEY[tool]))
        return [r] if r else []
    if tool == "Bash":
        rules = dict.fromkeys(r for _, r in missing)
        return [] if None in rules else list(rules)
    if tool == "Skill":
        n = tool_input.get("skill")
        return [f"Skill({n})"] if n else []
    return [tool]


def main():
    try:
        data = json.load(sys.stdin)
    except Exception:
        sys.exit(0)
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input", {}) or {}
    rules, stop, broken = load_rules()
    if broken:
        rules = []
    ctx = context(data.get("cwd"))
    missing = []
    if tool == "Bash":
        cmd = tool_input.get("command", "") or ""
        if bash_stopped(stop, cmd, data.get("cwd")):
            return  # a deny or ask rule may apply: no decision, Claude Code applies its own
        missing = [] if "Bash" in rules else bash_missing(rules, cmd, data.get("cwd"))
        matched = "every simple command" if not missing else None
    else:
        if ccrules.stops(stop, tool, tool_input, ctx):
            return  # a deny or ask rule may apply: no decision, Claude Code applies its own
        matched = ccrules.allows(rules, tool, tool_input, ctx)
    if matched:
        print(json.dumps({
            "hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "allow",
                "permissionDecisionReason": f"matched rule: {matched}",
            }
        }))
        return

    rules = [] if broken else hints(tool, tool_input, missing)
    got = {}
    telegram = _permission()
    choice, by = telegram.ask(CONSUMER, data, rules, watch_pane=False, timeout_note="perm.note_denied", answer=got,
                              no_always=("perm.broken", {"file": str(broken)}) if broken else ("perm.no_always", {}))
    where = got.get("via") or "Telegram"
    if choice in ("y", "a"):
        decision, reason = "allow", f"{by} said yes on {where}"
        if choice == "a":
            why = store(got.get("rules") or rules)  # the rules edited where it was answered, if they were
            reason += f", rule NOT stored: {why}" if why else ", rule stored"
            if why:
                telegram.tell(CONSUMER, "perm.not_stored", why=why)
    elif choice == "n":
        decision, reason = "deny", f"{by} said no on {where}"
    elif by == "timeout":
        decision = "deny"
        reason = f"{tool} not in allow list and nobody answered on Telegram in time: do not retry on your own, ask"
    else:
        # No Telegram path (bridge-maintenance session, bot down, or no
        # admins). Fall back to CC's native interactive prompt rather than
        # denying silently with a misleading message.
        decision = "ask"
        reason = f"{tool} not in allow list — no Telegram operator configured, prompt locally"
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
            "permissionDecisionReason": reason,
        }
    }))


if __name__ == "__main__":
    main()
