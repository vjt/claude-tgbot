#!/usr/bin/env python3
"""The permission hooks' files in <consumer>/perm/, with a stub tg-send (nothing reaches Telegram): the request is there
whole before the DMs leave, an answer from elsewhere (`via`, edited `rules`) is honoured and shown in the DMs, a
bridge-style answer works as before, the first answer stands, a request whose hook is dead has expired, <id>.done records
how each request ended; and the message with the buttons fits, and says what it leaves out.
usage: python3 tests/test_perm_files.py   (stdlib only; copies hooks/ and the modules next to a fake bin/tg-send)"""
import json, os, shutil, subprocess, sys, tempfile, threading, time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    ok += bool(cond)
    fail += not cond
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(extra)}", flush=True)


tmp = Path(tempfile.mkdtemp(prefix="tgbot-perm-"))
root = tmp / "bridge"
(root / "hooks").mkdir(parents=True)
(root / "bin").mkdir()
for f in ("permission.py", "gate-permission.py"):
    shutil.copy(REPO / "hooks" / f, root / "hooks" / f)
for f in REPO.glob("*.py"):
    shutil.copy(f, root)
sends = tmp / "sends.log"
stub = root / "bin" / "tg-send"
stub.write_text(f"""#!{sys.executable}
import sys, json, glob
args = sys.argv[1:]
doc = open(args[args.index("--document") + 1]).read() if "--document" in args else None
there = [json.load(open(f)) for f in glob.glob({str(tmp / "consumer" / "perm")!r} + "/*.json")]
open({str(sends)!r}, "a").write(json.dumps({{"args": args, "text": sys.stdin.read(), "doc": doc, "there": there}}) + "\\n")
print(("edited" if "--edit" in args else "sent") + " id=7")
""")
stub.chmod(0o755)
consumer = tmp / "consumer"
proj = tmp / "proj"
(consumer).mkdir()
(proj / ".claude").mkdir(parents=True)
(consumer / ".env").write_text("TELEGRAM_PERM_WAIT=20\nTELEGRAM_LANG=en\n")
(consumer / "users.json").write_text(json.dumps({"111": {"role": "admin", "name": "alice"}, "222": {"role": "publisher", "name": "bob"}}))
(proj / ".claude" / "settings.json").write_text('{"permissions": {"allow": []}}\n')
perm = consumer / "perm"
env = dict(os.environ, CLAUDE_PROJECT_DIR=str(proj))


def run(hook_file, arg, hook, answer=None, wait_pending=True):
    """Runs a hook with `hook` on stdin; once its pending file shows `until`, writes `answer` (if any). Returns
    (stdout JSON or None, the pending seen, the id)."""
    p = subprocess.Popen([sys.executable, str(root / "hooks" / hook_file), *arg], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, env=env, text=True)
    p.stdin.write(json.dumps(hook))
    p.stdin.close()
    seen, pid = None, None
    end = time.time() + 10
    while wait_pending and time.time() < end:
        for f in perm.glob("*.json") if perm.exists() else []:
            try:
                d = json.loads(f.read_text())
            except ValueError:
                continue
            if "until" in d:
                seen, pid = d, f.stem
        if seen:
            break
        time.sleep(0.05)
    if answer is not None and pid:
        permfiles.answer(perm, pid, answer)
    out = p.stdout.read()
    p.wait(30)
    return (json.loads(out) if out.strip() else None), seen, pid


sys.dont_write_bytecode = True
sys.path.insert(0, str(REPO))
import permfiles  # noqa: E402


def sent_texts():
    return [json.loads(l) for l in sends.read_text().splitlines()] if sends.exists() else []


# ---- permission.py: an answer from elsewhere, «always» with an edited rule
hook = {"tool_name": "Bash", "tool_input": {"command": "git log --oneline -3", "description": "recent commits"}, "cwd": str(proj)}
out, seen, pid = run("permission.py", [str(consumer)], hook, {"choice": "a", "by": "alice", "chat": 0, "via": "pavarotti",
                                                               "rules": ["Bash(git log --oneline *)"]})
check("the request, whole before the DM leaves: tool, at, agent, what, desc, rules, kind, until",
      seen and seen["tool"] == "Bash" and seen["what"] == "git log --oneline -3" and seen["desc"] == "recent commits"
      and seen["rules"] == ["Bash(git log --oneline -3)"] and seen["kind"] == "dialog" and seen["agent"] == "proj"
      and isinstance(seen["until"], int) and seen["until"] > time.time() and sent_texts()[0]["there"] == [seen], (seen, sent_texts()[0]["there"]))
