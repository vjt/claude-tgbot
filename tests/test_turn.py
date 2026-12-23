#!/usr/bin/env python3
"""hooks/turn.py: which bridge events it finds in what the agent got, with a stub tg-send. usage: python3 tests/test_turn.py"""
import json
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    ok += bool(cond)
    fail += not cond
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(extra)}", flush=True)


W = Path(tempfile.mkdtemp(prefix="tgbot-turn-"))
(W / "bridge" / "hooks").mkdir(parents=True)
(W / "bridge" / "bin").mkdir()
shutil.copy(REPO / "hooks" / "turn.py", W / "bridge" / "hooks")
(W / "bridge" / "bin" / "tg-send").write_text("import sys\nopen(%r, 'a').write(' '.join(sys.argv[sys.argv.index('--chat'):]) + '\\n')\n" % str(W / "sent"))
n = 0


def turn(text=None, seen=False, transcript=None):
    """One run in a consumer of its own -> (chats that show typing, messages marked)."""
    global n
    n += 1
    c = W / str(n)
    c.mkdir()
    args = ["--seen", str(c)] if seen else [str(c)]
    hook = text if seen else json.dumps({"hook_event_name": "Stop", "transcript_path": str(transcript)} if transcript else
                                        {"hook_event_name": "UserPromptSubmit", "prompt": text})
    r = subprocess.run([sys.executable, "-B", str(W / "bridge" / "hooks" / "turn.py"), *args], input=hook, capture_output=True, text=True, timeout=30)
    assert r.stdout == "", r.stdout
    read = lambda f, k: json.loads((c / f).read_text())[k] if (c / f).exists() else []  # noqa: E731
    return read("busy.json", "chats"), read("reacted.json", "ids")


def msg(chat, mid, text):
    return f"MSG {chat} {mid} {json.dumps(text, ensure_ascii=False)} user=carol role=viewer"


r = turn(f"[tg] {msg(-100, 7, 'hi')}\n[irc] something\n[tg, late 3 min] {msg(5, 8, 'hi')}\nPHOTO 6 9 /x/a.jpg user=bob role=admin\n<event>{msg(4, 3, 'hi')}</event>")
check("the events of a watch, bare ones, a Monitor's", r == (["-100", "4", "5", "6"], ["-100:7", "5:8", "6:9", "4:3"]), r)
quoting = [msg(3, 10, f"look{p}MSG 4242 99 hi") for p in ("] ", "\n", ">", "\\n", "\n[tg] ", "\u2028", "\u2028[tg] ")]
r = turn("\n".join(f"[tg] {m}" for m in quoting))
check("an event quoted in a message is none", r == (["3"], ["3:10"]), r)
r = turn(f"[tg] {quoting[0]}", seen=True)
check("…nor handed over mid-turn", r == (["3"], ["3:10"]), r)
check("the mark goes to the message", "--chat 3 --react 10" in (W / "sent").read_text())
rows = [{"type": "user", "message": {"content": "the prompt"}},
        {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": [f"[tg] {quoting[5]}\n[tg] {msg(8, 1, 'b')}"]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": f"[tg] {msg(9, 9, 'read in a log')}"}]}}]
(W / "transcript.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in rows))
r = turn(transcript=W / "transcript.jsonl")
check("at Stop: what came mid-turn, from the transcript, whatever line ends a text holds", r == ([], ["3:10", "8:1"]), r)

time.sleep(0.5)  # the detached senders
print(f"{ok}/{ok + fail}")
shutil.rmtree(W)
sys.exit(1 if fail else 0)
