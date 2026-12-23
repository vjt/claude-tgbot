"""bashline — what a command line runs and which files it writes, read in a subset of bash: exactly, or not at all.
Stdlib only: hooks/gate-permission.py loads it by path.

pieces(cmd, cwd) gives every simple command a rule has to cover (those inside $( ), backticks, <( ), loops, functions and
unquoted heredocs included) and every file written by a redirection. Whatever this does not read as bash surely reads it
raises CannotFollow: the caller asks. So a construct is added here only with its whole meaning, and a new one is safe to
leave out. Nothing is dropped as harmless on its name alone:
  - an assignment is the script's own business only while programs do not see it (the name is not in the environment, not
    exported) and the shell does not read it either (PATH, PS4, BASH_*…);
  - bash runs the $( ) it finds in the VALUE of what it takes for a number or a variable's name (x='a[$(id)]'; $((x)),
    [[ $x -eq 0 ]], test -v "$x"): those need a value known to be a number, or a name written out;
  - a path after a cd is looked for in every directory the line may be in by then.
"""
import os
import re

NAME = r"[A-Za-z_]\w*"
ASSIGN = re.compile(rf"({NAME})(\[(?:@|\*|[^\[\]\s'\"`\\()]*|\"\$\{{?{NAME}\}}?\")\])?(\+?)=")
KEYWORD = re.compile(r"(?:if|then|elif|else|fi|for|while|until|do|done|case|esac|select|function|coproc|time|\[\[|[{}!])(?=[\s;&|<>()]|$)")
REDIR = re.compile(r"(\d*)(<<<|<<-|<<|<>|<&|<|>>|>\||>&|>)|()(&>>|&>)")
PLAIN = re.compile(r"""[^\s;&|()<>\\'"$`~]+""")
INSIDE = {'"': re.compile(r'[^"$`\\\n]+'), None: re.compile(r"[^$`\\\n]+")}
OPERAND = re.compile(r"""\\.|\$'(?:[^'"`${}\\\n]|\\[a-z\d])*'|"[^"\\`${}'\n]*"|'[^'"\\`${}\n]*'|[^\\"'`${}<>\n]|[<>](?!\()""", re.S)  # of ${x#…}: quotes only around plain text
SAFE_ENV = re.compile(r"TZ|LANG|LANGUAGE|LC_[A-Z]+|TERM|COLUMNS|NO_COLOR")  # what a program sees of these changes how it writes, not what it does
# the shell's own variables that change what a later word means or runs (bash(1), Shell Variables)
SHELL_VAR = re.compile(r"BASH\w*|CDPATH|COMP\w*|ENV|EXECIGNORE|FCEDIT|FPATH|GLOBIGNORE|HIST\w*|histchars|HOME|HOSTFILE|INPUTRC|MAIL\w*"
                       r"|OLDPWD|PATH|POSIXLY_CORRECT|PROMPT\w*|PS\d|PWD|READLINE\w*|SHELL|SHELLOPTS|TMPDIR|TMOUT|ZDOTDIR")
DECLARE = {"declare", "typeset", "local", "readonly", "export"}
SETS_NAMES = DECLARE | {"read", "mapfile", "readarray", "getopts", "let", "printf", "unset", "wait"}
TAKES_NAMES = SETS_NAMES | {"test", "[", "shift"}  # they run the $( ) in a[$( )], where they take a name or a number
SHELL_CODE = {"eval", "source", ".", "trap", "command", "builtin"}  # runs in this shell what is not read here
MOVES = SHELL_CODE | {"cd", "pushd", "popd"}
UNARY = re.compile(r"-[abcdefghknoprstuwxzLOGSN]")  # not -v and -R: their operand is a variable's name
BINARY = {"=", "==", "!=", "<", ">", "-nt", "-ot", "-ef"}
NUMERIC = {"-eq", "-ne", "-lt", "-le", "-gt", "-ge"}

# what Claude Code strips before it matches a rule (its documentation, "Wrappers"), with the options that only tune it
WRAPPER = re.compile(r"(?:nohup |builtin |command (?!-)|timeout (?:-v |--foreground |--preserve-status |(?:-[ks] ?|--kill-after=|--signal=)\w+ )*[\d.]+[smhd]? "
                     r"|nice (?:(?:-n ?|--adjustment=|-)-?\d+ )?(?!-)|stdbuf (?:-[ioe] ?\w+ )+)+")


class CannotFollow(Exception):
    """This is not in the subset; the message says what."""


class Word:
    """One word: `text` as a rule sees it (as written, a substitution as $(…)), and its parts, (kind, text, quoted):
    lit; var (a variable's value); num (surely a number); sub (a substitution, its commands as text); tilde; other
    (any other value); many (any number of words); next (between two of an array)."""
    __slots__ = ("text", "parts")

    def __init__(self, text="", parts=()):
        self.text, self.parts = text, list(parts)


