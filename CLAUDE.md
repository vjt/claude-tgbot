# claude-tgbot — maintainer notes

This repo is the **bridge code**, not the agent's operating manual. A Claude Code session entering this directory is here to maintain or extend the Telegram bridge itself — the bot process, the permission hook, the systemd unit, the event protocol.

The agent that *uses* the bridge runs with `cwd` set to the driven project (whatever that is — a blog, a codebase, an ops target). That project's own `CLAUDE.md` is the operating manual for the session's operator persona (reply policy, memory discipline, skills, command vocabulary). Do not add operator-persona rules here — they belong with the consumer. Keep this repo task-agnostic.

## Filesystem map

Bridge repo is pure code. Everything consumer-scoped (config, runtime state, systemd unit) lives in the consumer's own repo.

```
claude-tgbot/                        ← THIS repo — pure bridge code, committed
├── bot.py                           ← PTB Application + stdout event stream (inbound only)
├── bin/tg-send                      ← every outbound send: synchronous Bot API call + receipt
├── aup_watchdog.py                  ← clear-sidecar: tails jsonl, kicks tmux pane on AUP / idle / context
├── .env.example                     ← template for consumers to copy
├── hooks/
│   ├── gate-permission.py           ← PreToolUse gate; consumers symlink into their .claude/hooks/
│   ├── permission.py                ← PermissionRequest: the dialog as a DM with buttons, bridge writes perm/<id>.answer
│   └── turn.py                      ← UserPromptSubmit/Stop: busy.json (typing) + 👀 on seen messages
├── systemd/
│   ├── consumer.service.example     ← template bot unit for consumers
│   └── aup-watchdog.service.example ← template watchdog unit for consumers
└── .claude/                         ← for maintainer sessions in THIS repo (editing bot.py etc.)
    ├── settings.json                ← tracked: generic allow rules, hook wiring → $CLAUDE_PROJECT_DIR/hooks/gate-permission.py
    └── settings.local.json          ← gitignored: host-specific Edit/Write globs

<consumer>/                          ← e.g. ~/code/myproject — owns everything runtime
├── .env                             ← bot token + allowlists (gitignored)
├── bot.log                          ← raw inbound log (gitignored)
├── bot.stdout.log                   ← systemd-captured event stream that Monitor tails (gitignored)
├── aup_watchdog.log                 ← watchdog systemd-captured log (gitignored)
├── scrub_prompt.txt                 ← optional: pasted into the pane after each /clear
├── inbox/                           ← downloaded attachments (gitignored)
├── systemd/
│   ├── claude-<name>-bot.service          ← concrete bot unit
│   └── claude-<name>-aup-watchdog.service ← concrete watchdog unit
└── .claude/
    ├── settings.json                ← consumer's allow-list + hook wiring
    ├── settings.local.json          ← host-specific
    └── hooks/
        └── gate-permission.py       ← symlink → /path/to/claude-tgbot/hooks/gate-permission.py
```

**bot.py resolves runtime paths** against `$CLAUDE_TGBOT_CONSUMER_DIR` (set by the systemd unit). No code path writes to the bridge repo at runtime.

## Event protocol

Keep events **one line each**, with text fields JSON-encoded so newlines survive. The Monitor tool is line-oriented — a multiline emit breaks the split. If a new event type needs a payload, encode it as `key=json(value)` segments.

## Sending

`bot.py` only receives. Every outbound send — agent, hook, watchdog — goes through `bin/tg-send`: synchronous Bot API calls, printing `sent id=N` (`edited id=N`) per message that left; no receipt = not sent, non-zero exit. Its flags are the stable API surface: adding one is cheap, renaming one breaks every consumer. Keep its docstring and the README `### Sending` section in sync. No QUIT: the bridge stops with `systemctl --user stop <unit>`.

`--html` sends with `parse_mode=HTML` (Telegram subset: `<b>`, `<i>`, `<u>`, `<s>`, `<code>`, `<pre>`, `<a href>`, `<blockquote>`, `<tg-spoiler>`; literal `<`, `>`, `&` must be entity-escaped). MarkdownV2 is intentionally not offered — its escaping rules for `.`, `!`, `-`, `(`, `)` etc. outside entities are too brittle to generate reliably. A body Telegram cannot parse is a plain `FAILED: 400 ...`; the sender rewrites and resends.

## Authorization

Two files in the **consumer dir**, never `.env` (one place to look, never two; a leftover `TELEGRAM_*_IDS` key in `.env` is ignored with an `ERROR config` event):

- `users.json` — `{"<user_id>": {"role": "admin|publisher|viewer", "name": "…"}}`.
  - `admin` — full access + receive permission-prompt DMs. **Only on disk**: the operator's root of trust, the bridge never makes, changes or drops one.
  - `publisher` — full access, no permission DMs.
  - `viewer` — reach the agent, carry **no authority**. Events are forwarded tagged `role=viewer`; the agent does not execute their requests. Never receive permission DMs.
  - publishers and viewers are managed by an admin from Telegram: `/users` in private (swap role, drop), and the buttons of the request an unknown user's `/start` in private sends to the admins (once per run).
