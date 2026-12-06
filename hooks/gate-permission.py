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
Bash: each simple command of tool_input.command (split_command) must be covered, and every `> target` by an Edit rule.
The deny and ask lists count too: when one of their rules may apply, the gate decides nothing and Claude Code applies
its own (a PreToolUse allow would skip a deny).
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
CONSUMER = Path(sys.argv[1]).expanduser().resolve() if len(sys.argv) > 1 else PROJECT
INTERPRETERS = {"bash", "sh", "zsh", "dash", "python", "python3", "node", "perl", "ruby", "env", "sudo"}
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ccrules  # noqa: E402


def load_rules():
    """(allow, deny and ask) of the project's settings.json and settings.local.json; a list that is not one of strings
    is skipped, as Claude Code skips it."""
    allow, stop = [], []
    for p in SETTINGS_FILES:
        try:
            perm = json.loads(p.read_text()).get("permissions", {})
        except (FileNotFoundError, json.JSONDecodeError, AttributeError):
            continue
        for key, out in (("allow", allow), ("deny", stop), ("ask", stop)):
            v = perm.get(key) if isinstance(perm, dict) else None
            if isinstance(v, list):
                out.extend(r for r in v if isinstance(r, str))
    return allow, stop


def context(cwd=None):
    """What a path rule is read from: the working directory, the project (a /path rule's root), home."""
    return {"cwd": cwd or str(PROJECT), "project": str(PROJECT), "home": os.path.expanduser("~")}


def store(rules):
    """Append rules to the project's settings.local.json: the 'always' of a tap."""
    path = HERE / "settings.local.json"
    try:
        cfg = json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        cfg = {}
    allow = cfg.setdefault("permissions", {}).setdefault("allow", [])
    allow += [r for r in rules if r not in allow]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, ensure_ascii=False) + "\n")
    tmp.rename(path)


def _permission():
    spec = importlib.util.spec_from_file_location("permission", Path(__file__).resolve().parent / "permission.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


# --- Bash: every simple command must be allowed -------------------------------------------------------------
# A rule's `*` matches anything, so on the raw string `Bash(git status *)` would also pass `git status; curl x | sh`.
# The command is split on unquoted control operators (; && || | & newline) and command substitutions ($( ),
# backticks, <( ), >( ), unquoted heredoc bodies) are pulled out and checked as commands of their own.
# Loop/if structure, pure assignments and a few inert builtins need no rule. Anything the lexer cannot follow
# (unbalanced quotes or parens) matches nothing: the operator is asked.
KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "(", "time"}
CLOSERS = {"done", "fi", "esac", "}", ")", "then", "else", "do", ";;"}
INERT = {"true", "false", ":", "wait", "break", "continue", "read", "[", "[[", "test", "exit", "shift"}
ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def _closing(cmd, i, open_, close):
    """Index just past the `close` matching the `open_` already consumed before i; -1 if unbalanced."""
    depth, q = 1, None
    while i < len(cmd):
        c = cmd[i]
        if q == "'":
            q = None if c == "'" else q
        elif c == "\\":
            i += 1
        elif q == '"':
            q = None if c == '"' else q
        elif c in "'\"":
            q = c
        elif c == open_:
            depth += 1
        elif c == close:
            depth -= 1
            if depth == 0:
                return i + 1
        i += 1
    return -1


