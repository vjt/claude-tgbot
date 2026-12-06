#!/usr/bin/env python3
"""ccrules.py against Claude Code itself. MEASURED holds what Claude Code 2.1.337 did with each rule (a throwaway session,
the rule as a deny: refused = it applies; allow probes where marked): ccrules may answer None (not known) but never the
opposite of Claude Code, and where it claims to know it must agree. NEGATIVE are the cases that must never allow (a path
next to the rule's, a .. or a link out of it, a word that only starts like the rule's…). GRAMMAR is the 41-rule corpus
whose verdicts matched Claude Code's /status rule by rule (pavarotti web/test/rules.json).
usage: python3 tests/test_ccrules.py   (stdlib only)"""
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import ccrules  # noqa: E402

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    ok += bool(cond)
    fail += not cond
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(extra)}", flush=True)


tmp = Path(tempfile.mkdtemp(prefix="ccrules-"))
A, P, H = tmp / "abs", tmp / "proj", tmp / "home"
for d in (A / "a" / "s", A / "ab", A / "r", A / "rr", A / "nb", A / "secret", P / "zz", P / "sub", P / "d", H):
    d.mkdir(parents=True, exist_ok=True)
CTX = {"cwd": str(P), "project": str(P), "home": str(H)}
W = lambda p: ("Write", {"file_path": str(p)})  # noqa: E731
B = lambda c: ("Bash", {"command": c})  # noqa: E731

# (rule, call, what Claude Code did: True applied / False did not, what ccrules answers)
MEASURED = [
    (f"Edit(/{A}/a/**)", W(A / "a/x.txt"), True, True),
    (f"Edit(/{A}/a/**)", W(A / "ab/x.txt"), False, False),
    (f"Edit(/{A}/a/**)", W(A / "a/s/t/x.txt"), True, True),
    (f"Edit(/{A}/a/*)", W(A / "a/s/x.txt"), True, None),  # a directory matching covers it: seen for a deny only
    (f"Edit(/{A}/a/*)", W(A / "a/x.txt"), True, True),
    (f"Write(/{A}/a/**)", W(A / "a/x.txt"), False, False),  # Write(…) never read: deny, and allow (the next Write asked)
    (f"Edit({A}/a/**)", W(A / "a/x.txt"), False, False),  # one slash: from the project, not the root
    ("Edit(/zz/**)", W(P / "zz/x.txt"), True, True),
    ("Edit(/zz/**)", W(P / ".claude/zz/x.txt"), False, False),
    ("Edit(sub/**)", W(P / "sub/x.txt"), True, True),
    ("Edit(./sub2/**)", W(P / "sub2/x.txt"), True, True),
    ("Edit(*.zz)", W(P / "d/x.zz"), True, True),
    ("Edit(*.zz)", W(A / "x.zz"), False, False),
    (f"Edit(/{A}/*.txt)", W(A / "s/x.txt"), False, False),
    (f"Edit(/{A}/q?.txt)", W(A / "qa.txt"), True, True),
    (f"Edit(/{A}/c[ab].txt)", W(A / "ca.txt"), True, True),
    ("Edit(~/.cache/voce-probe/**)", W(H / ".cache/voce-probe/x.txt"), True, True),
    (f"Edit(/{A}/a/**)", ("Write", {"file_path": f"{A}/a/../ab/y.txt"}), False, False),
    (f"Edit(/{A}/nb/**)", ("NotebookEdit", {"notebook_path": str(A / "nb/n.ipynb")}), True, True),
    (f"Read(/{A}/r/**)", ("Read", {"file_path": str(A / "r/x.txt")}), True, True),
    (f"Read(/{A}/r/**)", ("Read", {"file_path": str(A / "rr/x.txt")}), False, False),
    ("Write", W(A / "w2/x.txt"), True, True),  # an allow: bare Write let the Write through
    ("Edit", W(A / "w3/x.txt"), False, None),  # an allow: bare Edit did not (a deny not seen)
    ("Bash(echo zz-[ab])", B("echo zz-a"), False, False),
    ("Bash(echo zz?)", B("echo zzq"), False, False),
    ("Bash(ls *)", B("lsblk --version"), False, False),
    ("Bash(ls *)", B("ls"), True, True),
    ("Bash(echo zz-pre:*)", B("echo zz-pre"), True, True),
    ("Bash(echo zz-pre:*)", B("echo zz-prex"), False, False),
    ("Bash(echo zz-pre:*)", B("echo zz-pre more"), True, True),
    ("Bash(echo zz-c)", B("echo zz-c"), True, True),  # a part of `true && echo zz-c`
    ("Bash(echo zz-d*)", B("echo zz-d/x y"), True, True),
    ("Bash(echo zz-e *)", B("echo zz-ex"), False, False),
    ("Bash(echo zz-f && echo zz-g)", B("echo zz-f && echo zz-g"), True, True),  # the whole line
    ("Bash(echo zz-h)", B("echo zz-h"), True, True),  # `TZ=UTC echo zz-h`, the assignment dropped
]
for rule, (tool, inp), cc, ours in MEASURED:
    got = ccrules.match(rule, tool, inp, CTX)
    what = f"{rule.replace(str(tmp), '<t>')} on {tool} {str(inp).replace(str(tmp), '<t>')}"
    check(f"measured: {what}: Claude Code {cc}, ours {got}", got is ours and got is not (not cc), (cc, ours, got))