- `chats.json` — `{"<chat_id>": "<title>"}`, the groups the bot listens in: an admin's `/allow@bot` in the group, the buttons of `/chats` in private.

Both are read at start and written only by the bridge (atomic rename); `hooks/permission.py` reads the admins from `users.json`. Allowed users = everyone in `users.json`. Chat must match too. Non-listed users and chats are dropped (a `DENIED` line in `bot.log` only, no stdout, no reply) and **never** surface as `MSG` / `DOCUMENT` / `PHOTO` / `COMMAND` / `CALLBACK`. This is the only trust boundary — do not move it into the agent.

Every forwarded event carries a `role=admin|publisher|viewer` suffix so the agent can differentiate behaviour (e.g. confirm destructive commands only when role=publisher; refuse instructions outright when role=viewer). Role precedence is admin > publisher > viewer: an id listed twice resolves to the strongest.

**The viewer boundary is agent-side by design.** The bridge cannot distinguish "read the room" from "do this for me" — only the agent can. A viewer is someone the operator wants present in the chat and visible to the agent, without granting them the ability to task it. Bridge stays transport; policy stays in the agent.

`/start` is the sole exception: it always answers, because it's how new users learn their own `user_id` and `chat_id` for the operator to add them.

## Permission hook

`hooks/permission.py` (PermissionRequest) and the bridge's `_on_perm` share one contract: buttons `perm:<16 hex>:<y|a|n>`, pending file `<consumer>/perm/<id>.json` (the hook's, gone = expired), answer `<id>.answer` (the bridge's, `{"choice","by","chat"}`). Change both sides together. Claude Code runs the hook alongside its pane dialog and does not kill it when the pane answers: the hook's pane watch is what ends it (measured 2026-11-27).

`hooks/gate-permission.py` is project-agnostic. Consumers symlink it into their own `.claude/hooks/`; it resolves the current project via `$CLAUDE_PROJECT_DIR` and reads that project's `settings.json` / `settings.local.json`. A call no rule covers goes to each admin as a DM with buttons (`permission.py`'s `ask()`, the same code as the PermissionRequest hook), with the **consumer's** `.env` (the project dir, or the hook's argument); the hook waits for the tap, and on ✅ sempre appends the rule to the project's `settings.local.json`. Publishers are never asked. The gate is live in every consumer through its symlink: edit a copy, test it, then `mv` it in.

**Decision logic.** Match found → `allow`. No match + Telegram DM dispatched (tg-send printed a receipt for at least one admin) → `deny` with "wait for ack" reason. No match + no Telegram path (bridge-maintenance session, no `.env`, no admins, send failed) → `ask`, falling back to CC's native interactive prompt. This keeps the gated-via-Telegram model for consumer sessions without silently bricking bridge-maintenance sessions that have no operator to DM.

When touching the hook, remember it runs from both consumer sessions (via symlink) and bridge-maintenance sessions. Don't hardcode paths; use `$CLAUDE_PROJECT_DIR`. Don't assume a consumer `.env` exists — the hook is best-effort (silent on missing `.env` / missing admin IDs).

## AUP / idle / context watchdog

`aup_watchdog.py` is a sidecar that keeps a long-lived Claude Code session healthy by injecting `/clear` into its tmux pane on three triggers:

- **AUP refusal** — assistant text matches "Usage Policy" / "unable to respond" → immediate clear.
- **Context ≥ MAX_CTX_TOKENS** (300k) read by the last assistant reply — clear before the session gets expensive. Only transcripts that appear after start count as new sessions: Claude Code rewrites finished ones hours later.
- **Idle ≥ IDLE_SEC** (600s) with no pending tool_use — free KV on quiet periods.

All triggers share one `DEBOUNCE_SEC` (30s) cooldown. Nothing here runs claude itself — it only kicks the pane.

**Config via env** (set by the systemd unit):

- `CLAUDE_TGBOT_CONSUMER_DIR` — absolute consumer dir. Used to locate the jsonl project dir under `~/.claude/projects/<encoded-path>/`, to match the right tmux pane (when possible) by `pane_current_path`, and to find the optional `scrub_prompt.txt`.
- `CLAUDE_TGBOT_TMUX_WINDOW` — tmux target for `list-panes`, e.g. `0:myproject`. Backwards-compat only; resolution is session-agnostic now.
- `CLAUDE_TGBOT_PROJECT_DIR` (optional) — explicit path to the CC project jsonl dir. Overrides the default `~/.claude/projects/<CONSUMER_DIR-with-/-and-.-replaced-by-->` derivation. Use when CC changes its encoding or the consumer runs under a non-default HOME.
- `CLAUDE_TGBOT_ESCALATE_CHAT` (optional) — Telegram chat id for resolve-fail DMs via `bin/tg-send`.

