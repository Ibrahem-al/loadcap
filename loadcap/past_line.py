"""Finds the heavy commands in a line of shell that an agent has run already, for `loadcap overlaps`: look().

The agents' hook reads only plain lines (agents/hooks/shell_line.py), because it writes into them. Here nothing is changed and nothing
is run, so this reads more: heredocs, loops, subshells, `$( )`, functions, `bash -c '...'`, scripts that the line itself has written.
It doesn't take the text of a heredoc, a quoted string or the pattern of a `grep` for a command.

Rather a command too few than one too many. What stands in a branch (`if ...; then npm test; fi`, `x || npm test`) may not have run, so it
isn't counted, and neither is what this can't read. But then it says so (Seen.hidden): "nothing found" is not "there was nothing".
Behind `npm ci &&`, `cd web || exit 1` or `set -e` it counts only if the end of the call, or its time, shows that it ran (Seen.settle)."""
import glob
import os
import re

NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
ASSIGN = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)(\+?)=")
PLAIN = re.compile(r"[^\s;&|<>()'\"\\$`]+")
SPECIAL = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[0-9?#@*$!-]")
IN_QUOTES = re.compile(r'[^"\\$`]*')
REDIRECT = re.compile(r"&>>|&>|<<<|<<-|<<|<>|>>|>\||>&|<&|>|<")
CLOSERS = {"then", "elif", "else", "fi", "do", "done", "esac", "}"}
UNKNOWN = {"repeat", "foreach", "coproc", "always"}         # (zsh, and one of bash that nobody uses)
WORD_END = " \t\n;&|<>()"
SHELLS = ("sh", "bash", "zsh", "dash")
DEEPEST, MOST = 12, 3000            # (levels, and commands looked at in one line: loops in loops)
# What a line does besides its build and takes no time
QUICK = {"cd", "echo", "printf", "tail", "head", "grep", "egrep", "rg", "cat", "tee", "export", "set", "unset", "true", ":", "test", "[", "ls", "pwd",
         "date", "wc", "sort", "uniq", "sed", "awk", "cut", "tr", "jq", "mkdir", "rm", "cp", "mv", "touch", "chmod", "which", "command", "exit", "source", ".",
         "pushd", "popd", "local", "shopt", "ulimit", "umask", "trap", "wait", "basename", "dirname", "read", "ln", "kill", "type", "false", "return"}
# What doesn't fail, so that what stands behind its `&&` runs. (`npm ci && npm test`: perhaps.)
SAFE = {"echo", "printf", "export", "set", "unset", "true", ":", "tail", "head", "tee", "date", "pwd", "touch", "chmod", "local", "shopt", "ulimit", "umask",
        "trap", "sort", "uniq", "wc", "cut", "tr", "basename", "dirname", "sleep"}
SLOW = {"rg", "wait", "read"}       # these of QUICK can take long, and those with -r: `grep -r`, `rm -rf`, `cp -R`
SETTINGS = re.compile(r"(activate(\.\w+)?|\.?\w*(rc|env|profile)|\.env[.\w]*|\w+\.env|nvm\.sh)$")      # `source .venv/bin/activate`: not a script that builds
NOT_CHANGED_BY = {"chmod", "cat", "echo", "ls", "head", "tail", "wc", "grep", "git", "shellcheck", "diff", "file", "stat"}
# What it takes that a command ran. No doubt: it ran in any case. If well: `npm ci && npm test`, if the call ended without an error. If long:
# `[ -d web ] && npm test`, if the call took long and nothing else in it can have. With none of them it stands in a branch.
NO_DOUBT, IF_WELL, IF_LONG = 4, 1, 2
ALL = NO_DOUBT | IF_WELL | IF_LONG
SCRIPTS = {"npm", "pnpm", "yarn", "bun", "deno", "composer", "make", "gmake", "just", "run-s", "run-p", "npm-run-all", "npm-run-all2", "concurrently"}
# `flock /tmp/lock npm test`, `./own-queue -- npm test`: that these start the command is likely, but not known. Those behind a `--` that surely
# mean something else, or start it on another computer or in a container:
STARTERS = {"xargs", "parallel", "xvfb-run", "flock", "setsid", "taskset", "find", "script", "systemd-run", "hyperfine", "strace"}
NO_STARTERS = {"git", "gh", "ssh", "kubectl", "docker", "podman", "docker-compose", "python", "python3", "node"}
# A build or test tool is named in a text that could not be read, or whose folder is gone. (Only for the sentence "a build may be in there".)
_VERB = r"(?:\s+[^\s;&|]+){0,3}?\s+[^\s;&|]*(?:build|test|check|compile|bundle|lint|e2e)"
TOOL = re.compile(r"(?<![\w.@$-])(?:(?:npm|pnpm|yarn|bun|deno|composer|npx|bunx|go|cargo|swift|dotnet|mix|zig|dune|flutter|dart|next|vite|nuxt|astro|ng|rails|rake|"
                  r"docker|podman|cmake|bazel|turbo|nx|lerna|meson|just|expo|tauri|maturin|playwright|cypress|manage\.py|artisan)%s"
                  r"|(?:pytest|py\.test|vitest|jest|tsc|vue-tsc|svelte-check|xcodebuild|gradlew?|mvnw?|sbt|ctest|ninja|msbuild|gotestsum|golangci-lint|"
                  r"rspec|phpstan|psalm|paratest|webpack|rollup|make)(?=\s+[\w./:-]|\s*[;&|)\n`'\"]|\s*$))" % _VERB)


INSIDE = re.compile(r"(?<!\\)(?:\$\([^()]*\)?|`[^`]*`)")


class Lost(Exception):
    """From here on this reader doesn't know what is a command and what is text."""


class Seen(object):
    """hits: [(label, cores, GB, folder, was it behind `loadcap run`?)] of the commands that surely ran. hidden: a build or test may be in
    there that isn't in hits. light: a build or test tool ran, in a way that loadcap doesn't call heavy (the tests of one file, say). others: other
    things ran too that can take time. script: a script ran whose text isn't in the line. loose: one of the hits was left running in the background."""

    def __init__(self):
        self.hits, self.maybe, self.hidden, self.light, self.others, self.slow = [], [], False, False, False, False
        self.script = self.loose = False

    def settle(self, well, long):
        """Which of those that depend on something ran? well: the call ended without an error. long: it took long."""
        alone = long and not (self.others or self.slow or self.hits or self.hidden) and all(hit == self.maybe[0][1] for _, hit in self.maybe)
        ran = [hit for sure, hit in self.maybe if (sure & IF_WELL and well) or (sure & IF_LONG and alone)]
        self.hidden = self.hidden or len(ran) < len(self.maybe)
        self.hits, self.maybe = self.hits + ran, []


# ------------------------------------------------------------------------------------------------ the grammar
# A list of commands is [(what joins it to the one before: "", "&&" or "||", [the commands of one pipeline], does it end with `&`?)], and a
# command a tuple with its kind first. A word is (as written, parts), and a part a text, ("$", name, default) or ("(", list of commands).
class Text(object):
    def __init__(self, s, depth=0):
        self.s, self.i, self.depth, self.pending, self.top, self.at = s, 0, depth, [], [], 0
        if depth > DEEPEST:
            raise Lost()

    def whole(self):
        """(the commands up to the first thing that can't be read, the text from there on)"""
        try:
            self.items(self.top)
            if self.i < len(self.s):
                raise Lost()
        except (Lost, RecursionError):
            return self.top, self.s[self.at:]
        return self.top, ""

    def space(self, lines=False):
        s = self.s
        while self.i < len(s):
            c = s[self.i]
            if c in " \t\r":
                self.i += 1
            elif c == "\\" and s[self.i + 1:self.i + 2] == "\n":
                self.i += 2
            elif c == "#":
                end = s.find("\n", self.i)
                self.i = end if end >= 0 else len(s)
            elif c == "\n" and lines:
                self.i += 1
                self.heredocs()
            else:
                break

    def heredocs(self):
        """The bodies that begin in this line."""
        waiting, self.pending = self.pending, []
        for end, tabs, doc in waiting:
            m = re.compile(r"^%s%s$" % (r"\t*" if tabs else "", re.escape(end)), re.M).search(self.s, self.i)
            if not m:
                raise Lost()
            doc.append(self.s[self.i:m.start()])
            self.i = min(m.end() + 1, len(self.s))

    def reserved(self):
        m = PLAIN.match(self.s, self.i)
        return m.group() if m and self.s[m.end():m.end() + 1] in ("",) + tuple(WORD_END) else ""

    def expect(self, *words):
        self.space(True)
        found = ")" if self.s[self.i:self.i + 1] == ")" else self.reserved()
        if found not in words:
            raise Lost()
        self.i += len(found)
        return found

    def items(self, out=None):
        """Commands up to a word or sign that ends such a list, or up to the end."""
        out, joint, s = [] if out is None else out, "", self.s
        while True:
            self.space(True)
            if out is self.top and not joint:
                self.at = self.i
            if self.i >= len(s) or s[self.i] == ")" or s.startswith((";;", ";&"), self.i) or self.reserved() in CLOSERS:
                if joint:
                    raise Lost()
                return out
            pipeline = [self.command()]
            self.space()
            while s.startswith("|", self.i) and not s.startswith("||", self.i):
                self.i += 2 if s.startswith("|&", self.i) else 1
                self.space(True)
                pipeline.append(self.command())
                self.space()
            two = s[self.i:self.i + 2]
            out.append((joint, pipeline, two[:1] == "&" and two != "&&"))
            joint = ""
            if two in ("&&", "||"):
                joint, self.i = two, self.i + 2
            elif two[:1] in (";", "&") and two not in (";;", ";&"):
                self.i += 2 if two in ("&!", "&|") else 1
            elif two[:1] not in ("", "\n", ")", ";"):
                raise Lost()

    def command(self):
        s, word = self.s, self.reserved()
        if self.sum(self.i):
            return ("nothing",)
        if s.startswith("(", self.i):
            self.i += 1
            body = self.items()
            self.expect(")")
            return self.behind(("(", body))
        if word == "{":
            self.i += 1
            body = self.items()
            self.expect("}")
            return self.behind(("{", body))
        if word in ("!", "time"):
            self.i += len(word)
            self.space()
            if word == "time" and s.startswith("-p ", self.i):
                self.i += 3
                self.space()
            return ("!", self.command()) if word == "!" else self.command()
        if word == "[[":
            self.i += 2
            self.space(True)
            while self.reserved() != "]]":
                if self.i >= len(s):
                    raise Lost()
                start = self.i
                self.word()
                self.i += self.i == start       # (an operator)
                self.space(True)
            self.i += 2
            return self.behind(("asks",))
        if word == "if":
            self.i += 2
            parts, end = [], "elif"
            while end == "elif":
                asked = self.items()
                self.expect("then")
                parts.append((asked, self.items()))
                end = self.expect("elif", "else", "fi")
            other = self.items() if end == "else" else []
            if end == "else":
                self.expect("fi")
            return self.behind(("if", parts, other))
        if word in ("while", "until"):
            self.i += 5
            asked = self.items()
            return self.behind((word, asked, self.loop()))
        if word in ("for", "select"):
            self.i += len(word)
            return self.behind(self.for_each(word == "select"))
        if word == "case":
            self.i += 4
            return self.behind(self.cases())
        if word == "function":
            self.i += 8
            self.space()
            name = self.reserved()
            self.i += len(name)
            self.space()
            self.i += len(re.compile(r"(\(\s*\))?").match(s, self.i).group())
            self.space(True)
            return ("function", name, self.command())
        if word in CLOSERS or word in UNKNOWN:
            raise Lost()
        return self.simple()

    def loop(self):
        self.expect("do")
        body = self.items()
        self.expect("done")
        return body

    def for_each(self, asks):
        self.space()
        name, words = None, None
        if not self.sum(self.i):
            m = NAME.match(self.s, self.i)
            if not m:
                raise Lost()
            name, self.i = m.group(), m.end()
            self.space(True)
            if self.reserved() == "in":
                self.i += 2
                words = self.words()
        self.space()
        self.i += self.s.startswith(";", self.i)
        return ("for", name, None if asks else words, self.loop())       # (`select` does what somebody answers)

    def words(self):
        out = []
        while True:
            self.space()
            if self.i >= len(self.s) or self.s[self.i] in "\n;)":
                return out
            out.append(self.word(True))

    def cases(self):
        self.space()
        self.word(True)
        self.space(True)
        if self.reserved() != "in":
            raise Lost()
        self.i += 2
        bodies = []
        while True:
            self.space(True)
            if self.reserved() == "esac":
                self.i += 4
                return ("case", bodies)
            self.i += self.s.startswith("(", self.i)
            while True:
                self.space()
                self.word(True)
                self.space()
                sign, self.i = self.s[self.i:self.i + 1], self.i + 1
                if sign == ")":
                    break
                if sign != "|":
                    raise Lost()
            bodies.append(self.items())
            m = re.compile(r";;&|;;|;&").match(self.s, self.i)
            self.i = m.end() if m else self.i

    def behind(self, command):
        """The redirections behind a compound command."""
        while True:
            self.space()
            fd = re.compile(r"\d+(?=[<>])").match(self.s, self.i)
            self.i = fd.end() if fd else self.i
            if not REDIRECT.match(self.s, self.i) or self.s.startswith(("<(", ">("), self.i):
                return command
            self.redirection()

    def redirection(self):
        """(sign, word or heredoc) at this place"""
        sign = REDIRECT.match(self.s, self.i).group()
        self.i += len(sign)
        self.space()
        if sign in ("<<", "<<-"):
            written, parts = self.word(True)
            doc = [written != "".join(p for p in parts if isinstance(p, str))]          # (quoted: its text is as it stands there)
            self.pending.append(("".join(p if isinstance(p, str) else "$" + str(p[1]) for p in parts), sign == "<<-", doc))
            return sign, doc
        return sign, self.word(True)

    def simple(self):
        words, files, doc, s = [], [], None, self.s
        while True:
            self.space()
            c, two = s[self.i:self.i + 1], s[self.i:self.i + 2]
            if two != "&>" and (not c or c in "\n;&|)"):
                break
            if c == "(":
                m = re.compile(r"\(\s*\)").match(s, self.i)
                if len(words) != 1 or not m:
                    raise Lost()
                self.i = m.end()
                self.space(True)
                return ("function", words[0][0], self.command())
            if two in ("<(", ">("):
                words.append(self.word())
            elif c in "<>&":
                sign, target = self.redirection()
                if sign in ("<<", "<<-"):
                    doc = target
                elif sign in (">", ">|", ">>"):
                    files.append((target, sign))
            else:
                word = self.word(True)
                if s[self.i:self.i + 1] not in ("<", ">") or not re.match(r"(\d+|\{\w+\})$", word[0]):      # (`2>&1`)
                    words.append(word)
                elif s[self.i] == ">" and word[0] != "1":
                    self.redirection()              # (its errors: not what a script is written with)
        if not words and not files and doc is None:
            raise Lost()
        return ("simple", words, files, doc)

    # ---------------------------------------------------------------------------------------------- words
    def word(self, needed=False):
        s, start, parts = self.s, self.i, []
        while self.i < len(s):
            c = s[self.i]
            if s.startswith(("<(", ">("), self.i) and self.i == start:
                self.i += 2
                parts.append(("(", self.items()))
                self.expect(")")
            elif c == "(" and self.i > start and s[self.i + 1:self.i + 2] != ")":       # (a list `a=(b c)`, a pattern `*(N)`, `@(a|b)`)
                if s[self.i - 1] == "=":
                    self.i += 1
                    self.space(True)
                    while not s.startswith(")", self.i):
                        self.word(True)
                        self.space(True)
                    self.i += 1
                else:
                    self.brackets("(", ")")
                parts.append(("$", None, None))
            elif c in WORD_END:
                break
            elif c == "'":
                end = s.find("'", self.i + 1)
                if end < 0:
                    raise Lost()
                parts.append(s[self.i + 1:end])
                self.i = end + 1
            elif c == '"':
                self.i += 1
                self.quoted(parts)
            elif c == "\\":
                parts.append(s[self.i + 1:self.i + 2].replace("\n", ""))
                self.i += 2
            elif c == "`":
                self.backquote(parts)
            elif c == "$":
                self.dollar(parts)
            else:
                m = PLAIN.match(s, self.i)
                parts.append(m.group())
                self.i = m.end()
        if needed and self.i == start:
            raise Lost()
        return s[start:self.i], parts

    def quoted(self, parts):
        s = self.s
        while True:
            m = IN_QUOTES.match(s, self.i)
            parts.append(m.group())
            self.i = m.end()
            c = s[self.i:self.i + 1]
            if not c:
                raise Lost()
            if c == '"':
                self.i += 1
                return
            if c == "\\":
                after = s[self.i + 1:self.i + 2]
                parts.append("" if after == "\n" else after if after in '"\\$`' else c + after)
                self.i += 2
            elif c == "`":
                self.backquote(parts)
            else:
                self.dollar(parts, True)

    def backquote(self, parts):
        m = re.compile(r"`((?:[^`\\]|\\.)*)`", re.S).match(self.s, self.i)
        if not m:
            raise Lost()
        self.i = m.end()
        inside, rest = Text(re.sub(r"\\([`\\$])", r"\1", m.group(1)), self.depth + 1).whole()
        if rest:
            raise Lost()
        parts.append(("(", inside))

    def dollar(self, parts, quoted=False):
        s, i = self.s, self.i
        after = s[i + 1:i + 2]
        if self.sum(i + 1):
            parts.append(("$", None, None))
        elif after == "(":
            self.i += 2
            inside = self.items()
            self.expect(")")
            parts.append(("(", inside))
        elif after == "{":
            m = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)(?::?-([\w./:=@%+,-]*))?\}").match(s, i + 1)
            self.i += 1
            if m:
                self.i = m.end()
            else:
                self.brackets("{", "}")
            parts.append(("$", m and m.group(1), m and m.group(2)))
        elif after == "'" and not quoted:
            m = re.compile(r"\$'((?:[^'\\]|\\.)*)'", re.S).match(s, i)
            if not m:
                raise Lost()
            self.i = m.end()
            parts.append(re.sub(r"\\(.)", lambda e: {"n": "\n", "t": "\t"}.get(e.group(1), e.group(1)), m.group(1), flags=re.S))
        elif after == "[":
            raise Lost()
        else:
            m = SPECIAL.match(s, i + 1)
            self.i = m.end() if m else i + 1
            if m:
                parts.append(("$", m.group(), None))
            elif quoted or after != '"':        # (`$"..."` is a quoted text)
                parts.append("$")

    def sum(self, at):
        """Goes behind `((1 + 2))` when there is one at this place. (`((a); b)` is a subshell in another one.)"""
        if not self.s.startswith("((", at):
            return False
        before, self.i = self.i, at
        try:
            self.brackets("(", ")")
            if self.s[self.i - 2] == ")":
                return True
        except Lost:
            pass
        self.i = before
        return False

    def brackets(self, left, right):
        """Goes behind the bracket that closes the one here, over quoted ones."""
        s, open_ = self.s, 0
        while self.i < len(s):
            c = s[self.i]
            if c == "\\":
                self.i += 2
                continue
            if c == "'" and left == "(":
                self.i = s.find("'", self.i + 1)
                if self.i < 0:
                    break
            elif c == '"':
                self.i += 1
                self.quoted([])
                continue
            open_ += (c == left) - (c == right)
            self.i += 1
            if not open_:
                return
        raise Lost()


