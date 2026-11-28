"""strings — every text the bridge, its hooks and the usage report show to people, in English and Italian.

TELEGRAM_LANG (the consumer .env, else the environment) picks the table: `en` (default) or `it`. A key
missing from `it` falls back to `en`, so a text that reads the same in both lives in `en` only. Stdlib
only: the hooks load it with the system python3.

    T = strings.using(lang)
    T("stop.done")                  -> "⏹ stopped"
    T("status.working", took="14s") -> "🟡 working for 14s"
"""
from __future__ import annotations

from typing import Callable

EN = {
    # /start
    "start.ok": "bridge online. your user_id={uid}, chat_id={cid}, role={role}.",
    "start.denied": "your user_id is {uid}, chat_id is {cid}. not authorized — ask operator to allow.",
    # access request (an unknown user's /start in private) and roles
    "access.asks": "🔑 {who} asks to get in.",
    "role.publisher": "👤 publisher",
    "role.viewer": "👁 viewer",
    "no": "❌ no",
    "admins_only": "admins only",
    "not_authorized": "not authorized",
    # /stop
    "stop.no_agent": "⏹ agent not found: no claude in tmux in that folder",
    "stop.idle": "⏹ the agent is not working, nothing to stop",
    "stop.failed": "⏹ cannot stop it ({err})",
    "stop.done": "⏹ stopped",
    "stop.forbidden": "⏹ you cannot stop it",
    "clear.done": "🧹 clear asked: the watchdog warns the agent, waits for its turn to end, then clears it",
    "clear.ready": "🧹 ✅ clear done: the agent has resumed, ready for the next thing",
    "clear.failed": "🧹 cannot ask for the clear ({err})",
    "clear.forbidden": "🧹 only an admin can clear the agent",
    # /model (TELEGRAM_MODELS)
    "model.head": "🧠 model of the last reply: {current}\npick one, or /model <name>",
    "model.current_unknown": "unknown",
    "model.no_agent": "🧠 agent not found: no claude in tmux in that folder",
    "model.busy": "🧠 the agent is working: try again when it is idle (/status)",
    "model.no_box": "🧠 no input box on the agent's screen: a dialog or a menu is open",
    "model.typing": "🧠 something is already typed in the agent's input box: not touching it",
    "model.failed": "🧠 cannot type it ({err})",
    "model.done": "🧠 {line}",
    "model.sent": "🧠 /model {name} typed, but no answer on the agent's screen",
    "model.bad_name": "🧠 not a model name",
    "model.forbidden": "🧠 only an admin can change the model",
    # /status
    "status.no_agent": "🔴 agent not found: no claude in tmux in that folder",
    "status.working": "🟡 working for {took}",
    "status.idle": "🟢 idle, waiting",
    "status.ctx": "🧠 {dot} context {pct}% ({used} of {window})",
    "status.queued_one": "📥 queued: {n} message",
    "status.queued_many": "📥 queued: {n} messages",
    # /chats, /allow
    "chats.none": "No groups: I listen only to the DMs of allowed users. To add one: /allow@{bot} in the group.",
    "chats.head": "Groups I listen in (plus the DMs of allowed users):",
    "chats.drop": "❌ drop {title}",
    "chats.dropped": "dropped: {title}",
    "chats.already_dropped": "already dropped",
    "allow.by_name": "by name: /allow@{bot}",
    "allow.already": "already listening here.",
    "allow.ok": "ok, listening here.",
    # /users
    "users.head": "Who reaches me (admins change only in users.json):",
    "users.admin_on_disk": "admins change only in users.json",
    "users.out": "❌ out",
    # attachments
    "file.too_big": "file too big (> {mb} MB), rejected",
    "photo.too_big": "photo too big (> {mb} MB), rejected",
    "audio.too_big": "audio too big (> {mb} MB), rejected",
    # permission requests (hooks/permission.py, hooks/gate-permission.py, the bridge's buttons)
    "perm.y": "✅ yes",
    "perm.a": "✅ always",
    "perm.n": "❌ no",
    "perm.asks": "🔐 {agent} asks permission: {tool}",
    "perm.always_is": "always = {rules}",
    "perm.admins_only": "only an admin decides permissions",
    "perm.expired_alert": "request expired: decide in the pane",
    "perm.expired": "⌛ expired",
    "perm.pane_decided": "🖥 decided in the pane",
    "perm.no_answer": "⌛ no answer: {note}",
    "perm.note_pane": "decide in the pane",
    "perm.note_denied": "denied, ask again",
    "perm.said_no": "{by} said no on Telegram",
    # the commands Telegram lists (setMyCommands)
    "cmd.stop": "stop the agent's turn",
    "cmd.clear": "clear the agent's context (admin)",
    "cmd.model": "the agent's model, change it (admin)",
    "cmd.status": "is the agent working? what is queued",
    "cmd.users": "who reaches me (admin, in private)",
    "cmd.chats": "the groups I listen in (admin, in private)",
    "cmd.allow": "listen in this group (admin, /allow@bot)",
    # usage report (TELEGRAM_USAGE=1): the command's name is a string too
    "usage.command": "usage",
    "cmd.usage": "Claude plan usage and resets",
    "usage.head": "usage",
    "usage.error": "usage: {err}",
    "usage.no_limits": "usage: no readable limits in the answer",
    "usage.creds": "credentials unreadable ({err})",
    "usage.fetch_error": "error ({err})",
    "usage.bad_answer": "unreadable answer",
    "usage.session": "5h session",
    "usage.week": "week",
    "usage.week_model": "week {model}",
    "usage.line": ", line {line:.0f}%",
    "usage.used_up": "{label} used up",
    "usage.over": "over budget: {label} +{gap:.0f}% above the line",
    "usage.risk": "at risk of going over: {label} {gap:.0f}% below the line",
    "usage.detail": " ({pct:.0f}% vs {line:.0f}%)",
    "usage.dry": " · at this week's pace the tokens run out {day} {at}: {span} without until the reset",
    "usage.nearly_gone": "tokens nearly gone: {label} {pct:.0f}%",
    "usage.out_head": "⛔ tokens gone — ",
    "usage.warn_head": "⚠️ ",
    "usage.reset_unknown": "reset ?",
    "usage.span_days": "{d}d {h}h",
    "usage.reset": "reset {day} {at} (in {span})",
    "usage.days": "Mon Tue Wed Thu Fri Sat Sun",
}

