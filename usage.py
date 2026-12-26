"""usage — the Claude subscription usage, for /usage (/bolletta in Italian) and for the budget warning.

Opt-in: the bridge loads it only with TELEGRAM_USAGE=1 in the consumer .env. It then answers the
command itself, without the agent: it costs no tokens and still works when the tokens are gone, which
is exactly when it is needed. The same numbers drive a warning the bridge sends an admin, in a
private chat, when a request arrives and the budget is at risk or over.

Source: the endpoint Claude Code's own /usage calls. Undocumented, so the parse is defensive and it
may break without notice. It reads Claude Code's OAuth token (TELEGRAM_USAGE_CREDS, default
~/.claude/.credentials.json), re-read from disk on every fetch and NEVER refreshed here: a refresh
from this side would rotate it under the live session.

The weekly budget line: `ceiling(reset_ts, now_ts)` from TELEGRAM_BUDGET_PY (default
~/.claude/usage.py) when that file exists, else a straight line from 0% to 100% over the week.

Every fetch leaves a sample in the bridge's samples file, the current week's: (time, weekly percent,
reset, session percent, its reset), the last two null without a 5-hour window open, and the bridge fetches every SAMPLE_EVERY on its own, so the samples are there whether anyone
asks or not.

One call per account, not per bridge: the endpoint answers 429 when several bridges of the same account
ask in the same second (four on one host did, every 10 minutes). Bridges that read the same credentials
file share the last answer in $XDG_CACHE_HOME/claude-tgbot/usage-<key>.json (default ~/.cache; key = a
hash of the file's real path), under a flock, so only one of them calls: an answer serves every bridge
for CACHE_TTL. The samplers wake together at the start of each slot of SAMPLE_EVERY (wall clock) and
take any answer from that slot: one call per slot per account, one sample per slot per bridge. A failed
call is shared too, for CACHE_TTL (or the 429's Retry-After, if longer), so the others do not pile on;
the samplers try again after CACHE_TTL while the slot lasts.

The verdict is the day's budget: what is left of the week at midnight (TELEGRAM_TZ), shared over the
time left to the reset in proportion to today's share of it (a full day in mid-week, the hours from the
week's start to midnight on its first day, everything left on its last). Spent today = the percent now
minus the percent at midnight (the sample nearest it). Over the day's budget = over, past DAY_RISK of it
= at risk. Overspend today and tomorrow's budget shrinks, and the other way round. Without a sample near
midnight (the bridge was down), the week's line decides as before.

When the tokens run out, as information: at the pace of the last PACE_WINDOW (a whole day-night cycle,
so the hour you look does not bias it), from the sample nearest PACE_WINDOW ago if one is at least
PACE_MIN old, else the week's average.

Tokens are not the only reason the agent stays silent: Anthropic itself can be down. service() reads
the public status page (status.anthropic.com, no token) for the components the agent needs
(TELEGRAM_STATUS_COMPONENTS, comma-separated; default the API and Claude Code). A major outage counts
as tokens gone (the agent cannot answer), a partial one or maintenance as a risk; a slowdown only
shows in /status.

`python3 usage.py <consumer dir>`: the same verdict for another program (a status page), as one JSON
line {at, level, lines, week, today?, session?, chart}: at = the newest sample's time, level OK/RISK/OVER/OUT as 0-3,
lines = /usage's lines (the week's first) and the status page's, week = {pct, line, level} and today = {spent, budget} in
percent of the week, the numbers behind those lines (today only with a sample near midnight), session = {pct, reset,
level, points?}, the 5-hour window (reset an epoch, null with no window open), only for a plan that has it and until its
reset, points = the window drawn: [seconds since it began, percent] of each sample taken in it, oldest first; level is the worst of the week's, the session's and the status page's. chart = {reset, hourly, line}, the week drawn: reset as an epoch, hourly[i] = the percent at the last sample of the week's hour i (null
for an hour without one; the week starts at reset - 7 days), line = the budget line at the week's start and at
the reset. It reads the consumer's .env (TELEGRAM_LANG, TELEGRAM_TZ, ...), the bridge's samples, which the bridge
takes every SAMPLE_EVERY, and for the session the account's last shared answer: no token read, no call to the usage
endpoint, nothing written.
"""
from __future__ import annotations

import fcntl
import hashlib
import importlib.util
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone, tzinfo
from zoneinfo import ZoneInfo

import strings

