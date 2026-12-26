# claude-tgbot

![A small copper robot at a night workshop desk, sending glowing paper planes out of the window](assets/cover.jpg)

A minimal, task-agnostic Telegram bridge that lets a [Claude Code](https://www.anthropic.com/claude-code) session talk to a person, or a small group, through a Telegram bot.

The bridge process (`bot.py`) writes every inbound Telegram event to stdout, one line each; the session hears those lines through [watchd](https://github.com/vjt/claude-watchd) (or the `Monitor` tool) and answers with `bin/tg-send`, which calls the Bot API directly. The bridge knows nothing about what the agent does: every slash command it does not answer itself reaches the agent as a `COMMAND` event, so a new verb in your workflow never needs a bridge change.

**Bridge = pure code, the consumer owns everything else.** The consumer is the directory the session runs in. Its `.env` (the token), `users.json` and `chats.json` (who reaches the agent), the logs and the attachment inbox all live there; `bot.py` reads `$CLAUDE_TGBOT_CONSUMER_DIR` and resolves every runtime path against it. One plugin checkout serves N consumers on a host: N bot tokens, N services, named after each consumer.

Not a one-click deploy: this is infrastructure, run it on a host you control.

## Setup from zero

You need: Linux with systemd user services (lingering on) or FreeBSD, `tmux`, `python3`, Claude Code, and a Telegram account.

1. **Start Claude Code inside tmux, in the consumer dir** (the project the agent works on): `tmux new -s agent`, `cd /path/to/consumer`, `claude`.
2. **Install the plugins**, watchd first (it is how the session hears the bridge):
   ```
   /plugin install watchd --marketplace vjt/claude-watchd
   /plugin install claude-tgbot --marketplace vjt/claude-tgbot
   ```
3. **Run `/tgbot-install`.** It walks you through @BotFather; you write the token into `.env` yourself, from a shell of your own (it never goes through the conversation). It creates `~/.venv-tgbot`, installs and starts the bridge service.
4. **DM your bot `/start`.** It answers with your `user_id`; tell it to the installer, which writes `users.json` with you as the admin.
5. **Groups:** add the bot to a group and type `/allow@<yourbot>` there. Other people: they DM the bot `/start`, you get a DM with 👤 publisher / 👁 viewer / ❌ no buttons.
6. **Hooks:** the installer links `gate-permission.py`, `permission.py` and `turn.py` into `.claude/hooks/` and wires them in `.claude/settings.json` (or tells you what to merge into yours), adds the watchd `tg` watch to `.claude/watchd.json` and seeds the session's memory.
7. **Start the session:** exit and start `claude` again in the consumer dir, inside tmux (hooks load at start), then run `/start`. It checks the service, makes sure the watch runs and greets you on Telegram.

Later: `/tgbot-update` after `/plugin update claude-tgbot`; `/tgbot-uninstall` to remove it (it keeps `.env`, users and memory unless you ask).

## How it works

- **Telegram client** (`python-telegram-bot` v21+). Long-polls the Bot API, takes text, documents, photos, voice notes and audio, anything else as a `MSG` naming what arrived, button taps and slash commands.
- **Structured stdout** — one line per event (`MSG`, `DOCUMENT`, `PHOTO`, `VOICE`, `COMMAND`, `CALLBACK`, `IDENTIFY`, `ERROR`, `FATAL`). The service appends it to `<consumer>/bot.stdout.log`; watchd tails that file for the session's whole life.
- **Outbound through `bin/tg-send`** — the bridge only receives. Every send is a synchronous Bot API call that prints a receipt.
- **Hooks** — a permission gate and Claude Code's permission dialog as Telegram DMs with buttons, 👀 on the messages the agent has seen and "typing…" while it works.

Single external dependency for the bridge: `python-telegram-bot`. `tg-send` and the hooks run on the system `python3`, stdlib only.

## Files in the consumer dir

| file | what | written by |
|---|---|---|
| `.env` | bot token and options (`.env.example`) | you |
| `users.json` | `{"<user_id>": {"role": "admin\|publisher\|viewer", "name": "…"}}`, with `"off": true` for one turned off | the first admin by hand; the rest the bridge |
| `chats.json` | `{"<chat_id>": "<title>"}`, the groups it listens in; `{"title": …, "addressed_only": true}` only lets through what names or answers the bot | the bridge (`addressed_only`: the 🔕/🔔 button of `/chats`) |
| `bot.stdout.log` | the event stream | the service |
| `bot.log` | raw log: in, out, denied | the bridge |
| `inbox/` | downloaded attachments | the bridge |
| `outbox/` | what the agent sends with `tg-send`: message bodies, files | the agent |
| `perm/` | pending permission requests, their answers and outcomes (`<id>.json`, `.answer`, `.done`) | hooks + bridge |
| `busy.json`, `reacted.json` | "typing…" chats, messages that got 👀 | `turn.py` |
| `.claude/hooks/*.py` | links into the plugin's `hooks/` | installer |
| `.claude/watchd.json` | the `tg` watch | installer |

The installer adds the runtime ones to the consumer's `.gitignore`.

## Configuration

Every key the code reads is in [`.env.example`](.env.example), one line each. The main ones:

| key | default | |
|---|---|---|
| `TELEGRAM_BOT_TOKEN` | — | required |
| `TELEGRAM_LANG` | `en` | `it` for Italian; every text the bridge and the hooks write is in [`strings.py`](strings.py) |
| `TELEGRAM_KEEP_DAYS` | `30` | files in `inbox/` and `outbox/` older than this are deleted, at start and then daily; `0` keeps them forever |
| `TELEGRAM_KEEP_PENDING` | off | `1` delivers what arrived while the bridge was down (Telegram keeps it 24 h); otherwise the bridge starts with `drop_pending_updates` and those messages are lost |
| `TELEGRAM_AGENT_DIR` | the consumer dir | where the agent's `claude` runs, for `/stop` and `/status` |
| `TELEGRAM_CLEAR_CMD` | off | the command `/clear` runs, without a shell: e.g. `systemctl --user kill -s SIGUSR1 claude-watchdog@mybot` ([claude-watchdog](https://github.com/vjt/claude-watchdog)) |
| `TELEGRAM_MODELS` | off | the models `/model` offers as buttons, Claude Code `/model` aliases or ids, space- or comma-separated: e.g. `opus sonnet haiku` |
| `TELEGRAM_CTX_WINDOW` | guessed | the agent's context window in tokens, for the percentage in `/status`: transcripts do not record it, so without this key a `[1m]` model id means 1000000, anything else 200000 |
| `TELEGRAM_PERM_WAIT` | `300` | seconds a permission DM waits for a tap |
| `TELEGRAM_BOT_API_URL` | cloud | a local Bot API server (see "File uploads") |
| `TELEGRAM_USAGE` | off | `1` turns on the usage report (see below: it reads Claude Code's OAuth token) |
| `TELEGRAM_STATUS_COMPONENTS` | the API, Claude Code | with the usage report on, the status page components whose trouble `/status` and the warning report (see below) |

Users and groups are never in `.env`: a leftover `TELEGRAM_*_IDS` key there is ignored, with an `ERROR config` event.

## Trust model

Hard boundary at the bridge, not in the LLM. An update reaches the agent only if its sender is in `users.json` **and** its chat is a group in `chats.json` or the DM of a user in `users.json`. Everything else is dropped: one `DENIED` line in `bot.log`, nothing on stdout, no reply, so a group the bot sits in costs the agent nothing.

- **admin** — full access, gets the permission DMs, manages everyone else. Written **only by hand** in `users.json`, where a change counts at once, no restart: the bridge never makes, changes or drops an admin.
- **publisher** — talks to the agent (messages, files, commands), no permission DMs.
- **viewer** — reaches the agent with **no authority**: events arrive tagged `role=viewer` and the agent must not act on them. A policy role, not a security boundary: it relies on the agent honouring the tag.

Publishers, viewers and groups are managed from Telegram, by an admin, never in a file by hand: `/users` in private lists everyone with buttons to turn someone off and on again (⏸ / ▶️), swap a role, or drop someone (❌); an unknown user's `/start` in private sends every admin a DM with 👤 publisher / 👁 viewer / ❌ no (once per run of the bridge, so a stranger cannot flood them); `/allow@<bot>` in a group lets the bridge listen there (by name: a bare `/allow` in a group with several bridges would open it to all of them); `/chats` in private lists the groups with a ❌ button each.

Someone turned off stays in the list with role and name, and is a stranger to the bridge until turned on again: nothing it writes reaches the agent, no command answers it but `/start` with its ids, and that `/start` sends the admins no request. A new role does not turn it on.

Telegram identities are numeric and assigned by Telegram, so there is no second check on top of them.

## Commands the bridge answers itself

The agent never sees these: they cost no tokens, work when the agent is busy or out of tokens, and the agent cannot change who reaches it. They are registered with `setMyCommands` at start, after whatever the consumer registered, so Telegram autocompletes them.

| command | who | what |
|---|---|---|
| `/start` | anyone | your `user_id` and `chat_id`; for an allowed user also an `IDENTIFY` event; for an unknown one in private, the access request to the admins |
| `/stop` | admin, publisher | Esc to the agent's tmux pane (the `claude` in `TELEGRAM_AGENT_DIR`, exact match), only while it shows "esc to interrupt": an Esc to an idle prompt is not harmless, two open the rewind menu |
| `/clear` | admin | only with `TELEGRAM_CLEAR_CMD`: runs it, so the watchdog warns the agent, waits for the turn to end and types `/clear` and the resume prompt |
| `/model` | admin | only with `TELEGRAM_MODELS`: the model of the agent's last reply (from its newest transcript) and a button per model; `/model <name>` or a tap types `/model <name>` into the agent's pane, only with no turn running and the input box empty, and answers with Claude Code's own line ("Set model to …"). Claude Code also saves it as the default for that user's new sessions |
| `/status` | anyone allowed | working (for how long, from Claude Code's spinner; its text, the current task, to admins only) or idle; how full its context is (the tokens its last reply read, from its newest transcript, over `TELEGRAM_CTX_WINDOW`), with a dot by tokens, not by share of the window: 🟡 from 200k, 🟠 from 350k, 🔴 from 500k; its subagents (Claude Code's `subagents/` of every session of the agent's dir: running = not marked finished and its transcript written in the last 15 minutes; to admins one line each, description, model, for how long, the last tool and when, plus those finished in the last 10 minutes; to the others only how many run); how many messages sent to the agent have no 👀 yet (with `turn.py`); with the usage report on, the budget warning (to everyone once the tokens are gone, to admins at any level) and the components of Anthropic's status page the agent needs that are not operational |
| `/users` | admin, private | who reaches the agent, with buttons |
| `/chats` | admin, private | the groups, with a ❌ button each |
| `/allow@<bot>` | admin, in the group | listen in this group |
| `/usage` (`/bolletta` with `TELEGRAM_LANG=it`) | anyone allowed | only with `TELEGRAM_USAGE=1`, see below; in a group only as `/usage@<bot>` |

Every other `/command` is forwarded as a `COMMAND` event.

## Usage report (opt-in)

> **Warning.** With `TELEGRAM_USAGE=1` the bridge reads **Claude Code's OAuth token** from `~/.claude/.credentials.json` (`TELEGRAM_USAGE_CREDS`) and calls `api.anthropic.com/api/oauth/usage`, the **undocumented** endpoint Claude Code's own `/usage` uses. It may change or break without notice. The token is re-read on every fetch and never refreshed (a refresh would rotate it under the live session). Off by default; leave it off unless you accept that.

On, the bridge answers `/usage` (`/bolletta` in Italian) with the subscription usage — 5 h session, week, per-model week — and the time to each reset (`TELEGRAM_TZ`, default the host's zone). The same numbers drive a warning: when an admin sends anything in a private chat, the bridge replies first, after the event is out, with one line if the budget needs it:

- week within 5 points of the budget line, or 5 h session at 80% or more: at risk / tokens nearly gone;
- week above the line: over budget, by how many points;
- 5 h session or week at 100%: tokens gone, with when the reset comes.

The verdict is the day's budget: what is left of the week at midnight (`TELEGRAM_TZ`), shared over the time left to the reset in proportion to today's share of it (a full day in mid-week, the hours from the week's start to midnight on its first day, everything left on its last). Spent today is the percent now minus the percent at midnight. Over the day's budget is over, past 80% of it at risk; overspend today and tomorrow's budget shrinks, and the other way round. The bridge fetches the usage every 10 minutes on its own and keeps a sample (time, weekly percent, the 5-hour session's percent) in `<consumer>/usage-samples.json`, the current week's, so the midnight one is there whether anyone asks or not; without it (the bridge was down at midnight) the week's line decides. `/usage` adds a line «today X% of Y%». Over or at risk, the warning adds when the tokens run out at the pace of the last 24 hours (a whole day-night cycle, so the hour you look does not bias it; the week so far until there is a sample 12 hours old), and how long they stay gone until the reset, if that comes first. The `/usage` answer shows the verdict alone under its numbers; `/status` and the warning carry the numbers too.

The budget line is `ceiling(reset_ts, now_ts)` from the Python file `TELEGRAM_BUDGET_PY` (default `~/.claude/usage.py`, loaded only with the report on), or a straight line from 0% to 100% over the week when that file is missing. A warning repeats in the same chat once an hour while the level holds, at once when it gets worse, and on every request once the tokens are gone. Publishers and viewers never get it. Usage is fetched at most every 2 minutes, and once per account, not per bridge: bridges that read the same credentials file share the last answer in `$XDG_CACHE_HOME/claude-tgbot/usage-<key>.json` (default `~/.cache`) under a lock, so one of them calls and the others take its answer. The samplers wake together at the start of each 10-minute slot (wall clock) and take any answer from that slot: one call per slot per account, one sample per slot per bridge. The endpoint answers 429 to several calls of one account at once. A failed call is shared too, for 2 minutes or the 429's `Retry-After` if longer, and the samplers try again every 2 minutes while the slot lasts.

Anthropic's own status counts too: the report on, the bridge also reads the public status page (`status.anthropic.com/api/v2/summary.json`, no token, at most every 2 minutes) for the components the agent needs, `TELEGRAM_STATUS_COMPONENTS` (comma-separated names as the page shows them; default `Claude API (api.anthropic.com),Claude Code`). A major outage warns like tokens gone (on every request), a partial outage or maintenance like a risk; a slowdown only shows in `/status`, which lists every one of those components that is not operational.

The same verdict for another program, a status page for instance: `python3 usage.py <consumer dir>` prints one JSON line, `{"at": <newest sample, epoch>, "level": 0-3 (ok, at risk, over, gone), "lines": [<the /usage lines, the week's first>, <the status page's>], "week": {"pct", "line", "level"}, "today": {"spent", "budget"}, "session": {"pct", "reset", "level"}, "chart": {"reset", "hourly", "line"}}`: `week` and `today` the numbers behind the lines in percent of the week (`today` only with a sample near midnight); `session` the 5 h session, its reset an epoch (`null` with no window open), only on a plan that has it and until that reset; each its own level, the verdict's the worst of them and of the status page's; `chart` the week drawn, the reset as an epoch, the percent at the last sample of each hour since the week's start (`null` for an hour without one) and the budget line at the week's start and at the reset. It reads the consumer's `.env`, the bridge's samples and, for the session, the account's last shared answer: no token, no call to the usage endpoint, nothing written.

## Agent contract

### Events (stdout, one line each)

```
READY
MSG       <chat_id> <msg_id> <json_text>        user=<username> role=<admin|publisher|viewer>
DOCUMENT  <chat_id> <msg_id> <local_path> [caption=<json>] user=<username> role=<…>   (videos and video notes too)
PHOTO     <chat_id> <msg_id> <local_path> [caption=<json>] user=<username> role=<…>
VOICE     <chat_id> <msg_id> <local_path> duration=<s> [caption=<json>] user=<username> role=<…>
COMMAND   <chat_id> <msg_id> <cmd> args=<json>  user=<username> role=<…>
CALLBACK  <chat_id> <msg_id> <json_data>        user=<username> role=<…>
IDENTIFY  chat_id=<n> user_id=<n> username=<s> role=<…>     (allowed /start only)
ERROR     <stage> <detail>
FATAL     <detail>                                         (the bridge is exiting)
```

A sender without a username comes with the name as JSON (`user="Ann Lee"`), and so does every other name here. An edited message comes again with `edited=1` at the end. A command counts as one only in a new message its sender wrote: in a forward or an edit it is text (`MSG`). A forward carries `fwd_from=<username> fwd_id=<id>` after `role=`: who wrote it (`fwd_id=hidden` when they hide forwards; `user=` is who forwarded it). A reply also carries `reply_to=<msg_id> reply_from=<username> reply_text=<json>` after `role=`: the message it answers, or the part the sender quoted, at most 200 characters. Text fields are JSON-encoded so newlines and quotes survive one-line emission. `caption=` appears only when the sender wrote text under the attachment. Anything else (sticker, video, location…) arrives as a `MSG` whose text names it, e.g. `"[Sticker]"`. `CALLBACK` is for buttons the agent sent with `--keyboard`; the bridge's own buttons (permissions, `/users`, `/chats`) never reach it.

### Listening: watchd

`Monitor` ends every watch after 30 minutes, so a session listening all day re-arms it twice an hour, a turn each. [watchd](https://github.com/vjt/claude-watchd) runs a command for the session's whole life and hands each stdout line to the agent: it starts a turn when the session is idle, and gets in between tool calls when one runs. The installer adds this watch to `<consumer>/.claude/watchd.json`:

```json
{
  "watches": [
    {
      "name": "tg",
      "command": "tail -F -n0 /path/to/consumer/bot.stdout.log | grep --line-buffered -E '^(MSG|DOCUMENT|PHOTO|VOICE|COMMAND|CALLBACK|IDENTIFY|ERROR|FATAL) '",
      "seen": ["python3", "/path/to/consumer/.claude/hooks/turn.py", "--seen", "/path/to/consumer"]
    }
  ]
}
```

`seen` runs whenever the watch's lines reach the agent, with those lines on stdin: `turn.py --seen` puts the 👀 on those messages right then, not at the end of the turn. The `start` skill checks the watch runs and falls back to `Monitor` when watchd is not there.

### Sending: `bin/tg-send`

The bridge only receives; every send goes through `bin/tg-send`. It calls the Bot API directly (the bridge need not be running), needs only the system `python3`, retries network errors, 5xx and 429 for about a minute, and prints `sent id=<n>` for each message that left (`edited id=<n>`, `reacted id=<n>`). No receipt = not sent, and the exit status is non-zero. Bot and server come from the consumer `.env` (`--env`, or `$CLAUDE_TGBOT_CONSUMER_DIR/.env`); a bot outside a consumer: `--token-file` and `--api`. `--chat` defaults to `$TG_CHAT_ID`.

```
tg-send --env <consumer>/.env --chat <id> < text.txt    # text on stdin, split at 4096 chars
tg-send --chat <id> --reply-to <msg_id> < text.txt
tg-send --chat <id> --html < text.html                  # parse_mode HTML
tg-send --chat <id> --voice reply.ogg --caption "..."    # also --photo, --document
tg-send --chat <id> --keyboard '[[{"text": "EN", "callback_data": "lang:en"}]]' < text.txt
tg-send --chat <id> --edit <msg_id> < text.txt
tg-send --chat <id> --react <msg_id> [--emoji 👀]
tg-send --chat <id> --typing
tg-send --chat <id> --ban <user_id>
```

Text comes on stdin, so newlines and shell metacharacters need no escaping. Files sent with `--voice` / `--photo` / `--document` are not deleted. Button taps come back as `CALLBACK` events carrying the `callback_data`.

**HTML.** Telegram's subset: `<b>`, `<i>`, `<u>`, `<s>`, `<code>`, `<pre>`, `<a href="…">`, `<blockquote>`, `<tg-spoiler>`; literal `<`, `>`, `&` as `&lt;`, `&gt;`, `&amp;`. MarkdownV2 is deliberately not offered — its escaping rules are too brittle to generate reliably. A body Telegram cannot parse fails with a plain `FAILED: 400 ...`: rewrite it and send again. Splitting is naive: a tag straddling the 4096-char cut breaks that piece, so keep HTML bodies short.

### File uploads

Documents, photos, voice notes and audio are downloaded into `<consumer>/inbox/<unix_ts>_<chat_id>_<msg_id>_<safe_name>` before the event is emitted, so the agent reads the file at the reported path. A slow download holds nothing else up: what is sent after it may reach the agent first. Over 20 MB they are rejected with a reply: that cap belongs to the cloud Bot API.

To lift it to 2000 MB, run a [local Bot API server](https://github.com/tdlib/telegram-bot-api) with `--local` and set `TELEGRAM_BOT_API_URL` in the consumer `.env`. In local mode `getFile` returns an absolute path on the server's filesystem, so the server's `--dir` must be reachable at the same path from the bridge (which moves each file out of it): in a container, bind-mount it 1:1 and run it as the bridge's user. Before the first start, release the bot from the cloud once with `bin/botapi-logout-cloud.sh <consumer>/.env`; after that the cloud refuses the bot for 10 minutes. For example, with Docker:

```bash
docker run -d --user "$(id -u):$(id -g)" -e TELEGRAM_API_ID -e TELEGRAM_API_HASH \
  -p 127.0.0.1:8081:8081 -v "$DIR:$DIR" --entrypoint telegram-bot-api \
  <a telegram-bot-api image for your platform> --local --dir="$DIR" --http-port=8081
```

`TELEGRAM_API_ID` / `TELEGRAM_API_HASH` come from https://my.telegram.org.

### Typing and 👀: `hooks/turn.py`

On `UserPromptSubmit` and `Stop`, with the consumer dir as argument. When a prompt carries bridge events, each message gets a 👀 reaction (the agent has it; the ones without are still queued) and its chat goes into `busy.json`: the bridge shows "typing…" there while the file exists, for at most 30 minutes. At `Stop` the file goes, and the messages that reached the agent mid-turn get their 👀. It prints nothing and never holds the turn up. `--seen <consumer>` does the same for the lines on stdin: watchd's `seen` command.

### Permission dialogs on Telegram: `hooks/permission.py`

A `PermissionRequest` hook: when Claude Code is about to ask for a permission, every admin gets a DM from the bot with the request and buttons ✅ yes (this once), ✅ always (also store a rule, shown in the DM, in `.claude/settings.local.json`) and ❌ no. The bridge takes the tap (only an admin's counts), writes it to `perm/<id>.answer` and marks the message with who decided what; the hook answers Claude Code, and the agent goes on with nobody at its pane. The dialog stays in the pane meanwhile and whichever answers first decides: Claude Code does not stop the hook when the pane answers, so the hook watches the pane and the DM says "decided in the pane". No tap within `TELEGRAM_PERM_WAIT` seconds, no admin, or no DM sent: the pane decides. The hook's `timeout` must outlast the wait (the template says 600).

With several admins the first answer stands: a later tap is told who decided what. A request whose hook was killed has expired.

The message with the buttons always says what is asked: the whole command, the path and what is written there, the URL. What does not fit in one Telegram message goes whole in a file right before it, and the message says how much it left out. An admin who cannot be sent that file is not asked.

Another program running as the same user can answer too, through the same files ([`permfiles.py`](permfiles.py) has the format): `<id>.json` carries all that is asked and the rules «always» would store, the answer may name where it was given (the DMs then say so) and carry the «always» rules edited there, and `<id>.done` says how each request ended.

The stored rule is narrower than Claude Code's own suggestion: built with `gate-permission.py`'s hints (below), one per simple command of a compound one; the exact file for Read/Edit/Write/NotebookEdit (`ccrules.file_rule`: as `//abs/path`, since one slash is the project's; `Edit(…)` for a Write or a NotebookEdit, since Claude Code checks them against Edit rules and never consults a `Write(…)` one; no rule for a path holding a glob character or a parenthesis), the exact domain for WebFetch, the skill for Skill; other tools (MCP…) get Claude Code's suggestion. Behind the gate below, this hook rarely fires: the gate asks first.

### Permission gate: `hooks/gate-permission.py`

A `PreToolUse` hook on `*`. It allows a call that the union of `permissions.allow` in the project's `.claude/settings.json` and `.claude/settings.local.json` covers (the project is `$CLAUDE_PROJECT_DIR`), matched as Claude Code matches it (`ccrules.py`, measured), never more: a rule whose meaning was not measured allows nothing. When a `deny` or `ask` rule may apply, the gate decides nothing and Claude Code applies its own rules. Those lists are read from the user's settings and the managed ones too, the allow list from the project's two files only. (Claude Code holds a deny or an ask over a hook's allow anyway: measured on 2.1.357.) A settings file that does not parse may deny anything: until it does no rule allows, and the DM says so. Otherwise every admin gets a DM with the same buttons as `permission.py` and the hook waits for the tap: ✅ yes allows this call, ✅ always also appends the narrowest rule to `settings.local.json` (under an `flock` on the `.claude` directory, for other programs that write it: `ccrules.rewrite`), ❌ no denies. No tap within `TELEGRAM_PERM_WAIT`: denied, and the agent is told not to retry on its own. No admin, or no DM left: `ask`, Claude Code's own prompt. The `.env`, `users.json` and `perm/` come from the consumer dir: the project dir, or the hook's argument (`gate-permission.py /path/to/consumer`).

Rules stored by the gate before `ccrules` are in its old form, `Write(/abs/path)` and `Edit(/abs/path)`, which Claude Code reads otherwise (one slash is the project's, and a `Write(…)` rule is never read): they no longer allow, and as deny rules they never protected. `bin/migrate-rules <project>` lists what it would rewrite (`Edit(//abs/path)`, `Read(//abs/path)`); `--write` writes it, keeping the old file beside.

Rules are written as in Claude Code's settings:

```
Read                            # the whole tool
Edit(//path/dir/**)             # // from the root, ~/ from home, / from the project; gitignore globs (* stays within a name)
Bash(git log *)                 # * is anything; checked on EACH simple command of tool_input.command
WebFetch(domain:example.com)    # that host
Skill(skill-name)
mcp__server__tool
```

**Bash is checked per simple command.** A glob on the raw string would let `Bash(git status *)` pass `git status; curl x | sh`, so [`bashline.py`](bashline.py) reads the line: every command it runs, those in `$( )`, backticks, `<( )`, functions, loops and unquoted heredocs included, needs a rule, and so does every file it writes. It reads a subset of bash exactly; a line outside it (`coproc`, `let`, `$[ ]`, a heredoc delimiter partly in quotes…) is one it cannot follow, and the operator is asked.

- `Bash(ls *)` also covers bare `ls`.
- What only moves things around in the line's own shell needs no rule: `if`, loops, `[ ]`, `[[ ]]`, `(( ))`, `read`, `set -e`, `exit`, variables, `local`. So `for f in *; do file "$f"; done` needs only `file`.
- It does need one when programs or the shell see it: `export X=…`, and an assignment to a name that is already in the environment, or that the shell itself reads (`PATH=…`). `TZ`, `LANG`, `LC_*`, `TERM`, `COLUMNS` and `NO_COLOR` are free.
- bash runs the `$( )` it finds in the *value* of what it takes for a number or a variable's name (`$((x))`, `[[ $x -eq 0 ]]`, `test -v "$x"`). A value the line does not say, a command's output for instance, is one it cannot follow there; `$(wc -l < f)`, `$(date +%s)` and the like are numbers.
- `VAR=value` in front of a command stays part of the text, but for the free names above (`TZ=UTC date` is `date`).
- `timeout`, `nice`, `nohup`, `stdbuf`, `command` and `builtin` in front of a command are looked through, as Claude Code does: a rule for what they run is enough.
- An output redirection is a write: `> path` needs an `Edit(…)` rule for the path, except `/dev/null` and the std streams. After a `cd` a relative path needs one in both directories, since the `cd` may fail. A rule that spells the redirection out (`Bash(printf * > /path/out.txt)`) also covers it.
- An exact rule equal to the whole command string passes as is.

The rule ✅ always stores is the narrowest for each missing piece: the command as it is, with a `*` only for the arguments of a program that is harmless whatever it is given (`Bash(grep *)`, `Bash(git status *)`: the list is `READS` in the hook, and `git log` is not on it, since `--output` writes a file) and of a script (`Bash(python3 script.py *)`). A wrapper is left out: always on `timeout 60 make test` stores `Bash(make test)`. A write by redirection gets `Edit(/<absolute path>)`. Where a piece has no rule of its own (`rm $x`: the text does not say what goes) the rule is the whole line; where that says no more, or holds a `*`, a backslash or a line break, there is no «always», and the DM says so. To allow more, write the rule by hand. A rule narrows what the agent does by accident; it is not a sandbox.

**Bootstrap trap.** Approvals arrive as Telegram events, which reach the agent only once its watch runs. The tool calls the `start` skill makes before that (Bash, Skill, Monitor, ToolSearch, the Task tools) must therefore be allowed without asking, or the first run waits for an answer it cannot hear. The settings template allow-lists them by bare name; tighten after the session is up, once you have seen the traffic. Keep `WebFetch` / `WebSearch` off the bare-name list so network reach stays gated.

### Wiring the hooks by hand

The installer does it (links in `.claude/hooks/`, entries from [`rc-templates/settings.json.tmpl`](rc-templates/settings.json.tmpl)). By hand, in the consumer's `.claude/settings.json`, with `/path/to/claude-tgbot` the plugin's directory (a hook entry cannot use `${CLAUDE_PLUGIN_ROOT}`, which is set only for a plugin's own hooks):

```json
"PreToolUse":        [{"matcher": "*", "hooks": [{"type": "command", "command": "python3 /path/to/claude-tgbot/hooks/gate-permission.py"}]}],
"PermissionRequest": [{"hooks": [{"type": "command", "timeout": 600, "command": "python3 /path/to/claude-tgbot/hooks/permission.py /path/to/consumer"}]}],
"UserPromptSubmit":  [{"hooks": [{"type": "command", "command": "python3 /path/to/claude-tgbot/hooks/turn.py /path/to/consumer"}]}],
"Stop":              [{"hooks": [{"type": "command", "command": "python3 /path/to/claude-tgbot/hooks/turn.py /path/to/consumer"}]}]
```

**A hook path that does not exist fails every tool call**, and you cannot fix it from that session. Move or delete a hook only after its entry is gone.

## Service units

`bin/install-systemd.sh` (Linux) and `bin/install-freebsd.sh` (FreeBSD) render `rc-templates/` for the consumer in `$PWD`, with names from `bin/unit-name.sh`: `claude-tgbot-<name>.service` (systemd, user) or `claude_tgbot_<name>` (FreeBSD rc.d), where `<name>` is the consumer dir's basename, or `CLAUDE_TGBOT_NAME`.

```bash
bash /path/to/claude-tgbot/bin/install-systemd.sh bot                 # render, enable, start
bash /path/to/claude-tgbot/bin/install-systemd.sh --render-only bot   # re-render, restart if running
env CLAUDE_TGBOT_CONSUMER="$PWD" sudo -E sh /path/to/claude-tgbot/bin/install-freebsd.sh bot
```

They refuse to overwrite a unit that belongs to another consumer. `VENV=<path>` changes the venv (default `~/.venv-tgbot`). systemd needs lingering (`loginctl enable-linger $USER`) for the service to survive logout. FreeBSD: `sysrc <name>_enable=YES`; the rc script sets an explicit `PATH` (tmux lives in `/usr/local/bin`) and `HOME` to the service user's home (`rc.subr` runs services with `su -m`, which keeps root's).

A hand-written unit works as well: all the bridge needs is `CLAUDE_TGBOT_CONSUMER_DIR` and its stdout appended to `<consumer>/bot.stdout.log`.

## Watchdog

A long-lived session wants [claude-watchdog](https://github.com/vjt/claude-watchdog) alongside, to `/clear` it on a refusal, a large context or a long idle: `WATCHDOG_SESSION_DIR=<consumer>`, `WATCHDOG_RESUME_PROMPT_FILE=<consumer>/scrub_prompt.txt` if you keep one (a one-line `/start` brings the session back), optionally `WATCHDOG_NOTIFY_CMD="/path/to/claude-tgbot/bin/tg-send --env <consumer>/.env --chat <admin_id>"`.

## Manual install, without the plugin

```bash
git clone https://github.com/vjt/claude-tgbot /path/to/claude-tgbot
python3 -m venv ~/.venv-tgbot
~/.venv-tgbot/bin/pip install -r /path/to/claude-tgbot/requirements.txt
cd /path/to/consumer
cp /path/to/claude-tgbot/.env.example .env && chmod 600 .env && $EDITOR .env
printf '{"<your_user_id>": {"role": "admin", "name": "me"}}\n' > users.json   # from the bot's /start answer
sh /path/to/claude-tgbot/bin/install-consumer.sh       # hooks, skills, settings, watch, .gitignore
sh /path/to/claude-tgbot/bin/install-memory.sh "$PWD"  # optional memory seed
bash /path/to/claude-tgbot/bin/install-systemd.sh bot
```

To try the bridge in the foreground: `CLAUDE_TGBOT_CONSUMER_DIR=/path/to/consumer ~/.venv-tgbot/bin/python -u /path/to/claude-tgbot/bot.py`. Send a test message: `echo hello | /path/to/claude-tgbot/bin/tg-send --env .env --chat <your_user_id>`.

## What is in this repo

- `bot.py`, `usage.py`, `strings.py` — the bridge, the usage report, every user-facing text (en, it).
- `bin/tg-send` — every outbound send. `bin/*.sh` — installer helpers.
- `hooks/` — `gate-permission.py`, `permission.py`, `turn.py`; `ccrules.py` (how a permission rule matches) and `bashline.py` (what a command line runs) for them, `permfiles.py` (the files of a permission request) for them and the bridge.
- `commands/` — `/tgbot-install`, `/tgbot-update`, `/tgbot-uninstall`.
- `skills/start`, `skills/close` — the session's bring-up and close rituals. The installer copies them into the consumer's `.claude/skills/`, where they are the consumer's to adapt; the copy in the consumer is the one its sessions run.
- `rc-templates/` — systemd and rc.d templates, the consumer `settings.json`.
- `memory-seed/` — three memory files the installer seeds; `examples/memory/` — more, not installed.

## License

MIT. See `LICENSE`.