IT = {
    "access.asks": "🔑 {who} chiede di entrare.",
    "admins_only": "solo un admin",
    "stop.no_agent": "⏹ non trovo l'agente: nessun claude in tmux in quella cartella",
    "stop.idle": "⏹ l'agente non sta lavorando, niente da fermare",
    "stop.failed": "⏹ non riesco a fermarlo ({err})",
    "stop.done": "⏹ fermato",
    "stop.forbidden": "⏹ non puoi fermarlo",
    "clear.done": "🧹 clear chiesto: il watchdog avvisa l'agente, aspetta la fine del turno, poi pulisce",
    "clear.ready": "🧹 ✅ clear fatto: l'agente è ripartito, pronto per la prossima",
    "clear.failed": "🧹 non riesco a chiedere il clear ({err})",
    "clear.forbidden": "🧹 solo un admin può pulire l'agente",
    "model.head": "🧠 modello dell'ultima risposta: {current}\nscegline uno, o /model <nome>",
    "model.current_unknown": "sconosciuto",
    "model.no_agent": "🧠 non trovo l'agente: nessun claude in tmux in quella cartella",
    "model.busy": "🧠 l'agente sta lavorando: riprova quando è fermo (/status)",
    "model.no_box": "🧠 nessuna casella di input sullo schermo dell'agente: c'è un dialogo o un menu aperto",
    "model.typing": "🧠 nella casella dell'agente c'è già del testo: non lo tocco",
    "model.failed": "🧠 non riesco a scriverlo ({err})",
    "model.sent": "🧠 /model {name} scritto, ma sullo schermo dell'agente nessuna risposta",
    "model.bad_name": "🧠 non è un nome di modello",
    "model.forbidden": "🧠 solo un admin può cambiare il modello",
    "status.no_agent": "🔴 agente non trovato: nessun claude in tmux in quella cartella",
    "status.working": "🟡 sta lavorando da {took}",
    "status.idle": "🟢 fermo, in attesa",
    "status.ctx": "🧠 {dot} contesto {pct}% ({used} di {window})",
    "status.queued_one": "📥 in coda: {n} messaggio",
    "status.queued_many": "📥 in coda: {n} messaggi",
    "chats.none": "Nessun gruppo: ascolto solo i DM di chi è in allowlist. Per aggiungerne uno: /allow@{bot} nel gruppo.",
    "chats.head": "Gruppi dove ascolto (più i DM di chi è in allowlist):",
    "chats.drop": "❌ togli {title}",
    "chats.dropped": "tolta: {title}",
    "chats.already_dropped": "già tolta",
    "allow.by_name": "per nome: /allow@{bot}",
    "allow.already": "già ascoltavo qui.",
    "allow.ok": "ok, ascolto qui.",
    "users.head": "Chi mi raggiunge (gli admin si cambiano solo in users.json):",
    "users.admin_on_disk": "gli admin si cambiano solo in users.json",
    "users.out": "❌ fuori",
    "perm.y": "✅ sì",
    "perm.a": "✅ sempre",
    "perm.asks": "🔐 {agent} chiede il permesso: {tool}",
    "perm.always_is": "sempre = {rules}",
    "perm.admins_only": "solo un admin decide i permessi",
    "perm.expired_alert": "richiesta scaduta: si decide nel pane",
    "perm.expired": "⌛ scaduta",
    "perm.pane_decided": "🖥 deciso nel pane",
    "perm.no_answer": "⌛ nessuna risposta: {note}",
    "perm.note_pane": "si decide nel pane",
    "perm.note_denied": "negato, va richiesto",
    "perm.said_no": "{by} ha detto no su Telegram",
    "cmd.stop": "ferma il turno dell'agente",
    "cmd.clear": "pulisci il contesto dell'agente (admin)",
    "cmd.model": "il modello dell'agente, cambialo (admin)",
    "cmd.status": "l'agente sta lavorando? cosa c'è in coda",
    "cmd.users": "chi mi raggiunge (admin, in privato)",
    "cmd.chats": "i gruppi dove ascolto (admin, in privato)",
    "cmd.allow": "ascolta in questo gruppo (admin, /allow@bot)",
    "usage.command": "bolletta",
    "cmd.usage": "uso del piano Claude e reset",
    "usage.head": "bolletta",
    "usage.error": "bolletta: {err}",
    "usage.no_limits": "bolletta: risposta senza limiti leggibili",
    "usage.creds": "credenziali illeggibili ({err})",
    "usage.fetch_error": "errore ({err})",
    "usage.bad_answer": "risposta illeggibile",
    "usage.session": "sessione 5h",
    "usage.week": "settimana",
    "usage.week_model": "settimana {model}",
    "usage.line": ", linea {line:.0f}%",
    "usage.used_up": "{label} finita",
    "usage.over": "fuori budget: {label} +{gap:.0f}% sopra la linea",
    "usage.risk": "rischi di sforare: {label} {gap:.0f}% sotto la linea",
    "usage.detail": " ({pct:.0f}% vs {line:.0f}%)",
    "usage.dry": " · al ritmo della settimana finiscono {day} {at}: {span} senza token fino al reset",
    "usage.nearly_gone": "token quasi finiti: {label} {pct:.0f}%",
    "usage.out_head": "⛔ token finiti — ",
    "usage.span_days": "{d}g {h}h",
    "usage.reset": "reset {day} {at} (tra {span})",
    "usage.days": "lun mar mer gio ven sab dom",
}

LANGS = {"en": EN, "it": IT}


def text(lang: str | None, key: str, **kw) -> str:
    """The text of `key` in `lang` (unknown language = English), filled with `kw`."""
    s = LANGS.get((lang or "en").strip().lower(), EN).get(key) or EN[key]
    return s.format(**kw) if kw else s


def using(lang: str | None) -> Callable[..., str]:
    """text() bound to one language."""
    return lambda key, **kw: text(lang, key, **kw)