# never allow where Claude Code would not; a deny never hidden
link = A / "a" / "link"
os.symlink(A / "secret", link)
NEGATIVE = [
    ("//a/** is not //ab/…", f"Edit(/{A}/a/**)", W(A / "ab/x.txt"), False),
    ("a .. out of the rule", f"Read(/{A}/a/**)", ("Read", {"file_path": f"{A}/a/../secret/k"}), False),
    ("a .. out of the root", f"Read(/{A}/a/**)", ("Read", {"file_path": f"{A}/a/../../../etc/shadow"}), False),
    ("a link out of the rule: the path as written is in it (allows() checks where it leads)", f"Edit(/{A}/a/**)", W(link / "k"), True),
    ("the rule's own directory is not in it", f"Edit(/{A}/a/**)", W(A / "a"), False),
    ("* does not cross a / for an allow", f"Edit(/{A}/a/*)", W(A / "a/s/x"), None),
    ("a relative path is no path", f"Edit(/{A}/a/**)", ("Write", {"file_path": "a/x"}), None),
    ("no path", f"Edit(/{A}/a/**)", ("Write", {}), None),
    ("a Read rule allows no write", f"Read(/{A}/**)", W(A / "a/x"), None),
    ("a Read rule outside its path: no", f"Read(/{A}/r/**)", W(A / "a/x"), False),
    ("an Edit rule allows no read", f"Edit(/{A}/**)", ("Read", {"file_path": str(A / "a/x")}), None),
    ("a Write rule allows nothing", f"Write(/{A}/**)", W(A / "a/x"), False),
    ("a relative rule, the working directory elsewhere", "Edit(sub/**)", W(P / "sub/x"), None),
    ("a backslash: not known", f"Edit(/{A}/a\\*)", W(A / "a*"), None),
    ("a trailing /: not known", f"Edit(/{A}/a/)", W(A / "a/x"), None),
    ("a [:class:]: not known", f"Edit(/{A}/[[:alpha:]])", W(A / "b"), None),
    ("a leading #: not known", "Edit(#x)", W(P / "#x"), None),
    ("a leading !: not known", "Edit(!x)", W(P / "x"), None),
    ("an invalid [z-a]: not known", f"Edit(/{A}/[z-a])", W(A / "b"), None),
    ("Bash: a longer word", "Bash(git *)", B("gitx status"), False),
    ("Bash: a longer word after :*", "Bash(git status:*)", B("git statusx"), False),
    ("Bash: ? is literal", "Bash(rm ?)", B("rm x"), False),
    ("Bash: [ ] literal", "Bash(rm [ab])", B("rm a"), False),
    ("Bash: an exact rule, more after it", "Bash(git status)", B("git status; rm -rf x"), False),
    ("Bash: a line break", "Bash(echo *)", B("echo a\nrm -rf x"), None),
    ("Bash: * and :* together: not known", "Bash(git *:*)", B("git log"), None),
    ("mcp: another server with the same start", "mcp__srv", ("mcp__srv2__x", {}), False),
    ("mcp: a server's tool from mcp__srv: not known", "mcp__srv", ("mcp__srv__x", {}), None),
    ("mcp: a tool's rule, another tool", "mcp__srv__a", ("mcp__srv__b", {}), False),
    ("WebFetch: a host ending like it", "WebFetch(domain:example.com)", ("WebFetch", {"url": "https://evilexample.com/"}), False),
    ("WebFetch: the domain inside another", "WebFetch(domain:example.com)", ("WebFetch", {"url": "https://example.com.evil.net/"}), False),
    ("WebFetch: a user@ in front", "WebFetch(domain:example.com)", ("WebFetch", {"url": "https://example.com@evil.net/"}), False),
    ("WebFetch: a subdomain: not known", "WebFetch(domain:example.com)", ("WebFetch", {"url": "https://a.example.com/"}), None),
    ("WebFetch: *.x: not known", "WebFetch(domain:*.example.com)", ("WebFetch", {"url": "https://example.com/"}), None),
    ("Skill: another skill", "Skill(a)", ("Skill", {"skill": "ab"}), False),
    ("another tool's content rule: not known", "Agent(Explore)", ("Agent", {"subagent_type": "Explore"}), None),
    ("a rule Claude Code rejects applies to nothing", "bash(ls)", B("ls"), False),
]
for name, rule, (tool, inp), want in NEGATIVE:
    got = ccrules.match(rule, tool, inp, CTX if "elsewhere" not in name else {**CTX, "cwd": str(A)})
    check(f"negative: {name}", got is want, got)

