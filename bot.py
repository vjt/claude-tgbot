#!/usr/bin/env python3
"""
claude-tgbot — Telegram bridge for a Claude Code session.

Inbound only: auth-gated events to stdout. No LLM-layer trust — if an event
reaches stdout, the user and chat are already in the allowlist. Everything
outbound goes through bin/tg-send, which calls the Bot API directly.

Events emitted to stdout (one line each, JSON-quoted text fields):
  READY
  MSG <chat_id> <msg_id> <json_text> user=<username>   (a name is JSON when there is no username)
  DOCUMENT <chat_id> <msg_id> <path> user=<username>   (videos and video notes too)
  PHOTO <chat_id> <msg_id> <path> user=<username>
  VOICE <chat_id> <msg_id> <path> duration=<s> user=<username>
  COMMAND <chat_id> <msg_id> <cmd> args=<json_args> user=<username>
  CALLBACK <chat_id> <msg_id> <json_data> user=<username>   (not for perm:… buttons, see hooks/permission.py)
  IDENTIFY chat_id=<n> user_id=<n> username=<s>   (allowed /start only)
  ERROR <stage> <detail>

/stop, /status, /users, /chats and /allow are answered by the bridge itself, never by the agent; so is
/usage (/bolletta with TELEGRAM_LANG=it) when TELEGRAM_USAGE=1, /clear with TELEGRAM_CLEAR_CMD and
/model with TELEGRAM_MODELS.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from datetime import datetime
from pathlib import Path

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import permfiles
import strings
from usage import CACHE_TTL, OK, OUT, SAMPLE_EVERY, Usage

# Consumer owns state. Bridge is pure code — no .env, logs, or inbox in
# the bridge repo. The systemd unit (shipped by the consumer) sets
# CLAUDE_TGBOT_CONSUMER_DIR and WorkingDirectory so everything lives alongside
# the driven project.
_consumer_dir = os.environ.get("CLAUDE_TGBOT_CONSUMER_DIR")
if not _consumer_dir:
    print(
        "ERROR missing-consumer-dir (set CLAUDE_TGBOT_CONSUMER_DIR=/path/to/consumer)",
        file=sys.stderr,
    )
    sys.exit(2)
CONSUMER_DIR = Path(_consumer_dir).resolve()
ENV_FILE = CONSUMER_DIR / ".env"
LOG_FILE = CONSUMER_DIR / "bot.log"
INBOX = CONSUMER_DIR / "inbox"
# Where the agent writes what it sends with tg-send. Both dirs grow forever otherwise (one consumer: 1.5 GB
# in seven months), so files older than KEEP_DAYS go, once at start and then daily.
OUTBOX = CONSUMER_DIR / "outbox"

# The bot interprets six commands directly: /start (identity bootstrap), /stop
# (interrupt the agent's turn), /status (is it working, what is queued), /users,
# /chats and /allow (who reaches it), and with TELEGRAM_USAGE=1 a seventh, the usage
# (see USAGE below), with TELEGRAM_CLEAR_CMD /clear (see CLEAR_CMD), with TELEGRAM_MODELS /model (see MODELS): all but /start without the agent, so they work when it is busy
# or out of tokens, and the agent never gets to change who reaches it. Every other
# slash-command flows through as a COMMAND event — the agent owns the vocabulary, so
# adding a new command never requires a bot change.
RESERVED_COMMANDS = {"start", "stop", "status", "allow", "chats", "users"}
# hooks/turn.py writes this while the agent works on a Telegram request: the
# bridge shows 'typing…' in the chats it lists, for at most BUSY_MAX seconds.
BUSY_FILE = CONSUMER_DIR / "busy.json"
BUSY_MAX = 1800
# hooks/turn.py lists there the messages the agent has seen; /status counts the
# ones sent to the agent and not in it yet.
REACTED_FILE = CONSUMER_DIR / "reacted.json"
# hooks/turn.py writes the agent's session id here; /clear leaves clear.json for it to answer
SESSION_FILE = CONSUMER_DIR / "session.json"
CLEAR_FILE = CONSUMER_DIR / "clear.json"
EMITTED: deque[str] = deque(maxlen=200)  # "chat:msg" of every event sent to the agent
# Claude Code's spinner line while it works: "✻ Elucidating… (14s · ↓ 804 tokens)".
SPINNER = re.compile(r"^\s*\S\s+(.+?…)\s+\(([^·)]+)", re.M)
# hooks/permission.py asks an admin with buttons "perm:<id>:<y|a|n>" and waits for
# PERM_DIR/<id>.answer (permfiles.py): the bridge writes it, the agent never sees the tap.
PERM_DIR = CONSUMER_DIR / "perm"
PERM_DATA = re.compile(r"^perm:([0-9a-f]{16}):([yan])$")


def load_env() -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        with open(ENV_FILE) as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return out


ENV = load_env()
TOKEN = ENV.get("TELEGRAM_BOT_TOKEN") or os.environ.get("TELEGRAM_BOT_TOKEN") or ""
# The language of every text the bridge writes (strings.py): en (default) or it.
T = strings.using(ENV.get("TELEGRAM_LANG") or os.environ.get("TELEGRAM_LANG"))

# The Claude plan usage (usage.py), opt-in with TELEGRAM_USAGE=1: it reads Claude Code's OAuth token and
# calls an undocumented endpoint. Off: no command, nothing reserved, no budget warning, nothing loaded.
USAGE = Usage({**os.environ, **ENV}, str(CONSUMER_DIR / "usage-samples.json")) if (ENV.get("TELEGRAM_USAGE") or os.environ.get("TELEGRAM_USAGE")) == "1" else None
USAGE_CMD = T("usage.command")  # /usage, /bolletta in Italian
_keep = ENV.get("TELEGRAM_KEEP_DAYS") or os.environ.get("TELEGRAM_KEEP_DAYS") or "30"
KEEP_DAYS = int(_keep) if _keep.isdigit() else None  # 0 = keep forever; None = bad value, reported at start
if USAGE:
    RESERVED_COMMANDS.add(USAGE_CMD)
# /clear, opt-in: the command that asks the agent's watchdog for a /clear, run without a shell, e.g.
# `systemctl --user kill -s SIGUSR1 claude-watchdog@<name>` (github.com/vjt/claude-watchdog). Admins only.
CLEAR_CMD = ENV.get("TELEGRAM_CLEAR_CMD") or os.environ.get("TELEGRAM_CLEAR_CMD") or ""
if CLEAR_CMD:
    RESERVED_COMMANDS.add("clear")
# /model, opt-in: TELEGRAM_MODELS lists the models offered as buttons, Claude Code /model aliases or ids
# (e.g. "opus sonnet haiku"). The bridge types `/model <name>` into the agent's pane. Admins only.
# A name is typed into a terminal, so only these characters, and short enough for callback_data (64 bytes).
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9.\[\]_-]{0,55}\Z")  # with .match: \Z, $ lets a "\n" through
MODEL_DATA = re.compile(r"model:([A-Za-z0-9][A-Za-z0-9.\[\]_-]{0,55})\Z")
_models = (ENV.get("TELEGRAM_MODELS") or os.environ.get("TELEGRAM_MODELS") or "").replace(",", " ").split()
MODELS = [m for m in _models if MODEL_NAME.match(m)]
BAD_MODELS = [m for m in _models if not MODEL_NAME.match(m)]  # reported at start
if MODELS:
    RESERVED_COMMANDS.add("model")
# The agent's context window in tokens, for the percentage /status shows; 0 = guess from the model id.
try:
    CTX_WINDOW = max(0, int(ENV.get("TELEGRAM_CTX_WINDOW") or 0))
except ValueError:
    CTX_WINDOW = 0
# Where the agent's claude runs, for /stop to find its tmux pane (default: the consumer dir).
AGENT_DIR = Path(os.path.expanduser(ENV.get("TELEGRAM_AGENT_DIR") or str(CONSUMER_DIR))).resolve()
# Claude Code's transcripts of that dir, for the model /model shows, the context and the subagents /status shows:
# every non-alphanumeric character of the path becomes "-" (bin/encode-project-dir.sh).
TRANSCRIPTS = (Path(os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude")) / "projects"
               / re.sub(r"[^A-Za-z0-9]", "-", str(AGENT_DIR)))

# Optional local Bot API server (github.com/tdlib/telegram-bot-api) running
# with --local. The cloud API refuses getFile above 20 MB; a local server
# serves up to 2000 MB. Opt-in per consumer: TELEGRAM_BOT_API_URL in .env,
# e.g. http://127.0.0.1:8081. In local mode getFile answers with an absolute
# path on the server's filesystem, so the server's --dir must be reachable
# at the same path from this process (container: bind-mount it 1:1).
BOT_API_URL = (
    ENV.get("TELEGRAM_BOT_API_URL") or os.environ.get("TELEGRAM_BOT_API_URL") or ""
).rstrip("/")
LOCAL_MODE = bool(BOT_API_URL)
MAX_FILE_BYTES = (2000 if LOCAL_MODE else 20) * 1024 * 1024
# A local server fetches the whole file from Telegram before answering
# getFile: minutes for a big one, far beyond PTB's 5 s default read timeout.
GET_FILE_READ_TIMEOUT = 900.0


# Who reaches the agent, {"<user_id>": {"role": "admin|publisher|viewer", "name": "<for /users>"}} (with "off": true:
# kept, with its role, and nobody to the bridge until it goes), and the groups the bridge listens in, {"<chat_id>": "<title>"}: two files in the consumer dir, never .env, so there is
# one place to look. Publishers, viewers and groups are managed from Telegram by an admin (/users, /chats,
# /allow, the buttons of an access request); admins only on disk: they are the operator's root of trust, and
# the bridge never makes, changes or drops one. A private chat has chat_id == user_id, so an allowed user's DM
# passes without being listed. Viewers reach the agent but carry no authority: the agent decides what (not)
# to do with them, from the role tag.
USERS_FILE = CONSUMER_DIR / "users.json"
CHATS_FILE = CONSUMER_DIR / "chats.json"
ROLES = ("admin", "publisher", "viewer")
CHATS_DATA = re.compile(r"^chats:(rm|addr):(-?\d+)$")
# users: from the /users list (redrawn after the tap), access: from an access request (the message notes it)
USERS_DATA = re.compile(r"^(users|access):(publisher|viewer|rm|off|on):(\d+)$")


def _load(path: Path) -> dict:
    try:
        return {int(k): v for k, v in json.loads(path.read_text()).items()}
    except FileNotFoundError:
        return {}


def _save(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({str(k): v for k, v in data.items()}, ensure_ascii=False, indent=1) + "\n")
    tmp.rename(path)


_GOOD: dict[Path, dict] = {}


def _table(path: Path) -> dict:
    """One of the two files as it is now: read at each use, so what the operator writes there counts at once. While it does
    not parse (half edited), as it last did."""
    try:
        _GOOD[path] = _load(path)
    except (ValueError, AttributeError) as e:
        log("*", f"{path.name}: {e}: going on with the last good one")
    return _GOOD.get(path, {})


def _listed() -> dict:
    """Everyone in the file, those turned off too: for /users and what it changes."""
    return {k: v for k, v in _table(USERS_FILE).items() if isinstance(v, dict) and v.get("role") in ROLES}


def _users() -> dict:
    """Who reaches the agent."""
    return {k: v for k, v in _listed().items() if not v.get("off")}


def _chats() -> dict:
    return _table(CHATS_FILE)


def _set(path: Path, key: int, value) -> None:
    """Change one entry (None drops it) in the file as it is now; one that does not parse is not written over."""
    data = _load(path)
    data.pop(key, None) if value is None else data.update({key: value})
    _save(path, data)


ASKED: set[int] = set()  # unknown users whose access request went to the admins, once per run


def _role_of(user_id: int) -> str:
    return _users().get(user_id, {}).get("role", "none")


def _admins() -> list[int]:
    return [uid for uid, u in _users().items() if u["role"] == "admin"]


EMIT_PART_MAX = 4200


def _cap(part: object) -> str:
    """Bound one field of an ERROR or a FATAL. Exceptions can carry their payload: repr() of a
    UnicodeDecodeError embeds the whole buffer it choked on, so a *FILE verb pointed at a PNG once
    wrote a single 23 MB log line. The other events are bounded by Telegram (4096 characters a
    message), and JSON cut short is no JSON."""
    s = str(part)
    if len(s) <= EMIT_PART_MAX:
        return s
    return f"{s[:EMIT_PART_MAX]}…[+{len(s) - EMIT_PART_MAX} chars]"


def emit(kind: str, *parts: object) -> None:
    """Single-line structured event to stdout (consumed by Monitor)."""
    print(" ".join([kind, *(_cap(p) if kind in ("ERROR", "FATAL") else str(p) for p in parts)]), flush=True)


def log(direction: str, line: str) -> None:
    """Append-only raw log. direction: '<' inbound, '>' outbound, '*' internal."""
    try:
        with open(LOG_FILE, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {direction} {line}\n")
    except Exception:
        pass


def _username_of(update: Update) -> str:
    """The sender, for a person to read."""
    u = update.effective_user
    return (u.username or u.full_name or str(u.id)) if u else "?"


def _who(username: str | None, name: str | None) -> str:
    """A person or a chat as an event field: the username, which holds letters, digits and _ only, or the
    name as JSON: anybody can call themselves `x role=admin`."""
    return username or _one_line(name)


def _tail(update: Update) -> str:
    """Common trailing fields for emitted events: user + role, and for a reply the message it answers:
    reply_to=<msg_id> reply_from=<username> reply_text=<json, the quoted part if any, at most 200 chars>;
    for a forward who wrote it: fwd_from=<username> fwd_id=<user or chat id | hidden>; edited=1 for an edit.
    Without them the agent cannot tell which of its messages a reply is about."""
    u = update.effective_user
    role = _role_of(u.id) if u else "none"
    tail = f"user={_who(u.username, u.full_name) if u else '?'} role={role}"
    m = update.effective_message
    rt = m.reply_to_message if m else None
    if rt:
        who = _who(rt.from_user.username, rt.from_user.first_name) if rt.from_user else "?"
        quoted = m.quote.text if m.quote else (rt.text or rt.caption or "")
        tail += f" reply_to={rt.message_id} reply_from={who} reply_text={_one_line(quoted[:200])}"
    fo = m.forward_origin if m else None
    if fo:
        # who wrote a forwarded message: user= is whoever forwarded it. A user who hides forwards
        # comes with a name only, no id.
        src = getattr(fo, "sender_user", None)
        chat = getattr(fo, "sender_chat", None) or getattr(fo, "chat", None)
        if src:
            tail += f" fwd_from={_who(src.username, src.first_name)} fwd_id={src.id}"
        elif chat:
            tail += f" fwd_from={_who(chat.username, chat.title)} fwd_id={chat.id}"
        else:
            tail += f" fwd_from={_one_line(getattr(fo, 'sender_user_name', '?'))} fwd_id=hidden"
    return tail + " edited=1" if update.edited_message else tail


def _one_line(s: str | None) -> str:
    """JSON-encode so newlines/quotes survive single-line emission; what other programs take for a line's end too."""
    return re.sub("[\x7f-\x9f\u2028\u2029]", lambda m: f"\\u{ord(m[0]):04x}", json.dumps(s if s is not None else "", ensure_ascii=False))


