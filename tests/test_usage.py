#!/usr/bin/env python3
"""usage.fetch() shared by the bridges of one account: one call to the endpoint serves all of them (for CACHE_TTL, the
samplers any answer of their slot), one sample per slot, a failure holds for CACHE_TTL or the 429's Retry-After, another credentials file is another
account, no shared file still works. The endpoint is a stub: nothing leaves the host.
usage: python3 tests/test_usage.py   (stdlib only)"""
import contextlib, email.message, io, json, os, sys, tempfile, threading, time, urllib.error
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
import usage  # noqa: E402

ok = fail = 0


def check(name, cond, extra=""):
    global ok, fail
    ok += bool(cond)
    fail += not cond
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(extra)}", flush=True)


tmp = Path(tempfile.mkdtemp(prefix="tgbot-usage-"))
RESET = "2030-01-07T00:00:00+00:00"
ANSWER = {"limits": [{"kind": "weekly_all", "percent": 42.0, "resets_at": RESET}]}
calls = []
reply = {"kind": "ok", "delay": 0.0}


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


def fake_urlopen(req, timeout=None):
    calls.append(req.full_url)
    time.sleep(reply["delay"])
    if reply["kind"] == "429":
        hdrs = email.message.Message()
        if reply.get("retry"):
            hdrs["Retry-After"] = str(reply["retry"])
        raise urllib.error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs, None)
    return _Resp(json.dumps(ANSWER).encode())


usage.urllib.request.urlopen = fake_urlopen


def creds(name):
    p = tmp / name
    p.write_text(json.dumps({"claudeAiOauth": {"accessToken": "tok-" + name}}))
    return str(p)


def bridge(cred, cache=None, name="b"):
    env = {"TELEGRAM_USAGE_CREDS": cred, "XDG_CACHE_HOME": str(cache or tmp / "cache")}
    return usage.Usage(env, str(tmp / f"{name}-samples.json"))


def reset(kind="ok", **kw):
    calls.clear()
    reply.clear()
    reply.update({"kind": kind, "delay": 0.0, **kw})


def shared_of(u):
    return json.loads(Path(u.shared).read_text())


acct = creds("acct")

# one call serves every bridge of the account
reset()
a, b = bridge(acct, name="a"), bridge(acct, name="b")
check("same credentials, same shared file", a.shared == b.shared)
da = a.fetch()
db = b.fetch()
check("one call for two bridges", len(calls) == 1, calls)
check("both get the answer", da == ANSWER and db == ANSWER, (da, db))
check("both keep the same sample", a.samples and b.samples and a.samples[-1] == b.samples[-1], (a.samples, b.samples))

# the interactive fetch wants an answer younger than CACHE_TTL, the sampler any from its slot (since = slot start)
reset()
rec = shared_of(a)
old = rec["ok"]["at"] = time.time() - (usage.CACHE_TTL + 60)
Path(a.shared).write_text(json.dumps(rec))
c = bridge(acct, name="c")
c.fetch(old)
check("sampler takes an answer of its slot older than CACHE_TTL", len(calls) == 0, calls)
c.fetch(old + 1)
check("an answer older than the slot does not serve", len(calls) == 1, calls)
reset()
rec = shared_of(a)
rec["ok"]["at"] = time.time() - (usage.CACHE_TTL + 60)
Path(a.shared).write_text(json.dumps(rec))
c2 = bridge(acct, name="c2")
c2.fetch()
check("interactive fetch calls past CACHE_TTL", len(calls) == 1, calls)

# a 429 holds for its Retry-After, for every bridge
reset("429", retry=900)
rec = shared_of(a)
rec["ok"]["at"] = time.time() - (usage.SAMPLE_EVERY + 60)
Path(a.shared).write_text(json.dumps(rec))
d = bridge(acct, name="d")
check("429 comes back as HTTP 429", d.fetch() == "HTTP 429")
e = bridge(acct, name="e")
check("another bridge gets the 429 without calling", e.fetch(time.time() - usage.SAMPLE_EVERY) == "HTTP 429" and len(calls) == 1, calls)
err = shared_of(a)["err"]
check("held for Retry-After", abs(err["until"] - err["at"] - 900) < 1, err)