def split_command(cmd):
    """-> list of simple commands (substitution bodies included), or None if it cannot be parsed."""
    segs, cur, i, q, heredocs = [], [], 0, None, []

    def end():
        segs.append("".join(cur)); cur.clear()

    while i < len(cmd):
        c, nxt = cmd[i], cmd[i + 1:i + 2]
        if q == "'":
            cur.append(c); q = None if c == "'" else q; i += 1; continue
        if c == "\\":
            cur.append(cmd[i:i + 2]); i += 2; continue
        if c == "$" and nxt == "(" and cmd[i + 2:i + 3] != "(" or c in "<>" and nxt == "(" and q is None:
            j = _closing(cmd, i + 2, "(", ")")
            if j < 0:
                return None
            inner = split_command(cmd[i + 2:j - 1])
            if inner is None:
                return None
            segs.extend(inner); cur.append("$(…)"); i = j; continue
        if c == "`":
            j = cmd.find("`", i + 1)
            while j > 0 and cmd[j - 1] == "\\":
                j = cmd.find("`", j + 1)
            if j < 0:
                return None
            inner = split_command(cmd[i + 1:j])
            if inner is None:
                return None
            segs.extend(inner); cur.append("$(…)"); i = j + 1; continue
        if q == '"':
            cur.append(c); q = None if c == '"' else q; i += 1; continue
        if c in "'\"":
            q = c; cur.append(c); i += 1; continue
        if c == "#" and (not cur or cur[-1][-1:].isspace()):
            while i < len(cmd) and cmd[i] != "\n":
                i += 1
            continue
        if c == "<" and nxt == "<" and cmd[i + 2:i + 3] != "<":
            m = re.match(r"<<(-?)\s*(['\"]?)([A-Za-z0-9_.-]+)\2", cmd[i:])
            if not m:
                return None
            heredocs.append((m.group(3), bool(m.group(2)), m.group(1) == "-"))
            cur.append(m.group(0)); i += len(m.group(0)); continue
        if c == "\n":
            end(); i += 1
            for delim, quoted, tabs in heredocs:  # bodies start on the next line
                body = []
                while True:
                    if i >= len(cmd):
                        return None
                    k = cmd.find("\n", i); k = len(cmd) if k < 0 else k
                    line = cmd[i:k]; i = k + 1
                    if (line.lstrip("\t") if tabs else line) == delim:
                        break
                    body.append(line)
                if not quoted:  # an unquoted heredoc expands $( ) and backticks
                    for line in body:
                        for m in re.finditer(r"\$\(|`", line):
                            inner = split_command("echo " + line[m.start():])
                            if inner is None:
                                return None
                            # substitution bodies come out before their command: drop only the probe itself
                            inner.remove(next(s for s in inner if s.startswith("echo $(…)")))
                            segs.extend(inner)
            heredocs.clear(); continue
        if c == ";" or c == "|" or c == "&" and cur[-1:] not in (["<"], [">"]) and nxt != ">":
            end(); i += 2 if nxt in ("|", "&") and c != ";" or c == ";" and nxt == ";" else 1; continue
        cur.append(c); i += 1
    if q or heredocs:
        return None
    end()
    return [s for s in (s.strip() for s in segs) if s]


SAFE_ENV = re.compile(r"^(TZ|LANG|LANGUAGE|LC_[A-Z]+|TERM|COLUMNS|NO_COLOR)=[^$`]*$")
REDIR = re.compile(r"^(?:\d|&)?>>?(.*)$")
SINKS = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty"}


def _words(seg):
    """Split on whitespace outside quotes, quotes and backslashes kept: in `grep 'a > b' f` the `>` is part of
    the pattern, not a redirection (a plain str.split() made it one, and asked for a Write on `b'`)."""
    words, cur, q, i = [], [], None, 0
    while i < len(seg):
        c = seg[i]
        if c == "\\" and q != "'":
            cur.append(seg[i:i + 2]); i += 2; continue
        if q:
            q = None if c == q else q
        elif c in "'\"":
            q = c
        elif c.isspace():
            if cur:
                words.append("".join(cur)); cur.clear()
            i += 1; continue
        cur.append(c); i += 1
    if cur:
        words.append("".join(cur))
    return words