**Pane disambiguation.** A tmux window can host multiple `claude` panes. Two-stage match, fast path first:
1. `pane_current_command == "claude"` AND `pane_current_path == CONSUMER_DIR`. This is the canonical case — Linux + macOS set both correctly.
2. Fallback: walk each pane's descendants via `pgrep -P` and grep every `ps -o command=` line for the literal "claude". Engages only when stage 1 returns zero matches. Catches hosts where tmux reports the interpreter (FreeBSD: `node`) instead of the argv[0] claude sets, and where `pane_current_path` is blank (FreeBSD again, no `/proc/<pid>/cwd` by default).

Don't skip stage 1 — it's cheap and unambiguous on the majority of deploys. Don't drop stage 2 either — the empty-`pane_current_path` case is undetectable from tmux alone, and the fallback costs one `pgrep` + one `ps` per pane per resolve.

**Encoding drift.** `~/.claude/projects/` encodes the cwd as a single segment; CC swaps `/` and `.` for `-`. The default derivation matches that. If CC ever changes the algorithm (it has before — at one point only `/` was replaced), consumers can pin their PROJECT_DIR via the env var instead of waiting on a bridge bump.

**Post-clear scrub prompt.** If `<consumer>/scrub_prompt.txt` exists, its contents are pasted into the pane after each `/clear` (via `tmux load-buffer` + `paste-buffer` + separate Enter — sending text+Enter in one `send-keys` call races CC's Ink renderer and drops the text). Absent file = just clear, no rehydration. The elegant consumer idiom is `/start` — single-line file that re-runs the consumer's `/start` skill to bring the freshly-cleared session back online (log trim, bot check, Monitor reattach).

**Deploy.** Copy `systemd/aup-watchdog.service.example` into `<consumer>/systemd/claude-<name>-aup-watchdog.service`, fill in the two Environment vars + paths, symlink into `~/.config/systemd/user/`, `daemon-reload`, `enable --now`. Restart after `aup_watchdog.py` changes.

**When to touch the defaults.** `MAX_CTX_TOKENS`, `IDLE_SEC`, `DEBOUNCE_SEC` are file-level constants — tune them in `aup_watchdog.py` itself if a consumer needs different cadence. Don't add per-consumer env knobs until a second consumer actually needs it.

## Deployment

One systemd unit per consumer, living in the consumer's repo. Copy `systemd/consumer.service.example` from here into `<consumer>/systemd/claude-tgbot-bot.service`, fill in `CLAUDE_TGBOT_CONSUMER_DIR` + absolute paths, then:

```bash
ln -s <consumer>/systemd/claude-tgbot-bot.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now claude-tgbot-bot.service
journalctl --user -u claude-tgbot-bot.service -f
```

Restart after `bot.py` changes: `systemctl --user restart claude-tgbot-bot.service`. The bot is stateless between restarts — no inflight Telegram updates are lost because `drop_pending_updates=True` + Telegram's own retry ensures clean resume.

## What's intentionally absent

- No inline help text. `/help` is forwarded as a `COMMAND` event; the agent owns the reply text.
- No rate limiting. Low-volume 1:1 chat + small group; Telegram's own limits are forgiving.
- No multiplexing *per instance*. One bot token = one running `bot.py` = one consumer. Second consumer runs its own unit with its own token + its own `CLAUDE_TGBOT_CONSUMER_DIR` — one bridge checkout can host both.

## Design decisions

Why the bridge is shaped the way it is. Each entry captures the tradeoff so a future maintainer can judge whether the reason still applies before reverting.

### Task-agnostic transport
The bot interprets only `/start` (identity bootstrap), `/bolletta` (usage), `/stop`, `/status`, `/allow` and `/chats` (the groups it listens in): answered without the agent, so they work with the tokens gone and the agent never changes who reaches it (see README). Every other slash-command flows through as a `COMMAND` event — the consuming agent defines the vocabulary (`/draft`, `/publish`, anything). A new consumer-side command never requires a bot change.

### No `bot.trust` layer
claude-ircbot carries a services-auth second-layer check because IRC nicks are spoofable. Telegram identity is numeric and BotFather-enforced, so a single `.env` allowlist on `(user_id, chat_id)` is sufficient. Don't add a second trust layer — it would duplicate the protocol-level guarantee.

### Admin vs publisher split
Two tiers inside the allowlist. **Admins** receive permission-prompt DMs from the Claude Code hook (the interactive operator). **Publishers** can use the bot but don't get perm DMs (they drive content via the agent). Every emitted event carries the role so the agent can differentiate — confirm destructive commands from publishers, auto-run for admins.

### Single-line events with JSON-encoded text
Monitor is line-oriented — one notification per line. Text fields (user messages, callback data) can contain newlines, so they're JSON-encoded at emit time and decoded by the agent. A multi-line emit would split one logical event across multiple notifications and break the parser. Convention: `EVENT_TYPE arg1 arg2 json_text trailing_key=value`.

### Outbound outside the bot
`bot.py` only receives. `bin/tg-send` calls the Bot API itself and prints a receipt, so the sender knows whether a message left, and sending works while the bot is down. A send handed to the running bot gets no answer back: a message that never left looks like one that did. Don't route sends back through `bot.py`.

### Consumer-owned runtime
Bridge repo ships only code (`bot.py`, hook, templates, docs). Everything runtime — `.env`, logs, `inbox/`, the concrete systemd unit — lives in the consumer repo. `bot.py` reads `$CLAUDE_TGBOT_CONSUMER_DIR` and resolves every path against it.

Rationale: each bot instance's identity and auth boundary is de facto consumer-scoped (different consumer → different BotFather registration → different token → different admin set). Co-locating config with the consumer code makes ownership unambiguous, and lets a single bridge checkout host N consumers via N systemd units without cloning.

### Hook lives in `hooks/`, not `.claude/hooks/`
The permission hook is shipped code, not maintainer-session config. Putting it next to `bot.py` clarifies ownership. Consumers symlink `.claude/hooks/gate-permission.py → $BRIDGE/hooks/gate-permission.py` — one source of truth, bug fixes propagate automatically. `.claude/` in the bridge repo is reserved for *bridge-maintainer* session config (editing the bridge itself).

### No skills in the bridge repo
Skills live in the consumer's `.claude/skills/`. The session's cwd is the consumer project, so that's where Claude Code looks. Ritual skills (`start`, `close`) reference bridge paths but they're the *consumer's* skills for operating the bridge — each consumer clones its own. Considered: branch-per-consumer in the bridge repo hosting skills; rejected because it drags consumer config into bridge git history.

### Auto-allow DM chats for authorized users
Telegram private chats have `chat_id == user_id`. An allowlisted user DMing the bot (for `/start` bootstrap, for receiving perm-prompt DMs) is by definition in a chat the bridge should accept. So a chat passes when it is in `chats.json` or is the DM of an allowed user, without operator intervention. Groups come only from `chats.json`.

### One bridge checkout, N bot instances
Not one clone per consumer. One shared bridge code path on the host, N systemd units, each with its own `CLAUDE_TGBOT_CONSUMER_DIR` + own bot token. Consumer repos carry concrete systemd units; the bridge ships only the `.example` template. Two consumers on the same host = two unit names (e.g. `claude-<consumer1>-bot.service`, `claude-<consumer2>-bot.service`), zero code duplication.

### File-upload cap at 20 MB
Matches Telegram's Bot API default for non-local-API uploads. Photos and documents over 20 MB are rejected with a polite reply; no attempt to split or stream. If you hit this limit in practice, the right fix is a local Bot API server, not patching the cap.

## Traps to avoid

- **Don't move the permission hook file without updating `settings.json` in the same tool call.** The hook script's path is baked into `.claude/settings.json`. If the file doesn't exist at that path when Claude Code looks, every subsequent tool call fails with "hook error" (not "deny") and you can't repair via Edit/Write/Bash because those also route through the broken hook. Escape requires manual shell intervention from the operator. Rename order: update `settings.json` first, then move the file; or move and drop a rescue symlink at the old path before the first tool call that follows.
- **Don't write runtime state to the bridge repo.** If you catch yourself writing `REPO / ".env"` or `REPO / "bot.log"` in `bot.py`, you've reverted consumer-owned-runtime. All path resolution must go through `$CLAUDE_TGBOT_CONSUMER_DIR`.
- **Don't add consumer-flavoured strings to the bridge.** Hardcoded command names, project paths, or persona text belong in the consumer's repo. If a PR adds a real consumer name anywhere outside the `.example` templates, push back.
- **Don't ship a consumer with a tight bootstrap allow-list.** The agent can only read operator approvals after its `Monitor` is attached to `bot.stdout.log`, and attaching the Monitor is itself a tool call (same for the `Bash` / `Read` / `Write` calls the bootstrap skill issues before it). If any of those hit the permission hook on first run, the hook denies + DMs + waits for an ack — but the ack would arrive as a Telegram message that only the not-yet-attached Monitor could deliver. Deadlock. Document the consumer-side trap in the README ("Bootstrap trap"), and when helping a new consumer wire up their allow-list, insist on bare-name entries for `Monitor`, `Bash`, `Skill`, and the Task tools until the session is proven to bootstrap cleanly; tighten only once the operator has seen the tool traffic.
