"""ccrules — Claude Code's permission rules, its grammar and how they match: the one implementation the gate
(hooks/gate-permission.py) matches with and the hooks build rules with (hooks/permission.py always(), the gate's hints);
and how a file that holds them is written (rewrite()).
Stdlib only: the hooks load it by path.

Grammar: Claude Code's own validator (read in 2.1.333; rule by rule the same verdict as its /status on 41 rules).
Matching: what Claude Code does, as measured on 2.1.337 (tests/test_ccrules.py lists every case), and NEVER more: a
construct whose meaning was not measured matches nothing, so the gate asks instead of allowing. Asking where Claude
Code would allow costs a tap; allowing where it would ask is the hole.
"""
import fcntl
import os
import re
import tempfile
from urllib.parse import urlparse

FILE_TOOLS = ("Read", "Write", "Edit", "Glob", "NotebookRead", "NotebookEdit", "Cd")


def _escaped(s, i):
    n = 0
    while i - 1 - n >= 0 and s[i - 1 - n] == "\\":
        n += 1
    return n % 2 == 1


def _unescaped(s, c, last=False):
    for i in (range(len(s) - 1, -1, -1) if last else range(len(s))):
        if s[i] == c and not _escaped(s, i):
            return i
    return -1


def _parse(rule):
    """("bare",), ("malformed",) or ("call", tool, raw content)."""
    if "(" not in rule and ")" not in rule:
        return ("bare",)
    t, n = _unescaped(rule, "("), _unescaped(rule, ")", last=True)
    if t == -1 and n == -1:
        return ("bare",)
    if t == -1 or n <= t or n != len(rule) - 1 or re.search(r"[()]", rule[:t]):
        return ("malformed",)
    return ("call", rule[:t], rule[t + 1:n])


def _count(s, c):
    return sum(1 for i, x in enumerate(s) if x == c and not _escaped(s, i))


def parse(rule):
    """(tool, content) as Claude Code reads a rule: content None for the whole tool (`Bash`, `Bash(*)`), the escapes
    \\( \\) \\\\ undone; None for a rule it rejects."""
    if not isinstance(rule, str) or rule_error(rule, "deny"):
        return None
    p = _parse(rule)
    if p[0] != "call" or not p[1]:
        return rule, None
    if p[2] == "*":
        return p[1], None
    return p[1], p[2].replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")


def _error(rule, kind):
    """(code, message) of why Claude Code would skip this rule of list `kind` (allow, ask, deny), or None."""
    if not isinstance(rule, str) or not rule.strip():
        return "empty", "empty rule"
    p = _parse(rule)
    if p[0] == "malformed":
        return "malformed", 'malformed: Tool or Tool(content), ending at its closing ")"'
    if p[0] == "call" and p[2] == "":
        return ("empty_parens", "empty parentheses") if p[1] else ("empty_parens_no_tool", "empty parentheses with no tool name")
    if p[0] != "call" or not p[1]:
        tool, content = rule, None
    elif p[2] == "*":
        tool, content = p[1], None
    else:
        tool, content = p[1], p[2].replace("\\(", "(").replace("\\)", ")").replace("\\\\", "\\")
    mcp = None
    if tool.startswith("mcp__"):
        n = tool.find("__", 5)
        mcp = (tool[5:] or None) if n == -1 else None if n == 5 else tool[5:n]
    if mcp:
        if p[0] == "call":
            return "mcp_pattern", "MCP rules take no pattern in parentheses: mcp__server, mcp__server__tool or mcp__server__*"
        if kind == "allow" and "*" in tool and "*" in mcp:
            return "mcp_server_wildcard", "a wildcard in the server name is not allowed in allow rules"
        return None
    if not tool:
        return "empty_tool", "empty tool name"
    if kind == "allow" and "*" in tool:
        return "tool_wildcard", "a wildcard in the tool name is not allowed in allow rules (only after mcp__<server>__)"
    if "_" not in tool and tool[0] != tool[0].upper():
        return "lowercase_tool", "tool names start with an uppercase letter"
    if p[0] == "call" and re.search(r"(?:^|[^\\])\\[()]", p[2]) and _count(p[2], "(") != _count(p[2], ")"):
        return "ambiguous_escape", 'ambiguous "\\(" or "\\)" beside an unescaped parenthesis'
    if content is not None:
        if tool == "WebSearch" and ("*" in content or "?" in content):
            return "websearch_wildcard", "WebSearch takes no wildcards"
        if tool == "WebFetch":
            if "://" in content or content.startswith("http"):
                return "webfetch_url", "WebFetch takes domain:<host>, not a URL"
            if not content.startswith("domain:"):
                return "webfetch_domain", 'WebFetch takes "domain:<host>"'
        if tool == "Bash" and content == ":*":
            return "bash_empty_prefix", "empty prefix before :*"
        if tool in FILE_TOOLS and ":*" in content:
            return "path_prefix", '":*" is only for Bash prefixes: use * and ** for paths'
    return None


