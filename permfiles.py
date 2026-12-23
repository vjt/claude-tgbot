"""permfiles — the files of a permission request, in <consumer>/perm/: what the hooks (hooks/permission.py), the bridge
(bot.py) and any other answerer running as the same user share. Stdlib only: the hooks load it by path.

    <id>.json     the request, written once before anybody is asked: {tool, at, agent, what, desc, rules, kind, until}: what
                  is asked (the whole command; a path and what is written there; a URL; the input), its description, the
                  rules «always» would store (none: no «always»), "dialog" (hooks/permission.py) or "gate"
                  (gate-permission.py), the epoch second it waits until. Its hook holds an flock on it while it waits: a
                  request nobody holds is dead (the hook was killed) and has expired.
    <id>.answer   the answer, {choice: y|a|n, by, chat}. The first one wins: it is linked into place, never written over.
                  Another answerer adds via (where it was given, shown in the DM) and may give rules, the «always» rules
                  edited there. choice null: the hook closed the request itself, nobody answers it any more.
    <id>.done     how it ended, written by the hook: {choice (null when the pane decided or nobody did), by, where:
                  telegram|pane|timeout|<via>, rules, at}.

The request goes when its hook ends, the other two after an hour, so a late answer finds what was decided; so does what
a killed hook left.
"""
import fcntl
import json
import os
import time

KEEP = 3600  # seconds an answer and an outcome stay


def _write(path, obj):
    fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o600)
    with open(fd, "wb", closefd=False) as f:
        f.write(json.dumps(obj, ensure_ascii=False).encode(errors="replace"))
    return fd


def ask(perm, pid, request):
    """Write a request. -> the descriptor that holds it: closed, or its process dead, the request has expired."""
    tmp = perm / f".{pid}.json"
    fd = _write(tmp, request)
    fcntl.flock(fd, fcntl.LOCK_EX)
    tmp.rename(perm / f"{pid}.json")
    return fd


def waiting(perm, pid):
    """Whether a hook waits for the answer to this request."""
    try:
        fd = os.open(perm / f"{pid}.json", os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def answered(perm, pid):
    """The answer that stands, None when there is none."""
    try:
        return json.loads((perm / f"{pid}.answer").read_text())
    except FileNotFoundError:
        return None


def answer(perm, pid, obj):
    """Answer a request, unless somebody has. -> None, or the answer that was already there."""
    tmp = perm / f".{pid}.{os.getpid()}.answer"
    os.close(_write(tmp, obj))
    try:
        os.link(tmp, perm / f"{pid}.answer")
    except FileExistsError:
        return answered(perm, pid)
    finally:
        tmp.unlink()


def done(perm, pid, outcome):
    tmp = perm / f".{pid}.done"
    os.close(_write(tmp, outcome))
    tmp.rename(perm / f"{pid}.done")


def sweep(perm):
    """Drop what is older than KEEP, but for a request whose hook still waits."""
    for p in perm.iterdir():
        try:
            if time.time() - p.stat().st_mtime > KEEP and not (p.suffix == ".json" and waiting(perm, p.stem)):
                p.unlink()
        except OSError:
            pass  # another hook's sweep took it
