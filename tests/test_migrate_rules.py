#!/usr/bin/env python3
"""bin/migrate-rules on a scratch project holding rules in the old gate's form: a dry run writes nothing; --write turns
them into Claude Code's form (allow, deny and ask; a rule written twice kept once), keeps the old file, and then the gate
allows the same paths through the new rules and honours the deny ones. usage: python3 tests/test_migrate_rules.py"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    ok += bool(cond)
    fail += not cond
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(extra)}", flush=True)


tmp = Path(tempfile.mkdtemp(prefix="tgbot-migrate-"))
proj, A = tmp / "proj", tmp / "abs"
(proj / ".claude").mkdir(parents=True)
(A / "work").mkdir(parents=True)
OLD = {"permissions": {
    "allow": [f"Edit({A}/work/**)", f"Write({A}/work/**)", f"Read({A}/pub/**)", f"Write(/{A}/out/**)", "Write(~/notes/**)", "Bash(ls *)",
              "Edit(//already/**)", f"Write({A}/a(1).txt)"],
    "deny": [f"Edit({A}/work/secret)", f"Write({A}/work/secret)", f"Read({A}/keys/**)", "Bash(*evil*)"],
    "ask": [f"Write({A}/work/ask/**)"]}, "hooks": {"Stop": []}}
local = proj / ".claude" / "settings.local.json"
local.write_text(json.dumps(OLD, indent=2) + "\n")
os.chmod(local, 0o640)
(proj / ".claude" / "settings.json").write_text('{"permissions": {"allow": ["Read"]}}\n')
before = local.read_bytes()
run = lambda *a: subprocess.run([sys.executable, str(REPO / "bin" / "migrate-rules"), str(proj), *a], capture_output=True, text=True,  # noqa: E731
                                env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
dry = run()
check("dry run: nothing written, every change listed", local.read_bytes() == before and "nothing written" in dry.stdout
      and dry.stdout.count("→") == 9 and "LEFT" in dry.stdout, dry.stdout)
wet = run("--write")
new = json.loads(local.read_text())
want = {"allow": [f"Edit(/{A}/work/**)", f"Read(/{A}/pub/**)", f"Edit(/{A}/out/**)", "Edit(~/notes/**)", "Bash(ls *)", "Edit(//already/**)",
                  f"Write({A}/a(1).txt)"],
        "deny": [f"Edit(/{A}/work/secret)", f"Read(/{A}/keys/**)", "Bash(*evil*)"],
        "ask": [f"Edit(/{A}/work/ask/**)"]}
check("written: Claude Code's form, a rule written twice kept once, a path with a parenthesis left as it was",
      new["permissions"] == want and new["hooks"] == {"Stop": []}, new["permissions"])
kept = [p for p in (proj / ".claude").iterdir() if p.name.startswith("settings.local.json.pre-migrate-")]
check("the old file kept byte for byte, the mode kept", len(kept) == 1 and kept[0].read_bytes() == before and (local.stat().st_mode & 0o777) == 0o640)
check("settings.json, nothing to change: untouched", (proj / ".claude" / "settings.json").read_text() == '{"permissions": {"allow": ["Read"]}}\n')
check("run again: nothing more to change", "0 changes" in run().stdout.split("settings.local.json")[1].split("\n")[0])

# the gate on the migrated rules
root = tmp / "bridge"
(root / "hooks").mkdir(parents=True)
(root / "bin").mkdir()
for f in ("permission.py", "gate-permission.py"):
    shutil.copy(REPO / "hooks" / f, root / "hooks" / f)
for f in ("strings.py", "ccrules.py", "bashline.py"):
    shutil.copy(REPO / f, root / f)
(root / "bin" / "tg-send").write_text("#!/bin/sh\nexit 1\n")
(root / "bin" / "tg-send").chmod(0o755)
cons = tmp / "consumer"
cons.mkdir()
(cons / "users.json").write_text("{}")


def gate(tool, path):
    r = subprocess.run([sys.executable, str(root / "hooks" / "gate-permission.py"), str(cons)], capture_output=True, text=True, timeout=60,
                       input=json.dumps({"tool_name": tool, "tool_input": {"file_path": str(path)}, "cwd": str(proj)}),
                       env=dict(os.environ, CLAUDE_PROJECT_DIR=str(proj), PYTHONDONTWRITEBYTECODE="1"))
    return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else "nothing"


for name, tool, path, want in (("a Write where Edit and Write were", "Write", A / "work/x", "allow"),
                               ("an Edit there", "Edit", A / "work/s/x", "allow"),
                               ("the denied file in it", "Edit", A / "work/secret", "nothing"),
                               ("the ask directory in it", "Write", A / "work/ask/x", "nothing"),
                               ("a Read denied under a bare Read", "Read", A / "keys/k", "nothing"),
                               ("a .. out of it", "Write", f"{A}/work/../other/x", "ask")):
    got = gate(tool, path)
    check(f"after: {name}: {want}", got == want, got)
print(f"{ok}/{ok + fail}")
shutil.rmtree(tmp)
sys.exit(1 if fail else 0)
