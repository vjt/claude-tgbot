#!/usr/bin/env python3
"""bashline.py: the commands and the writes it reads in a line, and the lines it says it cannot follow. Where bash is there,
what it reads is held against it: random lines made of shell syntax, run by bash in an empty directory with `touch` as
the only program; one that makes the file without bashline having seen it is a failure (the seed says which lines).
usage: python3 tests/test_bashline.py [seed [seconds]]   (stdlib only; default: seed 1, 5 seconds)"""
import os
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import bashline  # noqa: E402

ok = fail = 0
ENV = {"PATH": "/bin", "TOKEN": "x"}
NO = "cannot follow"


def check(name, cond, extra=""):
    global ok, fail
    ok += bool(cond)
    fail += not cond
    print(f"{'ok  ' if cond else 'FAIL'} {name}{'' if cond else '  ' + str(extra)}", flush=True)


def read(line, cwd="/w"):
    """The commands, then `> path` (every one it may be; > ? where not known) for each write."""
    try:
        ps = bashline.pieces(line, cwd, "/home/u", ENV)
    except bashline.CannotFollow:
        return NO
    return [x for p in ps for x in [*([p.text] if p.text else []), *(f"> {' '.join(w or ['?'])}" for _, w in p.writes)]]


CASES = [
    # words and quotes
    ("a; b && c || d | e & f", ["a", "b", "c", "d", "e", "f"]),
    ("a 'x; y' \"p | q\" \\; # b; c\nd", ["a 'x; y' \"p | q\" \\;", "d"]),
    ("a $'\\'' ; b #'", ["a $'\\''", "b"]),
    ("a \\\n  b", ["a b"]),
    ("a 'open", NO),
    # substitutions, wherever they are
    ("a $(b $(c)) `d` <(e) \"$(f)\"", ["c", "b $(…)", "d", "e", "f", 'a $(…) $(…) $(…) "$(…)"']),
    ("a $((b) )", NO),
    ("a ${x:-$(b)} ${x#\"$(c)\"}", NO),
    ("a ${x:-$(b)}", ["b", "a ${x:-$(b)}"]),
    ("a $((1 << 2)) $((x + 1))", ["a $((1 << 2)) $((x + 1))"]),
    ("a $[1]", NO),
    # heredocs
    ("a <<'E'\n$(b)\nE\nc", ["a", "c"]),
    ("a <<E\n$(b)\nE\nc", ["a", "b", "c"]),
    ("a <<-E\n\tx\n\tE\nc", ["a", "c"]),
    ("a <<E\"F\"\nx\nEF\nb", NO),
    ("a <<E\nx", NO),
    ("X=1; a $((1<<X))\nb\nX", ["a $((1<<X))", "b", "X"]),
    # compound commands
    ("if a; then b; elif c; then d; else e; fi", ["a", "b", "c", "d", "e"]),
    ("for x in 1 2; do a $x; done; while b; do c; done", ["a $x", "b", "c"]),
    ("case $x in a|b) c;; *) d;; esac", ["c", "d"]),
    ("f() { a; }; f; (b; c) > o", ["a", "b", "c", "> /w/o"]),
    ("coproc a", NO),
    # what is the line's own
    ("x=1; y=$x; [ -n \"$y\" ] && [[ $y -eq 1 ]]; ((y++)); set -e; shift; true", []),
    ("x=$(a); read -r y z; local w; export TZ=UTC", ["a"]),
    ("TZ=UTC a", ["a"]),
    # …and what programs or the shell see
    ("PATH=/x; a", ["PATH=/x", "a"]),
    ("TOKEN=y; a", ["TOKEN=y", "a"]),
    ("X=1 a", ["X=1 a"]),
    ("export X=1; a", ["export X=1", "a"]),
    ("for PATH in /x; do a; done", NO),
    # what bash evaluates in a value or a name
    ("[[ $(a) -eq 1 ]]", NO),
    ("[[ $(wc -l < f) -eq 1 ]]", ["wc -l"]),
    ("x='a[$(b)]'; echo $((x))", NO),
    ("test -v 'a[$(b)]'", NO),
    ("read 'a[$(b)]'", NO),
    ("printf -v 'a[$(b)]' x", NO),
    ("declare -i x; x='a[$(b)]'", NO),
    ("let x=1", NO),
    # writes, and the directory they are in
    ("a>o 2>>/e 2>&1 &>/dev/null", ["a", "> /w/o", "> /e", "> /dev/null"]),
    ("a >&o", ["a", "> /w/o"]),
    ("a > ~/o; d=/x; a > \"$d/o\"; a > $e", ["a", "> /home/u/o", "a", "> /x/o", "a", "> ?"]),
    ("a > {b,c}", ["a", "> ?"]),
    ("cd /x && a > o", ["cd /x", "a", "> /w/o /x/o"]),
    ("cd \"$d\"; a > o; a > /o", ["cd \"$d\"", "a", "> ?", "a", "> /o"]),
    ("$c; a > o", ["$c", "a", "> ?"]),
    ("~/bin/c; ./c; a > o", ["~/bin/c", "./c", "a", "> /w/o"]),
    ("while a; do cd ..; b > o; done", ["a", "cd ..", "b", "> ?"]),
    ("a {fd}> o", NO),
]
for line, want in CASES:
    got = read(line)
    check(f"{line!r}: {want}", got == want, got)