def rule_error(rule, kind):
    """Why Claude Code would skip this rule of list `kind` (allow, ask, deny), or None."""
    e = _error(rule, kind)
    return e[1] if e else None


# Claude Code's validator also warns of rules that match more, or less, than they seem (read in 2.1.333, as its warnings)
def _star_in(s):
    return any(c == "*" and not _escaped(s, i) for i, c in enumerate(s))


def _shell_op(t):
    return re.match(r"^(?:[|&;<>]|\d+[<>])", t) is not None


def _star_before(e):
    """A Bash allow rule whose * comes before the rest of the command: the command it then approves any option for."""
    if e.endswith(":*"):
        return None
    n = e.split()
    if len(n) < 3 or _star_in(n[0]):
        return None
    seen = False
    for w in n[1:]:
        if _shell_op(w):
            return None
        if _star_in(w):
            seen = True
        elif not w.startswith("-"):
            return n[0] if seen else None
    return None


def _star_in_var(e):
    """A Bash allow rule with a * in a variable's value (VAR=a* cmd): the command it may then approve later in the line."""
    if e.endswith(":*"):
        return None
    n = e.split()
    r = next((i for i, w in enumerate(n) if not re.match(r"^[A-Za-z_]\w*\+?=", w)), -1)
    if r == -1 or _shell_op(n[r]) or not any(_star_in(w) for w in n[:r]):
        return None
    m = re.match(r"^[^*]+", n[r])
    return m.group(0) if m else None


def _warning(rule, kind):
    """(code, message, args) of what Claude Code's validator warns of a valid rule, or None."""
    p = parse(rule)
    if not p or p[1] is None:
        return None
    tool, content = p
    if tool == "Bash":
        if kind == "allow":
            v = _star_in_var(content)
            if v is not None:
                return "bash_star_in_var", f"a * in a variable's value spans spaces too: it may approve another command with {v} later on", {"cmd": v}
            b = _star_before(content)
            if b is not None:
                return ("bash_star_before", "a * before the rest of the command approves any option there"
                        + (" (for git, -c and --exec-path run commands)" if b == "git" else ""), {"cmd": b})
        m = re.match(r"^(.+):\*$", content)
        if m and _star_in(m.group(1).rstrip()):
            return "bash_star_and_prefix", "a * with the final :* is read literally: it almost certainly never matches", {}
        if not m and ":*" in content:
            return "bash_prefix_not_last", ":* not at the end works as a * (the : is literal)", {}
    as_ = "Edit" if tool in ("Write", "NotebookEdit", "MultiEdit") else "Read" if tool == "Glob" else None
    if as_ and ":*" not in content:
        return "file_rule_unread", f"{tool}(…) does not count in file checks: {as_}(…) does", {"tool": tool, "as": as_}
    return None


def check(rule, kind):
    """What Claude Code says of a rule of list `kind`: {error, warning (codes, None), message, args}."""
    e = _error(rule, kind)
    if e:
        return {"error": e[0], "warning": None, "message": e[1], "args": {}}
    w = _warning(rule, kind)
    return {"error": None, "warning": w[0] if w else None, "message": w[1] if w else None, "args": w[2] if w else {}}