check("only the admin was sent the DM", [s["args"][s["args"].index("--chat") + 1] for s in sent_texts() if "--edit" not in s["args"]] == ["111"])
d = out and out["hookSpecificOutput"]["decision"]
check("allowed, with the edited rule stored (not the hook's own)", d and d["behavior"] == "allow"
      and d["updatedPermissions"][0]["rules"] == [{"toolName": "Bash", "ruleContent": "git log --oneline *"}], out)
edits = [s["text"] for s in sent_texts() if "--edit" in s["args"]]
check("the DM says who, where, and the rule stored", edits and edits[-1].endswith("→ ✅ always (alice, on pavarotti) · always = Bash(git log --oneline *)"),
      edits[-1:] if edits else None)
done = json.loads((perm / f"{pid}.done").read_text())
check("<id>.done: always, alice, pavarotti, the rule", done["choice"] == "a" and done["by"] == "alice" and done["where"] == "pavarotti"
      and done["rules"] == ["Bash(git log --oneline *)"], done)
check("the request is over, its answer stays for who comes late", not (perm / f"{pid}.json").exists() and not permfiles.waiting(perm, pid)
      and permfiles.answer(perm, pid, {"choice": "n", "by": "bob"})["by"] == "alice")

# ---- a bridge-style answer, as before: no via, no rules
sends.unlink()
out, seen, pid = run("permission.py", [str(consumer)], hook, {"choice": "n", "by": "alice", "chat": 111})
d = out and out["hookSpecificOutput"]["decision"]
check("a bridge answer: denied, «said no on Telegram»", d and d["behavior"] == "deny" and d["message"] == "alice said no on Telegram", out)
check("the tapped copy is the bridge's: no edit", not [s for s in sent_texts() if "--edit" in s["args"]])
done = json.loads((perm / f"{pid}.done").read_text())
check("<id>.done: no, telegram", done["choice"] == "n" and done["where"] == "telegram" and done["rules"] is None, done)
out, seen, pid = run("permission.py", [str(consumer)], hook, {"choice": "n", "by": "alice", "chat": 0, "via": "pavarotti"})
check("no from elsewhere: «said no on pavarotti»", out["hookSpecificOutput"]["decision"]["message"] == "alice said no on pavarotti", out)
out, seen, pid = run("permission.py", [str(consumer)], hook, {"choice": "a", "by": "alice", "chat": 0, "via": "x\ny", "rules": "Bash"})
d = out["hookSpecificOutput"]["decision"]
check("a bad via and bad rules are ignored: the hook's own rule", d["updatedPermissions"][0]["rules"] == [{"toolName": "Bash", "ruleContent": "git log --oneline -3"}]
      and json.loads((perm / f"{pid}.done").read_text())["where"] == "telegram", d)

# ---- «always» for a Write stores Edit(//path): Claude Code checks a file write against Edit rules only, a Write(…)
# rule is never consulted (measured 2026-12-06, 2.1.337: with Write(//dir/**) stored the next Write under it asked
# again, with Edit(//dir/**) it went through); its own validator warns «Write(…)… use Edit(…)»
wf = str(tmp / "out" / "new.txt")
out, seen, pid = run("permission.py", [str(consumer)], {"tool_name": "Write", "tool_input": {"file_path": wf, "content": "x"}, "cwd": str(proj)},
                     {"choice": "a", "by": "alice", "chat": 111})
check("Write: the DM and the pending file show Edit(//path)", seen and seen["rules"] == [f"Edit(/{wf})"], seen and seen["rules"])
d = out and out["hookSpecificOutput"]["decision"]
check("Write «always»: Edit(//path) stored, not Write", d and d["updatedPermissions"][0]["rules"] == [{"toolName": "Edit", "ruleContent": "/" + wf}], out)
out, seen, pid = run("permission.py", [str(consumer)], {"tool_name": "Read", "tool_input": {"file_path": wf}, "cwd": str(proj)},
                     {"choice": "a", "by": "alice", "chat": 111})
check("Read «always»: Read(//path), as before", out["hookSpecificOutput"]["decision"]["updatedPermissions"][0]["rules"]
      == [{"toolName": "Read", "ruleContent": "/" + wf}], out)

