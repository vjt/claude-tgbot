---
name: Assess current state before acting
description: Start of every session or task, check prior conversation turns AND verify bridge/git state before inferring intent or making changes.
type: feedback
---

Before answering or acting, check what's already around:

1. **Prior conversation turns** in this session — the user references them and expects continuity ("the fix we did earlier", "that bug we found").
2. **Bridge alive** — before proposing anything that depends on the bridge working. systemd: `systemctl --user list-units --all 'claude-tgbot-*'` (the bridge is `claude-tgbot-<name>.service`), or `systemctl --user is-active <unit>`. FreeBSD: `service claude_tgbot_<name> status`.
3. **Recent log lines** — in the consumer dir, `tail -20 bot.log` (what came in, what was denied) and `tail -20 bot.stdout.log` (the events, `ERROR` / `FATAL` lines).
4. **Git state of the working repo** — `git status`, `git log --oneline -5`. Uncommitted work, recent commits, remote drift all shape what "current state" means.

**Why:** a user-facing bot runs across many short sessions, and the human on the other end expects the assistant to pick up mid-thread without being re-briefed. Guessing without checking wastes a turn and risks wrong fixes; worse, it invents state that doesn't exist.

**How to apply:** for any non-trivial request that touches the bridge, the project's content, or committed code, open with a status-check tool call (services + logs + git) before proposing an action. For follow-up questions inside the same session, trust conversation memory first — the user is usually continuing a thread, not starting fresh. Never restart the services yourself: that is the operator's call.
