# claude-tgbot — maintainer notes

This repo is the **bridge code** and the Claude Code plugin that installs it, not the agent's operating manual. A session entering this directory is here to maintain the bridge itself — the bot process, the hooks, the installer, the event protocol.

The agent that *uses* the bridge runs with its cwd in the consumer (the project it works on). That project's own `CLAUDE.md` is the operating manual for its persona (reply policy, memory discipline, command vocabulary). Do not add persona rules here — they belong with the consumer. Keep this repo task-agnostic and free of any operator's names, paths and hosts.

## Filesystem map

```
claude-tgbot/                        ← THIS repo — pure code, also the plugin root
├── bot.py                           ← PTB Application + stdout event stream (inbound only)
├── usage.py                         ← the usage report, loaded only with TELEGRAM_USAGE=1
├── strings.py                       ← every user-facing text, en + it, picked by TELEGRAM_LANG
├── ccrules.py                       ← Claude Code's permission rules: its grammar and how they match, as measured
├── bashline.py                      ← what a command line runs and writes: a subset of bash read exactly, or "cannot follow"
├── permfiles.py                     ← a permission request's files in <consumer>/perm/: for the hooks, the bridge, other answerers
├── bin/tg-send                      ← every outbound send: synchronous Bot API call + receipt
├── bin/unit-name.sh                 ← service name of a consumer (claude-tgbot-<name>)
├── bin/install-{systemd,freebsd,consumer,memory}.sh  ← installer steps, idempotent
├── hooks/
│   ├── gate-permission.py           ← PreToolUse gate; the DM + buttons through permission.ask()
│   ├── permission.py                ← PermissionRequest: the dialog as a DM, bridge writes perm/<id>.answer
│   └── turn.py                      ← UserPromptSubmit/Stop/--seen: busy.json (typing) + 👀
├── commands/                        ← /tgbot-install, /tgbot-update, /tgbot-uninstall
├── skills/{start,close}/            ← bring-up / close rituals, copied into the consumer at install
├── rc-templates/                    ← systemd + rc.d templates, the consumer settings.json
├── memory-seed/                     ← installed into the consumer's memory; examples/memory/ is not
├── .claude-plugin/                  ← plugin.json + marketplace.json
└── .claude/settings.json            ← for maintainer sessions in THIS repo

<consumer>/                          ← owns everything runtime
├── .env                             ← token + options (gitignored)
├── users.json, chats.json           ← who reaches the agent, the groups (bridge-written)
├── bot.stdout.log, bot.log          ← event stream (watchd tails it), raw log
├── inbox/, perm/, busy.json, reacted.json
└── .claude/
    ├── settings.json                ← allow-list + hook wiring
    ├── settings.local.json          ← host-specific rules, the "always" taps
    ├── watchd.json                  ← the "tg" watch
    ├── hooks/*.py                   ← symlinks → <plugin>/hooks/*.py
    └── skills/{start,close}/        ← the consumer's copies
```

**Runtime paths resolve against `$CLAUDE_TGBOT_CONSUMER_DIR`** (set by the unit). No code path writes to this repo at runtime.

## Event protocol

Events are **one line each**, text fields JSON-encoded so newlines survive: Monitor and watchd are line-oriented, a multiline emit splits one event into several. A new event type with a payload encodes it as `key=json(value)` segments. Convention: `EVENT_TYPE arg1 arg2 json_text trailing_key=value`. Keep the README's event list and `bot.py`'s docstring in sync.

## Sending

`bot.py` only receives. Every outbound send, the agent's and the hooks', goes through `bin/tg-send`: synchronous Bot API calls, printing `sent id=N` (`edited id=N`, `reacted id=N`) per message that left; no receipt = not sent, non-zero exit. Its flags are the stable API surface: adding one is cheap, renaming one breaks every consumer. Keep its docstring and the README `### Sending` section in sync. Stdlib only: it runs on the system python3. No QUIT: the bridge stops through its service manager.

`--html` sends with `parse_mode=HTML`. MarkdownV2 is intentionally not offered — its escaping rules are too brittle to generate reliably.

## Strings