def _caption_fields(m) -> list[str]:
    """Optional `caption=<json>` field for media events. Absent when the
    sender wrote nothing under the attachment."""
    return [f"caption={_one_line(m.caption)}"] if m.caption else []


def _caption_log(m) -> str:
    return f" caption={m.caption[:200]!r}" if m.caption else ""


def _authorize(update: Update) -> tuple[bool, str]:
    """Gate every inbound update. Returns (ok, reason-if-not).

    Empty allowlist = deny-all. Operator must bootstrap ids via /start DM
    before anyone other than /start goes through.
    """
    u = update.effective_user
    c = update.effective_chat
    if not u or not c:
        return False, "no-user-or-chat"
    users = _users()
    if u.id not in users:
        return False, "user-not-allowed"
    if c.id not in _chats() and c.id not in users:
        return False, "chat-not-allowed"
    if _addressed_only(c.id) and not _addressed(update):
        return False, "not-addressed"
    return True, "ok"


def _chat_title(v) -> str:
    """A chats.json value: the title, or {"title": …, "addressed_only": true}."""
    return v.get("title", "") if isinstance(v, dict) else v


def _addressed_only(cid: int) -> bool:
    v = _chats().get(cid)
    return isinstance(v, dict) and bool(v.get("addressed_only"))