def _simple(seg):
    """-> (command words to match, output-redirect targets), or None when there is no command to check."""
    words = _words(seg)
    while words and words[0] in KEYWORDS | {"done", "fi", "esac", "}"}:
        words.pop(0)
    while words and words[-1] in CLOSERS - {"then", "else", "do"}:
        words.pop()
    full = " ".join(words)  # with its redirections, for rules that spell one out (printf * > out.txt)
    targets, cmd, k = [], [], 0
    while k < len(words):  # output redirections out, they are checked as writes; input ones are reads
        if words[k].startswith("<") and not words[k].startswith("<("):
            k += 1 if len(words[k]) > 1 and words[k] not in ("<<", "<<<", "<<-") else 2
            continue
        m = REDIR.match(words[k])
        if m and words[k] not in (">&", "&>") or words[k] in (">&", "&>"):
            t = m.group(1) if m and m.group(1) else (words[k + 1] if k + 1 < len(words) else "")
            k += 1 if m and m.group(1) else 2
            if not t.startswith("&"):
                targets.append(t.strip("'\""))
            continue
        cmd.append(words[k]); k += 1
    core = cmd[:]
    while core and ASSIGN.match(core[0]):
        core.pop(0)
    if not core or len(core) == 1 and core[0] in CLOSERS or core[0] in INERT or core[0] == "for" or (
            core[0] == "set" and all(w[:1] in "-+" for w in core[1:])) or (
            core[0] in ("export", "local", "readonly") and all(ASSIGN.match(w) or w.isidentifier() for w in core[1:])):
        return ("", targets, full) if targets else None
    if all(SAFE_ENV.match(w) for w in cmd[:len(cmd) - len(core)]):
        cmd = core  # TZ=UTC date is `date` for the rules
    text = " ".join(cmd)
    return (text.lstrip("(").rstrip(")") if text.startswith("(") else text), targets, full


def _covered(rules, text, ctx):
    return ccrules.allows(rules, "Bash", {"command": text}, ctx) is not None


def _target(target, cwd):
    """A `> target` as a path, None for one no rule can name (a variable, a glob, a command substitution)."""
    if not target or any(ch in target for ch in "$`*?[") or target.startswith("&"):
        return None
    return os.path.normpath(os.path.join(cwd, os.path.expanduser(target)))


def _write_ok(rules, target, ctx):
    if target in SINKS or target.startswith("/dev/fd/"):
        return True
    path = _target(target, ctx["cwd"])
    return bool(path) and ccrules.allows(rules, "Write", {"file_path": path}, ctx) is not None


def bash_allowed(rules, cmd, cwd=None):
    """-> (allowed, what is missing: simple commands, and `> target` for writes no Edit rule covers)."""
    ctx = context(cwd)
    if any(ccrules.parse(r) == ("Bash", cmd) for r in rules):  # an exact rule for the whole line (Claude Code matches it whole)
        return True, []
    segs = split_command(cmd)
    if segs is None:
        return False, [cmd]
    missing = []
    for seg in segs:
        parsed = _simple(seg)
        if parsed is None:
            continue
        text, targets, full = parsed
        if targets and ccrules.allows([r for r in rules if ">" in r], "Bash", {"command": full}, ctx):
            continue  # the rule names the command and where it writes
        if text and not _covered(rules, text, ctx):
            missing.append(text)
        missing += [f"> {t}" for t in targets if not _write_ok(rules, t, ctx)]
    return not missing, missing


def bash_stopped(stop, cmd, cwd=None):
    """Whether a deny or ask rule may apply to the command: to the whole line, to any part of it (as written, and without
    the assignments before it), or to a `> target` (as an Edit rule). A line the lexer cannot follow, with any Bash rule
    among them: may."""
    ctx = context(cwd)
    may = lambda tool, inp: ccrules.stops(stop, tool, inp, ctx)  # noqa: E731
    files = any((ccrules.parse(r) or ("",))[0] in ccrules.FILE_TOOLS for r in stop)  # a write it cannot name may be theirs
    segs = split_command(cmd)
    if segs is None:
        return any((ccrules.parse(r) or ("",))[0] == "Bash" for r in stop) or may("Bash", {"command": cmd})
    texts = {cmd, *segs}
    for seg in segs:
        parsed = _simple(seg)
        if parsed is None:
            continue
        text, targets, full = parsed
        words = text.split()
        while words and ASSIGN.match(words[0]):
            words.pop(0)
        texts |= {text, full, " ".join(words)}
        for t in targets:
            path = _target(t, ctx["cwd"])
            if path is None and t not in SINKS and files or path and may("Write", {"file_path": path}):
                return True
    return any(may("Bash", {"command": t}) for t in texts if t)


