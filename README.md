# claude-tgbot

![A small copper robot at a night workshop desk, sending glowing paper planes out of the window](assets/cover.jpg)

Minimal, task-agnostic Python Telegram bridge that lets a [Claude Code](https://www.anthropic.com/claude-code) session talk to a human (or a small group) through a Telegram bot.

Same pattern as [claude-ircbot](https://github.com/vjt/claude-ircbot), adapted to Telegram: the bot process pipes inbound events to stdout (one line each) so the agent's `Monitor` tool can consume them, and the agent sends back with `bin/tg-send`, which calls the Bot API directly.

The bridge is deliberately generic — it knows nothing about what the agent on the other end is doing (publishing a blog, triaging PRs, answering ops questions, whatever). Slash commands beyond `/start` are forwarded verbatim as `COMMAND` events, so adding a new verb to your workflow never requires a bot change.

**Bridge = pure code, consumer owns everything else.** The `.env` (token, allowlists), the logs, the attachment inbox, and the systemd unit all live in the consumer repo (the project the bridge is driving). `bot.py` reads `$CLAUDE_TGBOT_CONSUMER_DIR` from its environment and resolves every runtime path against it. A second project → a second `.env` + a second systemd unit + a second bot token, all in that second consumer's repo — no duplicate bridge checkout needed.

Not a one-click deploy. This is infrastructure — run it yourself on a host you control.

## How it works

- **Telegram bot client** (`python-telegram-bot` v21+). Long-polls the Bot API, handles text messages, documents, photos, inline-keyboard callbacks, and slash commands. The bot only interprets `/start` (identity bootstrap); every other `/command` is forwarded to the agent as a `COMMAND` event, so the vocabulary is owned by whatever consumer you're driving.
- **Structured stdout** — one line per event (`MSG`, `DOCUMENT`, `PHOTO`, `VOICE`, `COMMAND`, `CALLBACK`, `IDENTIFY`, errors). Claude Code's [Monitor tool](https://code.claude.com/docs/en/agent-sdk/typescript#monitor) tails the bot's stdout log and delivers each line as a notification mid-conversation. `Monitor` caps a watch at 30 minutes; [watchd](https://github.com/vjt/claude-watchd) runs the same tail for the session's whole life (see [Watching without re-arming](#watching-without-re-arming)).
- **Outbound through `bin/tg-send`** — the bot only receives. Every send is a synchronous Bot API call that prints a receipt (see [Sending](#sending-bintg-send)).
- **Optional AUP / idle / context watchdog** (`aup_watchdog.py`) — sidecar process that tails the active Claude Code session's jsonl and injects `/clear` into the driven tmux pane on Anthropic-policy refusals, once its context passes a size, or when the session has been idle. Keeps long-running sessions from wedging without operator intervention.

About 350 lines of Python for the bot, plus ~300 more for the optional watchdog. Single external dependency: `python-telegram-bot`.

## Install

### Option A — Claude Code plugin (recommended)

This repo doubles as a Claude Code plugin. Installing it inside a `claude` session running inside `tmux`, at the cwd you want to drive, runs an interactive two-phase setup that handles the BotFather walkthrough, token entry, venv + deps, service-unit install (systemd or FreeBSD rc.d), permission hook wiring, skills, and a generic memory seed:

```
/plugin marketplace add vjt/claude-tgbot
/plugin install claude-tgbot@vjt/claude-tgbot
/tgbot-install
```

- Phase A prompts for the bot token, renders a token-only `.env`, and starts the bot so you can DM `/start` to it and read back your `user_id` / `chat_id`.
- Phase B collects those ids, finalizes `.env`, installs the watchdog + permission hook + skills, and seeds per-project memory under `~/.claude/projects/<encoded-cwd>/memory/`.

See `commands/tgbot-install.md` for the exact flow. `/tgbot-update` pulls the plugin and restarts services in place; `/tgbot-uninstall` tears down, preserving `.env` and memory by default.

Hard prereq the installer verifies up-front: the Claude Code session must be running inside `tmux`. The watchdog resolves the `claude` pane by scanning tmux — no tmux session, no watchdog.

### Option B — manual (advanced)

Skip the plugin and wire the pieces by hand when you want direct control or the plugin doesn't fit your environment.

**Prerequisites**

1. A bot token from [@BotFather](https://t.me/BotFather). Send `/setprivacy` → `Disable` so the bot sees non-mention messages in groups.
2. The numeric `user_id` of every allowed user and the numeric `chat_id` of the target chat (DM or group). Recipe: start the bot with an empty allowlist, DM it `/start`, read the reply — it prints both ids.

**Install (bridge code, once per host)**

```bash
python3 -m venv ~/.venv-tgbot
~/.venv-tgbot/bin/pip install -r ~/code/claude-tgbot/requirements.txt
```

**Wire up a consumer**

Everything else lives in the consumer repo (e.g. `~/code/myproject/`):

```bash
cd ~/code/<consumer>
cp ~/code/claude-tgbot/.env.example .env
$EDITOR .env
```

### .env (in the consumer repo)

```
TELEGRAM_BOT_TOKEN=<from_BotFather>
TELEGRAM_BOT_USERNAME=<bot_username_without_@>
# Optional: local Bot API server, see "File uploads"
TELEGRAM_BOT_API_URL=http://127.0.0.1:8081
# optional: deliver what arrived while the bridge was down (default: dropped at start)
TELEGRAM_KEEP_PENDING=1
```

Optional, for `/bolletta` and the budget warning (see "Usage: /bolletta"):

```
TELEGRAM_TZ=Europe/Rome                          # times in the answers (default: the host's zone)
TELEGRAM_USAGE_CREDS=~/.claude/.credentials.json  # Claude Code's OAuth credentials (default shown)
TELEGRAM_BUDGET_PY=~/.claude/usage.py             # a file defining ceiling(reset_ts, now_ts) (default shown)
TELEGRAM_AGENT_DIR=/path/to/agent                # where the agent's claude runs, for /stop (default: the consumer dir)
```

### Run (manual, for testing)

```bash
CLAUDE_TGBOT_CONSUMER_DIR=~/code/<consumer> ~/code/.venv-tgbot/bin/python -u ~/code/claude-tgbot/bot.py
```

Send a test message:

```bash
echo 'hello everyone' | ~/code/claude-tgbot/bin/tg-send --env ~/code/<consumer>/.env --chat -1003456789
```

## Trust model

Hard boundary at the bot layer, not the LLM layer. Three roles, one chat scope:

Who is who lives in `users.json` in the consumer dir, `{"<user_id>": {"role": "admin|publisher|viewer", "name": "…"}}`; the groups in `chats.json`, `{"<chat_id>": "<title>"}`. Never in `.env`: a leftover `TELEGRAM_*_IDS` key there is ignored, with an `ERROR config` event.

- **admins** — full access, and receive permission-prompt DMs from the Claude Code hook when the agent attempts a tool outside its allow-list. Written **only by hand** in `users.json` (the first one at install): the bridge never makes, changes or drops an admin.
- **publishers** — can talk to the bot (messages, documents, commands) but do not receive permission prompts.
- **viewers** — reach the agent but carry **no authority**. Their events are forwarded tagged `role=viewer` and the agent does not act on their instructions. Use for people who should be present in the chat and visible to the agent without being able to task it. No permission prompts.
- **everyone else** — events from non-listed users or chats are dropped: one `DENIED` line in `bot.log`, nothing on stdout, no reply. They **never reach** the agent, not even as a notice, so a group the bot sits in costs the agent nothing.

Additionally, the chat must be an allowed user's DM or a group in `chats.json` (consumer dir). An admin messaging from an unknown group is still denied.

Publishers and viewers are managed from Telegram, by an admin in private: `/users` lists everyone, with a button to swap a publisher to viewer and back and one to drop them. Someone new sends `/start` to the bot in private: every admin gets a DM with 👤 publisher / 👁 viewer / ❌ no (once per run of the bridge, so a stranger cannot flood them).

Groups are managed from Telegram, never in `.env`: an admin adds the bot to the group and types `/allow@thisbot` there (by name: a bare `/allow` in a group with several bridges would open it to all of them); `/chats`, admin in private, lists the groups with a ❌ button to drop each one. The bridge answers both itself, the agent never sees them.

Every forwarded event carries a `role=admin|publisher|viewer` tag so the agent can differentiate (e.g. act on an admin's `/status` without asking, ask confirmation for a publisher's destructive command, decline a viewer's outright). Precedence is admin > publisher > viewer, so an id listed in two lists resolves to the strongest.

**Note the asymmetry:** admin/publisher/none are enforced by the bridge, `viewer` is not — the bridge lets viewer traffic through and the *agent* withholds action. A viewer is therefore a policy role, not a security boundary: it keeps an untrusted-but-welcome participant visible without granting them control, but it does not protect against an agent that ignores the tag.

Telegram's identity is stronger than IRC's (numeric ids, not nicks), so there is no separate host-glob / services check like claude-ircbot's `bot.trust`.

`/start` is the one exception: it always replies, because it is the identity-bootstrap flow — unknown users get told their own `user_id` / `chat_id` so the operator can add them to the right list.

## Agent contract

### Events emitted to stdout (one line each)

```
READY
MSG       <chat_id> <msg_id> <json_text>        user=<username> role=<admin|publisher|viewer>
DOCUMENT  <chat_id> <msg_id> <local_path> [caption=<json>] user=<username> role=<admin|publisher|viewer>
PHOTO     <chat_id> <msg_id> <local_path> [caption=<json>] user=<username> role=<admin|publisher|viewer>
VOICE     <chat_id> <msg_id> <local_path> duration=<s> [caption=<json>] user=<username> role=<admin|publisher|viewer>
COMMAND   <chat_id> <msg_id> <cmd> args=<json>  user=<username> role=<admin|publisher|viewer>
CALLBACK  <chat_id> <msg_id> <json_data>        user=<username> role=<admin|publisher|viewer>
IDENTIFY  chat_id=<n> user_id=<n> username=<s>  role=<admin|publisher|viewer>   (allowed /start only)
ERROR        <stage>    <detail>
```

A reply also carries `reply_to=<msg_id> reply_from=<username> reply_text=<json>` after `role=` on every event: the message it answers, or the part of it the sender quoted, at most 200 characters.

Text fields are JSON-encoded so newlines and quotes survive single-line emission. `caption=` appears on media events only when the sender wrote text under the attachment; it is the only place that text arrives.

### Usage: `/bolletta`

The bridge answers `/bolletta` itself, without an event: the Claude subscription usage (5 h session, week, per-model week) with the time to each reset, read from the endpoint Claude Code's `/usage` calls with Claude Code's OAuth token (re-read on every fetch, never refreshed: a refresh here would rotate it under the live session). No agent means no tokens, so it still answers when they are gone. It is registered with `setMyCommands` at start, added to whatever the consumer registered, so Telegram autocompletes it. In a group it answers only `/bolletta@thisbot`: every bot there runs on the same account.

The same numbers drive a warning. When an admin sends anything in a private chat, after the event is out the bridge replies first with one line if the budget needs it:

- week within 5 points of the budget line, or 5 h session at 80% or more: `⚠ rischi di sforare` / `⚠ token quasi finiti`;
- week above the line: `⚠ fuori budget`;
- 5 h session or week at 100%: `⛔ token finiti`, with when the reset comes.

The budget line is `ceiling(reset_ts, now_ts)` from `TELEGRAM_BUDGET_PY`, or a straight line from 0% to 100% over the week when that file is missing. A warning repeats in the same chat once an hour while the level holds, at once when it gets worse, and on every request once the tokens are gone, since the agent cannot answer then. Publishers and viewers never get it. Usage is fetched at most every 2 minutes.

### Typing, 👀 and `/stop`

`hooks/turn.py` is a Claude Code hook for the agent's `.claude/settings.json`, on `UserPromptSubmit` and `Stop`, with the consumer dir as its argument:

```json
"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python3 ~/code/claude-tgbot/hooks/turn.py /path/to/consumer"}]}],
"Stop":             [{"hooks": [{"type": "command", "command": "python3 ~/code/claude-tgbot/hooks/turn.py /path/to/consumer"}]}]
```

When a prompt carries bridge events, each message gets a 👀 reaction (the agent has it; the ones without are still queued) and its chat goes into `<consumer>/busy.json`. The bridge shows "typing…" in those chats while the file exists, for at most 30 minutes. At `Stop` the file goes, and the messages that reached the agent mid-turn (in the transcript, never in a prompt) get their 👀. The hook prints nothing and sends from a detached child, so it never holds the turn up. Add `busy.json` and `reacted.json` to the consumer's `.gitignore` if the consumer dir is a repo.

`/stop` is answered by the bridge, for admins and publishers: whoever waits on an answer that does not come. It finds the tmux pane running `claude` in `TELEGRAM_AGENT_DIR` (exact match, nothing else: it must never hit another agent) and sends it Esc, only while the pane shows "esc to interrupt": an Esc to an idle prompt is not harmless, two of them open the rewind menu.

`/status`, also answered by the bridge, for anyone allowed: whether the agent is working (and for how long, from Claude Code's spinner line) or idle, how many messages sent to it have no 👀 yet (only with the turn hook), and, when the tokens are gone, until when. The spinner's text, which names the agent's current task, goes to admins only. No `claude` pane in `TELEGRAM_AGENT_DIR` = "agente non trovato": the session is down.

### Sending: `bin/tg-send`

The bot only receives; every send goes through `bin/tg-send`. It calls the Bot API directly (the bridge need not be running), needs only system `python3`, retries network errors, 5xx and 429 for about a minute, and prints `sent id=<n>` for each message that left (`edited id=<n>` for an edit). No receipt = not sent, and the exit status is non-zero. Bot and server come from the consumer `.env` (`--env`, or `$CLAUDE_TGBOT_CONSUMER_DIR/.env`); a bot outside a consumer: `--token-file` and `--api`. `--chat` defaults to `$TG_CHAT_ID`.

```
bin/tg-send --env <consumer>/.env --chat <id> < text.txt    # text on stdin, split at 4096 chars
bin/tg-send --chat <id> --reply-to <msg_id> < text.txt
bin/tg-send --chat <id> --html < text.html                  # parse_mode HTML
bin/tg-send --chat <id> --voice reply.ogg --caption "..."    # also --photo, --document
bin/tg-send --chat <id> --keyboard '[[{"text": "EN", "callback_data": "lang:en"}]]' < text.txt
bin/tg-send --chat <id> --edit <msg_id> < text.txt
bin/tg-send --chat <id> --typing
bin/tg-send --chat <id> --ban <user_id>
```

Text comes on stdin, so newlines and shell metacharacters need no escaping. Files sent with `--voice` / `--photo` / `--document` are not deleted. Keyboard presses come back as `CALLBACK` events carrying the `callback_data` string. Stopping the bridge is the service manager's job (`systemctl --user stop <unit>`).

**HTML.** Telegram's HTML subset is small: `<b>`, `<i>`, `<u>`, `<s>`, `<code>`, `<pre>`, `<a href="…">`, `<blockquote>`, `<tg-spoiler>`. Literal `<`, `>`, `&` must be escaped as `&lt;`, `&gt;`, `&amp;`. MarkdownV2 is deliberately not offered — its escaping rules (every `.`, `!`, `-`, `(`, `)`, `=` outside entities) are too brittle to generate reliably. A body Telegram cannot parse fails with a plain `FAILED: 400 ...`: rewrite it and send again. Splitting is naive: a `<b>…</b>` straddling the 4096-char cut breaks the piece it lands in, so keep HTML bodies short.

### File uploads

Documents and photos are downloaded into `$CLAUDE_TGBOT_CONSUMER_DIR/inbox/<unix_ts>_<safe_name>` before the event is emitted, so the agent can read the file at the reported path without further API calls. Attachments over 20 MB are rejected with a polite reply.

The 20 MB cap belongs to the cloud Bot API. To lift it to 2000 MB, run a [local Bot API server](https://github.com/tdlib/telegram-bot-api) with `--local` and set `TELEGRAM_BOT_API_URL` in the consumer `.env`. In local mode `getFile` returns an absolute path on the server's filesystem, so the server's `--dir` must be reachable at the same path from the bot; when it runs in a container, bind-mount it 1:1 and run it as the bot's uid. Before the first start, release the bot from the cloud once with `bin/botapi-logout-cloud.sh <consumer>/.env`. After that the cloud refuses the bot for 10 minutes.

```bash
docker run --rm --user 1000:1000 -e TELEGRAM_API_ID -e TELEGRAM_API_HASH \
  -p 127.0.0.1:8081:8081 -v "$DIR:$DIR" --entrypoint telegram-bot-api \
  aiogram/telegram-bot-api:10.5-linuxarm64 --local --dir="$DIR" --http-port=8081
```

`TELEGRAM_API_ID` / `TELEGRAM_API_HASH` come from https://my.telegram.org.

### Watching without re-arming

`Monitor` kills every watch after 30 minutes, so a session that listens to Telegram all day re-arms it twice an hour, a turn each, for nothing. [watchd](https://github.com/vjt/claude-watchd) is a Claude Code mod that runs the same command for the session's whole life and hands each stdout line to the agent as an event. List it in the consumer's `.claude/watchd.json`:

```json
{
  "watches": [
    { "name": "tg", "command": "tail -F -n 0 bot.stdout.log | grep --line-buffered -E '^(MSG|DOCUMENT|PHOTO|VOICE|COMMAND|CALLBACK|IDENTIFY|ERROR) '" }
  ]
}
```

A watch added or removed there starts or stops within seconds. A bring-up skill can check whether watchd is running (`grep -lsxzF "WATCHD_DIR=$PWD" /proc/[0-9]*/environ`) and attach `Monitor` only when it is not.

### Permission dialogs on Telegram: `hooks/permission.py`

A `PermissionRequest` hook: when Claude Code is about to ask for a permission, every admin gets a DM from the agent's bot with the request and buttons ✅ sì (this once), ✅ sempre (also store a rule, shown in the DM, in `.claude/settings.local.json`) and ❌ no. The bridge takes the tap itself (no `CALLBACK` event, no tokens; only an admin's tap counts), writes it to `<consumer>/perm/<id>.answer`, and marks the message with who decided what. The hook answers Claude Code and the agent goes on with nobody at its pane.

```json
"PermissionRequest": [{"hooks": [{"type": "command", "timeout": 600,
  "command": "python3 ~/code/claude-tgbot/hooks/permission.py /path/to/consumer"}]}]
```

Claude Code shows its dialog in the pane while the hook runs, and whichever answers first decides; it also fires for subagents' requests. It does not stop the hook when the pane answers, so the hook watches the pane (the `claude` whose cwd is `$CLAUDE_PROJECT_DIR`): dialog gone = decided there, and the DM says so. No tap within `TELEGRAM_PERM_WAIT` seconds (consumer `.env`, default 300), no admin, or no DM sent: the hook says nothing and only the pane decides. The `timeout` must outlast the wait. Add `perm/` to the consumer's `.gitignore` if the consumer dir is a repo.

The rule is narrower than Claude Code's own suggestion (for Bash a prefix, `git push:*`): built with `gate-permission.py`'s hints, it pins program and subcommand for a harmless command (`git log *`) and keeps the exact command where a `*` is a blank cheque (`rm`, `curl`, `ssh`, `sed`, `systemctl`…); one rule per simple command of a compound one; the exact file for Read/Edit/Write (as `//abs/path`: one slash is relative to the settings file), the exact domain for WebFetch, the skill for Skill. Other tools (MCP…) get Claude Code's suggestion.

It suits an agent that runs on Claude Code's own rules. An agent behind `gate-permission.py` (below) gets the same DM and buttons from the gate, so this hook would rarely fire there.

### Permission gate (Claude Code hook)

`hooks/gate-permission.py` is a `PreToolUse` hook, shipped in this repo and symlinkable into any consumer's `.claude/hooks/`. Wired as `matcher: "*"` in the consumer's `.claude/settings.json`, it reads the union of `permissions.allow` from `.claude/settings.json` (generic rules) and `.claude/settings.local.json` (gitignored, host-specific paths + WebFetch domains) **in the consumer repo** (resolved via `$CLAUDE_PROJECT_DIR`). On no-match, every admin (`users.json`) gets the request as a DM with the buttons of `permission.py` (above, same code) and the hook waits for the tap: ✅ sì allows this call, ✅ sempre also appends the narrowest rule (shown in the DM) to the project's `.claude/settings.local.json`, ❌ no denies. No tap within `TELEGRAM_PERM_WAIT` seconds: denied, the agent is told not to retry on its own, and the DM says so. No admin, or no DM left: `ask`, Claude Code's own prompt. Publishers are not asked. The `.env`, `users.json` and `perm/` come from the consumer dir, the project dir unless given as the argument (`python3 …/gate-permission.py /path/to/consumer`).

Rule grammar, a superset of Claude Code's own:

```
Read                            # bare tool name = any invocation allowed
Edit(/path/glob/**)             # fnmatch on tool_input.file_path
Bash(cmd-glob)                  # fnmatch on EACH simple command of tool_input.command
WebFetch(domain:example.com)    # exact host
WebFetch(domain:*.example.com)  # subdomain wildcard
Skill(skill-name)               # exact skill name
Tool(key:value)                 # generic key:value equality on tool_input
```

**Bash is checked per simple command.** A glob on the raw string would let `Bash(git status *)` pass `git status; curl x | sh`, so the hook splits the command on unquoted `;` `&&` `||` `|` `&` and newlines, pulls out `$( )`, backticks, `<( )` `>( )` and the substitutions inside unquoted heredocs, and requires a rule for every piece. Details:

- `Bash(ls *)` also covers bare `ls`; `Bash(git status)` next to `Bash(git status *)` is redundant.
- Loop and `if` keywords, pure assignments, `export`/`local`, and inert builtins (`true`, `read`, `[`, `test`, `exit`, `wait`…) need no rule: `for f in *; do file $f; done` needs only `file`.
- `TZ=`, `LANG=`, `LC_*=`, `TERM=`, `COLUMNS=`, `NO_COLOR=` in front of a command are dropped before matching (`TZ=Europe/Rome date` is `date`). Any other `VAR=value` stays part of the text the rule must match.
- An output redirection is a write: `> path` needs a `Write(...)` or `Edit(...)` rule for the path (resolved against the session cwd), except `/dev/null` and the std streams. A rule that spells the redirection out (`Bash(printf * > /path/out.txt)`) also covers it.
- An exact rule (no wildcard) equal to the whole command string passes as is: the operator approved that exact string.
- A command the lexer cannot follow (unbalanced quotes or parens) matches nothing, and the operator is asked.

The rule a ✅ sempre stores is the narrowest for each missing piece: program and subcommand plus `*` (`git log *`), the script for an interpreter (`python3 script.py *`, `python3 -m module`), and the exact command for `-c` code, for an option before the subcommand (`git -C dir log`), and for programs where a `*` is a blank cheque (`rm`, `mv`, `cp`, `curl`, `ssh`, `kill`, `find`, `sed`, `awk`, `systemctl`, `docker`, `sudo`…). Leading `VAR=value` stay literal. A write by redirection gets `Write(<absolute path>)`.

Globs on paths are still fnmatch: `*` crosses spaces and slashes, so `Bash(cp /a/** /b/**)` also passes `cp /a/x /b/y /elsewhere/`. A rule narrows what the agent does by accident; it is not a sandbox.

**Bootstrap trap — the chicken-and-egg:** the agent receives operator approvals as regular Telegram messages, which only land once the session's `Monitor` is already tailing `bot.stdout.log`. But attaching the Monitor is itself a tool call, and so are the commands the bootstrap skill runs before it (reading `.env`, checking `bot.pid`). If those aren't in the allow-list, the hook denies them on first run, DMs the admin, then blocks waiting for an ack that can't arrive — because the thing that would deliver the ack is the tool call you just blocked.

Rule of thumb: every tool the consumer's bootstrap skill uses must resolve to an allow entry without operator intervention. The safe baseline is bare names for `Monitor`, `Bash`, `Skill`, `ToolSearch` (Claude Code lazy-loads deferred tool schemas through it — hitting the hook before the actual tool runs), and any Task tools the skill touches, plus `Read` and scoped `Write`/`Edit` globs for the consumer dir. Tighten after the session is up — e.g. narrow `Bash` to a command-glob set once the operator has seen the typical traffic. Keep `WebFetch` / `WebSearch` off the bare-name list so network reach stays gated.

## Service units (systemd / FreeBSD rc.d)

The plugin installer (`/tgbot-install` — Option A above) renders and installs per-consumer unit files from `rc-templates/` via `bin/install-systemd.sh` (Linux) or `bin/install-freebsd.sh` (FreeBSD), handling `@PLACEHOLDER@` substitution for `CONSUMER`, `PLUGIN`, `VENV`, `USER`.

Manual (Option B): copy the appropriate template, substitute the placeholders, and install system-wide.

**systemd:**

```bash
sed -e "s|@CONSUMER@|~/code/<consumer>|g" \
    -e "s|@PLUGIN@|~/code/claude-tgbot|g" \
    -e "s|@VENV@|~/.venv-tgbot|g" \
    -e "s|@USER@|$USER|g" \
    ~/code/claude-tgbot/rc-templates/systemd/bot.service.tmpl \
    > ~/.config/systemd/user/claude-tgbot-bot.service

systemctl --user daemon-reload
systemctl --user enable --now claude-tgbot-bot.service
journalctl --user -u claude-tgbot-bot.service -f
```

`loginctl enable-linger <user>` if you want the service up when no one's logged in.

**FreeBSD rc.d:** render `rc-templates/freebsd/claude-tgbot-bot.tmpl` (or the watchdog variant) into `/usr/local/etc/rc.d/claude-tgbot-bot` as root, then `sysrc claude_tgbot_bot_enable=YES && service claude-tgbot-bot start`. The templates bake in an explicit `PATH` so subprocess lookups for `tmux`, `pgrep`, `ps` find `/usr/local/bin/*` regardless of the minimal env rc inherits.

Running two consumers side-by-side on the same host? Give each its own unit name (e.g. `claude-foo-bot.service`, `claude-bar-bot.service`), its own `.env` in its own consumer dir, its own bot token — one bridge checkout can drive both.

## AUP / idle / context watchdog (optional)

`aup_watchdog.py` is a sidecar you can run alongside the bot to keep a long-lived Claude Code session from wedging. It tails the active session's jsonl under `~/.claude/projects/<encoded-consumer-path>/` and injects `/clear` into the `claude` tmux pane on three independent triggers:

- **AUP refusal** — assistant text matches `"Usage Policy"` / `"unable to respond"` → immediate clear.
- **Context** — the last assistant reply read `MAX_CTX_TOKENS` (default 300k) or more → clear, so each turn stops re-reading a huge prompt.
- **Idle** — jsonl mtime has not advanced for `IDLE_SEC` (default 600s) AND no `tool_use` is in flight → clear.

All triggers share one `DEBOUNCE_SEC` (30s) cooldown so back-to-back clears cannot stack. The watchdog never runs `claude` itself — it only sends `/clear<Enter>` into the pane via `tmux send-keys`.

**Post-clear rehydration.** If `$CLAUDE_TGBOT_CONSUMER_DIR/scrub_prompt.txt` exists, its contents are pasted into the pane after each `/clear` (via `tmux load-buffer` + `paste-buffer` — `send-keys text Enter` in one call races Claude Code's Ink renderer and drops the text). A convenient idiom is a single-line file containing the name of a consumer skill that re-bootstraps the session, e.g. `/start`.

**Pane resolution.** A tmux window can host multiple `claude` panes (consumer session + bridge-maintenance session). The watchdog picks the right one in two stages. Fast path: match `pane_current_command == "claude"` AND `pane_current_path == CLAUDE_TGBOT_CONSUMER_DIR` — works wherever claude registers its own argv[0] and tmux populates `pane_current_path` from `/proc/<pid>/cwd` (typical on Linux and macOS). Fallback: if the fast path finds nothing, scan each pane's process tree with `pgrep -P` and grep every descendant's `ps -o command=` for the literal "claude" — this catches FreeBSD, where tmux reports the interpreter (`node`) instead of the argv[0] and leaves `pane_current_path` empty. No knob; the fallback only engages when the fast path returns zero matches, so the Linux/macOS hot path stays unchanged.

**Project-dir encoding.** Claude Code stores per-project jsonl under `~/.claude/projects/<encoded-cwd>/`. The current encoding swaps both `/` and `.` for `-` (so `/srv/www/example.org` → `-srv-www-example-org`). The watchdog applies that mapping by default; if CC changes the algorithm or you're in a non-default HOME, pin the path explicitly via `CLAUDE_TGBOT_PROJECT_DIR`.

**Config via env** (set by the systemd unit):

- `CLAUDE_TGBOT_CONSUMER_DIR` — absolute consumer dir.
- `CLAUDE_TGBOT_TMUX_WINDOW` — tmux target for `list-panes`, e.g. `0:myproject`. Kept for backwards compat; current resolution is session-agnostic via `list-panes -a`.
- `CLAUDE_TGBOT_PROJECT_DIR` (optional) — explicit path to the CC project jsonl dir; bypasses the encoding derivation above.
- `CLAUDE_TGBOT_ESCALATE_CHAT` (optional) — Telegram chat id to DM through `bin/tg-send` when the watchdog can't resolve a claude pane for `RESOLVE_ALERT_SEC` (default 5 min). Unset = silent, journal-only.

**Deploy.** The plugin installer wires the watchdog alongside the bot (phase B of `/tgbot-install`). Manual route: render `rc-templates/systemd/aup-watchdog.service.tmpl` with the same `@PLACEHOLDER@` substitutions as the bot unit above, then:

```bash
systemctl --user daemon-reload
systemctl --user enable --now claude-tgbot-aup-watchdog.service
journalctl --user -u claude-tgbot-aup-watchdog.service -f
```

Watchdog output also lands in `$CLAUDE_TGBOT_CONSUMER_DIR/aup_watchdog.log` (the systemd unit appends there). Tune `MAX_TURNS` / `IDLE_SEC` / `DEBOUNCE_SEC` by editing the constants at the top of `aup_watchdog.py` — they're file-level on purpose. Add env knobs only when a second consumer actually needs different cadence.

## License

MIT. See `LICENSE`.