check("a line nested deeper than Python goes", read("$(" * 5000 + ")" * 5000) == NO)
for line, inner in (("timeout 5 a b", "a b"), ("nice -n 5 nohup a", "a"), ("timeout -k 1 5s a 'b  c'", "a 'b  c'"), ("command -v a", ""),
                    ("X=1 timeout 5 a", ""), ("xargs a", ""), ("env a", ""), ("stdbuf -oL a", "a")):
    got = bashline.pieces(line, "/w")[0].inner
    check(f"{line!r} runs {inner!r}", got == inner, got)

# ---- against bash
SEED, SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 1, float(sys.argv[2]) if len(sys.argv) > 2 else 5
R = random.Random(SEED)
EVIL = "a[$(touch P)]"
TOKENS = ["'", '"', "$'", "\\", "\\\n", "$(", ")", "(", "((", "))", "$((", "[[", "]]", "[", "]", "`", "<<E", "<<'E'", "<<-E", "<<\\E", '<<"E"', "<<<",
          "E", "\nE\n", "\n", ";", "|", "||", "&&", "&", "#", " # ", "x=1", "x=", f"x='{EVIL}'", "$x", '"$x"', "${x", "${x}", "${#x}", "${x:-", "${x//",
          "${x:", "}", "{", "{ ", ": ", "echo ", "touch P", ">P", "> P", "2>P", "&>P", ">&P", ">", "<", "if ", "then ", "fi", "do ", "done", "else ",
          "for i in a", f"for x in '{EVIL}'", "while ", "until ", "case x in ", "esac", "x) ", ";;", "<(", ">(", " -eq ", " = ", "test ", "read ",
          "export ", "declare ", "declare -i ", "local ", "printf ", "-v ", "a[", "unset ", "let ", "x", "y", "0", "1", " ", " ", " ", "~", "*", "?", "!",
          " ! ", "f() ", "f", "time ", "coproc ", "function f ", "+", "=", ",", "%", "/", "@", "-", ":", "\t", "=~ ", "$", "$#", "$@", "$1", "set -- ",
          "shift ", "wait ", "exit ", "true", "x+=", "a=(", "a[0]=", f"'{EVIL}'", '"a[\\$(touch P)]"', "$'\\''", "$'\\x27'"]
SIMPLE = ["touch P", "echo x", "echo x>P", f": '{EVIL}'", f"x='{EVIL}'", "x=1", '[ "$x" -eq 0 ]', "[[ $x -eq 1 ]]", "((x++))", "echo $((x+1))",
          'echo "$x"', "read x", "test -v x", "echo '#' x", "y=$x", "printf '%d' $x", "echo ${x:-1}", "a=(1 2)", "echo ${a[x]}", "export x", "unset x"]
COMPOUND = ["$(%s)", "echo $(%s)", "`%s`", "if %s; then %s; fi", "for x in 1 2; do %s; done", "case $x in a) %s;; *) %s;; esac", "(%s)", "{ %s; }",
            "cat() { %s; }; %s", ": <<E\n%s\nE\n%s", ": <<'E'\n%s\nE\n%s", "%s && %s", "%s | %s", '"%s"', "echo '%s'", "%s\n%s",
            "while %s; do %s; break; done", ": <(%s)", 'echo "$(%s)"', "echo $(( %s ))", "[[ %s ]]", "echo ${x:-%s}", 'echo "${x#%s}"', "%s # %s"]


def some(depth):
    if depth <= 0 or R.random() < .5:
        return R.choice(SIMPLE)
    form = R.choice(COMPOUND)
    return form % tuple(some(depth - 1) for _ in range(form.count("%s")))


def line():
    if R.random() < .2:
        return "".join(R.choice(TOKENS) for _ in range(R.randint(3, 14)))
    s = "; ".join(some(3) for _ in range(R.randint(1, 3)))
    for _ in range(R.choice([0, 1, 1, 2, 3, 5])):
        i, k = R.randrange(len(s) + 1), R.random()
        s = s[:i] + R.choice(TOKENS) + s[i:] if k < .7 else s[:i] + s[i + R.choice([1, 1, 2, 4]):]
    return s


def seen(ps):
    """Whether the pieces say that P may be made: touch, a program not known, code run as it is, a write to P or to anywhere."""
    return any(p.values and p.values[0] in (None, "touch", "eval") or any(w is None or any("P" in os.path.basename(f) for f in w) for _, w in p.writes)
               for p in ps)


if (bash := shutil.which("bash")) and (touch := shutil.which("touch")):
    base = Path(tempfile.mkdtemp(prefix="tgbot-bashline-"))
    (base / "bin").mkdir()
    os.symlink(touch, base / "bin" / "touch")
    env, ran, end, missed = {"PATH": str(base / "bin"), "HOME": str(base)}, 0, time.time() + SECONDS, []
    while time.time() < end:
        s = line()
        try:
            if "P" not in s or seen(bashline.pieces(s, str(base / "w"), str(base), env)):
                continue
        except bashline.CannotFollow:
            continue
        shutil.rmtree(base / "w", ignore_errors=True)
        (base / "w").mkdir()
        ran += 1
        try:
            subprocess.run([bash, "-c", s], cwd=base / "w", env=env, capture_output=True, timeout=3, stdin=subprocess.DEVNULL)
        except subprocess.TimeoutExpired:
            pass
        if (base / "w" / "P").exists():
            missed.append(s)
    check(f"seed {SEED}: {ran} lines it read as harmless, run by bash", not missed, missed)
    shutil.rmtree(base)
print(f"{ok}/{ok + fail}")
sys.exit(1 if fail else 0)