USAGE_URL = "https://api.anthropic.com/api/oauth/usage"
STATUS_URL = "https://status.anthropic.com/api/v2/summary.json"
COMPONENTS = "Claude API (api.anthropic.com),Claude Code"
WEEK = 7 * 86400
SESSION = 5 * 3600
CACHE_TTL = 120  # seconds: one fetch serves a burst of messages
RISK_MARGIN = 5  # weekly within this many points of the line = at risk
SESSION_RISK = 80  # 5h window at or above this percent = at risk
REPEAT = 3600  # the same warning again in the same chat after this long
PACE_WINDOW = 24 * 3600  # the pace is measured over about this long: one day-night cycle
PACE_MIN = 12 * 3600  # a sample younger than this gives no pace: the week's average instead
SAMPLE_EVERY = 600  # one sample per this long is plenty
MIDNIGHT_SLACK = 1800  # the midnight sample may be this far from midnight
DAY_RISK = 0.8  # this share of the day's budget spent = at risk

OK, RISK, OVER, OUT = 0, 1, 2, 3
# statuspage component status -> level; any other status but "operational" counts as RISK.
SERVICE = {"degraded_performance": OK, "under_maintenance": RISK, "partial_outage": RISK, "major_outage": OUT}


class Usage:
    def __init__(self, env: dict[str, str], samples: str | None = None):
        self.creds = os.path.expanduser(env.get("TELEGRAM_USAGE_CREDS") or "~/.claude/.credentials.json")
        key = hashlib.sha256(os.path.realpath(self.creds).encode()).hexdigest()[:16]
        cache = env.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache")
        self.shared = os.path.join(cache, "claude-tgbot", f"usage-{key}.json")
        self.t = strings.using(env.get("TELEGRAM_LANG"))
        tz = env.get("TELEGRAM_TZ")
        self.tz: tzinfo | None = ZoneInfo(tz) if tz else None
        self.ceiling = _load_ceiling(os.path.expanduser(env.get("TELEGRAM_BUDGET_PY") or "~/.claude/usage.py"))
        self._cache: tuple[float, dict | str] = (0.0, "")
        self.components = {c.strip() for c in (env.get("TELEGRAM_STATUS_COMPONENTS") or COMPONENTS).split(",") if c.strip()}
        self._status_cache: tuple[float, list | None] = (0.0, None)
        self._warned: dict[int, tuple[int, float]] = {}  # chat_id -> (level, when)
        self.samples_path = samples
        # (when, weekly percent, reset, session percent, its reset): the last two None without a window, or not kept then
        self.samples: list[tuple[float, float, float, float | None, float | None]] = []
        try:
            with open(samples) as f:
                self.samples = [(*map(float, s[:3]), *(s[3:5] or (None, None))) for s in json.load(f)]
        except (TypeError, OSError, ValueError):
            pass

    # ---- data ------------------------------------------------------------

    def fetch(self, since: float | None = None) -> dict | str:
        """The usage JSON, or an error string. Blocking: call it from a thread. since: the oldest answer
        that serves, this bridge's or another's from the shared file (default CACHE_TTL ago; the sampler
        passes the start of its slot)."""
        since = time.time() - CACHE_TTL if since is None else since
        at, data = self._cache
        if data and at >= since:
            return data
        try:
            with open(self.creds) as f:
                tok = json.load(f)["claudeAiOauth"]["accessToken"]
        except (OSError, ValueError, KeyError) as e:
            return self.t("usage.creds", err=type(e).__name__)
        lock = None
        try:
            os.makedirs(os.path.dirname(self.shared), exist_ok=True)
            lock = open(f"{self.shared}.lock", "a")
            fcntl.flock(lock, fcntl.LOCK_EX)  # the holder waits at most the call's timeout
        except OSError:
            pass  # no shared file: this bridge calls on its own, as before
        try:
            shared = self._shared_read() if lock else {}
            now = time.time()
            ok, err = shared.get("ok"), shared.get("err")
            if ok and ok["at"] >= since:
                at, data = ok["at"], ok["data"]
            elif err and now < err["until"]:
                return self._error(err["code"])
            else:
                result = self._call(tok)
                if lock:
                    shared[result[0]] = result[1]
                    self._shared_write(shared)
                if result[0] == "err":
                    return self._error(result[1]["code"])
                at, data = result[1]["at"], result[1]["data"]
        finally:
            if lock:
                lock.close()  # releases the flock
        self._cache = (at, data)
        self._sample(data, at)
        return data

    def _call(self, tok: str) -> tuple[str, dict]:
        """One call to the endpoint: ("ok", {at, data}) or ("err", {at, until, code}). A failure holds for
        CACHE_TTL, or the 429's Retry-After when that is longer."""
        req = urllib.request.Request(USAGE_URL, headers={
            "Authorization": f"Bearer {tok}",
            "anthropic-beta": "oauth-2025-04-20",
        })
        now, wait = time.time(), 0.0
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            code = ["http", e.code]
            try:
                wait = float(e.headers.get("Retry-After") or 0)
            except (TypeError, ValueError):
                pass  # an HTTP date: CACHE_TTL
        except (OSError, ValueError) as e:
            code = ["fetch", type(e).__name__]
        else:
            if isinstance(data, dict):
                return "ok", {"at": now, "data": data}
            code = ["bad"]
        return "err", {"at": now, "until": now + max(CACHE_TTL, wait), "code": code}

    def _error(self, code: list) -> str:
        if code[0] == "http":
            return f"HTTP {code[1]}"
        if code[0] == "fetch":
            return self.t("usage.fetch_error", err=code[1])
        return self.t("usage.bad_answer")

    def _shared_read(self) -> dict:
        """{"ok": {at, data}, "err": {at, until, code}}, either missing; {} when unreadable."""
        try:
            with open(self.shared) as f:
                rec = json.load(f)
            ok, err = rec.get("ok"), rec.get("err")
            out = {}
            if isinstance(ok, dict) and isinstance(ok.get("data"), dict):
                out["ok"] = {"at": float(ok["at"]), "data": ok["data"]}
            if isinstance(err, dict) and isinstance(err.get("code"), list) and err["code"]:
                out["err"] = {"at": float(err["at"]), "until": float(err["until"]), "code": err["code"]}
            return out
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            return {}

    def _shared_write(self, rec: dict) -> None:
        tmp = f"{self.shared}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(rec, f)
            os.replace(tmp, self.shared)
        except OSError:
            pass

    def _sample(self, data: dict, now: float) -> None:
        """Keep this fetch's weekly percent, for the current week: the pace and the midnight sample need the
        last two days, a chart of the week (the CLI below) all of it."""
        open_ = {kind: (pct, reset) for kind, pct, reset, _ in self.limits(data) if reset}
        if "weekly_all" not in open_:
            return
        pct, reset = open_["weekly_all"]
        keep = [s for s in self.samples if abs(s[2] - reset) < 3600 and now - s[0] < WEEK]
        if keep and keep[-1][0] // SAMPLE_EVERY >= now // SAMPLE_EVERY:  # one per slot of SAMPLE_EVERY
            self.samples = keep
            return
        self.samples = keep + [(now, pct, reset, *open_.get("session", (None, None)))]
        if not self.samples_path:
            return
        tmp = f"{self.samples_path}.tmp"
        try:
            with open(tmp, "w") as f:
                json.dump(self.samples, f)
            os.replace(tmp, self.samples_path)
        except OSError:
            pass

    def service(self) -> list[tuple[str, str]] | str:
        """(component, status) of the watched Anthropic components that are not operational, or an
        error string. Blocking: call it from a thread."""
        at, down = self._status_cache
        if down is not None and time.time() - at < CACHE_TTL:
            return down
        # urllib's default User-Agent gets a 403 from the status page
        req = urllib.request.Request(STATUS_URL, headers={"User-Agent": "claude-tgbot"})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                comps = json.load(r)["components"]
            down = [(c["name"], c["status"]) for c in comps if isinstance(c, dict)
                    and c.get("name") in self.components and c.get("status") not in (None, "operational")]
        except urllib.error.HTTPError as e:
            return f"HTTP {e.code}"
        except (OSError, ValueError, KeyError, TypeError) as e:
            return self.t("usage.fetch_error", err=type(e).__name__)
        self._status_cache = (time.time(), down)
        return down

    def service_status(self, down: list[tuple[str, str]]) -> tuple[int, str]:
        """(level, one line) for the components service() found; ("", OK) when all are up. A slowdown
        has a line but level OK: /status shows it, a request is not warned for it."""
        if not down:
            return OK, ""
        what = ", ".join(f"{name} {self.t('usage.svc.' + st) if st in SERVICE else st}" for name, st in down)
        return max(SERVICE.get(st, RISK) for _, st in down), self.t("usage.service", what=what)

    def limits(self, data: dict) -> list[tuple[str, float, float | None, str]]:
        """(kind, percent, reset epoch or None, label) for every limit the answer carries."""
        out = []
        for lim in data.get("limits") or []:
            if not isinstance(lim, dict) or not isinstance(lim.get("percent"), (int, float)):
                continue
            kind = lim.get("kind") or "?"
            label = {"session": self.t("usage.session"), "weekly_all": self.t("usage.week")}.get(kind, kind)
            if kind == "weekly_scoped":
                model = ((lim.get("scope") or {}).get("model") or {}).get("display_name") or "?"
                label = self.t("usage.week_model", model=model)
            out.append((kind, float(lim["percent"]), _epoch(lim.get("resets_at")), label))
        return out

    def session(self, now: float) -> tuple[float, float | None, float] | None:
        """(percent, reset epoch or None, when it was read) of the 5-hour window in the account's last shared answer. None
        when the plan has none, or when that window has reset since: its percent says nothing about the one after."""
        ok = self._shared_read().get("ok", {})
        for kind, pct, reset, _ in self.limits(ok.get("data", {})):
            if kind == "session" and (reset is None or reset > now):
                return pct, reset, ok["at"]
        return None

    # ---- verdicts --------------------------------------------------------

    def status(self, data: dict, now: float | None = None, short: bool = False) -> tuple[int, str]:
        """(level, one line) for the warning. Level OK = nothing to say. short: without the numbers and
        the reset times the usage report already shows on lines of their own."""
        now = time.time() if now is None else now
        level, parts = OK, []
        for kind, pct, reset, label in self.limits(data):
            if kind not in ("session", "weekly_all"):
                continue
            when = "" if short else ", " + self._when(reset, now)
            if pct >= 100:
                level = max(level, OUT)
                parts.append(self.t("usage.used_up", label=label) + when)
            elif kind == "weekly_all" and reset and (today := self._today(pct, reset, now)):
                spent, budget = today
                if spent > DAY_RISK * budget:
                    over = spent > budget
                    level = max(level, OVER if over else RISK)
                    text = self.t("usage.day_over" if over else "usage.day_risk", spent=spent, budget=budget)
                    if not short:
                        text += ", " + label + self.t("usage.detail", pct=pct, line=self.ceiling(reset, now)) + when
                    parts.append(text + self._dry(pct, reset, now))
            elif kind == "weekly_all" and reset:
                line = self.ceiling(reset, now)
                if pct > line - RISK_MARGIN:
                    over = pct > line
                    level = max(level, OVER if over else RISK)
                    text = self.t("usage.over" if over else "usage.risk", label=label, gap=abs(pct - line))
                    if not short:
                        text += self.t("usage.detail", pct=pct, line=line) + when
                    parts.append(text + self._dry(pct, reset, now))
            elif kind == "session" and pct >= SESSION_RISK:
                level = max(level, RISK)
                parts.append(self.t("usage.nearly_gone", label=label, pct=pct) + when)
        if level == OK:
            return OK, ""
        head = self.t("usage.out_head" if level == OUT else "usage.warn_head")
        return level, head + " · ".join(parts)

    def report(self, data: dict | str, now: float | None = None) -> str:
        """The answer to the usage command."""
        if isinstance(data, str):
            return self.t("usage.error", err=data)
        now = time.time() if now is None else now
        lines = []
        for kind, pct, reset, label in self.limits(data):
            if kind == "weekly_scoped" and not pct:
                continue
            extra = ""
            if kind == "weekly_all" and reset:
                extra = self.t("usage.line", line=self.ceiling(reset, now))
            lines.append(f"{label} {pct:.0f}%{extra} — {self._when(reset, now)}")
            if kind == "weekly_all" and reset and (today := self._today(pct, reset, now)):
                lines.append(self.t("usage.today", spent=today[0], budget=today[1]))
        if not lines:
            return self.t("usage.no_limits")
        _, warn = self.status(data, now, short=True)
        return "\n".join([self.t("usage.head"), *lines] + ([warn] if warn else []))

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

    def _today(self, pct: float, reset: float, now: float) -> tuple[float, float] | None:
        """(percent spent today, today's budget), or None without a sample near midnight."""
        midnight = datetime.fromtimestamp(now, self.tz).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
        start = midnight
        if start <= reset - WEEK:  # the week began today
            start, was = reset - WEEK, 0.0
        else:
            near = [s for s in self.samples if abs(s[2] - reset) < 3600 and abs(s[0] - start) <= MIDNIGHT_SLACK]
            if not near:
                return None
            was = min(near, key=lambda s: abs(s[0] - start))[1]
        end = min(midnight + 86400, reset)  # today's share of the time left: a DST day is off by an hour, no matter
        budget = (100 - was) * (end - start) / (reset - start) if reset > start else 100 - was
        return pct - was, budget

    def _pace(self, pct: float, reset: float, now: float) -> tuple[float, int] | None:
        """(percent per second, hours it was measured over) from the sample nearest PACE_WINDOW ago,
        or None when no sample of this week is at least PACE_MIN old."""
        old = [s for s in self.samples if abs(s[2] - reset) < 3600 and now - s[0] >= PACE_MIN]
        if not old:
            return None
        at, was, _ = min(old, key=lambda s: abs(now - s[0] - PACE_WINDOW))
        return (pct - was) / (now - at), round((now - at) / 3600)

    def _dry(self, pct: float, reset: float, now: float) -> str:
        """At the pace of the last hours (or of the week so far, without samples): when the tokens run
        out, if that is before the reset, and for how long the agent then stays without."""
        pace = self._pace(pct, reset, now)
        if pace:
            rate, hours = pace
        else:
            elapsed = now - (reset - WEEK)
            if pct <= 0 or elapsed <= 0:
                return ""
            rate, hours = pct / elapsed, 0
        if rate <= 0:
            return ""
        end = now + (100 - pct) / rate
        if end >= reset:
            return ""
        key, extra = ("usage.dry_recent", {"h": hours}) if hours else ("usage.dry", {})
        return self.t(key, day=self._day(end), at=self._at(end), span=self._span(reset - end), **extra)

    def _when(self, reset: float | None, now: float) -> str:
        if not reset:
            return self.t("usage.reset_unknown")
        return self.t("usage.reset", day=self._day(reset), at=self._at(reset), span=self._span(reset - now))

    def _day(self, ts: float) -> str:
        return self.t("usage.days").split()[datetime.fromtimestamp(ts, self.tz).weekday()]

    def _at(self, ts: float) -> str:
        return f"{datetime.fromtimestamp(ts, self.tz):%H:%M}"

    def _span(self, secs: float) -> str:
        left = max(0, int(secs))
        d, h, m = left // 86400, left % 86400 // 3600, left % 3600 // 60
        return self.t("usage.span_days", d=d, h=h) if d else f"{h}h{m:02d}m" if h else f"{m}m"