# a held 429 does not hide an answer still young enough for the sampler
reset("429")
rec = shared_of(a)
rec["ok"]["at"] = time.time() - 300
Path(a.shared).write_text(json.dumps(rec))
f = bridge(acct, name="f")
check("sampler takes the answer over a newer 429", f.fetch(time.time() - usage.SAMPLE_EVERY) == ANSWER and not calls, calls)

# once the failure expires the next bridge calls again; without Retry-After it holds CACHE_TTL
reset("429")
rec = shared_of(a)
rec["ok"]["at"] = time.time() - (usage.SAMPLE_EVERY + 60)
rec["err"]["until"] = time.time() - 1
Path(a.shared).write_text(json.dumps(rec))
g = bridge(acct, name="g")
check("expired failure: calls again", g.fetch() == "HTTP 429" and len(calls) == 1, calls)
err = shared_of(a)["err"]
check("no Retry-After: held CACHE_TTL", abs(err["until"] - err["at"] - usage.CACHE_TTL) < 1, err)

# recovery: the answer replaces the failure for everyone
reset()
rec = shared_of(a)
rec["err"]["until"] = time.time() - 1
Path(a.shared).write_text(json.dumps(rec))
h = bridge(acct, name="h")
check("recovers after the failure", h.fetch() == ANSWER and len(calls) == 1, calls)
check("others take the new answer", bridge(acct, name="i").fetch() == ANSWER and len(calls) == 1, calls)

# another credentials file is another account
reset()
other = bridge(creds("other"), name="o")
check("other credentials, other shared file", other.shared != a.shared)
other.fetch()
check("other account calls on its own", len(calls) == 1, calls)

# no shared file (the cache dir cannot be made): the bridge calls on its own, as before
reset()
blocker = tmp / "not-a-dir"
blocker.write_text("")
lone = bridge(creds("lone"), cache=blocker, name="lone")
check("no shared file: still answers", lone.fetch() == ANSWER and len(calls) == 1, calls)

