"""ccrules — Claude Code's permission rules, its grammar and how they match: the one implementation the gate
(hooks/gate-permission.py) matches with and the hooks build rules with (hooks/permission.py always(), the gate's hints).
Stdlib only: the hooks load it by path.

Grammar: Claude Code's own validator (read in 2.1.333; rule by rule the same verdict as its /status on 41 rules).
Matching: what Claude Code does, as measured on 2.1.337 (tests/test_ccrules.py lists every case), and NEVER more: a
construct whose meaning was not measured matches nothing, so the gate asks instead of allowing. Asking where Claude
Code would allow costs a tap; allowing where it would ask is the hole.
"""
import os
import re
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


def rule_error(rule, kind):
    """Why Claude Code would skip this rule of list `kind` (allow, ask, deny), or None."""
    if not isinstance(rule, str) or not rule.strip():
        return "empty rule"
    p = _parse(rule)
    if p[0] == "malformed":
        return 'malformed: Tool or Tool(content), ending at its closing ")"'
    if p[0] == "call" and p[2] == "":
        return "empty parentheses" if p[1] else "empty parentheses with no tool name"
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
            return "MCP rules take no pattern in parentheses: mcp__server, mcp__server__tool or mcp__server__*"
        if kind == "allow" and "*" in tool and "*" in mcp:
            return "a wildcard in the server name is not allowed in allow rules"
        return None
    if not tool:
        return "empty tool name"
    if kind == "allow" and "*" in tool:
        return "a wildcard in the tool name is not allowed in allow rules (only after mcp__<server>__)"
    if "_" not in tool and tool[0] != tool[0].upper():
        return "tool names start with an uppercase letter"
    if p[0] == "call" and re.search(r"(?:^|[^\\])\\[()]", p[2]) and _count(p[2], "(") != _count(p[2], ")"):
        return 'ambiguous "\\(" or "\\)" beside an unescaped parenthesis'
    if content is not None:
        if tool == "WebSearch" and ("*" in content or "?" in content):
            return "WebSearch takes no wildcards"
        if tool == "WebFetch":
            if "://" in content or content.startswith("http"):
                return "WebFetch takes domain:<host>, not a URL"
            if not content.startswith("domain:"):
                return 'WebFetch takes "domain:<host>"'
        if tool == "Bash" and content == ":*":
            return "empty prefix before :*"
        if tool in FILE_TOOLS and ":*" in content:
            return '":*" is only for Bash prefixes: use * and ** for paths'
    return None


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


def path_covers(content, path, ctx):
    """Whether the path rule `content` (of a Read or an Edit rule) covers `path`. ctx: {cwd, project, home}."""
    if not isinstance(path, str) or not os.path.isabs(path) or "\n" in path:
        return None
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
    if "\\" in content or "\n" in text:
        return None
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


def file_rule(tool, path):
    """The rule «always» stores for a file tool's call: Read(//path) for a Read, Edit(//path) for an edit (Claude Code
    checks Write and NotebookEdit against Edit rules). None for a path a rule cannot name exactly (not absolute, or
    holding a glob character, a parenthesis, a backslash, a line break)."""
    if tool not in FAMILY or not isinstance(path, str) or not os.path.isabs(path) or re.search(r"[*?\[\]()\\\n]", path) \
            or path.endswith(" ") or os.path.normpath(path)[1:2] in ("#", "!"):
        return None
    return f"{FAMILY[tool]}(/{os.path.normpath(path)})"