Every text a person sees — replies, buttons, alerts, permission DMs, the usage report, `setMyCommands` descriptions — comes from `strings.py`: `T = strings.using(lang)`, `T("key", **fields)`. `en` must have every key; `it` only the ones that differ (a missing key falls back to `en`). Adding a language is one more dict in `LANGS`. Log lines, event fields and agent-facing texts (`permissionDecisionReason`) stay in English and out of the module. The hooks load it by path (`sys.path` from their resolved location), so it stays stdlib-only.

The `it` table is the text a running deploy already shows: change it only on purpose.

## Authorization

Two files in the **consumer dir**, never `.env` (a leftover `TELEGRAM_*_IDS` key in `.env` is ignored with an `ERROR config` event):

- `users.json` — `{"<user_id>": {"role": "admin|publisher|viewer", "name": "…"}}`.
  - `admin` — full access + permission DMs. **Only on disk**: the operator's root of trust; the bridge never makes, changes or drops one.
  - `publisher` — full access, no permission DMs.
  - `viewer` — reaches the agent, carries **no authority**: forwarded tagged `role=viewer`, the agent does not act on it.
  - Publishers and viewers are managed by an admin from Telegram: `/users` in private, and the buttons of the request an unknown user's `/start` in private sends to the admins (once per run).
- `chats.json` — `{"<chat_id>": "<title>"}`: an admin's `/allow@bot` in the group, the buttons of `/chats` in private.
  - `{"<chat_id>": {"title": "…", "addressed_only": true}}` (the 🔕/🔔 button of `/chats` switches it): only what names the bot (`@bot`, a mention), replies to it, or is a `/command@bot` gets through; the rest is a `SKIP` line in `bot.log`. For a group where the bot must be admin — Telegram's privacy mode delivers no `@mention` to a non-admin bot, and every message to an admin one — while people talk among themselves. Off again = back to the plain title.

Both are read again at each use, so an edit by hand counts at once (while the file does not parse, the last good one does); the bridge changes one entry at a time, on the file as it is then (atomic rename). The hooks read the admins from `users.json`. A private chat has `chat_id == user_id`, so an allowed user's DM passes without being listed; groups only from `chats.json`. Everything else is dropped (a `DENIED` line in `bot.log`, nothing on stdout, no reply). This is the only trust boundary — do not move it into the agent.

**The viewer boundary is agent-side by design.** The bridge cannot distinguish "read the room" from "do this for me" — only the agent can. Bridge stays transport; policy stays in the agent.

`/start` is the exception: it always answers, with the sender's ids, so a new user can be added.

## Commands the bridge answers