def show(rule):
    """A rule as a page shows it: {tool, pattern} (an mcp__ rule as tool mcp and the rest, the pattern as written)."""
    p = _parse(rule) if isinstance(rule, str) else ("malformed",)
    if p[0] == "call" and p[1]:
        return {"tool": p[1], "pattern": p[2]}
    if isinstance(rule, str) and rule.startswith("mcp__"):
        return {"tool": "mcp", "pattern": rule[5:]}
    return {"tool": rule if isinstance(rule, str) else "", "pattern": ""}


# ---- matching
# match() says whether a rule applies to a call: True, False, or None when that is not known (a form or a case whose
# meaning Claude Code was not seen to give). An allow rule counts only when True; a deny or an ask rule whenever it is not
# False. So an unknown never allows, and never hides a deny. Measured on Claude Code 2.1.337 (deny rules: a match is
# refused with no dialog), every case in tests/test_ccrules.py:
#   paths      //x from the root, ~/x from home, /x from the PROJECT (not the filesystem root: Edit(/zz/**) covered
#              <project>/zz/x.txt and not /zz), x and ./x from the working directory, a pattern with no / at any depth
#              under it (*.zz covered <project>/d/x.zz, not one outside). gitignore globs: ** any depth, * ? [ab] within
#              a name (//A/*.txt did not cover A/s/x.txt), //A/a/** not A/ab/x. The path is normalized (A/a/../ab/y.txt
#              was not covered by //A/a/**). A directory that matches covers what is in it (//A/a/* covered A/a/s/x.txt):
#              seen for deny only, so here None. Through a link: not measured, so allows() wants the path and where it
#              leads both covered, and stops() either.
#   file tools Read rules for Read; Edit(…) rules for Edit, Write and NotebookEdit; Write(…) rules for nothing, allow or
#              deny. A bare rule is its tool's only: bare Write allowed Write, bare Edit did not.
#   Bash       * any characters, spaces and / included; a final " *" and ":*" end at a word (ls * covers ls and ls -l,
#              not lsblk; echo x:* not echo xy); ? and [ab] literal; a part of a compound command is checked alone,
#              and the whole string too (an exact rule for a && b matched it); TZ=UTC before a command is dropped.
PATH_KEY = {"Read": "file_path", "Edit": "file_path", "Write": "file_path", "NotebookEdit": "notebook_path"}
FAMILY = {"Read": "Read", "Edit": "Edit", "Write": "Edit", "NotebookEdit": "Edit"}  # the rules a file tool is checked against


def _glob(pat):
    """A path glob as Claude Code reads it (gitignore), as a regex; None for what was not measured (a backslash, a
    trailing /, a [:class:], a [ with no ] or holding a /)."""
    if not pat or "\\" in pat or pat.endswith("/") or "[:" in pat or pat[0] in "#!" or pat.endswith(" "):
        return None  # gitignore: # a comment, ! a negation, a trailing space dropped
    out, i = [], 0
    while i < len(pat):
        if pat.startswith("**/", i) and (i == 0 or pat[i - 1] == "/"):
            out.append("(?:[^/]+/)*"); i += 3
        elif pat.startswith("/**", i) and i + 3 == len(pat):
            out.append("/[^\n]+"); i += 3
        elif pat[i] == "*":
            while i < len(pat) and pat[i] == "*":
                i += 1
            out.append("[^/\n]*")
        elif pat[i] == "?":
            out.append("[^/\n]"); i += 1
        elif pat[i] == "[":
            j = i + 1 + (pat[i + 1:i + 2] in ("!", "^"))
            k = pat.find("]", j + 1)
            if k == -1 or "/" in pat[i:k] or "[" in pat[i + 1:k]:
                return None
            body = "".join("-" if c == "-" else re.escape(c) for c in pat[j:k])
            out.append(f"(?![/\n])[^{body}]" if j > i + 1 else f"[{body}]"); i = k + 1
        else:
            out.append(re.escape(pat[i])); i += 1
    return "".join(out)


ANY = "\ue000"  # a character no rule holds: only a wildcard covers it