class Cmd:
    """kind: run (words, assigns before them, redirs), group (the redirs of a compound command), number (words the shell
    takes for numbers), func, for. assigns: (name, subscript, value, the whole Word). redirs: (operator, Word, text). sure: it
    runs, once, in the line's own shell. again: in a loop or a function. piped: into another command."""
    __slots__ = ("kind", "words", "assigns", "redirs", "name", "sure", "again", "piped")

    def __init__(self, kind, again, words=(), assigns=(), redirs=(), name=None):
        self.kind, self.again, self.sure, self.name, self.piped = kind, again, not again, name, False
        self.words, self.assigns, self.redirs = list(words), list(assigns), list(redirs)


class Reader:
    """The grammar: fills `out` with Cmds in the order of the text, a substitution's before the command it is in."""

    def __init__(self, s, out, again=False):
        self.s, self.i, self.out, self.again = s, 0, out, again
        self.docs, self.held = [], False  # heredocs whose body starts at the next newline; the same, of the text around

    # -- characters
    def at(self, *what):
        return self.s.startswith(what, self.i)

    def blanks(self):
        while self.i < len(self.s):
            if self.s[self.i] in " \t":
                self.i += 1
            elif self.at("\\\n"):
                self.i += 2
            elif self.at("#"):
                k = self.s.find("\n", self.i)
                self.i = len(self.s) if k < 0 else k
            else:
                return

    def newline(self):
        self.i += 1
        if self.held:
            raise CannotFollow("a line break before a heredoc's body")
        docs, self.docs = self.docs, []
        for delim, quoted, tabs in docs:
            body = []
            while True:
                if self.i >= len(self.s):
                    raise CannotFollow("a heredoc with no end")
                k = self.s.find("\n", self.i)
                k = len(self.s) if k < 0 else k
                line, self.i = self.s[self.i:k], k + 1
                while not quoted and (len(line) - len(line.rstrip("\\"))) % 2 and self.i < len(self.s):
                    k = self.s.find("\n", self.i)  # a \ at the end joins the next line, the delimiter's too
                    k = len(self.s) if k < 0 else k
                    line, self.i = line[:-1] + self.s[self.i:k], k + 1
                if (line.lstrip("\t") if tabs else line) == delim:
                    break
                body.append(line)
            if not quoted:
                r = Reader("\n".join(body), self.out, self.again)
                r.quoted(None)

    def newlines(self):
        self.blanks()
        while self.at("\n"):
            self.newline()
            self.blanks()

    # -- words
    def word(self):
        """The word that starts here, None where none does."""
        parts, start = [], self.i
        text = []
        while self.i < len(self.s):
            c = self.s[self.i]
            if c in " \t\n;&|()" or c in "<>" and not self.at("<(", ">("):
                break
            k = self.i
            if c == "\\":
                self.i += 2
                if self.s[k + 1:k + 2] == "\n":
                    continue
                if self.i > len(self.s):
                    raise CannotFollow("a backslash at the end")
                parts.append(("lit", self.s[k + 1], True))
            elif c == "'":
                j = self.s.find("'", k + 1)
                if j < 0:
                    raise CannotFollow("a quote with no end")
                self.over_lines(k, j)
                self.i = j + 1
                parts.append(("lit", self.s[k + 1:j], True))
            elif c == '"':
                self.i += 1
                inner, shown = self.quoted('"')
                parts += inner or [("lit", "", True)]
                text.append(f'"{shown}"')
                continue
            elif c in "<>":
                self.i += 2
                self.nested()
                parts.append(("other", "", True))
                text.append("$(…)")
                continue
            elif c in "$`":
                p, shown = self.dollar(False) if c == "$" else self.backticks()
                parts.append(p)
                text.append(shown)
                continue
            elif c == "~" and k == start:
                m = re.compile(r"~(?=[/\s;&|<>()]|$)").match(self.s, k)
                self.i += 1
                parts.append(("tilde", "~", False) if m else ("other", "", True))
            else:
                m = PLAIN.match(self.s, k)
                self.i = m.end() if m else k + 1
                parts.append(("lit", self.s[k:self.i], False))
            text.append(self.s[k:self.i])
        return Word("".join(text), parts) if self.i > start and parts else None

    def over_lines(self, a, b):
        if (self.docs or self.held) and self.s.find("\n", a, b) >= 0:
            raise CannotFollow("a line break before a heredoc's body")

    def quoted(self, end):
        """The inside of "…" (end '"'), or a heredoc's body (end None: to the end). -> its parts, its text."""
        parts, text = [], []
        while True:
            if self.i >= len(self.s):
                if end:
                    raise CannotFollow("a quote with no end")
                return parts, "".join(text)
            c, k = self.s[self.i], self.i
            if c == end:
                self.i += 1
                return parts, "".join(text)
            if c in "$`":
                p, shown = self.dollar(True) if c == "$" else self.backticks()
                parts.append(p)
                text.append(shown)
                continue
            if c == "\n":
                self.over_lines(k, k + 1)
            m = INSIDE[end].match(self.s, k)
            self.i = m.end() if m else k + 1
            c = self.s[k:self.i]
            if c == "\\" and self.i < len(self.s):
                n = self.s[self.i]
                self.i += 1
                if n == "\n":
                    continue
                c = n if n in '$`\\' + (end or "") else c + n
            parts.append(("lit", c, True))
            text.append(self.s[k:self.i])

    def nested(self):
        """The commands of a $( ), <( ) or >( ), its opening already read."""
        docs, held, again = self.docs, self.held, self.again
        self.docs, self.held = [], held or bool(docs)
        n = len(self.out)
        self.commands((")",))
        if self.docs:
            raise CannotFollow("a heredoc whose body is outside its substitution")
        for c in self.out[n:]:
            c.sure = False
        self.docs, self.held, self.again = docs, held, again
        return self.out[n:]

    def backticks(self):
        k = self.s.find("`", self.i + 1)
        body = self.s[self.i + 1:k]
        if k < 0 or "\\" in body:
            raise CannotFollow("backticks with a backslash or no end")
        self.over_lines(self.i, k)
        self.i, n = k + 1, len(self.out)
        r = Reader(body, self.out, self.again)
        r.commands(())
        for c in self.out[n:]:
            c.sure = False
        return ("sub", self.out[n:], False), "$(…)"

    def dollar(self, q):
        """A $ and what it expands. -> (its part, its text)."""
        s, k = self.s, self.i
        if self.at("$(("):
            self.i += 3
            self.arithmetic("))")
            return ("num", "", q), s[k:self.i]
        if self.at("$("):
            self.i += 2
            return ("sub", self.nested(), q), "$(…)"
        if self.at("${"):
            p = self.parameter(q)
            return p, s[k:self.i]
        if self.at("$'") and not q:
            m = re.compile(r"\$'(?:[^'\\]|\\.)*'", re.S).match(s, k)
            if not m:
                raise CannotFollow("a quote with no end")
            self.over_lines(k, m.end())
            self.i = m.end()
            return ("lit", s[k + 2:self.i - 1], True) if "\\" not in m[0] else ("other", "", True), m[0]
        if self.at('$"', "$[") and not (q and self.at('$"')):
            raise CannotFollow('$" or $[')
        m = re.compile(rf"\$(?:({NAME})|([#?$!])|([@*])|([-\d]))").match(s, k)
        self.i = m.end() if m else k + 1
        if not m:
            return ("lit", "$", True), "$"
        return ("var", m[1], q) if m[1] else ("num", "", q) if m[2] else ("many", "", q) if m[3] else ("other", "", q), m[0]

    def parameter(self, q):
        """${…}."""
        s = self.s
        for rx, kind in ((rf"\$\{{#(?:{NAME}(?:\[[@*]\])?|[@*])?\}}", "num"), (rf"\$\{{!{NAME}\[[@*]\]\}}", "many")):
            m = re.compile(rx).match(s, self.i)
            if m:
                self.i = m.end()
                return kind, "", q
        m = re.compile(rf"\$\{{(?:({NAME})(?:\[([^\[\]\s`\\()'\"]+|\"\$\{{?{NAME}\}}?\")\])?|[@*\d]\d*)").match(s, self.i)
        if not m:
            raise CannotFollow("a ${ } it does not know")
        self.i = m.end()
        many = m[0][2:] in "@*" or m[2] in ("@", "*")
        if m[2] and not many:
            self.subscript(m[1], m[2])
        kind = ("many" if many else "var" if m[1] else "other", m[1] or "", q)
        if self.at("}"):
            self.i += 1
            return kind
        op = re.compile(r":?[-=+?]|##?|%%?|//?|\^\^?|,,?|@[QULu](?=\})|:").match(s, self.i)
        if not op:
            raise CannotFollow("a ${ } it does not know")
        self.i = op.end()
        if op[0] == ":":  # ${x:from:length}, both arithmetic
            self.arithmetic("}")
            return "many" if many else "other", "", q
        if "=" in op[0]:
            if not m[1]:
                raise CannotFollow("a ${ } it does not know")
            self.out.append(Cmd("run", True, assigns=[(m[1], None, None, Word(m[1] + "="))]))  # it may assign
        while not self.at("}"):
            if (o := OPERAND.match(s, self.i)):
                self.i = o.end()
            elif self.at("$"):
                self.dollar(True)
            elif self.at("`"):
                self.backticks()
            else:
                raise CannotFollow("quotes or braces inside ${ }")
        self.i += 1
        return "many" if many else "other", "", q

    def subscript(self, name, sub):
        """The [ ] of an indexed array is arithmetic; of an associative one, a word."""
        r = Reader(sub.strip('"') + "]", self.out, self.again)
        n = len(self.out)
        r.arithmetic("]")
        if r.i != len(r.s):
            raise CannotFollow("a subscript it does not know")
        for c in self.out[n:]:
            if c.kind == "number":
                c.name = name

    def arithmetic(self, end):
        """An expression up to `end`: numbers, names, operators, parentheses, and expansions, all of them numbers."""
        depth, words = 0, []
        while True:
            if depth == 0 and self.at(end):
                self.i += len(end)
                break
            m = re.compile(rf"(?:0[xX][0-9a-fA-F]+|\d+(?:#\w+)?)(?!\w)|\d+#(?=\$)|({NAME})|[\s+\-*/%<>=!&|^~?:,;]+").match(self.s, self.i)
            if m:
                self.over_lines(self.i, m.end())
                self.i = m.end()
                if m[1]:
                    words.append(Word(m[1], [("var", m[1], True)]))
                    self.out.append(Cmd("run", True, assigns=[(m[1], None, Word("0", [("num", "", True)]), Word(m[0] + "="))]))  # x++, x=1
            elif self.at("(", "["):
                depth += 1
                self.i += 1
            elif self.at(")", "]") and depth:
                depth -= 1
                self.i += 1
            elif self.at("$"):
                p, text = self.dollar(True)
                if p[0] != "num":
                    words.append(Word(text, [p]))
            else:
                raise CannotFollow("arithmetic it does not know")
        if words:
            self.out.append(Cmd("number", self.again, words))

    # -- commands
    def commands(self, until):
        """Commands up to one of `until` (reserved words, ")", ";;"), or to the end of the text. -> which."""
        while True:
            self.newlines()
            if self.i >= len(self.s):
                if until or self.docs:
                    raise CannotFollow("the end inside a compound command or a heredoc")
                return None
            m = KEYWORD.match(self.s, self.i) or re.compile(r"\)|;;&|;;|;&").match(self.s, self.i)
            if m and m[0] in until:
                self.i = m.end()
                return m[0]
            n = len(self.out)
            self.pipeline()
            while True:
                self.blanks()
                if not self.at("&&", "||"):
                    break
                self.i += 2
                self.newlines()
                k = len(self.out)
                self.pipeline()
                self.unsure(k)
            if self.at("&"):
                self.unsure(n)
            if self.at(";;", ";&"):
                if not until:
                    raise CannotFollow("a ;; outside a case")
            elif self.at(";", "&"):
                self.i += 1
            elif self.i < len(self.s) and not self.at("\n", ")"):
                raise CannotFollow("a word after a compound command")

    def unsure(self, n):
        for c in self.out[n:]:
            c.sure = False

    def pipeline(self):
        self.blanks()
        n = len(self.out)
        while m := re.compile(r"(?:!|time(?:[ \t]+-p)?)(?=[\s(])").match(self.s, self.i):
            self.i = m.end()
            self.blanks()
        self.command()
        self.blanks()
        while self.at("|") and not self.at("||"):
            self.i += 2 if self.at("|&") else 1
            for c in self.out[n:]:
                c.piped = True
            self.newlines()
            self.command()
            self.blanks()
            self.unsure(n)

    def body(self, *until):
        """Commands that may not run, or run again."""
        n = len(self.out)
        end = self.commands(until)
        self.unsure(n)
        return end

    def command(self):
        self.blanks()
        n, m = len(self.out), KEYWORD.match(self.s, self.i)
        word = m[0] if m else "(" if self.at("(") else None
        if not word:
            return self.simple()
        self.i += len(word)
        again = self.again
        if word == "(" and self.at("("):
            self.i += 1
            self.arithmetic("))")
        elif word == "(":
            self.body(")")
        elif word == "{":
            self.commands(("}",))
        elif word == "[[":
            self.condition()
        elif word == "if":
            self.commands(("then",))
            while (end := self.body("elif", "else", "fi")) != "fi":
                if end == "elif":
                    self.body("then")
        elif word in ("while", "until"):
            self.again = True
            self.body("do")
            self.body("done")
        elif word == "for":
            self.for_()
        elif word == "case":
            self.case()
        elif word == "function":
            self.blanks()
            m = re.compile(rf"({NAME})(?:[ \t]*\([ \t]*\))?(?=[\s{{])").match(self.s, self.i)
            if not m:
                raise CannotFollow("a function it does not know")
            self.i = m.end()
            self.function(m[1])
        else:
            raise CannotFollow(f"{word} here")
        if again != self.again:
            self.again = again
            for c in self.out[n:]:
                c.again, c.sure = True, False
        redirs = []
        while (r := self.redirection()):
            redirs.append(r)
        if redirs:
            self.out.append(Cmd("group", self.again, redirs=redirs))

    def for_(self):
        self.again = True
        self.blanks()
        if self.at("(("):
            self.i += 2
            self.arithmetic("))")
        else:
            m = re.compile(NAME).match(self.s, self.i)
            if not m:
                raise CannotFollow("a for with no name")
            self.i, words = m.end(), [Word("", [("many", "", False)])]  # with no `in`: the arguments
            self.newlines()
            if re.compile(r"in(?=\s)").match(self.s, self.i):
                self.i, words = self.i + 2, []
                self.blanks()
                while (w := self.word()):
                    words.append(w)
                    self.blanks()
            self.out.append(Cmd("for", True, words, name=m[0]))
        self.blanks()
        if self.at(";"):
            self.i += 1
        self.newlines()
        if (m := KEYWORD.match(self.s, self.i)) is None or m[0] != "do":
            raise CannotFollow("a for with no do")
        self.i = m.end()
        self.body("done")

    def case(self):
        self.blanks()
        if not self.word():
            raise CannotFollow("a case with no word")
        self.newlines()
        if not re.compile(r"in(?=\s)").match(self.s, self.i):
            raise CannotFollow("a case with no in")
        self.i += 2
        end = None
        while end != "esac":
            self.newlines()
            if re.compile(r"esac(?=[\s;&|<>()]|$)").match(self.s, self.i):
                self.i += 4
                return
            if self.at("("):
                self.i += 1
            while True:
                self.blanks()
                if not self.word():
                    raise CannotFollow("a case pattern it does not know")
                self.blanks()
                if not self.at("|"):
                    break
                self.i += 1
            if not self.at(")"):
                raise CannotFollow("a case pattern it does not know")
            self.i += 1
            end = self.body(";;", ";&", ";;&", "esac")

    def function(self, name):
        self.newlines()
        if not self.at("{"):
            raise CannotFollow("a function whose body is not { }")
        self.out.append(Cmd("func", self.again, name=name))
        n, again = len(self.out), self.again
        self.i += 1
        self.again = True
        self.body("}")
        self.again = again
        for c in self.out[n:]:
            c.again = True

    def condition(self):
        """[[ … ]], its opening already read."""
        depth, want = 0, True  # want: a term starts here
        while True:
            self.newlines()
            if self.at("]]") and not want and not depth:
                self.i += 2
                return
            if want and re.compile(r"!(?=\s)").match(self.s, self.i):
                self.i += 1
            elif want and self.at("("):
                self.i, depth = self.i + 1, depth + 1
            elif not want and self.at(")") and depth:
                self.i, depth = self.i + 1, depth - 1
            elif not want and self.at("&&", "||"):
                self.i, want = self.i + 2, True
            elif want:
                want = False
                a = self.word()
                self.blanks()
                if a and a.text in ("-v", "-R") or not a or a.text == "]]":
                    raise CannotFollow("a [[ ]] it does not know")
                if UNARY.fullmatch(a.text) and not self.at("]]", "&&", "||", ")"):
                    if not self.word():
                        raise CannotFollow("a [[ ]] it does not know")
                    continue
                if self.at("]]", "&&", "||", ")", "\n"):
                    continue
                op = self.word()
                op = op.text if op else self.s[self.i:self.i + 1]
                self.i += op in ("<", ">")
                self.blanks()
                b = self.regex() if op == "=~" else self.word()
                if not b or op not in BINARY | NUMERIC | {"=~"}:
                    raise CannotFollow("a [[ ]] it does not know")
                if op in NUMERIC:
                    self.out.append(Cmd("number", self.again, [a, b]))
            else:
                raise CannotFollow("a [[ ]] it does not know")

    def regex(self):
        k, depth = self.i, 0
        while True:
            w = self.word()
            if self.at("(", "|"):
                depth += self.at("(")
            elif self.at(")") and depth:
                depth -= 1
            else:
                break
            self.i += 1
        if depth or self.i == k or not self.at(" ", "\t", "\n"):
            raise CannotFollow("a regular expression it does not know")
        return w or Word("x")

    def redirection(self):
        self.blanks()
        if re.compile(rf"\{{{NAME}\}}[<>]").match(self.s, self.i):
            raise CannotFollow("a redirection to a named descriptor")
        m = REDIR.match(self.s, self.i)
        if not m or self.at("<(", ">("):
            return None
        self.i = m.end()
        op, text = m[2] or m[4], m[0] + (" " if self.at(" ", "\t") else "")
        self.blanks()
        if op in ("<<", "<<-"):
            d = re.compile(r"(?:'([^'\n]+)'|\"([^\"\\$`\n]+)\"|\\?([\w.-]+))(?=[\s;&|<>)]|$)").match(self.s, self.i)
            if not d:
                raise CannotFollow("a heredoc delimiter it does not know")
            self.i = d.end()
            self.docs.append((d[1] or d[2] or d[3], d[3] is None or d[0][0] == "\\", op == "<<-"))
            return op, Word(d[0]), text + d[0]
        w = self.word()
        if not w:
            raise CannotFollow("a redirection to nothing")
        return op, w, text + w.text

    def simple(self):
        words, assigns, redirs, full = [], [], [], []
        while True:
            self.blanks()
            if self.i >= len(self.s) or self.at("\n", ";", "|", ")") or self.at("&") and not self.at("&>"):
                break
            r = self.redirection()
            if r:
                redirs.append(r)
                full.append(r[2])
                continue
            if self.at("("):
                m = re.compile(r"\([ \t]*\)").match(self.s, self.i)
                if not m or len(words) != 1 or assigns or redirs or not re.fullmatch(r"[A-Za-z_][\w-]*", words[0].text):
                    raise CannotFollow("a ( here")
                self.i = m.end()
                return self.function(words[0].text)
            m = ASSIGN.match(self.s, self.i) if not words or words[0].text in DECLARE else None
            if m:
                assigns.append(self.assignment(m))
                w = assigns[-1][3]
                if words:
                    words.append(w)
            else:
                w = self.word()
                if not w:
                    raise CannotFollow("a character it does not know")
                words.append(w)
            full.append(w.text)
        if not (words or assigns or redirs):
            raise CannotFollow("no command where one should be")
        c = Cmd("run", self.again, words, assigns, redirs)
        c.name = " ".join(full)  # with its redirections, for the rules that spell one out (printf * > out.txt)
        self.out.append(c)

    def assignment(self, m):
        """NAME=value, NAME=(…), NAME[…]=value -> (name, subscript or None, the value's Word, the whole Word)."""
        self.i = m.end()
        sub = m[2][1:-1] if m[2] else None
        if sub is not None:
            self.subscript(m[1], sub)
        if self.at("("):
            self.i += 1
            parts, text = [], []
            while True:
                self.newlines()
                if self.at(")"):
                    self.i += 1
                    if self.i < len(self.s) and self.s[self.i] not in " \t\n;&|)":
                        raise CannotFollow("an array it does not know")
                    break
                w = self.word()
                if not w or w.text.startswith("[") and "=" in w.text and any(p[0] != "lit" or "$" in p[1] or "`" in p[1] for p in w.parts):
                    raise CannotFollow("an array it does not know")
                parts += [*w.parts, ("next", "", False)]
                text.append(w.text)
            v = Word("(" + " ".join(text) + ")", parts)
        else:
            v = self.word() or Word()
            if any(p[0] == "lit" and not p[2] and ":~" in p[1] for p in v.parts):
                v.parts.append(("other", "", True))
        if not v.parts:
            v.parts.append(("lit", "", True))
        return m[1], sub, v, Word(m[0] + v.text, [("lit", m[0], True), *v.parts])


