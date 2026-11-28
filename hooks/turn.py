#!/usr/bin/env python3
"""turn.py — Claude Code hook: show on Telegram what the agent has seen and when it is working.

UserPromptSubmit: every bridge event in the prompt (`MSG|VOICE|PHOTO|DOCUMENT|COMMAND <chat> <msg>`) gets
a 👀 reaction, so the sender knows the agent has it, and its chat goes into <consumer>/busy.json: the
bridge shows 'typing…' there while that file exists (at most 30 min, in case a turn dies).
Stop: the events that reached the agent mid-turn (they are in the transcript, never in a prompt) get
their 👀 now, and busy.json goes.
--seen <consumer>: the same as UserPromptSubmit for the lines on stdin. claude-watchd runs it as a
watch's "seen" command when it hands lines to the agent mid-turn, so the 👀 lands then, not at Stop:
    {"name": "tg", "command": "tail -F …", "seen": ["python3", "/path/to/claude-tgbot/hooks/turn.py", "--seen", "/path/to/consumer"]}

Wire it in the agent's .claude/settings.json, on both events:
    {"type": "command", "command": "python3 /path/to/claude-tgbot/hooks/turn.py /path/to/consumer"}

It never holds the turn up: the reactions leave from a detached child, it prints nothing (a
UserPromptSubmit hook's stdout would land in the agent's context), and every error is swallowed.
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

EVENT = re.compile(r"(?:^|\] |\\n|>)(?:MSG|VOICE|PHOTO|DOCUMENT|COMMAND) (-?\d+) (\d+) ", re.M)
TG_SEND = Path(__file__).resolve().parent.parent / "bin" / "tg-send"
KEEP = 500  # reacted messages remembered, so none gets a second call


def main() -> None:
    if len(sys.argv) > 2 and sys.argv[1] == "--react":
        return react_now(Path(sys.argv[2]), json.loads(sys.argv[3]))
    if len(sys.argv) > 2 and sys.argv[1] == "--seen":  # watchd handed these lines (stdin) to the agent
        consumer = Path(sys.argv[2]).expanduser().resolve()
        hook = {"hook_event_name": "UserPromptSubmit", "prompt": sys.stdin.read()}
    else:
        consumer = Path(sys.argv[1]).expanduser().resolve()
        hook = json.load(sys.stdin)
    busy = consumer / "busy.json"
    if hook.get("hook_event_name") == "UserPromptSubmit":
        found = EVENT.findall(hook.get("prompt") or "")
        if not found:
            return
        chats = sorted({c for c, _ in found} | set(_read(busy).get("chats", [])))
        busy.write_text(json.dumps({"since": time.time(), "chats": chats}))
    else:  # Stop
        busy.unlink(missing_ok=True)
        found = EVENT.findall(_tail(hook.get("transcript_path")))
    seen_f = consumer / "reacted.json"
    seen = _read(seen_f).get("ids", [])
    new = [f"{c}:{m}" for c, m in dict.fromkeys(found) if f"{c}:{m}" not in seen]
    if not new:
        return
    seen_f.write_text(json.dumps({"ids": (seen + new)[-KEEP:]}))
    if sys.argv[1] == "--seen":  # nobody waits on it, and a detached child would die with it
        return react_now(consumer, new)
    subprocess.Popen([sys.executable, __file__, "--react", str(consumer), json.dumps(new)],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def react_now(consumer: Path, ids: list[str]) -> None:
    for key in ids:
        chat, msg = key.rsplit(":", 1)
        subprocess.run([sys.executable, str(TG_SEND), "--env", str(consumer / ".env"), "--chat", chat,
                        "--react", msg], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=90)


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _tail(path: str | None) -> str:
    """What reached the agent mid-turn in the transcript, from the prompt that opened this turn on:
    hook context (claude-watchd's PostToolBatch) and queued prompts. Never tool output, which may
    quote events it only read. Whole turn, not a byte window: screenshots make a turn megabytes."""
    try:
        with open(path, "rb") as f:
            rows = f.read().decode("utf-8", "ignore").splitlines()
    except (OSError, TypeError):
        return ""
    out = []
    for row in reversed(rows):
        if '"attachment"' not in row and '"type":"user"' not in row:
            continue
        try:
            d = json.loads(row)
        except ValueError:
            continue
        if d.get("type") == "user" and isinstance((d.get("message") or {}).get("content"), str):
            break  # the prompt this turn started with
        a = d.get("attachment") or {}
        if a.get("type") == "hook_additional_context":
            out += [str(c) for c in a.get("content") or []]
        elif a.get("type") == "queued_command":
            out.append(str(a.get("prompt") or ""))
    return "\n".join(out)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        pass