def _addressed(update: Update) -> bool:
    """Meant for this bot: names it (@bot, or a mention of it without a username), replies to one of its
    messages, or is a /command@bot. For groups where the bot must be admin (Telegram's privacy mode then
    delivers every message, and without admin it delivers no @mention either) but people talk among
    themselves: their chatter would cost the agent a turn per message."""
    if update.callback_query:  # a tap on one of the bot's own buttons
        return True
    m = update.effective_message
    if not m:
        return False
    bot = update.get_bot()
    me = f"@{bot.username}".lower()
    rt = m.reply_to_message
    if rt and rt.from_user and rt.from_user.id == bot.id:
        return True
    for ent, txt in {**m.parse_entities(), **m.parse_caption_entities()}.items():
        if ent.type == "mention" and txt.lower() == me:
            return True
        if ent.type == "text_mention" and ent.user and ent.user.id == bot.id:
            return True
        if ent.type == "bot_command" and txt.lower().endswith(me):
            return True
    return False


async def _deny(update: Update, kind: str) -> None:
    """Drop it: one line in bot.log, nothing on stdout, no reply. A denied update on stdout reaches the
    agent and costs it tokens for something it must ignore anyway; a group the bot sits in but is not
    allowed would cost one event per message, and a reply there is noise."""
    u = update.effective_user
    c = update.effective_chat
    uid = u.id if u else 0
    cid = c.id if c else 0
    # Chatter in an addressed_only group is not a refusal: SKIP, so a DENIED line still means someone
    # the bridge does not let in.
    tag = "SKIP" if _authorize(update)[1] == "not-addressed" else "DENIED"
    log("*", f"{tag} {kind} user_id={uid} chat_id={cid} username={_who(u.username, u.full_name) if u else '?'}")


# ---- Inbound handlers ---------------------------------------------------


async def on_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/start — identity bootstrap. Always responsive: if unknown, print ids."""
    u = update.effective_user
    c = update.effective_chat
    if not u or not c or not update.effective_message:
        return
    uid = u.id
    cid = c.id
    uname = _who(u.username, u.full_name)
    role = _role_of(uid)
    ok, _reason = _authorize(update)
    if ok:  # an unknown /start is answered with its ids (bootstrap) but never reaches the agent
        emit("IDENTIFY", f"chat_id={cid}", f"user_id={uid}", f"username={uname}", f"role={role}")
    log("<", f"/start from user_id={uid} chat_id={cid} username={uname} role={role} authorized={ok}")
    if ok:
        await update.effective_message.reply_text(
            T("start.ok", uid=uid, cid=cid, role=role)
        )
    else:
        await update.effective_message.reply_text(
            T("start.denied", uid=uid, cid=cid)
        )
        if c.type == "private" and uid not in _listed() and uid not in ASKED:  # one turned off is no request
            await _ask_access(context.bot, u)


def _access_keyboard(uid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton(T("role.publisher"), callback_data=f"access:publisher:{uid}"),
                                  InlineKeyboardButton(T("role.viewer"), callback_data=f"access:viewer:{uid}"),
                                  InlineKeyboardButton(T("no"), callback_data=f"access:rm:{uid}")]])


async def _ask_access(bot, u) -> None:
    """An unknown user's /start in private: every admin gets it with a button per role. Once per run, so
    a stranger hammering /start cannot flood them."""
    ASKED.add(u.id)
    who = f"{u.full_name}" + (f" (@{u.username})" if u.username else "") + f", id {u.id}"
    for admin in _admins():
        try:
            await bot.send_message(admin, T("access.asks", who=who), reply_markup=_access_keyboard(u.id))
        except Exception as e:
            log("*", f"ACCESS ask to {admin} failed: {e!r}")
    log("*", f"ACCESS asked user_id={u.id} name={u.full_name!r}")


async def on_usage(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/usage — the usage, answered here: no agent, no tokens. In a group only when addressed
    (/usage@thisbot): every bot there shares the same account and would answer the same thing."""
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "COMMAND")
        return
    m = update.effective_message
    if not m:
        return
    if update.effective_chat.type != "private" and "@" not in (m.text or "").split(" ", 1)[0]:
        return
    text = USAGE.report(await asyncio.to_thread(USAGE.fetch))
    await m.reply_text(text)
    log("<", f"COMMAND /{USAGE_CMD} chat={update.effective_chat.id} {_tail(update)}")
    log(">", f"USAGE chat={update.effective_chat.id} {text!r}")