# one sample per slot: an answer mid-slot, then the next slot's, both kept; a second in the same slot is not
reset()
sl = bridge(creds("slots"), name="slots")
k = (time.time() // usage.SAMPLE_EVERY - 3) * usage.SAMPLE_EVERY
sl._sample(ANSWER, k + usage.SAMPLE_EVERY - 100)  # an interactive answer late in slot k
sl._sample(ANSWER, k + usage.SAMPLE_EVERY + 5)  # the sampler's, 105 s later but in slot k+1
check("next slot's sample kept however close", len(sl.samples) == 2, sl.samples)
sl._sample(ANSWER, k + usage.SAMPLE_EVERY + 300)
check("a second sample in the same slot is not", len(sl.samples) == 2, sl.samples)

# two bridges at the same second: the flock lets one call, the other waits and takes its answer
reset(delay=0.5)
race = creds("race")
out = []
threads = [threading.Thread(target=lambda n=n: out.append(bridge(race, name=f"r{n}").fetch())) for n in range(4)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("four at once, one call", len(calls) == 1, calls)
check("all four answered", out == [ANSWER] * 4, out)

# a sample keeps the 5 h session beside the week, and one written before it did is still read
end = time.time() + 3600
ANSWER["limits"].append({"kind": "session", "percent": 7.0, "resets_at": datetime.fromtimestamp(end, timezone.utc).isoformat()})
reset()
b = bridge(creds("both"), name="both")
Path(b.samples_path).write_text(json.dumps([[time.time() - 700, 41.0, usage._epoch(RESET)]]))
b = bridge(creds("both"), name="both")
b.fetch()
kept = json.loads(Path(b.samples_path).read_text())
check("a sample: the week and the session, one line", len(kept) == 2 and kept[0][1] == 41 and kept[1][1] == 42 and kept[1][3] == 7
      and abs(kept[1][4] - end) < 1, kept)
b = bridge(creds("both"), name="both")
check("…read back as written, the older one without a session", [s[3:] for s in b.samples] == [(None, None), (7.0, kept[1][4])], b.samples)
ANSWER["limits"].pop()

# the CLI: the week from the bridge's samples, the 5 h session from the account's last shared answer, no call of its own
def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


# a zone where it is about noon: no sample near midnight, so the week's line decides
off = 12 - time.gmtime().tm_hour
NOON = f"Etc/GMT{-off:+d}" if off else "UTC"


def cli(name, *limits, week=10.0, shared=True, before=()):
    """main()'s JSON for a consumer dir with one sample of the week and these limits in the shared answer; before: the
    samples kept before that one."""
    now = time.time()
    reset()
    d = tmp / f"cli-{name}"
    d.mkdir()
    cred, cache = creds(f"creds-{name}"), d / "cache"
    (d / ".env").write_text(f"TELEGRAM_USAGE_CREDS={cred}\nXDG_CACHE_HOME={cache}\nTELEGRAM_BUDGET_PY=/nonexistent\n"
                              f"TELEGRAM_TZ={NOON}\n")
    (d / "usage-samples.json").write_text(json.dumps([*before, [now - 60, week, now + 3 * 86400]]))
    if shared:
        u = bridge(cred, cache=cache, name=f"cli-{name}")
        Path(u.shared).parent.mkdir(parents=True)
        weekly = {"kind": "weekly_all", "percent": week, "resets_at": iso(now + 3 * 86400)}
        u._shared_write({"ok": {"at": now - 60, "data": {"limits": [*limits, weekly]}}})
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        usage.main(str(d))
    return json.loads(out.getvalue()), now


def session(pct, resets_at):
    return {"kind": "session", "percent": pct, "resets_at": resets_at}


o, now = cli("low", session(19.0, iso(time.time() + 3600)))
check("cli: the 5 h session, its percent, reset and level", {**o.get("session", {}), "points": 0} == {"pct": 19, "reset": o.get("session", {}).get("reset"), "level": 0, "points": 0}
      and abs(o["session"]["reset"] - now - 3600) < 5, o)
check("cli: the week's line first, the session's after", o["lines"][0].startswith("week 10%") and any(x.startswith("5h session 19%") for x in o["lines"][1:]), o["lines"])
check("cli: a quiet session leaves the verdict alone", o["level"] == 0 and o["week"]["level"] == 0, o)
check("cli: no call to the usage endpoint", usage.USAGE_URL not in calls, calls)
o, _ = cli("high", session(85.0, iso(time.time() + 3600)))
check("cli: a session nearly gone is the verdict's, not the week's", (o["level"], o["session"]["level"], o["week"]["level"]) == (1, 1, 0), o)
o, _ = cli("gone", session(100.0, iso(time.time() + 3600)))
check("cli: a session used up: tokens gone", (o["level"], o["session"]["level"], o["week"]["level"]) == (3, 3, 0), o)
o, _ = cli("ended", session(100.0, iso(time.time() - 1)))
check("cli: a window already reset says nothing", "session" not in o and o["level"] == 0 and not any("5h" in x for x in o["lines"]), o)
o, _ = cli("fresh", session(0.0, None))
check("cli: no window open: 0%, no reset, nothing to draw", o.get("session") == {"pct": 0, "reset": None, "level": 0}, o)
end = time.time() + 7200  # a window begun 3 h ago
wk = time.time() + 3 * 86400
o, now = cli("drawn", session(30.0, iso(end)), before=[
    [end - 6 * 3600, 8.0, wk, 90.0, end - 5 * 3600],  # the window before it
    [end - 5 * 3600 + 600, 9.0, wk, 2.0, end], [end - 5 * 3600 + 1200, 9.0, wk, 4.5, end + 1],
    [end - 4 * 3600, 9.0, wk], [end - 3 * 3600, 9.0, wk, None, None]])  # one kept before the session was, one without a window
pts = o["session"].get("points", [])
check("cli: the window drawn: its own samples, seconds from its start, and the answer the percent is from",
      [p for _, p in pts] == [2, 4.5, 30] and all(abs(t - w) <= 2 for (t, _), w in zip(pts, (600, 1200, 10800 - 60))), pts)
check("cli: the week drawn from the same samples", o["chart"]["hourly"][-1] == 10 and 9 in o["chart"]["hourly"], o["chart"])
o, _ = cli("week over", session(5.0, iso(time.time() + 3600)), week=99.0)
check("cli: the week over its line is the week's level, not the session's", (o["level"], o["week"]["level"], o["session"]["level"]) == (2, 2, 0), o)
o, _ = cli("none")
check("cli: a plan without the 5 h limit has no session", "session" not in o and o["week"]["pct"] == 10, o)
o, _ = cli("unshared", shared=False)
check("cli: no shared answer: the week alone", "session" not in o and o["week"]["pct"] == 10, o)

print(f"\n{ok} ok, {fail} failed")
sys.exit(1 if fail else 0)
