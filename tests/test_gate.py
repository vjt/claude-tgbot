#!/usr/bin/env python3
"""hooks/gate-permission.py end to end: the hook run as Claude Code runs it, on a scratch project whose settings hold the
rules, a consumer with no admin (so what it does not allow it hands to the pane: "ask"), nothing sent. allow / ask /
nothing (a deny or ask rule may apply: Claude Code decides by its own rules). Rules in Claude Code's form are honoured
as Claude Code honours them, and only so; deny rules are not passed over.
usage: python3 tests/test_gate.py   (stdlib only; copies hooks/ and the modules they load beside a stub bin/tg-send)"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    ok += bool(cond)
    fail += not cond
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(extra)}", flush=True)


tmp = Path(tempfile.mkdtemp(prefix="tgbot-gate-"))
root = tmp / "bridge"
(root / "hooks").mkdir(parents=True)
(root / "bin").mkdir()
for f in ("permission.py", "gate-permission.py"):
    shutil.copy(REPO / "hooks" / f, root / "hooks" / f)
for f in ("strings.py", "ccrules.py", "bashline.py"):
    if (REPO / f).exists():
        shutil.copy(REPO / f, root / f)
(root / "bin" / "tg-send").write_text("#!/bin/sh\nexit 1\n")  # nothing leaves
(root / "bin" / "tg-send").chmod(0o755)
cons, proj, A = tmp / "consumer", tmp / "proj", tmp / "abs"
for d in (cons, proj / ".claude", A / "a", A / "secret", A / "out", A / "pub", A / "keys", A / "nb", proj / "sub"):
    d.mkdir(parents=True)
(cons / ".env").write_text("TELEGRAM_PERM_WAIT=1\n")
(cons / "users.json").write_text("{}")  # no admin: what the gate does not allow goes to the pane


def gate(allow, tool, inp, deny=(), ask=(), cwd=None):
    (proj / ".claude" / "settings.local.json").write_text(json.dumps({"permissions": {"allow": list(allow), "deny": list(deny), "ask": list(ask)}}))
    r = subprocess.run([sys.executable, str(root / "hooks" / "gate-permission.py"), str(cons)], capture_output=True, text=True, timeout=60,
                       input=json.dumps({"tool_name": tool, "tool_input": inp, "cwd": str(cwd or proj)}),
                       env=dict(os.environ, CLAUDE_PROJECT_DIR=str(proj), HOME=str(tmp / "home"), PYTHONDONTWRITEBYTECODE="1"))
    out = r.stdout.strip()
    return json.loads(out)["hookSpecificOutput"]["permissionDecision"] if out else "nothing"


W = lambda p: {"file_path": str(p)}  # noqa: E731
T = f"touch {A}/other/f"
CASES = [
    # Claude Code's form, honoured
    ("Edit(//…/a/**) allows a Write in it", [f"Edit(/{A}/a/**)"], "Write", W(A / "a/x.txt"), (), (), "allow"),
    ("…and not next to it (//a/** is not //ab/…)", [f"Edit(/{A}/a/**)"], "Write", W(tmp / "abs/ab/x.txt"), (), (), "ask"),
    ("Edit(//…) allows an Edit", [f"Edit(/{A}/a/**)"], "Edit", W(A / "a/x.txt"), (), (), "allow"),
    ("Edit(//…) allows a NotebookEdit (notebook_path)", [f"Edit(/{A}/nb/**)"], "NotebookEdit", {"notebook_path": str(A / "nb/n.ipynb")}, (), (), "allow"),
    ("Read(//…) allows a Read", [f"Read(/{A}/pub/**)"], "Read", W(A / "pub/x"), (), (), "allow"),
    ("Edit(/sub/**) is the project's sub/", ["Edit(/sub/**)"], "Write", W(proj / "sub/x"), (), (), "allow"),
    # the gate's old form is not Claude Code's: no longer allowed
    ("Edit(/abs/**), one slash, is not the absolute path", [f"Edit({A}/a/**)"], "Write", W(A / "a/x.txt"), (), (), "ask"),
    ("Write(…) allows nothing (Claude Code never reads it)", [f"Write(/{A}/a/**)", f"Write({A}/a/**)"], "Write", W(A / "a/x.txt"), (), (), "ask"),
    ("bare Edit allows no Write", ["Edit"], "Write", W(A / "a/x.txt"), (), (), "ask"),
    # out of a rule
    ("a .. out of the rule", [f"Read(/{A}/pub/**)", f"Read({A}/pub/**)"], "Read", {"file_path": f"{A}/pub/../keys/k"}, (), (), "ask"),
    ("a link out of the rule", [f"Edit(/{A}/a/**)"], "Write", W(A / "a/link/k"), (), (), "ask"),
    ("* does not cross a /", [f"Edit(/{A}/a/*)", f"Edit({A}/a/*)"], "Write", W(A / "a/s/x"), (), (), "ask"),
    ("a Read rule allows no Write", [f"Read(/{A}/**)"], "Write", W(A / "a/x"), (), (), "ask"),
    # deny and ask are not passed over
    ("a deny inside an allowed directory", [f"Edit(/{A}/**)"], "Write", W(A / "secret/trust"), [f"Edit(/{A}/secret/**)"], (), "nothing"),
    ("…the rest of the directory still allowed", [f"Edit(/{A}/**)"], "Write", W(A / "a/x"), [f"Edit(/{A}/secret/**)"], (), "allow"),
    ("a Read deny under a bare Read", ["Read"], "Read", W(A / "keys/k"), [f"Read(/{A}/keys/**)"], (), "nothing"),
    ("a deny the gate cannot read for sure (a directory matching)", [f"Edit(/{A}/**)"], "Write", W(A / "secret/s/k"), [f"Edit(/{A}/secret/*)"], (), "nothing"),
    ("an ask rule", ["Bash"], "Bash", {"command": "git push origin main"}, (), ["Bash(git push *)"], "nothing"),
    ("a Bash deny under a bare Bash", ["Bash"], "Bash", {"command": "curl https://katia.sh/x"}, ["Bash(*katia.sh*)"], (), "nothing"),
    ("…in a part of a compound line", ["Bash"], "Bash", {"command": "true && curl katia.sh"}, ["Bash(*katia.sh*)"], (), "nothing"),
    ("…behind an assignment", ["Bash"], "Bash", {"command": "X=1 rm -rf x"}, ["Bash(rm *)"], (), "nothing"),
    ("a redirection onto a denied path", ["Bash"], "Bash", {"command": f"echo x > {A}/secret/trust"}, [f"Edit(/{A}/secret/**)"], (), "nothing"),
    ("a bare Bash, no deny for it", ["Bash"], "Bash", {"command": "ls -la"}, [f"Edit(/{A}/secret/**)"], (), "allow"),
    # Bash as Claude Code matches it
    ("Bash(git log *) allows git log -3", ["Bash(git log *)"], "Bash", {"command": "git log -3"}, (), (), "allow"),
    ("…and bare git log", ["Bash(git log *)"], "Bash", {"command": "git log"}, (), (), "allow"),
    ("…not git logx", ["Bash(git log *)"], "Bash", {"command": "git logx"}, (), (), "ask"),
    ("…not with another command after it", ["Bash(git log *)"], "Bash", {"command": "git log; rm -rf x"}, (), (), "ask"),
    ("Bash(x:*) is a prefix: x", ["Bash(echo zz:*)"], "Bash", {"command": "echo zz"}, (), (), "allow"),
    ("…not a longer word", ["Bash(echo zz:*)"], "Bash", {"command": "echo zzx"}, (), (), "ask"),
    ("? is literal in a Bash rule", ["Bash(echo a?)"], "Bash", {"command": "echo ab"}, (), (), "ask"),
    ("a redirection into an Edit(//…) rule", ["Bash(echo *)", f"Edit(/{A}/out/**)"], "Bash", {"command": f"echo x > {A}/out/f"}, (), (), "allow"),
    ("…not into another directory", ["Bash(echo *)", f"Edit(/{A}/out/**)"], "Bash", {"command": f"echo x > {A}/other/f"}, (), (), "ask"),
    ("an exact rule for the whole line", ["Bash(echo a && echo b)"], "Bash", {"command": "echo a && echo b"}, (), (), "allow"),
    ("TZ= before a command", ["Bash(date *)"], "Bash", {"command": "TZ=UTC date +%s"}, (), (), "allow"),
    # a line is read as bash reads it, or not at all: nothing in it runs without a rule for it
    ("an operand of [[ ]] that bash evaluates", [], "Bash", {"command": f"[[ 'a[$({T})]' -eq 0 ]]"}, (), (), "ask"),
    ("a name of test -v that bash evaluates", [], "Bash", {"command": f"test -v 'a[$({T})]'"}, (), (), "ask"),
    ("a name of read that bash evaluates", [], "Bash", {"command": f"read 'a[$({T})]' <<< x"}, (), (), "ask"),
    ("a value that arithmetic evaluates", [], "Bash", {"command": f"x='a[$({T})]'; [[ $x -eq 0 ]]"}, (), (), "ask"),
    ("a command after $'…'", ["Bash(echo *)"], "Bash", {"command": f"echo $'\\'' ; {T} #'"}, (), (), "ask"),
    ("a subshell in $( ), not arithmetic", ["Bash(echo *)"], "Bash", {"command": f"echo $(({T}) )"}, (), (), "ask"),
    ("a redirection glued to a word", ["Bash(echo *)"], "Bash", {"command": f"echo x>{A}/other/f"}, (), (), "ask"),
    ("a redirection with >&", ["Bash(echo *)"], "Bash", {"command": f"echo x >&{A}/other/f"}, (), (), "ask"),
    ("a heredoc delimiter partly in quotes", ["Bash(cat *)"], "Bash", {"command": f'cat <<E"OF"\nEOF\n{T}\nE'}, (), (), "ask"),
    ("a shift that looks like a heredoc", ["Bash(echo *)"], "Bash", {"command": f"X=1; echo $((1<<X))\n{T}\nX"}, (), (), "ask"),
    ("an export the next command reads", ["Bash(git diff *)"], "Bash", {"command": f"export GIT_EXTERNAL_DIFF='{T}'; git diff"}, (), (), "ask"),
    ("an assignment of a name already exported", ["Bash(git diff *)"], "Bash", {"command": "PATH=/x; git diff"}, (), (), "ask"),
    ("a write after a cd is where the cd leads", ["Bash(cd *)", "Bash(echo *)", f"Edit(/{proj}/**)"], "Bash", {"command": f"cd {A}/other && echo x > f"}, (), (), "ask"),
    ("…allowed where both directories are", ["Bash(cd *)", "Bash(echo *)", f"Edit(/{proj}/**)"], "Bash", {"command": "cd sub && echo x > f"}, (), (), "allow"),
    ("…and seen by a deny", ["Bash"], "Bash", {"command": f"cd {A}/secret && echo x > trust"}, [f"Edit(/{A}/secret/**)"], (), "nothing"),
    ("a command in the body of a function", ["Bash(echo *)"], "Bash", {"command": f"f() {{ {T}; }}; f; echo x"}, (), (), "ask"),
    # what a script needs around its commands asks nothing by itself
    ("variables, tests, loops and arithmetic of the line's own", ["Bash(echo *)", "Bash(ls *)"], "Bash",
     {"command": 'n=0; D=sub; for f in a b; do [ -f "$D/$f" ] && n=$((n+1)); if [[ $n -gt 1 ]]; then echo "$n"; fi; done; ls "$D" 2>/dev/null | while read -r l; do echo "$l"; done'}, (), (), "allow"),
    ("a heredoc in quotes is text", ["Bash(cat)"], "Bash", {"command": f"cat <<'EOF'\n$({T})\nEOF"}, (), (), "allow"),
    ("…without quotes its $( ) runs", ["Bash(cat)"], "Bash", {"command": f"cat <<EOF\n$({T})\nEOF"}, (), (), "ask"),
    ("a rule covers a command behind timeout", ["Bash(git log *)"], "Bash", {"command": "timeout 9 nice -n 5 git log -3"}, (), (), "allow"),
    ("…not behind what is no plain wrapper", ["Bash(git log *)"], "Bash", {"command": "xargs git log"}, (), (), "ask"),
    ("a deny in the middle of a long text it does not match", ["Bash"], "Bash", {"command": "git commit -m 'one\ntwo'"}, ["Bash(curl *)"], (), "allow"),
    # other tools
    ("a bare tool", ["Monitor"], "Monitor", {}, (), (), "allow"),
    ("an mcp tool by name", ["mcp__srv__a"], "mcp__srv__a", {}, (), (), "allow"),
    ("WebFetch(domain:x), that host", ["WebFetch(domain:example.com)"], "WebFetch", {"url": "https://example.com/a"}, (), (), "allow"),
    ("…not a host ending like it", ["WebFetch(domain:example.com)"], "WebFetch", {"url": "https://evilexample.com/a"}, (), (), "ask"),
    ("a relative rule, the session elsewhere", ["Edit(sub/**)"], "Write", W(proj / "sub/x"), (), (), "ask", A),
]
os.symlink(A / "secret", A / "a" / "link")
for name, allow, tool, inp, deny, ask, want, *cwd in CASES:
    got = gate(allow, tool, inp, deny, ask, cwd[0] if cwd else None)
    check(f"{name}: {want}", got == want, got)
# ---- the user's own settings: their deny and ask count, their allow does not
user = tmp / "home" / ".claude"
user.mkdir(parents=True)
for name, settings, allow, tool, inp, want in (
        ("a deny of the user's settings", {"permissions": {"deny": ["Bash(curl *)"]}}, ["Bash(curl *)"], "Bash", {"command": "curl x"}, "nothing"),
        ("…an ask", {"permissions": {"ask": ["Bash(curl *)"]}}, ["Bash(curl *)"], "Bash", {"command": "curl x"}, "nothing"),
        ("…an allow is not the project's", {"permissions": {"allow": ["Bash"]}}, [], "Bash", {"command": "curl x"}, "ask"),
        ("…its /path is from its own directory", {"permissions": {"deny": ["Edit(/plans/**)"]}}, ["Edit(//**)"], "Write", W(user / "plans/x"), "nothing"),
        ("settings that do not parse may deny anything", None, ["Bash(ls *)"], "Bash", {"command": "ls"}, "ask")):
    (user / "settings.json").write_text(json.dumps(settings) if settings else '{"permissions": {"deny": ["Bash(ls *)"],}}')
    got = gate(allow, tool, inp)
    check(f"{name}: {want}", got == want, got)
shutil.rmtree(user)

# ---- «always»: the rules stored for a command let it through the next time, and nothing else behind the same words
os.environ.update(CLAUDE_PROJECT_DIR=str(proj), HOME=str(tmp / "home"))
sys.argv, sys.dont_write_bytecode = ["gate"], True
spec = importlib.util.spec_from_file_location("gate", root / "hooks" / "gate-permission.py")
G = importlib.util.module_from_spec(spec)
spec.loader.exec_module(G)
RM = "rm -rf /x"
ALWAYS = [  # the command, the rules, another command they must not let through
    ("ls -la d | grep -v x", ["Bash(ls *)", "Bash(grep *)"], RM),
    ("git status -s", ["Bash(git status *)"], "git stash"),
    ("make test", ["Bash(make test)"], "make install"),
    ("git log -p", ["Bash(git log -p)"], "git log --output=f"),
    ("git config user.name x", ["Bash(git config user.name x)"], "git config core.pager x"),
    ("timeout 60 pytest -q", ["Bash(pytest -q)"], f"timeout 1 {RM}"),
    ("nohup nice -n 5 ./run.sh", ["Bash(./run.sh)"], f"nohup {RM}"),
    ("env A=1 make", ["Bash(env A=1 make)"], f"env A=1 {RM}"),
    ("A=1 make", ["Bash(A=1 make)"], f"A=1 {RM}"),
    ("flock l make", ["Bash(flock l make)"], f"flock l {RM}"),
    ("source ./env.sh", ["Bash(source ./env.sh)"], "source /tmp/x"),
    ("python3 tools/a.py 1 2", ["Bash(python3 tools/a.py *)"], "python3 b.py"),
    ("python3 -c 'print(1)'", ["Bash(python3 -c 'print(1)')"], "python3 -c 'print(2)'"),
    ("bash -x a.sh", ["Bash(bash -x a.sh)"], "bash -c x"),
    ("awk '{print $1}' f", ["Bash(awk '{print $1}' f)"], "awk 1 f"),
    (f"echo x > {A}/out/f", ["Bash(echo *)", f"Edit(/{A}/out/f)"], f"echo x > {A}/out/g"),
    ("d=out; rm $d/x", ["Bash(d=out; rm $d/x)"], "d=/; rm $d/x"),  # no rule for the part: the whole line
    ("find . | xargs rm", ["Bash(find . | xargs rm)"], "echo / | xargs rm"),
]
NEVER = ["rm $x", "rm *.o", "python3 -", "python3 - <<'E'\nprint(1)\nE", "bash -s", "xargs rm < f", "sed 's/a*/b/' f", "$x a", "eval \"$x\""]
for cmd, want, other in ALWAYS:
    got = G.hints("Bash", {"command": cmd}, G.bash_missing([], cmd, str(proj)))
    check(f"always on {cmd!r}: {want}", got == want, got)
    check(f"…lets it through, and not {other!r}", not G.bash_missing(got, cmd, str(proj)) and G.bash_missing(got, other, str(proj)),
          (G.bash_missing(got, cmd, str(proj)), G.bash_missing(got, other, str(proj))))
for cmd in NEVER:
    got = G.hints("Bash", {"command": cmd}, G.bash_missing([], cmd, str(proj)))
    check(f"no always on {cmd!r}", got == [], got)

# ---- storing them: nothing that is in the file is lost
local = proj / ".claude" / "settings.local.json"
local.write_text('{"permissions": {"deny": ["Read(//k)"]}, "env": {"é": "1"}}')
local.chmod(0o600)
two = [threading.Thread(target=lambda n=n: [G.store([f"Bash(t{n} {i})"]) for i in range(25)]) for n in (1, 2)]
for t in two:
    t.start()
for t in two:
    t.join()
got = json.loads(local.read_text())
check("two writers at once: every rule of both, the rest as it was", len(got["permissions"]["allow"]) == 50 and got["permissions"]["deny"] == ["Read(//k)"]
      and got["env"] == {"é": "1"} and local.stat().st_mode & 0o777 == 0o600, len(got["permissions"]["allow"]))


def meanwhile(old):
    """A writer that takes no lock comes in after the first read."""
    if b"other" not in old:
        local.write_text('{"other": 1}')
    return json.dumps({**json.loads(old), "mine": 1})


G.ccrules.rewrite(local, meanwhile)
check("another program wrote it meanwhile: both changes", json.loads(local.read_text()) == {"other": 1, "mine": 1}, local.read_text())
for name, text in (("a comma too many", '{"permissions": {"deny": ["Read(//k)"],}}'), ("a list", "[]"), ("a permissions that is none", '{"permissions": []}')):
    local.write_text(text)
    check(f"{name}: said, nothing written", G.store(["Bash(x)"]) and local.read_text() == text, local.read_text())
local.unlink()
local.symlink_to(tmp / "elsewhere.json")
check("a link: said, nothing written", G.store(["Bash(x)"]) and not (tmp / "elsewhere.json").exists())
local.unlink()
check("no file: one with the rule", G.store(["Bash(x)"]) is None and json.loads(local.read_text()) == {"permissions": {"allow": ["Bash(x)"]}})
check("no temporary file left", os.listdir(proj / ".claude") == ["settings.local.json"], os.listdir(proj / ".claude"))
print(f"{ok}/{ok + fail}")
shutil.rmtree(tmp)
sys.exit(1 if fail else 0)