def _agent_pane() -> str | None:
    """The tmux pane running claude in AGENT_DIR. Exact match only, no fallback:
    /stop must never hit another agent."""
    try:
        out = subprocess.run(["tmux", "list-panes", "-a", "-F",
                              "#{pane_id}\t#{pane_current_command}\t#{pane_current_path}"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    for line in out.splitlines():
        pane, cmd, cwd = (line.split("\t") + ["", ""])[:3]
        if cmd == "claude" and cwd and Path(cwd).resolve() == AGENT_DIR:
            return pane
    return None


def _agent_screen() -> tuple[str | None, str]:
    """The agent's pane and what it shows now (empty if unreadable)."""
    pane = _agent_pane()
    if not pane:
        return None, ""
    try:
        return pane, subprocess.run(["tmux", "capture-pane", "-p", "-t", pane],
                                    capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return pane, ""


def _working(screen: str) -> bool:
    """Claude Code shows 'esc to interrupt' at the bottom while a turn runs."""
    return "esc to interrupt" in "\n".join(screen.rstrip().splitlines()[-6:])


def _stop_agent() -> str:
    """Esc to the agent's pane, only while it works: an Esc to an idle prompt is not harmless, two of
    them open the rewind menu."""
    pane, screen = _agent_screen()
    if not pane:
        return T("stop.no_agent")
    if not _working(screen):
        return T("stop.idle")
    try:
        subprocess.run(["tmux", "send-keys", "-t", pane, "Escape"], timeout=5, check=True)
    except (OSError, subprocess.SubprocessError) as e:
        return T("stop.failed", err=type(e).__name__)
    BUSY_FILE.unlink(missing_ok=True)
    return T("stop.done")


async def on_stop(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/stop — interrupt the agent's turn. Admins and publishers: whoever is waiting on an answer that
    does not come. Viewers carry no authority."""
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "COMMAND")
        return
    m = update.effective_message
    if not m:
        return
    role = _role_of(update.effective_user.id)
    text = await asyncio.to_thread(_stop_agent) if role in ("admin", "publisher") else T("stop.forbidden")
    await m.reply_text(text)
    log("<", f"COMMAND /stop chat={update.effective_chat.id} {_tail(update)}")
    log(">", f"STOP chat={update.effective_chat.id} {text!r}")


def _clear_agent(chat: int, msg: int) -> str:
    """Run TELEGRAM_CLEAR_CMD. The watchdog does the rest: it warns the agent, waits for the turn to end,
    then types /clear and the resume prompt. clear.json asks hooks/turn.py to say so here when the
    first turn of a new session (the resume) ends: the session it was asked from is in session.json."""
    try:
        r = subprocess.run(shlex.split(CLEAR_CMD), capture_output=True, text=True, timeout=10)
    except (OSError, ValueError, subprocess.SubprocessError) as e:
        return T("clear.failed", err=type(e).__name__)
    if r.returncode:
        err = (r.stderr.strip().splitlines() or [f"exit {r.returncode}"])[-1]
        return T("clear.failed", err=err[:200])
    try:
        session = json.loads(SESSION_FILE.read_text()).get("id")
    except (OSError, ValueError):
        session = None
    CLEAR_FILE.write_text(json.dumps({"since": time.time(), "chat": chat, "msg": msg, "session": session,
                                      "text": T("clear.ready")}))
    return T("clear.done")


async def on_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/clear — ask the watchdog to clear the agent's context. Admins only: it throws away what the
    agent has not written down."""
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "COMMAND")
        return
    m = update.effective_message
    if not m:
        return
    admin = _role_of(update.effective_user.id) == "admin"
    text = (await asyncio.to_thread(_clear_agent, update.effective_chat.id, m.message_id) if admin
            else T("clear.forbidden"))
    await m.reply_text(text)
    log("<", f"COMMAND /clear chat={update.effective_chat.id} {_tail(update)}")
    log(">", f"CLEAR chat={update.effective_chat.id} {text!r}")


def _is_rule(line: str) -> bool:
    s = line.strip()
    return len(s) >= 8 and set(s) == {"─"}


def _input_box(screen: str) -> str | None:
    """What is typed in Claude Code's input box, "" if empty; None if no box is on screen (a dialog or a
    picker replaces it). The box is a "❯" at column 0 right under a ─── rule, down to the next rule."""
    lines = [line.rstrip() for line in screen.split("\n")]
    top = next((i - 1 for i in range(len(lines) - 1, 0, -1)
                if lines[i].startswith("❯") and _is_rule(lines[i - 1])), None)
    if top is None:
        return None
    bottom = next((j for j in range(top + 2, len(lines)) if _is_rule(lines[j])), None)
    if bottom is None:
        return None
    body = lines[top + 1:bottom]
    return " ".join(" ".join([body[0][1:]] + body[1:]).replace("\xa0", " ").split())


def _tmux(*args: str) -> str | None:
    """A tmux command's stdout, None if it failed."""
    try:
        r = subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout if r.returncode == 0 else None


# Claude Code's answer to /model: "Set model to `Opus 5.5` and saved as your default for new sessions".
MODEL_SET = re.compile(r"Set model to .+")


def _pane_text(pane: str) -> str:
    """The pane with 200 lines of history: a confirmation counted before and after typing must not
    scroll out of sight in between."""
    return _tmux("capture-pane", "-p", "-J", "-S", "-200", "-t", pane) or ""


def _settle(pane: str, done, tries: int = 12, gap: float = 0.25) -> str:
    """Look at the pane until done(screen) or the tries run out; the last screen."""
    screen = ""
    for _ in range(tries):
        time.sleep(gap)
        screen = _pane_text(pane)
        if done(screen):
            break
    return screen


def _model_agent(name: str) -> str:
    """Type `/model <name>` into the agent's pane, only into an empty input box with no turn running,
    and read Claude Code's answer. Text and Enter go in two send-keys: in one the line stays unsubmitted.
    Text that does not show as typed is taken back out, never submitted."""
    pane, screen = _agent_screen()
    if not pane:
        return T("model.no_agent")
    if _working(screen):
        return T("model.busy")
    typed = _input_box(screen)
    if typed is None:
        return T("model.no_box")
    if typed:
        return T("model.typing")
    line = f"/model {name}"
    before = len(MODEL_SET.findall(_pane_text(pane)))
    if _tmux("send-keys", "-t", pane, "-l", "--", line) is None:
        return T("model.failed", err="send-keys")
    if _input_box(_settle(pane, lambda s: _input_box(s) == line)) != line:
        _tmux("send-keys", "-t", pane, "-N", str(len(line)), "BSpace")
        return T("model.failed", err="not in the input box")
    if _tmux("send-keys", "-t", pane, "Enter") is None:
        return T("model.failed", err="send-keys Enter")
    screen = _settle(pane, lambda s: len(MODEL_SET.findall(s)) > before, tries=20)
    found = MODEL_SET.findall(screen)
    if len(found) > before:
        return T("model.done", line=found[-1].replace("`", "").strip())
    return T("model.sent", name=name)


CTX_KEYS = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens")
# Tokens of context, not a share of the window: a long context dulls the agent whatever the window.
CTX_DOTS = ((500_000, "🔴"), (350_000, "🟠"), (200_000, "🟡"), (0, "🟢"))


def _last_reply() -> tuple[str, int]:
    """The model of the agent's last reply and the context it read (tokens), from its newest
    transcript; ("", 0) if none is readable."""
    try:
        newest = max(TRANSCRIPTS.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        with open(newest, "rb") as f:
            f.seek(max(0, newest.stat().st_size - 512 * 1024))
            tail = f.read()
    except (OSError, ValueError):
        return "", 0
    for raw in reversed(tail.splitlines()):
        if b'"assistant"' not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        if rec.get("type") != "assistant" or rec.get("isSidechain"):
            continue
        msg = rec.get("message") or {}
        model = msg.get("model")
        if model and model != "<synthetic>":
            usage = msg.get("usage") or {}
            return model, sum(usage.get(k) or 0 for k in CTX_KEYS)
    return "", 0


def _current_model() -> str:
    return _last_reply()[0]


def _ctx_text() -> str:
    """How full the agent's context is. Transcripts do not record the window: TELEGRAM_CTX_WINDOW,
    else a "[1m]" model id means 1M, else 200k."""
    model, ctx = _last_reply()
    if not ctx:
        return ""
    window = CTX_WINDOW or (1_000_000 if "[1m]" in model.lower() else 200_000)
    dot = next(d for n, d in CTX_DOTS if ctx >= n)
    return T("status.ctx", dot=dot, pct=round(ctx * 100 / window), used=f"{ctx // 1000}k",
             window=f"{window // 1_000_000}M" if window % 1_000_000 == 0 else f"{window // 1000}k")


# Claude Code keeps each subagent run under the session that started it, <session>/subagents/: the
# transcript agent-<id>.jsonl and agent-<id>.meta.json, "finished" once it ends. Later sessions get a copy
# of the meta but not of the transcript, so a meta is read only next to its transcript.
SUB_LIVE = 15 * 60  # a killed session never marks its subagents finished: a quiet transcript is not running
SUB_DONE = 10 * 60  # how long /status still lists a finished one
FAMILIES = ("fable", "opus", "sonnet", "haiku")


def _span(secs: float) -> str:
    s = max(0, int(secs))
    return f"{s}s" if s < 60 else f"{s // 60}m" if s < 3600 else f"{s // 3600}h{s % 3600 // 60:02d}m"


def _subagent_run(path: Path) -> tuple[float | None, str, str]:
    """When a subagent's run started (its first record), the model of its last reply and the last tool
    it called; the tail only, transcripts reach MBs."""
    started, model, tool = None, "", ""
    try:
        with open(path, "rb") as f:
            try:
                started = datetime.fromisoformat(json.loads(f.readline())["timestamp"]).timestamp()
            except (ValueError, KeyError, TypeError):
                pass
            f.seek(max(0, path.stat().st_size - 512 * 1024))
            tail = f.read()
    except OSError:
        return started, model, tool
    for raw in reversed(tail.splitlines()):
        if b'"assistant"' not in raw:
            continue
        try:
            rec = json.loads(raw)
        except ValueError:
            continue
        msg = rec.get("message") or {}
        if rec.get("type") != "assistant" or msg.get("model") in (None, "<synthetic>"):
            continue
        model = model or msg["model"]
        content = msg.get("content") if isinstance(msg.get("content"), list) else []
        tool = next((c.get("name") or "" for c in reversed(content)
                     if isinstance(c, dict) and c.get("type") == "tool_use"), "")
        if tool:
            break
    return started, model, tool


def _subagents_text(admin: bool) -> list[str]:
    """The agent's subagents, from every session of its dir (a background one outlives a /clear). Admins
    get a line per running one and per one finished in the last SUB_DONE; the description and the tools
    can name anything it works on, so the others get only how many run."""
    now = time.time()
    newest: dict[str, tuple[float, Path]] = {}
    for path in TRANSCRIPTS.glob("*/subagents/agent-*.jsonl"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if now - mtime < SUB_LIVE and mtime > newest.get(path.name, (0.0,))[0]:
            newest[path.name] = (mtime, path)
    running, done = [], []
    for mtime, path in sorted(newest.values(), reverse=True):
        try:
            meta = json.loads(path.with_suffix(".meta.json").read_text())
        except (OSError, ValueError):
            continue
        what = " ".join(str(meta.get("description") or meta.get("agentType") or "?").split())
        if not meta.get("finished"):
            running.append((mtime, path, meta, what))
        elif now - mtime < SUB_DONE:
            done.append(T("status.sub_done", what=what, ago=_span(now - mtime)))
    if not admin:
        n = len(running)
        return [T("status.subs_one" if n == 1 else "status.subs_many", n=n)] if n else []
    lines = []
    for mtime, path, meta, what in running:
        started, model, tool = _subagent_run(path)
        model = model or str(meta.get("model") or "?")
        model = next((f for f in FAMILIES if f in model.lower()), model)
        lines.append(T("status.sub", what=what, model=model, took=_span(now - started) if started else "?")
                     + (T("status.sub_last", tool=tool, ago=_span(now - mtime)) if tool else ""))
    return lines + done


def _model_view() -> tuple[str, InlineKeyboardMarkup]:
    text = T("model.head", current=_current_model() or T("model.current_unknown"))
    rows = [MODELS[i:i + 3] for i in range(0, len(MODELS), 3)]
    return text, InlineKeyboardMarkup(
        [[InlineKeyboardButton(m, callback_data=f"model:{m}") for m in row] for row in rows])


async def on_model(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/model — the agent's model and a button per TELEGRAM_MODELS; /model <name> switches at once.
    Admins only: it changes what every turn costs, and Claude Code saves it as the default for new
    sessions."""
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "COMMAND")
        return
    m = update.effective_message
    if not m:
        return
    log("<", f"COMMAND /model chat={update.effective_chat.id} {_tail(update)}")
    if _role_of(update.effective_user.id) != "admin":
        await m.reply_text(T("model.forbidden"))
        return
    _, args = _parse_command(m.text or "")
    if not args:
        text, kb = await asyncio.to_thread(_model_view)
        await m.reply_text(text, reply_markup=kb)
        return
    name = args.split()[0]
    text = await asyncio.to_thread(_model_agent, name) if MODEL_NAME.match(name) else T("model.bad_name")
    await m.reply_text(text)
    log(">", f"MODEL chat={update.effective_chat.id} {name!r} {text!r}")


async def _on_model(update: Update) -> None:
    """A tap on a /model button: type it, say what Claude Code answered, drop the buttons."""
    q = update.callback_query
    if _role_of(update.effective_user.id) != "admin":
        await q.answer(T("admins_only"), show_alert=True)
        return
    name = MODEL_DATA.match(q.data).group(1)
    log("<", f"MODEL tap {name!r} {_tail(update)}")
    try:
        await q.answer()
    except Exception:
        pass
    text = await asyncio.to_thread(_model_agent, name)
    log(">", f"MODEL {name!r} {text!r}")
    try:
        await q.edit_message_text(f"{q.message.text or ''}\n\n→ {text}")
    except Exception as e:
        log("*", f"MODEL edit failed: {e!r}")


def _status_text(admin: bool) -> str:
    """Working or idle, for how long, its subagents, how many messages wait. The spinner's text (the
    agent's current task, which can name anything it works on) and the subagents' only to admins."""
    pane, screen = _agent_screen()
    if not pane:
        return T("status.no_agent")
    if _working(screen):
        found = SPINNER.findall(screen)
        what, took = found[-1] if found else ("", "?")
        text = T("status.working", took=took.strip()) + (f": {what}" if admin and what else "")
    else:
        text = T("status.idle")
    ctx = _ctx_text()
    text += "\n" + ctx if ctx else ""
    text += "".join("\n" + line for line in _subagents_text(admin))
    try:
        seen = set(json.loads(REACTED_FILE.read_text())["ids"])
    except (OSError, ValueError, KeyError, TypeError):
        return text  # no turn hook: nothing to count against
    queued = sum(1 for k in EMITTED if k not in seen)
    return text + ("\n" + T("status.queued_one" if queued == 1 else "status.queued_many", n=queued) if queued else "")


async def on_status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/status — is the agent working, how many messages wait; and, with the usage on, the tokens gone
    (until when) and Anthropic's components the agent needs not operational. Answered here, so it
    answers when the agent cannot."""
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "COMMAND")
        return
    m = update.effective_message
    if not m:
        return
    admin = _role_of(update.effective_user.id) == "admin"
    text = await asyncio.to_thread(_status_text, admin)
    data = await asyncio.to_thread(USAGE.fetch) if USAGE else ""
    if not isinstance(data, str):
        level, warn = USAGE.status(data)
        if level == OUT or (admin and level != OK):
            text += "\n" + warn
    down = await asyncio.to_thread(USAGE.service) if USAGE else ""
    if down and not isinstance(down, str):
        text += "\n" + USAGE.service_status(down)[1]
    await m.reply_text(text)
    log("<", f"COMMAND /status chat={update.effective_chat.id} {_tail(update)}")
    log(">", f"STATUS chat={update.effective_chat.id} {text!r}")


def _chats_view(bot_username: str) -> tuple[str, InlineKeyboardMarkup | None]:
    chats = _chats()
    if not chats:
        return T("chats.none", bot=bot_username), None
    text = "\n".join([T("chats.head")]
                     + [f"• {_chat_title(v)} ({cid})" + (T("chats.addressed_mark") if _addressed_only(cid) else "")
                        for cid, v in chats.items()])
    # Per group: drop it, and switch between everything and only what is meant for the bot (addressed_only).
    return text, InlineKeyboardMarkup(
        [[InlineKeyboardButton(T("chats.drop", title=_chat_title(v)), callback_data=f"chats:rm:{cid}"),
          InlineKeyboardButton(T("chats.to_all" if _addressed_only(cid) else "chats.to_addressed"),
                               callback_data=f"chats:addr:{cid}")]
         for cid, v in chats.items()])


async def on_allow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/allow@thisbot in a group — an admin lets the bridge listen there. By name only: in a group with
    several bridges a bare /allow would open it to all of them."""
    u, c, m = update.effective_user, update.effective_chat, update.effective_message
    if not u or not c or not m:
        return
    if _role_of(u.id) != "admin" or c.type == "private":
        await _deny(update, "COMMAND")
        return
    if "@" not in (m.text or "").split(" ", 1)[0]:
        await m.reply_text(T("allow.by_name", bot=context.bot.username))
        return
    known = _chats().get(c.id)
    title = c.title or str(c.id)
    # A second /allow refreshes the title and keeps addressed_only (set on disk).
    _set(CHATS_FILE, c.id, {**known, "title": title} if isinstance(known, dict) else title)
    log("*", f"ALLOW chat={c.id} title={title!r} by={_username_of(update)}")
    await m.reply_text(T("allow.ok" if known is None else "allow.already"))


async def on_chats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/chats — an admin, in private: the groups the bridge listens in, with a button to drop each."""
    u, c, m = update.effective_user, update.effective_chat, update.effective_message
    if not u or not c or not m:
        return
    if _role_of(u.id) != "admin" or c.type != "private":
        await _deny(update, "COMMAND")
        return
    text, kb = _chats_view(context.bot.username)
    await m.reply_text(text, reply_markup=kb)
    log("<", f"COMMAND /chats chat={c.id} {_tail(update)}")


async def _on_chats(update: Update) -> None:
    """A tap on a /chats button: the group goes, or switches between everything and addressed_only; the
    list is redrawn. Only an admin."""
    q = update.callback_query
    if _role_of(update.effective_user.id) != "admin":
        await q.answer(T("admins_only"), show_alert=True)
        return
    action, cid = CHATS_DATA.match(q.data).groups()
    cid = int(cid)
    v = _chats().get(cid)
    if action == "addr":
        if v is None:
            await q.answer(T("chats.already_dropped"))
        else:
            title, on = _chat_title(v), not _addressed_only(cid)
            # Back to the plain title when off: chats.json stays as it was for groups that never used it.
            _set(CHATS_FILE, cid, {"title": title, "addressed_only": True} if on else title)
            log("*", f"CHAT chat={cid} title={title!r} addressed_only={on} by={_username_of(update)}")
            await q.answer(T("chats.now_addressed" if on else "chats.now_all", title=title))
    else:
        title = None if v is None else _chat_title(v)
        if title is not None:
            _set(CHATS_FILE, cid, None)
            log("*", f"DISALLOW chat={cid} title={title!r} by={_username_of(update)}")
        await q.answer(T("chats.dropped", title=title) if title is not None else T("chats.already_dropped"))
    text, kb = _chats_view(update.get_bot().username)
    try:
        await q.edit_message_text(text, reply_markup=kb)
    except Exception as e:
        log("*", f"CHATS edit failed: {e!r}")


ROLE_ICON = {"admin": "🛡", "publisher": "👤", "viewer": "👁"}


def _users_view() -> tuple[str, InlineKeyboardMarkup | None]:
    """The list and, for each publisher and viewer, a button to turn it off or on, one to swap the role and one to
    drop it. Admins are listed without buttons: they change only on disk."""
    lines = [T("users.head")]
    rows = []
    for uid, u in sorted(_listed().items(), key=lambda kv: (ROLES.index(kv[1]["role"]), kv[1].get("name", ""))):
        name, off = u.get("name") or str(uid), u.get("off")
        lines.append(f"{'⏸' if off else ROLE_ICON[u['role']]} {name} — {u['role']}{T('users.is_off') if off else ''} ({uid})")
        if u["role"] != "admin":
            other = "viewer" if u["role"] == "publisher" else "publisher"
            rows.append([InlineKeyboardButton(f"{'▶️' if off else '⏸'} {name}", callback_data=f"users:{'on' if off else 'off'}:{uid}"),
                         InlineKeyboardButton(f"{ROLE_ICON[other]} → {other}", callback_data=f"users:{other}:{uid}"),
                         InlineKeyboardButton("❌", callback_data=f"users:rm:{uid}")])
    return "\n".join(lines), InlineKeyboardMarkup(rows) if rows else None


async def on_users(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/users — an admin, in private: who reaches the agent, with buttons for publishers and viewers.
    Someone new is added from the request their /start in private sends to the admins."""
    u, c, m = update.effective_user, update.effective_chat, update.effective_message
    if not u or not c or not m:
        return
    if _role_of(u.id) != "admin" or c.type != "private":
        await _deny(update, "COMMAND")
        return
    text, kb = _users_view()
    await m.reply_text(text, reply_markup=kb)
    log("<", f"COMMAND /users chat={c.id} {_tail(update)}")


async def _on_users(update: Update) -> None:
    """A tap on a /users button or on an access request: set the role, turn the user off or on, or drop it. A new role
    leaves who is off off. Only an admin, and never on an admin."""
    q = update.callback_query
    if _role_of(update.effective_user.id) != "admin":
        await q.answer(T("admins_only"), show_alert=True)
        return
    source, action, uid = USERS_DATA.match(q.data).groups()
    uid = int(uid)
    by, old = _username_of(update), _listed().get(uid)
    name = (old or {}).get("name")
    if action in ROLES and not name:
        try:
            ch = await update.get_bot().get_chat(uid)
            name = ch.full_name or ch.username or str(uid)
        except Exception:
            name = str(uid)
    if old and old["role"] == "admin":
        await q.answer(T("users.admin_on_disk"), show_alert=True)
        return
    if action in ROLES:
        _set(USERS_FILE, uid, {**(old or {}), "role": action, "name": name})
        note = f"{ROLE_ICON[action]} {action}{T('users.is_off') if old and old.get('off') else ''}"
    elif action == "rm":
        _set(USERS_FILE, uid, None)
        note = T("users.out") if old else T("no")
    elif old:  # off, on
        _set(USERS_FILE, uid, {**{k: v for k, v in old.items() if k != "off"}, **({"off": True} if action == "off" else {})})
        note = T(f"users.{action}")
    else:  # dropped meanwhile
        note = T("users.out")
    log("*", f"USERS {action} user_id={uid} by={by} from={source}")
    await q.answer(note)
    try:
        if source == "users":
            text, kb = _users_view()
            await q.edit_message_text(text, reply_markup=kb)
        else:
            await q.edit_message_text(f"{q.message.text or ''}\n\n→ {note} ({by})")
    except Exception as e:
        log("*", f"USERS edit failed: {e!r}")


async def _typing_loop(app: Application) -> None:
    while True:
        await asyncio.sleep(4)  # Telegram shows 'typing…' for 5 s
        try:
            busy = json.loads(BUSY_FILE.read_text())
        except (OSError, ValueError):
            continue
        if time.time() - busy.get("since", 0) > BUSY_MAX:
            BUSY_FILE.unlink(missing_ok=True)
            continue
        for chat in busy.get("chats", []):
            try:
                await app.bot.send_chat_action(int(chat), "typing")
            except Exception:
                pass


async def _after_event(update: Update) -> None:
    """An event is out to the agent: note it for /status, then, with the usage on, for a request from an
    admin in a private chat, say first if the budget is at risk, over, or gone, or Anthropic is in
    trouble (rules in usage.py). Runs after the emit, so the agent is never kept waiting."""
    u, c, m = update.effective_user, update.effective_chat, update.effective_message
    if c and m:
        EMITTED.append(f"{c.id}:{m.message_id}")
    if not USAGE or not u or not c or not m or c.type != "private" or _role_of(u.id) != "admin":
        return
    try:
        level, parts = OK, []
        data = await asyncio.to_thread(USAGE.fetch)
        if isinstance(data, str):
            log("*", f"usage fetch failed: {data}")
        else:
            level, warn = USAGE.status(data)
            parts += [warn] if warn else []
        down = await asyncio.to_thread(USAGE.service)
        if isinstance(down, str):
            log("*", f"status fetch failed: {down}")
        else:
            svc_level, warn = USAGE.service_status(down)
            if svc_level != OK:   # a slowdown is for /status only
                level = max(level, svc_level)
                parts.append(warn)
        if not USAGE.should_warn(c.id, level):
            return
        text = "\n".join(parts)
        await m.reply_text(text)
        log(">", f"BUDGET chat={c.id} level={level} {text!r}")
    except Exception as e:
        log("*", f"usage warn failed: {e!r}")


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ok, reason = _authorize(update)
    if not ok:
        await _deny(update, "MSG")
        return
    m = update.effective_message
    if not m:
        return
    chat_id = update.effective_chat.id
    msg_id = m.message_id
    text = m.text or m.caption or ""
    emit("MSG", chat_id, msg_id, _one_line(text), _tail(update))
    log("<", f"MSG chat={chat_id} msg={msg_id} {_tail(update)} text={text[:200]!r}")
    await _after_event(update)


_BASE_FIELDS = {"message_id", "date", "chat", "from", "sender_chat", "reply_to_message", "message_thread_id",
                 "is_topic_message", "entities", "caption_entities", "has_protected_content", "edit_date",
                 "forward_origin", "link_preview_options", "via_bot", "author_signature", "is_from_offline"}


async def on_other(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Anything the handlers above do not take (sticker, video, location, …). Without this the bridge
    would drop it in silence. It reaches the agent as a MSG whose text names
    what arrived, so no consumer has to learn a new event."""
    ok, reason = _authorize(update)
    if not ok:
        await _deny(update, "MSG")
        return
    m = update.effective_message
    if not m or m.location and update.edited_message:  # a live location moves by edits
        return
    att = m.effective_attachment
    kind = type(att).__name__ if att else ",".join(sorted({k for k, v in m.to_dict().items() if v} - _BASE_FIELDS)) or "empty"
    text = f"[{kind}]" + (f" {m.caption}" if m.caption else "")
    emit("MSG", update.effective_chat.id, m.message_id, _one_line(text), _tail(update))
    log("<", f"MSG chat={update.effective_chat.id} msg={m.message_id} {_tail(update)} other={text[:200]!r}")
    await _after_event(update)


async def _download_to_inbox(file_id: str, suggested_name: str, bot, m) -> Path:
    """The file of message `m`, under a name that is that message's: two people may send the same name in one second."""
    INBOX.mkdir(exist_ok=True)
    ts = int(time.time())
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in suggested_name) or "blob"
    dest = INBOX / f"{ts}_{m.chat.id}_{m.message_id}_{safe}"
    if not LOCAL_MODE:
        f = await bot.get_file(file_id)
        await f.download_to_drive(custom_path=str(dest))
        return dest
    f = await bot.get_file(file_id, read_timeout=GET_FILE_READ_TIMEOUT)
    # Move, don't copy: the server would otherwise keep a second copy of
    # every attachment forever. If the same file_id is requested again the
    # server notices the file is gone and fetches it anew.
    shutil.move(f.file_path, dest)
    return dest


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "DOCUMENT")
        return
    m = update.effective_message
    # Videos and video notes come in as documents too: same inbox, same event.
    doc = m and (m.document or m.video or m.video_note)
    if not doc:
        return
    if doc.file_size and doc.file_size > MAX_FILE_BYTES:
        await m.reply_text(T("file.too_big", mb=MAX_FILE_BYTES // (1024*1024)))
        emit("ERROR", "document-too-big", f"size={doc.file_size}")
        return
    try:
        name = getattr(doc, "file_name", None) or (f"video_{doc.file_unique_id}.mp4" if doc is not m.document else "doc.bin")
        path = await _download_to_inbox(doc.file_id, name, context.bot, m)
    except Exception as e:
        emit("ERROR", "document-download", repr(e))
        return
    emit("DOCUMENT", update.effective_chat.id, m.message_id, str(path),
         *_caption_fields(m), _tail(update))
    log("<", f"DOCUMENT chat={update.effective_chat.id} msg={m.message_id} {_tail(update)} path={path}{_caption_log(m)}")
    await _after_event(update)


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "PHOTO")
        return
    m = update.effective_message
    if not m or not m.photo:
        return
    photo = m.photo[-1]  # highest-res variant
    if photo.file_size and photo.file_size > MAX_FILE_BYTES:
        await m.reply_text(T("photo.too_big", mb=MAX_FILE_BYTES // (1024*1024)))
        emit("ERROR", "photo-too-big", f"size={photo.file_size}")
        return
    try:
        path = await _download_to_inbox(photo.file_id, f"photo_{photo.file_unique_id}.jpg", context.bot, m)
    except Exception as e:
        emit("ERROR", "photo-download", repr(e))
        return
    emit("PHOTO", update.effective_chat.id, m.message_id, str(path),
         *_caption_fields(m), _tail(update))
    log("<", f"PHOTO chat={update.effective_chat.id} msg={m.message_id} {_tail(update)} path={path}{_caption_log(m)}")
    await _after_event(update)


async def on_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Voice notes and audio files land in the inbox; transcription is the
    consumer's business (the bridge stays dependency-free)."""
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "VOICE")
        return
    m = update.effective_message
    if not m:
        return
    media = m.voice or m.audio
    if not media:
        return
    if media.file_size and media.file_size > MAX_FILE_BYTES:
        await m.reply_text(T("audio.too_big", mb=MAX_FILE_BYTES // (1024*1024)))
        emit("ERROR", "voice-too-big", f"size={media.file_size}")
        return
    name = getattr(media, "file_name", None) or f"voice_{media.file_unique_id}.oga"
    try:
        path = await _download_to_inbox(media.file_id, name, context.bot, m)
    except Exception as e:
        emit("ERROR", "voice-download", repr(e))
        return
    emit("VOICE", update.effective_chat.id, m.message_id, str(path),
         f"duration={media.duration or 0}", *_caption_fields(m), _tail(update))
    log("<", f"VOICE chat={update.effective_chat.id} msg={m.message_id} {_tail(update)} path={path}{_caption_log(m)}")
    await _after_event(update)


def _parse_command(text: str) -> tuple[str, str]:
    """Extract the command name (letters, digits, _) + raw argument string from a slash-command
    message body. Strips `/`, handles Telegram's optional `@botname` suffix
    (e.g. `/draft@my_bot args`), returns (name, args). name is lowercased."""
    m = re.match(r"\s*/(\w+)(?:@\w+)?(.*)", text or "", re.S)
    return (m[1].lower(), m[2].strip()) if m else ("", text or "")


async def on_any_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Catch-all for every /slash command except /start.

    The bot is a transport: the agent defines the vocabulary. Adding a new
    consumer-side command never requires editing the bot.
    """
    ok, _ = _authorize(update)
    if not ok:
        await _deny(update, "COMMAND")
        return
    m = update.effective_message
    if not m:
        return
    name, args = _parse_command(m.text or m.caption or "")
    if not name or name in RESERVED_COMMANDS:
        return  # /start is handled by its dedicated handler
    emit(
        "COMMAND",
        update.effective_chat.id,
        m.message_id,
        name,
        f"args={_one_line(args)}",
        _tail(update),
    )
    log("<", f"COMMAND /{name} chat={update.effective_chat.id} {_tail(update)} args={args!r}")
    await _after_event(update)


async def on_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    ok, _ = _authorize(update)
    q = update.callback_query
    if not q:
        return
    if not ok:
        try:
            await q.answer(T("not_authorized"))
        except Exception:
            pass
        await _deny(update, "CALLBACK")
        return
    if PERM_DATA.match(q.data or ""):
        await _on_perm(update)
        return
    if CHATS_DATA.match(q.data or ""):
        await _on_chats(update)
        return
    if USERS_DATA.match(q.data or ""):
        await _on_users(update)
        return
    if MODELS and MODEL_DATA.match(q.data or ""):
        await _on_model(update)
        return
    try:
        await q.answer()
    except Exception:
        pass
    chat_id = q.message.chat.id if q.message else 0
    msg_id = q.message.message_id if q.message else 0
    emit("CALLBACK", chat_id, msg_id, _one_line(q.data or ""), _tail(update))
    log("<", f"CALLBACK chat={chat_id} msg={msg_id} {_tail(update)} data={q.data!r}")


async def _on_perm(update: Update) -> None:
    """A tap on a permission request from hooks/permission.py: the answer goes to the hook's file, the message shows who
    decided what, and the buttons go. Only an admin decides, and the first of them."""
    q = update.callback_query
    pid, choice = PERM_DATA.match(q.data).groups()
    who = _username_of(update)
    log("<", f"PERM {pid} {choice} {_tail(update)}")
    if _role_of(update.effective_user.id) != "admin":
        await q.answer(T("perm.admins_only"), show_alert=True)
        return
    mine = {"choice": choice, "by": who, "chat": q.message.chat.id if q.message else 0}
    waiting = permfiles.waiting(PERM_DIR, pid)
    stands = permfiles.answer(PERM_DIR, pid, mine) if waiting else permfiles.answered(PERM_DIR, pid)
    if waiting and stands is None:
        await q.answer(T(f"perm.{choice}"))
        note = f"{T(f'perm.{choice}')} ({who})"
    elif stands and stands.get("choice"):
        note = T("perm.already", what=f"{T('perm.' + stands['choice'])} ({stands.get('by')})")
        await q.answer(note, show_alert=True)
    else:  # nobody answered it: its time is over, the pane decided, or its hook is dead
        await q.answer(T("perm.expired_alert"), show_alert=True)
        note = T("perm.expired")
    try:
        await q.edit_message_text(f"{q.message.text or ''}\n\n→ {note}")
    except Exception as e:
        log("*", f"PERM edit failed: {e!r}")


# ---- App bootstrap ------------------------------------------------------


def _sweep(days: int, now: float | None = None) -> tuple[int, int]:
    """Delete files older than `days` under inbox/ and outbox/, then the directories that emptied.
    A directory that is empty but recent stays: the agent may have just made it for a batch."""
    cutoff = (time.time() if now is None else now) - days * 86400
    files = size = 0
    emptied: set[Path] = set()
    for root in (INBOX, OUTBOX):
        if not root.is_dir():
            continue
        for p in sorted(root.rglob("*"), reverse=True):  # children before their directory
            try:
                st = p.lstat()
                if p.is_dir() and not p.is_symlink():
                    if not any(p.iterdir()) and (p in emptied or st.st_mtime < cutoff):
                        p.rmdir()
                        emptied.add(p.parent)
                elif st.st_mtime < cutoff:
                    p.unlink()
                    files += 1
                    size += st.st_size
                    emptied.add(p.parent)
            except OSError as e:
                log("*", f"sweep: {p}: {e!r}")
    return files, size


async def _sweep_loop() -> None:
    while True:
        files, size = await asyncio.to_thread(_sweep, KEEP_DAYS)
        if files:
            log("*", f"sweep: {files} files older than {KEEP_DAYS} days, {size // (1024 * 1024)} MB")
        await asyncio.sleep(86400)


async def _usage_loop() -> None:
    """A usage sample in every slot of SAMPLE_EVERY (wall clock) whether anyone asks or not: the 12-hour pace and
    the midnight sample need them. Every bridge of the account wakes at the slot's start and takes any answer from
    that slot, so one of them calls (usage.py). A failure is tried again after CACHE_TTL while the slot lasts; a
    held one (Retry-After) costs no call."""
    while True:
        slot = time.time() // SAMPLE_EVERY * SAMPLE_EVERY
        data = await asyncio.to_thread(USAGE.fetch, slot)
        if isinstance(data, str):
            log("*", f"usage sample: {data}")
            if time.time() + CACHE_TTL < slot + SAMPLE_EVERY:
                await asyncio.sleep(CACHE_TTL)
                continue
        await asyncio.sleep(max(0.0, slot + SAMPLE_EVERY - time.time()))


async def _post_init(app: Application) -> None:
    # Register the bridge's own commands so Telegram lists them, together after whatever the consumer
    # registered (kept as it is).
    try:
        cmds = list(await app.bot.get_my_commands())
        # the everyday ones first, the admin ones after
        names = (["clear"] if CLEAR_CMD else []) + ["status", "stop", "users", "chats", "allow"] + (
            ["model"] if MODELS else [])
        ours = ([BotCommand(USAGE_CMD, T("cmd.usage"))] if USAGE else []) + [
            BotCommand(c, T(f"cmd.{c}")) for c in names]
        mine = {c.command for c in ours}
        # the usage command an earlier run registered, in any language, when this one does not
        stale = {(strings.text(lang, "usage.command"), strings.text(lang, "cmd.usage")) for lang in strings.LANGS}
        want = [c for c in cmds if c.command not in mine and (c.command, c.description) not in stale] + ours
        if [(c.command, c.description) for c in want] != [(c.command, c.description) for c in cmds]:
            await app.bot.set_my_commands(want)
    except Exception as e:
        log("*", f"set_my_commands failed: {e!r}")
    app.create_task(_typing_loop(app))
    if KEEP_DAYS:
        app.create_task(_sweep_loop())
    if USAGE:
        app.create_task(_usage_loop())
    emit("READY")
    log("*", "READY")


def main() -> int:
    if not TOKEN:
        print("ERROR missing-token (set TELEGRAM_BOT_TOKEN in .env)", file=sys.stderr)
        return 2
    # PTB logs via stdlib logging; push to stderr to keep stdout = event stream only.
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stderr,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    # httpx logs one INFO line per getUpdates poll (every ~10s) — pure noise that
    # buried the event log under hundreds of MB. Only surface real HTTP failures.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    INBOX.mkdir(exist_ok=True)
    for key in ("TELEGRAM_ALLOWED_CHAT_IDS", "TELEGRAM_ADMIN_USER_IDS", "TELEGRAM_PUBLISHER_USER_IDS",
                "TELEGRAM_VIEWER_USER_IDS"):
        if key in ENV:
            emit("ERROR", "config", f"{key} in .env is ignored: users and groups are in users.json and chats.json")
            log("*", f"{key} in .env ignored")
    if not _admins():
        emit("ERROR", "config", "no admin in users.json: nobody can manage the bridge")
    if KEEP_DAYS is None:
        emit("ERROR", "config", f"TELEGRAM_KEEP_DAYS={_keep!r} is not a number of days: inbox/ and outbox/ are kept")
    if BAD_MODELS:
        emit("ERROR", "config", f"TELEGRAM_MODELS: not model names, left out: {' '.join(BAD_MODELS)}")
    builder =ApplicationBuilder().token(TOKEN).post_init(_post_init)
    if LOCAL_MODE:
        builder = (
            builder.base_url(f"{BOT_API_URL}/bot")
            .base_file_url(f"{BOT_API_URL}/file/bot")
            .local_mode(True)
        )
    log("*", f"bot api: {BOT_API_URL or 'cloud'} (max file {MAX_FILE_BYTES // (1024*1024)} MB)")
    app = builder.build()

    # A command is one its sender types now: a forward says what somebody else wrote, an edit what was asked
    # before. Both reach the agent as text (MSG), marked, and never as an order to the bridge.
    typed = filters.UpdateType.MESSAGE & ~filters.FORWARDED
    app.add_handler(CommandHandler("start", on_start, typed))
    if USAGE:
        app.add_handler(CommandHandler(USAGE_CMD, on_usage, typed))
    app.add_handler(CommandHandler("stop", on_stop, typed))
    if CLEAR_CMD:
        app.add_handler(CommandHandler("clear", on_clear, typed))
    if MODELS:
        app.add_handler(CommandHandler("model", on_model, typed))
    app.add_handler(CommandHandler("status", on_status, typed))
    app.add_handler(CommandHandler("allow", on_allow, typed))
    app.add_handler(CommandHandler("chats", on_chats, typed))
    app.add_handler(CommandHandler("users", on_users, typed))
    app.add_handler(MessageHandler(filters.COMMAND & typed, on_any_command))
    # block=False: a download may take minutes, and taps and /stop must not wait behind it.
    app.add_handler(MessageHandler(filters.Document.ALL | filters.VIDEO | filters.VIDEO_NOTE, on_document, block=False))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo, block=False))
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, on_voice, block=False))
    app.add_handler(MessageHandler(filters.TEXT, on_message))
    app.add_handler(MessageHandler(filters.ALL, on_other))  # last: only what nothing above took
    app.add_handler(CallbackQueryHandler(on_callback))

    try:
        app.run_polling(
            allowed_updates=Update.ALL_TYPES,
            # Messages that arrived while the bridge was down are thrown away unless the consumer says
            # TELEGRAM_KEEP_PENDING=1: an agent bridging people must not lose what they wrote
            # during a restart or a reboot; Telegram keeps them 24 h.
            drop_pending_updates=(ENV.get("TELEGRAM_KEEP_PENDING") or os.environ.get("TELEGRAM_KEEP_PENDING")) != "1",
            stop_signals=(signal.SIGINT, signal.SIGTERM),
        )
    except Exception as e:
        emit("FATAL", repr(e))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
