"""bolletta — the Claude subscription usage, for /bolletta and for the budget warning.

The bridge answers /bolletta itself, without the agent: it costs no tokens and still works when the
tokens are gone, which is exactly when it is needed. The same numbers drive a warning the bridge
sends an admin, in a private chat, when a request arrives and the budget is at risk or over.

Source: the endpoint Claude Code's own /usage calls. Undocumented, so the parse is defensive. The
OAuth token is Claude Code's, re-read from disk on every fetch and NEVER refreshed here: a refresh
from this side would rotate it under the live session.

The weekly budget line: `ceiling(reset_ts, now_ts)` from TELEGRAM_BUDGET_PY (default
~/.claude/usage.py) when that file exists, else a straight line from 0% to 100% over the week.
"""
from __future__ import annotations

import importlib.util
import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, tzinfo
from zoneinfo import ZoneInfo

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
WEEK = 7 * 86400
CACHE_TTL = 120  # seconds: one fetch serves a burst of messages
RISK_MARGIN = 5  # weekly within this many points of the line = at risk
SESSION_RISK = 80  # 5h window at or above this percent = at risk
REPEAT = 3600  # the same warning again in the same chat after this long

OK, RISK, OVER, OUT = 0, 1, 2, 3
DAYS = ("lun", "mar", "mer", "gio", "ven", "sab", "dom")


class Bolletta:
    def __init__(self, env: dict[str, str]):
        self.creds = os.path.expanduser(env.get("TELEGRAM_USAGE_CREDS") or "~/.claude/.credentials.json")
        tz = env.get("TELEGRAM_TZ")
        self.tz: tzinfo | None = ZoneInfo(tz) if tz else None
        self.ceiling = _load_ceiling(os.path.expanduser(env.get("TELEGRAM_BUDGET_PY") or "~/.claude/usage.py"))
        self._cache: tuple[float, dict | str] = (0.0, "")
        self._warned: dict[int, tuple[int, float]] = {}  # chat_id -> (level, when)

    # ---- data ------------------------------------------------------------

    def fetch(self) -> dict | str:
        """The usage JSON, or an error string. Blocking: call it from a thread."""
        at, data = self._cache
        if data and time.time() - at < CACHE_TTL:
            return data
        try:
            with open(self.creds) as f:
                tok = json.load(f)["claudeAiOauth"]["accessToken"]
        except (OSError, ValueError, KeyError) as e:
            return f"credenziali illeggibili ({type(e).__name__})"
        req = urllib.request.Request(USAGE_URL, headers={
            "Authorization": f"Bearer {tok}",
            "anthropic-beta": "oauth-2025-04-20",
        })
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            return f"HTTP {e.code}"
        except (OSError, ValueError) as e:
            return f"errore ({type(e).__name__})"
        if not isinstance(data, dict):
            return "risposta illeggibile"
        self._cache = (time.time(), data)
        return data

    def limits(self, data: dict) -> list[tuple[str, float, float | None, str]]:
        """(kind, percent, reset epoch or None, label) for every limit the answer carries."""
        out = []
        for lim in data.get("limits") or []:
            if not isinstance(lim, dict) or not isinstance(lim.get("percent"), (int, float)):
                continue
            kind = lim.get("kind") or "?"
            label = {"session": "sessione 5h", "weekly_all": "settimana"}.get(kind, kind)
            if kind == "weekly_scoped":
                model = ((lim.get("scope") or {}).get("model") or {}).get("display_name") or "?"
                label = f"settimana {model}"
            out.append((kind, float(lim["percent"]), _epoch(lim.get("resets_at")), label))
        return out

    # ---- verdicts --------------------------------------------------------

    def status(self, data: dict, now: float | None = None) -> tuple[int, str]:
        """(level, one line) for the warning. Level OK = nothing to say."""
        now = time.time() if now is None else now
        level, parts = OK, []
        for kind, pct, reset, label in self.limits(data):
            if kind not in ("session", "weekly_all"):
                continue
            if pct >= 100:
                level = max(level, OUT)
                parts.append(f"{label} finita, {self._when(reset, now)}")
            elif kind == "weekly_all" and reset:
                line = self.ceiling(reset, now)
                if pct > line:
                    level = max(level, OVER)
                    parts.append(f"fuori budget: {label} {pct:.0f}% sopra la linea {line:.0f}%, {self._when(reset, now)}")
                elif pct > line - RISK_MARGIN:
                    level = max(level, RISK)
                    parts.append(f"rischi di sforare: {label} {pct:.0f}% vs linea {line:.0f}%, {self._when(reset, now)}")
            elif kind == "session" and pct >= SESSION_RISK:
                level = max(level, RISK)
                parts.append(f"token quasi finiti: {label} {pct:.0f}%, {self._when(reset, now)}")
        if level == OK:
            return OK, ""
        head = "⛔ token finiti — " if level == OUT else "⚠ "
        return level, head + " · ".join(parts)

    def report(self, data: dict | str, now: float | None = None) -> str:
        """The /bolletta answer."""
        if isinstance(data, str):
            return f"bolletta: {data}"
        now = time.time() if now is None else now
        lines = []
        for kind, pct, reset, label in self.limits(data):
            if kind == "weekly_scoped" and not pct:
                continue
            extra = ""
            if kind == "weekly_all" and reset:
                extra = f", linea {self.ceiling(reset, now):.0f}%"
            lines.append(f"{label} {pct:.0f}%{extra} — {self._when(reset, now)}")
        if not lines:
            return "bolletta: risposta senza limiti leggibili"
        _, warn = self.status(data, now)
        return "\n".join(["bolletta", *lines] + ([warn] if warn else []))

    def should_warn(self, chat_id: int, level: int, now: float | None = None) -> bool:
        """Once an hour per chat while the level holds, at once when it gets worse, on every request
        when the tokens are gone (the agent cannot answer, the bridge must)."""
        now = time.time() if now is None else now
        if level == OK:
            self._warned.pop(chat_id, None)
            return False
        last_level, last_at = self._warned.get(chat_id, (OK, 0.0))
        if level == OUT or level > last_level or now - last_at >= REPEAT:
            self._warned[chat_id] = (level, now)
            return True
        return False

    def _when(self, reset: float | None, now: float) -> str:
        if not reset:
            return "reset ?"
        t = datetime.fromtimestamp(reset, self.tz)
        left = max(0, int(reset - now))
        d, h, m = left // 86400, left % 86400 // 3600, left % 3600 // 60
        span = f"{d}g {h}h" if d else f"{h}h{m:02d}m" if h else f"{m}m"
        return f"reset {DAYS[t.weekday()]} {t:%H:%M} (tra {span})"


def _epoch(iso) -> float | None:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return None


def _linear(reset_ts: float, now_ts: float | None = None) -> float:
    now_ts = time.time() if now_ts is None else now_ts
    return 100 * (now_ts - (reset_ts - WEEK)) / WEEK


def _load_ceiling(path: str):
    if not os.path.exists(path):
        return _linear
    try:
        spec = importlib.util.spec_from_file_location("budget_line", path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.ceiling
    except Exception:
        return _linear