# through a link: allowed only when the path and where it leads are both covered (by any rules); a deny on either stops
L = W(link / "k")
check("link: one rule for the path only: not allowed", ccrules.allows([f"Edit(/{A}/a/**)"], *L, CTX) is None)
check("link: rules for both ends: allowed", ccrules.allows([f"Edit(/{A}/a/**)", f"Edit(/{A}/secret/**)"], *L, CTX) == f"Edit(/{A}/a/**)")
check("link: a deny on where it leads stops it", ccrules.stops([f"Edit(/{A}/secret/**)"], *L, CTX) is True)
check("link: a deny on the path as written stops it", ccrules.stops([f"Edit(/{A}/a/**)"], *L, CTX) is True)
check("link: a deny elsewhere does not", ccrules.stops([f"Edit(/{A}/r/**)"], *L, CTX) is False)

# what «always» stores: the rule Claude Code checks, exactly the file
for name, (tool, path), want in (
        ("Write: Edit(//path)", ("Write", "/srv/x/a.txt"), "Edit(//srv/x/a.txt)"),
        ("Edit: Edit(//path)", ("Edit", "/srv/x/a.txt"), "Edit(//srv/x/a.txt)"),
        ("NotebookEdit: Edit(//path)", ("NotebookEdit", "/srv/n.ipynb"), "Edit(//srv/n.ipynb)"),
        ("Read: Read(//path)", ("Read", "/srv/x/a.txt"), "Read(//srv/x/a.txt)"),
        ("a .. is resolved", ("Write", "/srv/x/../y/a.txt"), "Edit(//srv/y/a.txt)"),
        ("a relative path: none", ("Write", "x/a.txt"), None),
        ("a glob character: none", ("Write", "/srv/a*b"), None),
        ("a [ ]: none", ("Write", "/srv/a[1]"), None),
        ("a parenthesis: none", ("Write", "/srv/a(1).txt"), None),
        ("a trailing space: none", ("Write", "/srv/a "), None),
        ("a leading #: none", ("Write", "/#x"), None),
        ("another tool: none", ("Bash", "/srv/x"), None)):
    check(f"file_rule: {name}", ccrules.file_rule(tool, path) == want, ccrules.file_rule(tool, path))
for path in ("/srv/x/a.txt", "/srv/x/../y/a.txt", "/home/u/n.ipynb"):
    r = ccrules.file_rule("Write", path)
    check(f"file_rule's rule covers that file, and its neighbour not: {path}",
          ccrules.match(r, "Write", {"file_path": path}, CTX) is True
          and ccrules.match(r, "Write", {"file_path": os.path.normpath(path) + "x"}, CTX) is False)