# ---- gate-permission.py: «always» from elsewhere, the edited rule stored in settings.local.json
out, seen, pid = run("gate-permission.py", [str(consumer)], {"tool_name": "Bash", "tool_input": {"command": "make test"}, "cwd": str(proj)},
                     {"choice": "a", "by": "alice", "chat": 0, "via": "pavarotti", "rules": ["Bash(make *)"]})
h = out and out["hookSpecificOutput"]
check("gate: pending kind gate, its hint as the rule", seen and seen["kind"] == "gate" and seen["rules"] == ["Bash(make test)"], seen)
check("gate: allowed, «said yes on pavarotti, rule stored»", h and h["permissionDecision"] == "allow"
      and h["permissionDecisionReason"] == "alice said yes on pavarotti, rule stored", h)
local = json.loads((proj / ".claude" / "settings.local.json").read_text())
check("gate: the edited rule in settings.local.json, not its hint", local["permissions"]["allow"] == ["Bash(make *)"], local)
out, seen, pid = run("gate-permission.py", [str(consumer)], {"tool_name": "Bash", "tool_input": {"command": "cargo build"}, "cwd": str(proj)},
                     {"choice": "y", "by": "alice", "chat": 111})
check("gate: a bridge yes, as before", out["hookSpecificOutput"]["permissionDecisionReason"] == "alice said yes on Telegram", out)

# ---- a settings file that does not parse: no rule counts, no «always», and one given anyway is not stored over it
broken = '{"permissions": {"deny": ["Read(//k)"],}}'
(proj / ".claude" / "settings.local.json").write_text(broken)
sends.unlink()
out, seen, pid = run("gate-permission.py", [str(consumer)], {"tool_name": "Bash", "tool_input": {"command": "make test"}, "cwd": str(proj)},
                     {"choice": "a", "by": "alice", "chat": 111, "rules": ["Bash(make *)"]})
said = sent_texts()
check("gate, broken settings: the DM says so, no «always» button", seen and seen["rules"] == [] and "does not parse" in said[0]["text"]
      and ":a\"" not in " ".join(said[0]["args"]), said and said[0])
check("…an «always» allows the call, the file is left as it was, the admins and the agent are told",
      (proj / ".claude" / "settings.local.json").read_text() == broken and "not stored" in said[-1]["text"]
      and "rule NOT stored" in out["hookSpecificOutput"]["permissionDecisionReason"], (out, said[-1]))
(proj / ".claude" / "settings.local.json").write_text(json.dumps(local))

# ---- file rules in Claude Code's form, from both hooks (ccrules.file_rule): a NotebookEdit's notebook_path; the gate's
# «always» on a Write
nb = str(tmp / "out" / "n.ipynb")
out, seen, pid = run("permission.py", [str(consumer)], {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": nb, "new_source": "x"},
                                                         "cwd": str(proj)}, {"choice": "a", "by": "alice", "chat": 111})
check("NotebookEdit: notebook_path, Edit(//path) proposed and stored", seen and seen["rules"] == [f"Edit(/{nb})"]
      and out["hookSpecificOutput"]["decision"]["updatedPermissions"][0]["rules"] == [{"toolName": "Edit", "ruleContent": "/" + nb}], seen)
gw = str(tmp / "out" / "gate.txt")
out, seen, pid = run("gate-permission.py", [str(consumer)], {"tool_name": "Write", "tool_input": {"file_path": gw, "content": "x"}, "cwd": str(proj)},
                     {"choice": "a", "by": "alice", "chat": 111})
local = json.loads((proj / ".claude" / "settings.local.json").read_text())
check("gate, Write «always»: Edit(//path) proposed and stored", seen and seen["rules"] == [f"Edit(/{gw})"] and f"Edit(/{gw})" in local["permissions"]["allow"]
      and out["hookSpecificOutput"]["permissionDecision"] == "allow", (seen and seen["rules"], local))
out = subprocess.run([sys.executable, str(root / "hooks" / "gate-permission.py"), str(consumer)], capture_output=True, text=True, env=env, timeout=30,
                     input=json.dumps({"tool_name": "Write", "tool_input": {"file_path": gw, "content": "y"}, "cwd": str(proj)})).stdout
check("…and the next Write of it is allowed by that rule", json.loads(out)["hookSpecificOutput"]["permissionDecision"] == "allow", out)