def path_covers(content, path, ctx):
    """Whether the path rule `content` (of a Read or an Edit rule) covers `path`. ctx: {cwd, project, home}."""
    if not isinstance(path, str) or not os.path.isabs(path):
        return None
    if "\n" in path:  # not measured: whether a wildcard covers it; nothing else can
        return None if path_covers(content, path.replace("\n", ANY), ctx) is not False else False
    if content.startswith("//"):
        root, pat, anywhere = "/", content[2:], False
    elif content.startswith("~/"):
        root, pat, anywhere = ctx["home"], content[2:], False
    elif content.startswith("~"):
        return None
    elif content.startswith("/"):
        root, pat, anywhere = ctx["project"], content[1:], False
    else:
        if os.path.normpath(ctx["cwd"]) != os.path.normpath(ctx["project"]):
            return None  # from the working directory or the project? measured only where they are the same
        pat = content[2:] if content.startswith("./") else content
        root, anywhere = ctx["cwd"], not content.startswith("./") and "/" not in pat
    try:
        rx = re.compile(_glob(pat) or "")
    except re.error:  # [z-a]
        return None
    if not rx.pattern:
        return None
    return _covers(rx, anywhere, root, os.path.normpath(path))


def _covers(rx, anywhere, root, path):
    rel = os.path.relpath(path, os.path.normpath(root))
    if rel in (".", "..") or rel.startswith("../"):
        return False
    parts = rel.split("/")
    if rx.fullmatch(parts[-1] if anywhere else rel):
        return True
    # a directory it is in matching: Claude Code covered it so for a deny; unknown for an allow
    return None if any(rx.fullmatch(parts[k - 1] if anywhere else "/".join(parts[:k])) for k in range(1, len(parts))) else False


def _bash_covers(content, text):
    """Whether the Bash rule `content` covers the command `text` (one simple command, or a whole command line)."""
    if "\\" in content:
        return None
    if "\n" in text:  # not measured: whether a wildcard covers it, or a space; nothing else can
        return None if any(_bash_covers(content, text.replace("\n", c)) is not False for c in (" ", ANY)) else False
    if content.endswith(":*"):
        p = content[:-2]
        if "*" in p:
            return None
        return text == p or text.startswith(p + " ")
    if ":*" in content:
        return None
    if "*" not in content:
        return text == content
    head, tail = (content[:-2], "(?: [^\n]*)?") if content.endswith(" *") else (content, "")
    rx = "[^\n]*".join(re.escape(part) for part in head.split("*")) + tail
    return re.fullmatch(rx, text) is not None


def _domain_covers(content, url):
    if not content.startswith("domain:"):
        return False
    want = content[7:]
    try:
        host = urlparse(url).hostname if isinstance(url, str) else None
    except ValueError:
        return None
    if not host:
        return None
    if "*" in want:
        return None  # domain:*.x: not measured
    if host == want:
        return True
    return None if host.endswith("." + want) else False  # a subdomain: not measured


def match(rule, tool, inp, ctx):
    """Whether Claude Code's `rule` applies to a call of `tool` with input `inp`: True, False or None (not known). For
    Bash, inp["command"] is the text to check: a simple command, or the whole line."""
    p = parse(rule)
    if p is None:
        return False  # a rule Claude Code skips
    rtool, content = p
    fam = FAMILY.get(tool)
    if rtool.startswith("mcp__") and tool.startswith("mcp__") and rtool != tool:
        n = rtool.find("__", 5)
        prefix = rtool[:-1] if rtool.endswith("__*") else rtool + "__" if n == -1 else None
        return None if prefix and tool.startswith(prefix) else False  # mcp__server, mcp__server__*: not measured
    if content is None:
        if rtool == tool:
            return True
        # another file tool's bare rule on a file tool (bare Edit on a Write: no for an allow; a deny not seen)
        return None if (fam or tool in ("Glob", "Grep")) and rtool in FILE_TOOLS else False
    if fam:
        if rtool == fam:
            return path_covers(content, inp.get(PATH_KEY[tool]), ctx)
        if rtool == "Write" or rtool not in FILE_TOOLS:
            return False  # Write(…) is never read (allow or deny); another tool's rule
        # a Read rule on an edit, an Edit rule on a Read, NotebookEdit(…): not measured, so only where its path is
        return False if path_covers(content, inp.get(PATH_KEY[tool]), ctx) is False else None
    if rtool != tool:
        if tool in ("Glob", "Grep") and rtool == "Read":
            return None  # Read rules on Glob and Grep: not measured
        return False
    if tool == "Bash":
        return _bash_covers(content, inp.get("command"))
    if tool == "WebFetch":
        return _domain_covers(content, inp.get("url"))
    if tool == "Skill":
        return True if content == inp.get("skill") else None if "*" in content or ":" in content else False
    return None  # a content rule of another tool (Agent(Explore), …): not measured