# ----------------------------------------------------------------------------------------------- what it did
class Shell(object):
    """What is known of a shell while its line goes on: folder, variables, functions, the scripts that the line has written, and what a
    function or script was called with (None: not known). main: its exit status is that of the call. strict, pipefail: `set -e -o pipefail`.
    goes_on: kind of end (exit, return, break) -> what it takes that this has not ended the rest, or None if it has."""

    def __init__(self, cwd, env=(), functions=(), files=(), given=None, main=True):
        self.cwd, self.env, self.functions, self.files, self.given = cwd, dict(env), dict(functions), dict(files), given
        self.main, self.strict, self.pipefail, self.goes_on, self.failed = main, False, False, {"exit": ALL}, False

    def copy(self, main=True):
        its = Shell(self.cwd, self.env, self.functions, self.files, self.given, self.main and main)
        its.strict, its.pipefail, its.goes_on, its.failed = self.strict, self.pipefail, dict(self.goes_on), self.failed
        return its

    def wrote(self, its):
        """A subshell has its own folder and variables, but the scripts that it changes are the same."""
        self.files = {k: v for k, v in self.files.items() if its.files.get(k) == v}

    def sure(self):
        """What it takes that the next command runs, or None if it surely doesn't"""
        out = ALL
        for sure in self.goes_on.values():
            if sure is None:
                return None
            out &= sure
        return out

    def end(self, words):
        """`exit 1`, `return`, `break`"""
        kind = words[0]
        self.failed = kind == "exit" and self.main and bool(re.match(r"0*[1-9]\d*$", "".join(words[1:2])))
        if kind in self.goes_on:
            self.goes_on[kind] = None
        else:                                   # (`return` without a function, `break` without a loop)
            self.zsh_gives_up()

    def zsh_gives_up(self):
        """After this bash goes on with the line, and zsh ends it with an error."""
        self.goes_on["exit"] &= IF_LONG | (IF_WELL if self.main else 0)

    def inside(self, *kinds):
        """Begins a function or loop. -> what to give to outside()"""
        before = {k: self.goes_on.get(k) for k in kinds if k in self.goes_on}
        self.goes_on.update({k: ALL for k in kinds})
        return kinds, before

    def outside(self, was):
        kinds, before = was
        left = [self.goes_on.pop(k, ALL) for k in kinds]
        if any(sure != ALL for sure in left):   # (`while ...; do [ -d x ] && break; exit; done`: it may have left before the `exit`)
            self.goes_on = {k: IF_LONG if sure is None else sure for k, sure in self.goes_on.items()}
        self.goes_on.update(before)

    def value(self, name, default):
        """What `$name` is, or None"""
        if name == "PWD":
            return self.cwd
        if name == "HOME":
            return os.path.expanduser("~")
        if name and name.isdigit() and self.given is not None:
            return self.given[int(name) - 1] if 0 < int(name) <= len(self.given) else default
        return self.env.get(name, default)

    def after(self, others):
        """One of these may be what became of this shell."""
        for o in others:
            self.cwd = self.cwd if self.cwd == o.cwd else None
            self.env = {k: v for k, v in self.env.items() if o.env.get(k) == v}
            self.files = {k: v for k, v in self.files.items() if o.files.get(k) == v}
            self.given = self.given if self.given == o.given else None
            self.strict, self.pipefail = self.strict or o.strict, self.pipefail or o.pipefail
            for k, sure in o.goes_on.items():
                mine = self.goes_on.get(k)
                if mine is None and sure is None:
                    continue
                if mine is None or sure is None:        # (one of the two has ended: then this is the other, if ...)
                    failed = (self if mine is None else o).failed
                    mine, sure = (sure if mine is None else mine), IF_LONG | (IF_WELL if failed else 0)
                self.goes_on[k] = mine & sure