# ---- nobody answers: <id>.done timeout; no admin: no pending left, nothing recorded
(consumer / ".env").write_text("TELEGRAM_PERM_WAIT=1\nTELEGRAM_LANG=en\n")
out, seen, pid = run("permission.py", [str(consumer)], hook)
check("no answer: the pane decides, <id>.done timeout", out is None and json.loads((perm / f"{pid}.done").read_text())["where"] == "timeout")
check("…and a tap after that is told so, not «yes»", permfiles.answer(perm, pid, {"choice": "y", "by": "alice"}) == {"choice": None})
(consumer / "users.json").write_text(json.dumps({"222": {"role": "publisher", "name": "bob"}}))
before = set(perm.iterdir())
out, seen, pid = run("permission.py", [str(consumer)], hook, wait_pending=False)
check("no admin: nothing pending, nothing recorded", out is None and set(perm.iterdir()) == before)

# ---- old outcomes and answers go, and a request whose hook was killed
old = [perm / "0123456789abcdef.done", perm / "0123456789abcdef.answer"]
for f in old:
    f.write_text("{}")
    os.utime(f, (time.time() - 7200, time.time() - 7200))
(consumer / "users.json").write_text(json.dumps({"111": {"role": "admin", "name": "alice"}}))
(consumer / ".env").write_text("TELEGRAM_PERM_WAIT=60\nTELEGRAM_LANG=en\n")
p = subprocess.Popen([sys.executable, str(root / "hooks" / "gate-permission.py"), str(consumer)], stdin=subprocess.PIPE, env=env, text=True)
p.stdin.write(json.dumps({"tool_name": "Bash", "tool_input": {"command": "cargo test"}, "cwd": str(proj)}))
p.stdin.close()
while not (killed := next((f.stem for f in perm.glob("*.json") if f.name[0] != "."), None)):
    time.sleep(0.05)
alive = permfiles.waiting(perm, killed)
p.kill()
p.wait()
check("a hook killed while it waits: its request has expired", alive and not permfiles.waiting(perm, killed))
os.utime(perm / f"{killed}.json", (time.time() - 7200, time.time() - 7200))
run("permission.py", [str(consumer)], hook, {"choice": "y", "by": "alice", "chat": 111})
check("what is older than an hour is swept at the next request, that one too", not [f for f in old if f.exists()] and not (perm / f"{killed}.json").exists())

# ---- what the message with the buttons shows
units = lambda s: len(s.encode("utf-16-le")) // 2  # noqa: E731
for name, inp, tool, must in (
        ("a command longer than a message", {"command": "echo " + "x" * 9000 + "; rm -rf /x", "description": "d"}, "Bash", "rm -rf /x"),
        ("a description that fills a message", {"command": "rm -rf /x", "description": "😀" * 4090 + "\nls"}, "Bash", "rm -rf /x"),
        ("a Write", {"file_path": "/x/f", "content": "one\n" * 3000 + "last"}, "Write", "last"),
        ("an Edit that fits", {"file_path": "/x/f", "old_string": "before", "new_string": "after"}, "Edit", "after")):
    sends.unlink()
    out, seen, pid = run("gate-permission.py", [str(consumer)], {"tool_name": tool, "tool_input": inp, "cwd": str(proj)}, {"choice": "n", "by": "a" * 60, "chat": 0})
    said = sent_texts()
    text, doc, edit = said[-2]["text"], said[0]["doc"], said[-1]["text"]
    first = inp.get("command") or inp["file_path"]
    check(f"{name}: in one message, also once it is answered, that starts with what is asked", len(said) == (3 if doc else 2) and max(units(text), units(edit)) <= 4096
          and text.split("\n")[1][:9] == first[:9] and "--keyboard" in said[-2]["args"], (len(said), units(text), units(edit), text[:80]))
    check("…all of it there, or in the file before it and the message says so", must in text and not doc or must in doc and "… (+" in text and "file above" in text, text[-300:])
    check("…all of it for the other answerers", must in seen["what"])
check("no temporary file left in perm/", not [p for p in perm.iterdir() if p.name.startswith(".")], list(perm.iterdir()))

print(f"{ok}/{ok + fail}")
if not fail:
    shutil.rmtree(tmp)
else:
    print("kept", tmp)
sys.exit(1 if fail else 0)