# the grammar: Claude Code's verdicts (its /status), rule by rule
GRAMMAR = [
    ["Bash", "allow", "ok"], ["Bash(git status:*)", "allow", "ok"], ["Bash(git log *)", "allow", "ok"], ["Bash(*)", "allow", "ok"],
    ["Read(//srv/**)", "allow", "ok"], ["Edit(~/x/**)", "allow", "ok"], ["WebFetch(domain:example.org)", "allow", "ok"],
    ["WebFetch(domain:*.example.org)", "allow", "ok"], ["WebSearch", "allow", "ok"], ["mcp__srv", "allow", "ok"],
    ["mcp__srv__tool", "allow", "ok"], ["mcp__srv__*", "allow", "ok"], ["Agent(Explore)", "allow", "ok"], ["Skill(x)", "allow", "ok"],
    ["Foo Bar", "allow", "ok"], ["Bash(a\\(b)", "allow", "ok"], ["Bash(python3 -c 'print(6*7)')", "allow", "ok"], ["Ba*sh", "deny", "ok"],
    ["mcp__*", "deny", "ok"], ["Bash(git * status)", "allow", "warning"], ["Bash(X=a* cmd)", "allow", "warning"],
    ["Bash(npm:* run)", "allow", "warning"], ["Bash(np*m:*)", "deny", "warning"], ["Write(src/**)", "allow", "warning"],
    ["Glob(src/**)", "allow", "warning"],
    ["", "allow", "error"], ["   ", "allow", "error"], ["Bash(foo", "allow", "error"], ["Bash)foo(", "allow", "error"], ["Bash()", "allow", "error"],
    ["()", "allow", "error"], ["bash(ls)", "allow", "error"], ["WebFetch(example.org)", "allow", "error"],
    ["WebFetch(https://example.org)", "allow", "error"], ["WebSearch(a*)", "allow", "error"], ["Bash(:*)", "allow", "error"],
    ["Read(a:*)", "allow", "error"], ["mcp__x(y)", "allow", "error"], ["mcp__*", "allow", "error"], ["Ba*sh", "allow", "error"],
    ["Bash(a\\(b))", "allow", "error"]]
wrong = [(r, k, w) for r, k, w in GRAMMAR if (ccrules.rule_error(r, k) is not None) != (w == "error")]
check(f"grammar: {len(GRAMMAR)} rules, Claude Code's verdicts", not wrong, wrong)
verdict = lambda c: "error" if c["error"] else "warning" if c["warning"] else "ok"  # noqa: E731
wrong = [(r, k, w, ccrules.check(r, k)) for r, k, w in GRAMMAR if verdict(ccrules.check(r, k)) != w]
check(f"check(): the {len(GRAMMAR)} rules' error, warning or nothing, as Claude Code's validator", not wrong, wrong)
check("check(): codes and arguments", ccrules.check("Bash(git * status)", "allow")["args"] == {"cmd": "git"}
      and ccrules.check("Write(src/**)", "allow")["warning"] == "file_rule_unread" and ccrules.check("bash(ls)", "allow")["error"] == "lowercase_tool"
      and ccrules.check("Bash(git * status)", "deny")["warning"] is None)
check("show(): tool and pattern as written", ccrules.show("Bash(a\\(b)") == {"tool": "Bash", "pattern": "a\\(b"}
      and ccrules.show("mcp__s__t") == {"tool": "mcp", "pattern": "s__t"} and ccrules.show("Read") == {"tool": "Read", "pattern": ""})
for e, p, want in (("Bash(git push origin *)", "Bash(git push *)", True), ("Bash(git *)", "Bash(git push *)", None),
                   ("Bash(git push*)", "Bash(git push *)", None), ("Edit(//a/b/**)", "Edit(//a/**)", True), ("Edit(//ab/**)", "Edit(//a/**)", None),
                   ("Edit(//**)", "Edit(//a/**)", None), ("Read(//a/x)", "Edit(//a/**)", None), ("Edit(//a/x)", "Edit", True),
                   ("Edit(/a/**)", "Edit(/a/**)", True), ("Edit(/a/b)", "Edit(/a/**)", None)):
    check(f"within({e}, {p}): {want}", ccrules.within(e, p) is want, ccrules.within(e, p))
check("parse: escapes undone, Bash(*) the whole tool", ccrules.parse("Bash(a\\(b)") == ("Bash", "a(b") and ccrules.parse("Bash(*)") == ("Bash", None)
      and ccrules.parse("Read") == ("Read", None) and ccrules.parse("bash(ls)") is None)

print(f"{ok}/{ok + fail}")
shutil.rmtree(tmp)
sys.exit(1 if fail else 0)