def _calls(tool, inp):
    """The call as rules are checked for it: a file tool's for its path as written (normalized) and where its links lead,
    any other once."""
    key = PATH_KEY.get(tool)
    path = inp.get(key) if key else None
    if not isinstance(path, str) or not os.path.isabs(path):
        return [inp]
    return [{**inp, key: p} for p in dict.fromkeys((os.path.normpath(path), os.path.realpath(path)))]


def allows(rules, tool, inp, ctx):
    """The allow rule that surely applies (for a file through a link: the path and where it leads, each covered by some
    rule), else None."""
    found = None
    for call in _calls(tool, inp):
        hit = next((r for r in rules if match(r, tool, call, ctx) is True), None)
        if hit is None:
            return None
        found = found or hit
    return found


def stops(rules, tool, inp, ctx):
    """Whether a deny or ask rule may apply (to the path, or to where it leads)."""
    return any(match(r, tool, call, ctx) is not False for call in _calls(tool, inp) for r in rules)


def within(edited, proposed):
    """Whether the rule `edited` allows nothing more than `proposed` (a permission request's «always», edited): True, or
    None when that cannot be shown (the page then says it is broader). The edited rule's text is read as a call of the
    proposed one: a Bash pattern as a command, an //absolute pattern as a path."""
    if edited == proposed:
        return True
    e, p = parse(edited), parse(proposed)
    if not e or not p or e[0] != p[0]:
        return None
    if p[1] is None:
        return True  # the proposed rule is the whole tool
    if e[1] is None:
        return None
    tool, ec, pc = e[0], e[1], p[1]
    if tool == "Bash":
        return True if _bash_covers(pc, ec) is True else None
    if tool in ("Read", "Edit") and ec.startswith("//") and pc.startswith("//"):
        root = {"cwd": "/", "project": "/", "home": "/"}
        return True if path_covers(pc, "/" + ec[2:].rstrip("/"), root) is True else None
    return None


def file_rule(tool, path):
    """The rule «always» stores for a file tool's call: Read(//path) for a Read, Edit(//path) for an edit (Claude Code
    checks Write and NotebookEdit against Edit rules). None for a path a rule cannot name exactly (not absolute, or
    holding a glob character, a parenthesis, a backslash, a line break)."""
    if tool not in FAMILY or not isinstance(path, str) or not os.path.isabs(path) or re.search(r"[*?\[\]()\\\n]", path) \
            or path.endswith(" ") or os.path.normpath(path)[1:2] in ("#", "!"):
        return None
    return f"{FAMILY[tool]}(/{os.path.normpath(path)})"


# ---- writing
def rewrite(path, change):
    """Replace a settings file, a Path: change(its bytes, None when there is none) gives the new text, or None to leave it.
    On the file as it is now, whole or not at all, one writer at a time: every program of ours that writes it holds an
    flock on its directory (a lock on the file would be on the one the rename replaces). Claude Code writes it too and
    takes no lock: when the file changed meanwhile, again from the new one. Raises OSError; ValueError for a link, and
    whatever `change` raises: nothing written."""
    lock = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        while True:
            if path.is_symlink():
                raise ValueError(f"{path.name} is a link")
            old = path.read_bytes() if path.exists() else None
            text = change(old)
            if text is None:
                return
            fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
            try:
                with os.fdopen(fd, "w") as f:
                    f.write(text)
                    f.flush()
                    os.fchmod(fd, 0o644 if old is None else path.stat().st_mode & 0o777)
                    os.fsync(fd)
                if (path.read_bytes() if path.exists() else None) == old:
                    os.replace(tmp, path)
                    return
            finally:
                if os.path.exists(tmp):
                    os.unlink(tmp)
    finally:
        os.close(lock)