`/start`, `/stop`, `/status`, `/users`, `/chats`, `/allow` — in `RESERVED_COMMANDS`, never forwarded. With `TELEGRAM_USAGE=1` also the usage command, `T("usage.command")`: `/usage`, `/bolletta` in Italian; with `TELEGRAM_CLEAR_CMD` `/clear`, with `TELEGRAM_MODELS` `/model`. All but `/start` answer without the agent, so they work when it is busy or out of tokens, and the agent never changes who reaches it. Every other slash command is a `COMMAND` event: the agent owns the vocabulary. `/model` is the only one that types into the pane: never during a turn, never into a non-empty or missing input box, text and Enter in two `send-keys`, and text that does not show as typed is backspaced out, not submitted (the same rules as claude-watchdog's). `/stop`, `/status`, `/model` and `permission.py` find the agent's pane by exact match only (`pane_current_command == claude`, `pane_current_path` the agent's dir), no fallback: they must never hit another agent. `_post_init` registers ours after the consumer's commands, and drops a usage command an earlier run registered when this one does not offer it.

## Usage report

`usage.py` reads Claude Code's OAuth token from disk and calls the undocumented endpoint Claude Code's `/usage` uses. It is **opt-in** (`TELEGRAM_USAGE=1`): off, `bot.py` does not even construct `Usage` (which would load `TELEGRAM_BUDGET_PY`, a Python file). Never refresh the token from here: it would rotate it under the live session. The parse is defensive; the endpoint can change without notice. With the report on it also reads `status.anthropic.com` (public, needs a User-Agent: urllib's default gets a 403) for `TELEGRAM_STATUS_COMPONENTS`: a major outage is level OUT, the agent cannot answer either way.

## Hooks

`hooks/permission.py` (PermissionRequest) and the bridge's `_on_perm` share one contract: buttons `perm:<16 hex>:<y|a|n>`, and the files in `<consumer>/perm/`, all through `permfiles.py` (its docstring is the reference). Other answerers running as the same user use the same files with code of their own: change the module and them together. The first answer stands (it is linked into place, never written over), a request nobody holds an `flock` on is dead, and the hook closes its request by answering it itself (`choice` null). `tests/test_perm_files.py` runs both hooks against them with a stub `tg-send`, `tests/test_bridge.py` the bridge's own handlers with a stub Telegram (it wants the venv). Claude Code runs the hook alongside its pane dialog and does not kill it when the pane answers: the hook's pane watch is what ends it (measured 2026-11-27).

`hooks/gate-permission.py` resolves the project via `$CLAUDE_PROJECT_DIR` and reads its `settings.json` / `settings.local.json`, and the deny and ask lists of the user's and the managed settings, matched with `ccrules.py` only (Claude Code's semantics as measured; an unknown never allows, never hides a deny; a deny or ask that may apply → no decision). Do not add a matcher of its own: a second dialect is how its rules stopped meaning what Claude Code reads. A command line is read by `bashline.py` only, held against bash itself by `tests/test_bashline.py`: a construct goes in there with its whole meaning or not at all, since what it cannot follow asks. A call no rule covers goes to each admin through `permission.ask()` with the **consumer's** `.env` and `users.json` (the project dir, or the hook's argument); it waits for the tap, and on ✅ always appends the rule to the project's `settings.local.json`, through `ccrules.rewrite` (an `flock` on the `.claude` directory, the protocol of every program of ours that writes it). Decision: match → `allow`; tap → `allow`/`deny`; DM sent, no tap in time → `deny` ("do not retry on your own"); no Telegram path (no `.env`, no admin, send failed — e.g. a maintainer session) → `ask`, Claude Code's own prompt. Best-effort everywhere: never assume a consumer `.env` exists.

Consumers reach the hooks through symlinks in `.claude/hooks/` (made by `install-consumer.sh`) or by absolute path. Their **command lines are an interface**: `gate-permission.py [consumer]`, `permission.py <consumer>`, `turn.py <consumer>`, `turn.py --seen <consumer>`; running consumers call them that way. Every hook resolves its own location with `Path(__file__).resolve()` to find `bin/tg-send` and `strings.py`; `gate-permission.py`'s fallback project dir walks up the unresolved path, so a symlinked hook still reports the consumer.

A hook is live in every consumer at its next call, and it loads the modules beside it: work on a copy of the checkout, test it there, then exchange the two folders in one step (`mv --exchange -T <copy> <checkout>`, coreutils 9.5), so no call finds half of a change.

## Watchdog

Not here: a long-lived session runs [claude-watchdog](https://github.com/vjt/claude-watchdog) alongside (`WATCHDOG_SESSION_DIR=<consumer>`, `WATCHDOG_RESUME_PROMPT_FILE=<consumer>/scrub_prompt.txt` if it keeps one, `WATCHDOG_NOTIFY_CMD` optional, e.g. `bin/tg-send`).

## Deployment

Per consumer, a bridge unit, named by `bin/unit-name.sh` (`claude-tgbot-<name>.service`; FreeBSD `claude_tgbot_<name>`), rendered from `rc-templates/` by `bin/install-systemd.sh` / `bin/install-freebsd.sh`. Hand-written units work too and are never touched by the scripts: the bridge needs only `CLAUDE_TGBOT_CONSUMER_DIR` and stdout appended to `<consumer>/bot.stdout.log`. Restart after changing `bot.py`, `usage.py`, `strings.py` or `permfiles.py`; the hooks and `tg-send` need no restart.

Pending updates: the bridge starts with `drop_pending_updates=True`, so what arrived while it was down is **lost**, unless the consumer sets `TELEGRAM_KEEP_PENDING=1` (Telegram keeps updates 24 h). An agent bridging people should set it.

The plugin lives in a versioned directory under Claude Code's plugin cache, so `/plugin update` moves it: `/tgbot-update` re-renders the unit (`--render-only`) and re-links the hooks against the new `${CLAUDE_PLUGIN_ROOT}`. Never `git pull` inside the plugin's directory.

## What's intentionally absent

- No inline help text. `/help` is forwarded as a `COMMAND` event; the agent owns the reply.
- No rate limiting. Low-volume chats; Telegram's own limits are forgiving.
- No multiplexing per instance. One bot token = one `bot.py` = one consumer; one checkout serves many.

## Design decisions

Why the bridge is shaped the way it is. Each entry captures the tradeoff so a future maintainer can judge whether the reason still applies before reverting.

### Task-agnostic transport
The bridge answers only the reserved commands above; every other slash command is a `COMMAND` event. A new consumer-side command never requires a bridge change.

### No second trust layer
Telegram identity is numeric and assigned by Telegram, so `users.json` + `chats.json` on `(user_id, chat_id)` is sufficient. Don't add a host-glob or services check on top: it would duplicate the protocol-level guarantee.

### Single-line events with JSON-encoded text
See "Event protocol". A multi-line emit would split one logical event across notifications.

### Outbound outside the bridge
`bin/tg-send` calls the Bot API itself and prints a receipt, so the sender knows whether a message left, and sending works while the bridge is down. A send handed to a running bridge gets no answer back: a message that never left looks like one that did. Don't route sends through `bot.py`.

### Consumer-owned runtime
Each bot's identity and auth boundary is consumer-scoped (different consumer → different token → different admins). Co-locating config with the consumer makes ownership unambiguous and lets one checkout serve N consumers via N units.

### Hooks live in `hooks/`, not `.claude/hooks/`
They are shipped code, not maintainer-session config. Consumers link `.claude/hooks/<hook>.py → <plugin>/hooks/<hook>.py`: one source of truth, fixes propagate. `.claude/` here is for maintainer sessions only.

### Skills ship as templates
`skills/start` and `skills/close` are the bring-up and close rituals a consumer session needs. The installer copies them into the consumer's `.claude/skills/`, where they become the consumer's to adapt (language, greeting, extra checks) and are never overwritten; `/tgbot-update` offers a diff. Being in the plugin's `skills/`, Claude Code also lists them as plugin skills. Keep them generic: no persona, no consumer names.

### watchd, Monitor as fallback
`Monitor` ends a watch after 30 minutes; watchd runs the tail for the whole session and its `seen` command (`turn.py --seen`) puts the 👀 on a message when the agent gets it, not at the end of the turn. The `start` skill falls back to `Monitor` only when watchd is not running.

### Auto-allow DM chats for authorized users
A private chat has `chat_id == user_id`; an allowed user's DM is by definition a chat the bridge should accept. Groups come only from `chats.json`.

### File-upload cap
20 MB on the cloud Bot API, 2000 MB with a local server (`TELEGRAM_BOT_API_URL`). No splitting or streaming: a local server is the fix.

## Traps to avoid

- **Don't move or delete a hook file before its settings entry is gone.** If the file doesn't exist at the configured path, every tool call fails with "hook error" (not "deny"), and Edit/Write/Bash can't repair it because they route through the broken hook. Order: update `settings.json` first, then move the file; or leave a symlink at the old path.
- **Don't change a hook's command line.** Running consumers call them by absolute path with fixed arguments.
- **Don't write runtime state to this repo.** All path resolution goes through `$CLAUDE_TGBOT_CONSUMER_DIR`.
- **Don't hardcode user-facing text.** It goes in `strings.py`, in English at least.
- **Don't add consumer-flavoured strings.** Command names, project paths, hosts, people or persona text belong in the consumer's repo; push back on a change that adds one.
- **Don't ship a tight bootstrap allow-list.** Approvals arrive as Telegram events, which reach the agent only once its watch runs; the tool calls before that (Bash, Skill, Monitor, ToolSearch, the Task tools) must be allowed without asking, or the first run deadlocks. Keep the template's bare-name entries; tighten only once the session is proven to bootstrap cleanly.