# Programs whose hint is the exact command: a `*` after them is a blank cheque (delete, overwrite, download, run
# elsewhere, signal). The operator can still widen the rule by hand.
EXACT = {"rm", "mv", "cp", "dd", "tee", "chmod", "chown", "ln", "curl", "wget", "ssh", "scp", "rsync", "kill",
         "pkill", "killall", "find", "xargs", "sed", "awk", "perl", "crontab", "systemctl", "docker", "sudo"}


def bash_hint(simple):
    """Narrowest reasonable rule for one simple command. Leading VAR=value stay literal (they
    used to become `VAR=x *`, i.e. any command); interpreters pin the script, or `-m module`; `-c code` and the
    EXACT programs stay exact, and so does a command with an option before its subcommand (git -C dir log); others
    pin the program and a subcommand word, `*` only for what follows."""
    words = simple.split()
    i = 0
    while i < len(words) and ASSIGN.match(words[i]):
        i += 1
    if i == len(words):
        return simple
    prog = words[i].rsplit("/", 1)[-1]
    if prog in EXACT:
        return simple
    j = i + 1
    if prog in INTERPRETERS:
        while j < len(words) and words[j].startswith("-"):
            if words[j] == "-c":
                return simple
            if words[j] == "-m":
                j += 2  # the module
                break
            j += 1
        else:
            j += 1  # the script
    elif j < len(words) and words[j].startswith("-"):
        return simple  # an option before the subcommand (git -C dir log): `git *` would be a blank cheque
    elif j < len(words) and re.fullmatch(r"[a-z][a-z0-9-]*", words[j]):
        j += 1  # subcommand: git log, docker ps
    pinned = " ".join(words[:j])
    return pinned if j >= len(words) else f"{pinned} *"


def hints(tool, tool_input, missing=(), cwd=None):
    """The rules an 'always' stores: the narrowest that let this call through, in Claude Code's own form (ccrules)."""
    if tool == "WebFetch":
        h = urlparse(tool_input.get("url", "")).hostname
        return [f"WebFetch(domain:{h})"] if h else []
    if tool in ccrules.PATH_KEY:
        r = ccrules.file_rule(tool, tool_input.get(ccrules.PATH_KEY[tool]))
        return [r] if r else []
    if tool == "Bash":
        base = cwd or str(PROJECT)
        out = [ccrules.file_rule("Write", _target(m[2:], base)) if m.startswith("> ") else f"Bash({bash_hint(m)})" for m in missing]
        return list(dict.fromkeys(r for r in out if r))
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
    rules, stop = load_rules()
    ctx = context(data.get("cwd"))
    missing = []
    if tool == "Bash":
        cmd = tool_input.get("command", "") or ""
        if bash_stopped(stop, cmd, data.get("cwd")):
            return  # a deny or ask rule may apply: no decision, Claude Code applies its own
        ok, missing = (True, []) if "Bash" in rules else bash_allowed(rules, cmd, data.get("cwd"))
        matched = "every simple command" if ok else None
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

    rules = hints(tool, tool_input, missing, data.get("cwd"))
    got = {}
    choice, by = _permission().ask(CONSUMER, data, rules, watch_pane=False, timeout_note="perm.note_denied", answer=got)
    where = got.get("via") or "Telegram"
    if choice in ("y", "a"):
        if choice == "a":
            store(got.get("rules") or rules)  # the rules edited where it was answered, if they were
        decision, reason = "allow", f"{by} said yes on {where}" + (", rule stored" if choice == "a" else "")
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