class Piece:
    """What one command needs. `text`: the simple command a Bash rule has to cover, without its redirections ("" when it
    does nothing outside the line's own shell), `full`: with them. `words`: the words of `text`; `fixed`, whether each is
    all in the line itself (no expansion but ~); `values`, what the program gets (None: not known), the program first.
    `wrapped`: how many of the words are a wrapper (timeout 9 X: 2), `inner`: the text without them, "" when none is.
    `writes`: (the target as written, the paths it may be, None when not known) of each output redirection. `reads`: the
    paths the shell opens for reading and those the words name."""
    __slots__ = ("text", "full", "words", "fixed", "values", "wrapped", "writes", "reads")

    def __init__(self):
        self.text, self.full, self.wrapped = "", "", 0
        self.words, self.fixed, self.values, self.writes, self.reads = [], [], [], [], []

    @property
    def inner(self):
        return " ".join(self.words[self.wrapped:]) if self.wrapped else ""


class Meaning:
    """The pieces of what Reader read, in order: the values of the variables the line sets, where it is, what is inert."""

    def __init__(self, cmds, cwd, home, env):
        self.cmds, self.home, self.env = cmds, home, env
        self.vars, self.known, self.assoc, self.funcs = {}, {}, set(), set()
        for c in cmds:
            for name, _, value, _ in c.assigns:
                self.vars.setdefault(name, []).append(value if not c.words or c.words[0].text in DECLARE else None)
            if c.kind == "for":
                self.vars.setdefault(c.name, []).extend(c.words or [None])
        self.wild = False  # code not read here may set any variable
        for c in cmds:
            self.collect(c)
        self.cwds = None if any(c.again and self.is_one_of(c, MOVES) for c in cmds) else [cwd]  # a loop comes back to its cd

    def is_one_of(self, c, names):
        """Whether the command's program may be one of `names`."""
        if c.kind != "run" or not c.words:
            return False
        if c.words[0].text == "command" and len(c.words) > 1 and c.words[1].text in ("-v", "-V"):
            return False
        for text, whole in self.starts(c.words[0]):
            first = re.match(r"\s*(\S*)(\s?)", text)
            if "/" not in first[1] and (first[1] in names or "\0" in first[1] or not (whole or first[2])):  # with a / it is a file, no builtin
                return True
        return False

    def starts(self, w, seen=()):
        """What the word may begin with, as {(text, whether that is all of it)}: a variable is whatever the line sets it to."""
        out = {("", True)}
        for kind, text, quoted in w.parts if w else [("other", "", False)]:
            if kind == "lit":
                more = {(text, quoted or not re.search(r"[*?\[{]", text) or text in ("{", "["))}
            elif kind == "tilde" or (kind, text) == ("var", "HOME") and "HOME" not in self.vars:
                more = {(self.home, True)}
            elif kind == "var" and text in self.vars and text not in seen and not self.wild:
                more = set().union(*(self.starts(v, (*seen, text)) for v in self.vars[text]))
            else:
                more = {("", False)}
            if quoted and not seen:  # one word whatever is in it: what follows is still of the first
                more = {(b if z else b + "\0", True) for b, z in more}
            out = {(a + b, z) for a, all_ in out if all_ for b, z in more} | {(a, False) for a, all_ in out if not all_}
        return out

    def collect(self, c):
        """The variables a builtin may set."""
        self.wild = self.wild or self.is_one_of(c, SHELL_CODE)
        first = c.words[0].text if c.kind == "run" and c.words else None
        if first not in SETS_NAMES and self.is_one_of(c, SETS_NAMES):
            self.wild = True
        elif first == "printf":
            v = [self.literal(w) or "" for w in c.words[1:3]]
            if v and v[0].startswith("-v"):
                self.vars.setdefault(v[0][2:] or v[-1], []).append(None)
        elif first in SETS_NAMES:
            for w in c.words[1:]:
                v = self.literal(w)
                if first in DECLARE and ASSIGN.match(w.text):
                    continue
                self.wild = self.wild or v is None and first != "wait"
                for name in re.findall(NAME, v or ""):
                    self.vars.setdefault(name, []).append(None)

    # -- values
    @staticmethod
    def literal(w):
        """The word when nothing in it expands, else None."""
        if any(k != "lit" or not q and re.search(r"[*?\[{]", t) for k, t, q in w.parts) and w.text not in ("{}", "["):
            return None
        return "".join(t for _, t, _ in w.parts)

    def value(self, w):
        """The word as the program gets it, where the line itself says it; else None."""
        out = []
        for kind, text, quoted in w.parts:
            if kind == "lit" and (quoted or not re.search(r"[*?\[{]", text) or w.text in ("{}", "[")):
                out.append(text)
            elif kind == "tilde" and "HOME" not in self.vars and not self.wild:
                out.append(self.home)
            elif kind == "var" and not self.wild:
                v = self.known.get(text) if text in self.vars else self.home if text == "HOME" else None
                if v is None or not quoted and (re.search(r"[\s*?\[]", v) or "IFS" in self.vars):
                    return None
                out.append(v)
            else:
                return None
        return "".join(out)

    def only(self, w, literal, seen=()):
        """Whether all that the word can be made of is numbers and `literal`s, as far as the line says: a variable it does
        not set is the environment's, as trusted as the shell."""
        return all(kind == "lit" and re.fullmatch(literal, text) or kind in ("num", "next")
                   or kind == "var" and not self.wild and (text in seen or all(
                       self.only(v, literal, (*seen, text)) for v in self.vars.get(text, ())))
                   or kind == "sub" and self.counts(text)
                   for kind, text, _ in (w.parts if w else [("other", "", False)]))

    def number(self, w):
        return self.only(w, r"[-+]?\d*|\{\d+\.\.\d+\}")

    def counts(self, cmds):
        """Whether a substitution can only print numbers: one pipeline, ending in a program that does."""
        if not cmds or not all(c.piped for c in cmds[:-1]) or cmds[-1].kind != "run" or cmds[-1].assigns:
            return False
        c = cmds[-1]
        line = " ".join(self.literal(w) or "$" for w in c.words)
        return all(r[0] in ("<", "<<<", "<<", "<<-") or r[2].replace(" ", "") == "2>/dev/null" for r in c.redirs) and re.fullmatch(
            r"date (.* )?\+(%[sNHMSdmYjuy])+|wc -[lcwm]|nproc|seq( \d+)+|id -[ug]", line) is not None

    def own(self, name):
        """Whether a variable is only the script's: programs do not get it, the shell does not read it."""
        return name == "_" or SAFE_ENV.fullmatch(name) is not None or name not in self.env and not SHELL_VAR.fullmatch(name)

    # -- commands
    def pieces(self):
        out = []
        for c in self.cmds:
            if c.kind == "number":
                if c.name not in self.assoc and not all(self.number(w) for w in c.words):
                    raise CannotFollow("arithmetic on a value it does not know")
            elif c.kind == "func":
                if c.sure:
                    self.funcs.add(c.name)
            elif c.kind == "for":
                if not self.own(c.name):
                    raise CannotFollow("a for over a variable that programs or the shell read")
            else:
                p = Piece()
                if not self.inert(c):
                    self.run(c, p)
                self.redirections(c, p)
                self.effects(c)
                if p.text or p.writes or p.reads:
                    out.append(p)
        return out

    def run(self, c, p):
        words = c.words
        p.values = [self.value(w) for w in words]
        texts = [w.text for w in words]
        k = m[0].count(" ") if (m := WRAPPER.match(" ".join(texts))) else 0
        v = p.values[k:]
        args = words[k + 1:]
        if v and v[0] == "printf":
            args = args[:0 if v[1:2] and v[1] and v[1][:2] != "-v" else 2]
        elif v and v[0] in DECLARE:
            args = [w for w in args if not ASSIGN.match(w.text)]
            if not all(re.fullmatch(rf"-[aAfgprx]+|{NAME}", self.literal(w) or "") for w in args):  # -i makes an assignment arithmetic
                raise CannotFollow(f"a {v[0]} it does not know")
        if v and v[0] == "let" or v and v[0] in TAKES_NAMES and not all(self.only(w, r"[^\[]*") or w.text == "[" for w in args):
            raise CannotFollow(f"a {v[0]} on a name or a value it does not know")
        before = [] if words and words[0].text in DECLARE else c.assigns
        if words and all(SAFE_ENV.fullmatch(a[0]) and self.literal(a[2]) is not None for a in before):
            before = []  # TZ=UTC date is `date` for the rules
        p.words = [a[3].text for a in before] + texts
        p.fixed = [all(kind == "tilde" or self.literal(Word(w.text, [(kind, t, q)])) is not None for kind, t, q in w.parts)
                   for w in [*(a[3] for a in before), *words]]
        p.text, p.full, p.wrapped = " ".join(p.words), c.name, 0 if before else k
        p.reads = self.paths([x.split("=", 1)[-1] if x.startswith("-") else x for x in v[1:] if x])

    def paths(self, names):
        return [os.path.join(d, n) for n in names for d in (self.cwds or (["/"] if os.path.isabs(n) else []))]

    def redirections(self, c, p):
        for op, w, _ in c.redirs:
            v = self.value(w)
            if op in ("<<", "<<-", "<<<") or op in (">&", "<&") and v and re.fullmatch(r"\d+-?|-", v):
                continue
            if op == "<&":
                raise CannotFollow("a <& it does not know")
            paths = list(dict.fromkeys(self.paths([v]))) if v else []
            if op == "<":
                p.reads += paths
            else:
                p.writes.append((w.text, paths or None))

    def effects(self, c):
        """What the command changes for those after it: the variables whose value is now known, the directory."""
        if not c.words or c.words[0].text in DECLARE:
            for name, sub, v, _ in c.assigns:
                if c.sure and sub is None and v and len(self.vars[name]) == 1:
                    self.known[name] = self.value(v)
        if not c.words:
            return
        first = c.words[0].text
        if first in ("declare", "typeset", "local") and c.sure and any(re.fullmatch(r"-[gr]*A[gr]*", w.text) for w in c.words[1:]):
            self.assoc |= {m[1] for w in c.words[1:] if (m := re.match(rf"({NAME})(?:=|$)", w.text))}
        if first == "cd":
            args = [self.value(w) for w in c.words[1:]]
            to = args[0] if len(args) == 1 else self.home if not args and "HOME" not in self.vars else None
            if to is None or to.startswith("-") or not re.match(r"\.{0,2}(/|$)", to) and ("CDPATH" in self.vars or "CDPATH" in self.env):
                self.cwds = None
            elif self.cwds or os.path.isabs(to):
                self.cwds = self.cwds and list(dict.fromkeys(self.cwds + self.paths([to])))  # it may have failed
        elif self.is_one_of(c, MOVES):
            self.cwds = None

    def inert(self, c):
        """Whether a command does nothing outside the line's own shell, whatever it is given: it needs no rule."""
        if any(not self.own(a[0]) for a in c.assigns):
            return False
        if not c.words:
            return True
        first, args = c.words[0].text, [self.literal(w) for w in c.words[1:]]
        if first in ("true", "false", ":", "exit", "return", "break", "continue") or first in self.funcs:
            return True
        if first in ("shift", "wait"):
            return all(a is not None and "[" not in a or self.number(w) for a, w in zip(args, c.words[1:]))
        if first == "read":
            return None not in args and all("[" not in a and (self.own(a) or not re.fullmatch(NAME, a)) for a in args)
        if first == "unset":
            return all(a and (a == "-v" or re.fullmatch(NAME, a) and self.own(a)) for a in args)
        if first == "set":
            return args[:1] == ["--"] or bool(args) and all(
                a and re.fullmatch(r"[-+][euxvf]*o?|pipefail|errexit|nounset|xtrace|verbose|noglob", a) for a in args)
        if first == "export":
            return bool(args) and all((m := re.match(rf"({NAME})(?:=|$)", w.text)) and SAFE_ENV.fullmatch(m[1]) for w in c.words[1:])
        if first in DECLARE:
            return all(ASSIGN.match(w.text) or a and (re.fullmatch(r"-[aAgr]+", a) or re.fullmatch(NAME, a) and self.own(a))
                       for a, w in zip(args, c.words[1:]))
        return first in ("[", "test") and self.test(c.words[1:], first)

    def test(self, words, first):
        """[ … ]: bash counts the words to tell an operator from an operand, so there must be as many as are written."""
        if first == "[" and (not words or words.pop().text != "]"):
            return False
        terms = [[]]
        for w in words:
            if w.text in ("-a", "-o"):
                terms.append([])
            else:
                terms[-1].append(w)
        for t in terms:
            while len(t) > 1 and t[0].text == "!":
                t = t[1:]
            if any(k == "many" or not q and k in ("var", "other", "sub") and not self.only(w, r"[^\[*?]*")  # no [ to run a $( ) in
                   or k == "lit" and not q and re.search(r"[*?\[{]", x) for w in t for k, x, q in w.parts):
                return False
            ops = [self.literal(w) or "" for w in t]
            if not (len(t) == 1 or len(t) == 2 and UNARY.fullmatch(ops[0]) or len(t) == 3 and ops[1] in BINARY | NUMERIC):
                return False
        return True


def pieces(cmd, cwd, home=None, env=None):
    """The Pieces of a command line run in `cwd`; CannotFollow for one outside the subset."""
    out = []
    try:
        Reader(cmd, out).commands(())
        return Meaning(out, cwd, home or os.path.expanduser("~"), os.environ if env is None else env).pieces()
    except RecursionError:
        raise CannotFollow("commands too deep in one another")