def _short(x: float) -> float | int:
    """One decimal, none when it is 0: 45 rather than 45.0, in a JSON line read on a phone."""
    r = round(x, 1)
    return int(r) if r == int(r) else r


def _epoch(iso) -> float | None:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return None


def _limit(kind: str, pct: float, reset: float | None) -> dict:
    """A limit as the endpoint's answer has it."""
    return {"kind": kind, "percent": pct,
            "resets_at": reset and datetime.fromtimestamp(reset, timezone.utc).isoformat()}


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


def main(consumer: str) -> int:
    env = dict(os.environ)
    try:
        with open(os.path.join(consumer, ".env")) as f:  # as the bridge reads it
            for raw in f:
                k, eq, v = raw.strip().partition("=")
                if eq and not k.startswith("#"):
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    u = Usage(env, os.path.join(consumer, "usage-samples.json"))
    if not u.samples:
        print("usage.py: no samples", file=sys.stderr)
        return 1
    at, pct, reset = u.samples[-1][:3]
    now = time.time()
    limits = [_limit("weekly_all", pct, reset)]
    if session := u.session(now):
        limits.append(_limit("session", *session[:2]))
    levels = [u.status({"limits": [lim]}, now)[0] for lim in limits]
    level = max(levels)
    lines = u.report({"limits": limits}, now).split("\n")[1:]  # the first is the title
    down = u.service()
    if isinstance(down, list):
        svc, line = u.service_status(down)
        level = max(level, svc)
        lines += [line] if line else []
    out = {"at": int(at), "level": level, "lines": lines,
           "week": {"pct": round(pct, 1), "line": round(u.ceiling(reset, now), 1), "level": levels[0]}}
    if today := u._today(pct, reset, now):
        out["today"] = {"spent": round(today[0], 1), "budget": round(today[1], 1)}
    if session:
        now_pct, end, read = session
        out["session"] = {"pct": _short(now_pct), "reset": end and int(end), "level": levels[1]}
        if end:  # the window drawn: its samples, and the answer that percent is from, newer than the last of them or the same
            taken = {t: p for t, _, _, p, r in u.samples if r and abs(r - end) < 3600} | {read: now_pct}
            out["session"]["points"] = [[int(t - (end - SESSION)), _short(p)] for t, p in sorted(taken.items()) if t >= end - SESSION]
    # the week drawn, one point an hour: a page's state stays small
    start, hourly = reset - WEEK, []
    for t, p, r, *_ in u.samples:
        if abs(r - reset) < 3600 and start <= t < reset:
            i = int((t - start) // 3600)
            hourly += [None] * (i + 1 - len(hourly))
            hourly[i] = _short(p)
    out["chart"] = {"reset": int(reset), "hourly": hourly,
                    "line": [_short(u.ceiling(reset, start)), _short(u.ceiling(reset, reset))]}
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("usage: usage.py <consumer dir>")
    sys.exit(main(sys.argv[1]))