class Look(object):
    """Goes through the commands of one line."""

    def __init__(self, hook, line):
        # last: when this command fails, the whole call fails. started: something heavy runs on in the background
        self.hook, self.line, self.seen, self.left, self.last, self.started_behind = hook, line, Seen(), MOST, True, False
        self.changed = set()            # (names of files that the line writes, in whatever way)

    def script(self, text, shell, sure, depth):
        if depth > DEEPEST:
            self.seen.hidden = self.seen.hidden or bool(TOOL.search(text))
            return
        items, rest = Text(text, depth).whole()
        self.seen.hidden = self.seen.hidden or bool(TOOL.search(rest))
        self.run(items, shell, sure, depth)

    def run(self, items, shell, sure, depth):
        last, to_end, behind, after = self.last, [], [], ""
        for joint, _, amp in reversed(items):       # (does its chain reach the end, only with `&&`? does its chain end with `&`?)
            behind.append(amp or (after != "" and behind[-1]))
            to_end.append(not behind[-1] and (not to_end or (after == "&&" and to_end[-1])))
            after = joint
        its, chain, before, fails = shell, ALL, None, ALL
        for n, (joint, pipeline, _) in enumerate(items):
            in_back, ends_it = behind[-1 - n], last and to_end[-1 - n]
            if not joint:
                its, chain, before = shell.copy(False) if in_back else shell, ALL, None
            elif joint == "&&":
                chain &= ALL if fails == ALL else fails & (IF_LONG | (IF_WELL if ends_it else 0))
            here = 0 if joint == "||" else chain
            goes_on = its.sure()
            if goes_on is None:                     # (it has ended)
                if its is shell:
                    break
                continue
            if here != ALL and before is None:
                before = its.copy()
            were = len(self.seen.hits) + len(self.seen.maybe)
            for c in pipeline:
                self.last = ends_it and len(pipeline) == 1
                part = its if len(pipeline) == 1 else its.copy(False)
                self.one(c, part, sure & here & goes_on, depth)
                its.wrote(part)
                shell.wrote(its)
            if in_back and len(self.seen.hits) + len(self.seen.maybe) > were:
                self.started_behind = True
            if before is not None and its.sure() is None:   # (`cd web || exit 1`)
                its.after([before])
            fails = ALL
            for c in pipeline if its.pipefail else pipeline[-1:]:
                fails &= self.fails(c, its)
            if n + 1 == len(items) or not items[n + 1][0]:      # the end of a chain
                if before is not None:
                    its.after([before])
                if its.strict and fails != ALL and its.goes_on["exit"] is not None:
                    its.goes_on["exit"] &= IF_LONG | (IF_WELL if its.main else 0)
        self.last = last

    def fails(self, c, shell):
        """ALL if this command never fails, else what a failure still allows. (Asked when it has run.)"""
        kind, may = c[0], IF_WELL | IF_LONG
        if kind in ("(", "{"):
            out = ALL
            for joint, pipeline, amp in reversed(c[1]):
                out &= ALL if amp else self.fails(pipeline[-1], shell)
                if joint != "&&":
                    break
            return out
        if kind != "simple":
            return ALL if kind == "function" else may
        words = [w[0] for w in c[1]]
        while words and ASSIGN.match(words[0]):
            if "$(" in words[0] or "`" in words[0]:
                return may
            words = words[1:]
        if not words or (words[0] in SAFE and words[0] not in shell.functions):
            return ALL
        if words[0] == "cd" and shell.cwd and os.path.isdir(shell.cwd):
            return ALL
        return ALL if words[0] in ("rm", "mkdir") and re.match(r"-\w*[fp]", "".join(words[1:2])) or words[0] == "exit" and words[1:] == ["0"] else may

    def one(self, c, shell, sure, depth):
        kind, last = c[0], self.last
        self.left -= 1
        if self.left < 0 or depth > DEEPEST:
            self.seen.hidden = True
        elif kind == "simple":
            self.simple(c, shell, sure, depth)
        elif kind == "(":
            its = shell.copy(last)
            self.run(c[1], its, sure, depth + 1)
            shell.wrote(its)
        elif kind == "{":
            self.run(c[1], shell, sure, depth + 1)
        elif kind == "function":
            shell.functions[c[1]] = c[2], sure
        elif kind not in ("nothing", "asks"):
            self.last = False
            if kind == "!":
                self.one(c[1], shell, sure, depth)
            else:
                self.branches(kind, c, shell, sure, depth)
            self.last = last

    def branches(self, kind, c, shell, sure, depth):
        if kind == "if":
            some = []
            for n, (asked, body) in enumerate(c[1]):
                self.run(asked, shell, 0 if n else sure, depth + 1)
                some.append(shell.copy())
                self.run(body, some[-1], 0, depth + 1)
            some.append(shell.copy())
            self.run(c[2], some[-1], 0, depth + 1)
            shell.after(some)
        elif kind in ("while", "until"):
            was = shell.inside("break", "continue")
            self.run(c[1], shell, sure, depth + 1)
            first = c[1][0][1][0] if c[1] else ("asks",)
            words = [w[0] for w in first[1]] if first[0] == "simple" and len(c[1]) == 1 else []
            if words in ((["true"], [":"]) if kind == "while" else (["false"],)):
                self.run(c[2], shell, sure, depth + 1)
            else:
                some = shell.copy()
                self.run(c[2], some, 0, depth + 1)
                shell.after([some])
            shell.outside(was)
        elif kind == "for":
            was = shell.inside("break", "continue")
            for v, known in self.values(c[2], shell, sure, depth):
                shell.env.pop(c[1], None)
                if v is not None:
                    shell.env[c[1]] = v
                shell.goes_on["continue"] = ALL
                goes_on = shell.sure()
                if goes_on is None:
                    break
                some = shell if known else shell.copy()
                self.run(c[3], some, sure & goes_on if known else 0, depth + 1)
                if some is not shell:
                    shell.after([some])
            shell.outside(was)
        elif kind == "case":
            some = [shell.copy() for _ in c[1]]
            for body, its in zip(c[1], some):
                self.run(body, its, 0, depth + 1)
            shell.after(some)

    def values(self, words, shell, sure, depth):
        """[(value or None, does the loop surely go through its body with it?)]"""
        if words is None:                   # (`for ((...))`, `for x; do`)
            return [(None, False)]
        out = []
        for w in words:
            if w[0] in ('"$@"', "$@", "$*"):
                out += [(None, False)] if shell.given is None else [(g, True) for g in shell.given]
                continue
            text, known = self.text(w, shell, sure, depth)
            if re.search(r"[*?\[]", w[0]) and w[0][:1] not in "'\"":
                there = bool(known and shell.cwd and glob.glob(os.path.join(glob.escape(shell.cwd), text)))      # (as the folder is today)
                out.append((None, there))
                if not there:
                    shell.zsh_gives_up()
            elif not known:                 # (`$(ls)` may be nothing; `$(seq 3)` isn't)
                out.append((None, w[0][:1] != "$" or w[0][:6] == "$(seq "))
            elif w[0][:1] == "$":
                out += [(v, True) for v in text.split()]
            else:
                out.append((None if "{" in w[0] else text, True))
        return list(dict.fromkeys(out))

    def text(self, word, shell, sure, depth):
        """(what the shell makes of a word, is all of it known?) Commands in it are looked at on the way."""
        out, known, last = [], True, self.last
        for p in word[1]:
            if isinstance(p, str):
                out.append(p)
                continue
            if p[0] == "(":
                self.last = False
                self.run(p[1], shell.copy(False), sure, depth + 1)
                self.last = last
                name, value = "()", self.folder_from(p[1], shell)
            else:
                name, value = p[1], shell.value(p[1], p[2])
            known = known and value is not None
            out.append("$%s" % name if value is None else value)
        text = "".join(out)
        return os.path.expanduser(text) if word[0][:1] == "~" and word[0][1:2] in ("", "/") else text, known

    @staticmethod
    def folder_from(items, shell):
        """`$(pwd)`, `$(git rev-parse --show-toplevel)`"""
        if len(items) != 1 or len(items[0][1]) != 1 or items[0][1][0][0] != "simple" or not shell.cwd:
            return None
        line = " ".join(w[0] for w in items[0][1][0][1])
        if line != "git rev-parse --show-toplevel":
            return shell.cwd if line == "pwd" else None
        d = shell.cwd
        while not os.path.exists(os.path.join(d, ".git")):
            if os.path.dirname(d) == d:
                return None
            d = os.path.dirname(d)
        return d

    def simple(self, c, shell, sure, depth):
        words, unknown = [], set()
        for w in c[1]:
            if w[0] in ('"$@"', "$@", "$*") and shell.given is not None:
                words += shell.given
                continue
            text, known = self.text(w, shell, sure, depth)
            split = len(w[1]) == 1 and w[0][:1] == "$" and not isinstance(w[1][0], str) and known       # (`$CMD` with "npm test" in it)
            some = text.split() if split else [text]
            if len(some) > 1 and all(ASSIGN.match(w) for w in words):       # (only bash makes several words of it: in zsh, the shell of a Mac, that is no command)
                sure &= IF_LONG | (IF_WELL if self.last else 0)
            unknown |= set() if known else {text}
            words += some
        self.written(c, words, shell, sure, depth)
        given = 0
        while given < len(words) and ASSIGN.match(words[given]):
            given += 1
        if c[3] and len(c[3]) == 2 and not c[3][0]:         # (a heredoc whose text the shell reads: what is in its `$( )` runs)
            self.seen.hidden = self.seen.hidden or any(TOOL.search(m.group()) for m in INSIDE.finditer(c[3][1]))
        if given == len(words):
            self.variables(words, unknown, shell)
            return
        waits = self.hook._waits_for_somebody(words[:given])
        self.started(words[given:], unknown, c[3], shell, 0 if waits else sure, depth)

    def written(self, c, words, shell, sure, depth):
        """`cat > check.sh <<'EOF'`: the line may start it later."""
        doc, targets = c[3], []
        for target, sign in c[2]:
            path, known = self.text(target, shell, sure, depth)
            targets.append((path, known and sign != ">>"))
        if words[:1] == ["tee"]:
            targets += [(w, "-a" not in words) for w in words[1:] if w[:1] != "-"]
        for path, known in targets:
            path = os.path.normpath(os.path.join(shell.cwd or "", path))
            shell.files.pop(path, None)
            self.changed.add(os.path.basename(path))
            if known and words[:1] in (["cat"], ["tee"]) and len(words) < 3 and doc and len(doc) == 2 and (doc[0] or not re.search(r"[$`\\]", doc[1])):
                shell.files[path] = doc[1]

    @staticmethod
    def variables(words, unknown, shell):
        for w in words:
            m = ASSIGN.match(w)
            if m:
                shell.env.pop(m.group(1), None)
                if not m.group(2) and w not in unknown:
                    shell.env[m.group(1)] = w[m.end():]

    def set(self, words, unknown, shell):
        """`set -euo pipefail`, `set -- a b`"""
        for n, w in enumerate(words):
            if w == "--":
                shell.given = words[n + 1:] if not unknown & set(words) else None
                return
            if re.match(r"[-+]\w*e", w) or (w == "errexit" and n):
                shell.strict = words[n - 1 if w == "errexit" else n][0] == "-"
            if w == "pipefail" and n:
                shell.pipefail = words[n - 1][0] == "-"

    def started(self, words, unknown, doc, shell, sure, depth, queued=False):
        """One command, without its assignments."""
        name = words[0]
        if name in shell.functions:
            (body, there), before, was = shell.functions[name], shell.given, shell.inside("return")
            shell.given = words[1:] if not unknown & set(words) else None
            self.one(body, shell, sure & there, depth + 1)
            shell.given = before
            shell.outside(was)
            return
        if name in ("exit", "return", "break", "continue"):
            return shell.end(words)
        if name in ("cd", "pushd"):
            to = [w for w in words[1:] if w not in ("-P", "-L", "--")]
            to = to[0] if len(to) == 1 else os.path.expanduser("~") if not to and name == "cd" else "-"
            known = to[:1] != "-" and to not in unknown and (shell.cwd or os.path.isabs(to))
            shell.cwd = os.path.normpath(os.path.join(shell.cwd or "", to)) if known else None
            return
        if name == "popd":
            shell.cwd = None
            return
        if name in ("export", "declare", "local", "readonly", "typeset"):
            return self.variables(words[1:], unknown, shell)
        if name in ("read", "unset"):
            for w in words[1:]:
                shell.env.pop(w, None)
            self.seen.slow = self.seen.slow or name == "read"
            return
        if name == "set":
            return self.set(words[1:], unknown, shell)
        if name == "shift":
            shell.given = shell.given[int(words[1]) if words[1:] and words[1].isdigit() else 1:] if shell.given is not None else None
            return
        if name == "wait":
            self.started_behind = self.started_behind and not sure & NO_DOUBT
            self.seen.slow = True
            return
        if name == "trap":
            self.seen.hidden = self.seen.hidden or bool(TOOL.search(" ".join(words[1:2])))
            return
        if name == "eval":
            self.seen.hidden = self.seen.hidden or bool(unknown & set(words) and TOOL.search(self.line))
            return self.script(" ".join(words[1:]), shell, 0 if unknown & set(words) else sure, depth + 1)
        if name in ("source", "."):
            text = shell.files.get(os.path.normpath(os.path.join(shell.cwd or "", words[1]))) if len(words) > 1 else None
            if text:
                self.script(text, shell, sure, depth + 1)
            elif len(words) > 1 and not SETTINGS.match(os.path.basename(words[1])):
                self.not_in_the_line(words[1])
            return
        argv, before = words, None
        while argv and argv != before:
            before = argv
            while argv and ASSIGN.match(argv[0]):
                argv = argv[1:]
            if argv[:1] in (["exec"], ["command"], ["builtin"], ["noglob"], ["nocorrect"], ["sudo"], ["!"]) and argv[1:2] and argv[1][:1] != "-":
                argv = argv[1:]
            argv, its = self.behind_loadcap(argv)
            queued = queued or its
            argv = self.hook.unwrap(argv)
        if not argv:
            return
        if argv[0] in unknown and argv[1:2] == ["-m"]:
            argv = self.hook.unwrap(["python"] + argv[1:])      # (`$PY -m pytest`)
        program = os.path.basename(argv[0])
        if program in SHELLS or os.path.normpath(os.path.join(shell.cwd or "", argv[0])) in shell.files:
            self.shell(program, argv, unknown, doc, shell, sure, depth, queued)
        else:
            self.heavy(argv, unknown, shell, sure, queued)
        if name == "exec" and len(words) > 1:           # (`exec > log.txt` goes on)
            shell.end(["exit"])

    @staticmethod
    def behind_loadcap(argv):
        """`loadcap run -q --cpu 4 -- npm test` -> (["npm", "test"], True)"""
        if len(argv) < 3 or os.path.basename(argv[0]) not in ("loadcap", "loadcap.exe") or argv[1] != "run":
            return argv, False
        i = 2
        while i < len(argv) and argv[i][:1] == "-":
            if argv[i] == "--":
                return argv[i + 1:], True
            i += 1 if argv[i] in ("-q", "--quiet", "--gpu", "--no-worker-limits") or "=" in argv[i] else 2
        return argv[i:], True

    def shell(self, program, argv, unknown, doc, shell, sure, depth, queued):
        """`bash -lc '...'`, `bash check.sh`, `./check.sh`, `bash -s <<'EOF'`: only when the text stands in the line itself."""
        text, inner = None, Shell(shell.cwd, shell.env, (), shell.files, None, shell.main and self.last)
        if program not in SHELLS:
            text, inner.given = shell.files[os.path.normpath(os.path.join(shell.cwd or "", argv[0]))], argv[1:]
            first = text.partition("\n")[0]
            text = text if first[:2] != "#!" or re.search(r"\b(ba|z|da)?sh\b", first) else None
            inner.strict = first[:2] == "#!" and bool(re.search(r"sh\s+-\w*e", first))
        else:
            i, given = 1, False
            while i < len(argv) and argv[i][:1] in ("-", "+") and len(argv[i]) > 1:
                if re.match(r"-[a-z]*n[a-z]*$", argv[i]):
                    return                  # (`bash -n check.sh` only reads it)
                given = given or bool(re.match(r"-[a-z]*c[a-z]*$", argv[i]))
                inner.strict = inner.strict or bool(re.match(r"-[a-z]*e[a-z]*$", argv[i]))
                i += 2 if argv[i] in ("-o", "+o", "-O", "--rcfile") else 1
            if given and i < len(argv):
                text, sure, inner.given = argv[i], 0 if argv[i] in unknown else sure, argv[i + 2:]
            elif i < len(argv):
                text, inner.given = shell.files.get(os.path.normpath(os.path.join(shell.cwd or "", argv[i]))), argv[i + 1:]
            elif doc and len(doc) == 2:
                text = doc[1]
        if text is None:                    # (a script that isn't in the log)
            i = min(i, len(argv)) if program in SHELLS else 0
            self.not_in_the_line(argv[i] if i < len(argv) else None)
            self.passed_on(argv[2:], shell)
            return
        was = len(self.seen.hits), len(self.seen.maybe)
        self.script(text, inner, sure, depth + 1)
        shell.wrote(inner)
        if queued:
            self.seen.hits[was[0]:] = [h[:4] + (True,) for h in self.seen.hits[was[0]:]]
            self.seen.maybe[was[1]:] = [(m, h[:4] + (True,)) for m, h in self.seen.maybe[was[1]:]]

    def not_in_the_line(self, path):
        """A script whose text isn't known. path: None if it comes through a pipe (`cat check.sh | bash`)"""
        self.seen.others = self.seen.script = True
        # (the line may have written it in another way: `python3 make.py > check.sh; bash check.sh`)
        if path is None or os.path.basename(path) in self.changed:
            self.seen.hidden = self.seen.hidden or bool(TOOL.search(self.line))

    def heavy(self, argv, unknown, shell, sure, queued):
        try:
            hit = self.hook.heavy(argv, shell.cwd)
        except self.hook.UNREADABLE:                # (a package script with a loop, say)
            self.seen.hidden, hit = True, None
        hit = None if any(a.startswith("--help") for a in argv) else hit      # (`swift build --help-hidden`)
        if hit and sure:
            hit = hit[:3] + (shell.cwd, queued)
            self.seen.hits += [hit] if sure & NO_DOUBT else []
            self.seen.maybe += [] if sure & NO_DOUBT else [(sure, hit)]
            return
        program = os.path.basename(argv[0])
        gone = program in SCRIPTS and not (shell.cwd and os.path.isdir(shell.cwd))         # (a worktree that was deleted since)
        if hit or ((gone or unknown & set(argv[:3])) and TOOL.search(" ".join(["npm" if argv[0] in unknown else program] + argv[1:]))):
            self.seen.hidden = True
        elif self.hook._program(program) in self.hook.HEAVY or program in SCRIPTS:
            self.seen.light = self.seen.light or bool(TOOL.search(" ".join([program] + argv[1:])))
        elif program in STARTERS:
            self.passed_on(argv[1:], shell)
        elif "--" in argv and program not in QUICK and program not in NO_STARTERS:
            self.passed_on(argv[argv.index("--"):], shell)
        if argv[0] in ("$None", "$()"):             # (`cmd=(npm test); "${cmd[@]}"`)
            self.seen.hidden = self.seen.hidden or bool(TOOL.search(self.line))
        if program not in NOT_CHANGED_BY:           # (`sed -i ... check.sh`: another text than the one that the line wrote)
            for a in argv[1:] if shell.files and program != "tee" else ():
                if shell.files.pop(os.path.normpath(os.path.join(shell.cwd or "", a)), None):
                    self.changed.add(os.path.basename(a))
        self.seen.slow = self.seen.slow or self.seen.others or program in SLOW or program in QUICK and any(a[:1] == "-" and re.match(r"-\w*[rR]", a) for a in argv[1:])
        if program not in QUICK:
            self.seen.others = True
        self.seen.script = self.seen.script or bool(re.search(r"\.(sh|bash|zsh|command)$", program))

    def passed_on(self, words, shell):
        """Is there a heavy command in what another program was given?"""
        for i, w in enumerate(words[:20]):
            program = os.path.basename(w)
            if w[:1] == "-" or not (program in SCRIPTS or self.hook._program(program) in self.hook.HEAVY):      # (it gets to `npm` in `env A=1 npm test`)
                continue
            try:
                self.seen.hidden = self.seen.hidden or bool(self.hook.heavy(self.hook.unwrap(words[i:]), shell.cwd))
            except self.hook.UNREADABLE:
                self.seen.hidden = True


def look(line, cwd, hook, well=False, long=False):
    """What a line of shell started in this folder, as Seen. hook: pre_tool_use.py as a module. well, long: see Seen.settle."""
    its = Look(hook, line)
    try:
        its.script(line, Shell(cwd), ALL, 0)
    except hook.UNREADABLE + (OSError, TypeError, AttributeError, KeyError, RecursionError):        # (a broken package.json, a name with \0)
        its.seen.hidden = True
    its.seen.settle(well, long)
    its.seen.loose = its.started_behind and bool(its.seen.hits)
    return its.seen
