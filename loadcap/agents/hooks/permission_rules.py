"""The user's permission rules in Claude Code and Codex CLI, and which of them name a command. (agent_rules.py: those of the other agents)"""
import json
import os
import re
import sys

from heavy_commands import _up, read_text
from shell_line import ASSIGN, parse


def _same_prefix(rule, words):
    """rule: words, lists of words, or None for one that this hook could not read (it may be any word). A longer rule is for
    another command: `cargo test parser` is none for `cargo test`. But ` *` can be nothing, and words has no redirection."""
    for r, w in zip(rule, words):
        if r is None:
            continue
        if isinstance(r, str) and "*" in r:         # (any text, spaces too. A quote or a `2>` before it: not compared any further)
            return w.startswith(re.split(r"\d*[<>]|[*\"'\\|&;]", r)[0])
        if w != r and not (isinstance(r, (list, tuple)) and w in r):
            return False
    more = rule[len(words):][:1]
    return more in ([], [None]) or (isinstance(more[0], str) and bool(re.search(r"^\*|[|&;<>]", more[0])))


def _project_dirs(cwd):
    """cwd and its parents up to the repository root; never the home folder (that is the user level)."""
    home = os.path.realpath(os.path.expanduser("~"))
    for d in _up(os.path.realpath(cwd)):
        if d == home or os.path.dirname(d) == d:
            return
        yield d
        if os.path.exists(os.path.join(d, ".git")):
            return


def _repository(cwd):
    """The folder that names the project: all worktrees of a Git repository are one."""
    for d in _project_dirs(cwd):
        dot = os.path.join(d, ".git")
        if os.path.isfile(dot):
            with open(dot, encoding="utf-8") as f:
                return os.path.join(d, f.read(4096).partition("gitdir:")[2].strip()).split("/.git/worktrees/")[0]
        if os.path.exists(dot):
            return d
    return os.path.realpath(cwd)


_session = []       # the folders of the agent's session: its rules count wherever the command does its `cd`
_more = []          # functions that give [(where, settings), ...] besides Claude Code's files: started_by.settings, skill_denies


def session_in(cwd, env=os.environ):
    _session[:] = [d for d in (cwd, env.get("CLAUDE_PROJECT_DIR")) if d]        # (Gemini CLI sets that too)


def _rule_dirs(cwd):
    """The folders whose rules count for a command in cwd: those of its project, and of the session's."""
    return list(dict.fromkeys(p for d in [cwd] + _session for p in _project_dirs(d)))


def skill_denies(log):
    """[(where, settings)]: what a skill or slash command forbids while it runs (`disallowed-tools: Bash(cargo build:*)`). Claude Code
    doesn't tell a hook, but notes it in the session's log with each result (2.1.358). Those of a skill that has ended count too, as long as
    they are in the last part of the log: the safe side."""
    try:
        with open(log or "", "rb") as f:
            f.seek(max(0, os.path.getsize(log) - 1000000))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return []                           # (a session without a log)
    lists = [json.JSONDecoder().raw_decode(text, m.end() - 1)[0] for m in re.finditer(r'"(?:skillDenies|disallowedTools)":\[', text)]
    return [("skill", {"permissions": {"deny": list(dict.fromkeys(r for rules in lists for r in rules if isinstance(r, str)))}})]


class Rule(list):
    """The words of a permission rule. text: the rule as it is written, kind: allow, ask, deny or sandbox (an entry of
    Claude Code's sandbox.excludedCommands), path: the file it is in. pattern: for an agent that compares a rule with the text
    of a command, the rule for fits(). line: the same for one that does so only with the whole line."""
    text = kind = path = line = pattern = None

    def found(self, text, kind, path):
        # (for people to read, in a terminal too: a project's own settings can have rules, and those can have anything in them)
        text, path = ("".join(c if c.isprintable() else "?" for c in t) for t in (text, path))
        self.text, self.kind, self.path = text if len(text) <= 300 else text[:297] + "...", kind, path
        return self


def pattern_rule(rule):
    """The Rule for an agent that compares its rules with the text of a command: rule is a pattern or a compiled
    regular expression."""
    out = Rule(rule.split() if isinstance(rule, str) else [])
    out.pattern = rule
    return out


FRONTS = {"time", "command", "exec", "sudo", "env", "nice", "nohup", "timeout", "gtimeout", "caffeinate"}


def behind_loadcap(rule):
    """The words that a permission rule has behind `loadcap`, if it names the command `loadcap run`. None: it doesn't, though it
    may name a folder or a package: `cd loadcap && cargo build`, `./loadcap*/gradlew`, `pnpm --filter loadcap run build`."""
    texts = [[w for w in (r if isinstance(r, (list, tuple)) else [r]) if isinstance(w, str)] for r in rule]
    front = True                            # (nothing but such words stands in front of it)
    for i, words in enumerate(texts):
        m = next(filter(None, (re.search(r"(?:^|[/\\*;&|(])loadcap(?:\.exe)?(\*[^/\\]*)?$", w) for w in words)), None)
        if m and m.group(1) and re.search(r";|&&|\|\|", " ".join([m.group(1)] + [w for more in texts[i + 1:] for w in more])):
            m = None                        # (`*loadcap* && cargo build`: a folder)
        if m and front and (m.group(1) or any(re.match(r"run(?![\w-])|.*\*", w) for w in texts[i + 1:i + 2] for w in w)):
            return [m.group(1) or ""] + [w for more in texts[i + 1:] for w in more]
        front = any(re.search(r"[;&|(]$", w) for w in words) or front and all(
            ASSIGN.match(w) or re.match(r"[-*\d]", w) or not re.search("[A-Za-z]", w) or os.path.basename(w) in FRONTS for w in words)
    return None


def fits(pattern, text):
    """Does a rule (or a compiled regular expression) fit this text? `*` is anything, `?` one character, and it may be only
    how the text begins. (That is as much as any of the agents takes for a match. `[ab]` is read both ways: as it is written, and as a or b.)"""
    if not isinstance(pattern, str):
        return bool(pattern.fullmatch(text))
    import fnmatch
    pattern, text = pattern.strip(), text.strip() + " "
    return any(fnmatch.fnmatchcase(text, p + end) for p in {pattern, pattern.replace("[", "[[]")} for end in (" ", " *", ""))


def with_home(text):
    """Claude Code compares `$HOME/x` with its value put in (2.1.358: not so `${HOME}`, `~` and other variables that the line doesn't set)."""
    return re.sub(r"\$HOME(?![A-Za-z0-9_])", lambda m: os.path.expanduser("~"), text)


def misses(rule, line, new):
    """Is this a rule for the whole line, such as `cd web && cargo build`, that the new line would escape? One that fits both,
    such as `cd *`, still does its work."""
    text = rule.line if rule.pattern is None else rule.pattern
    if text is None:
        return False
    # (Claude Code compares it without the quotes too)
    ways = [(line, new)] + ([(with_home(line), with_home(new))] if rule.pattern is None and "$HOME" in line + new else [])
    ways += [[" ".join(words(t)) for t in way] for way in ways for words in (str.split, _rule_words)]
    return any(fits(text, old) and not fits(text, now) for old, now in ways)


def allows_only(rule, new, old):
    """`Bash(/opt/homebrew/bin/*)`, `Bash(* run *)`: would this rule allow the new line, though the user was to be asked about the old one?
    (Not one for loadcap itself: that was meant, and `loadcap doctor` warns of it.) The rules of other agents than Claude Code don't say here
    what they are for, so each counts."""
    text = rule.line if rule.pattern is None else getattr(rule.pattern, "pattern", rule.pattern)
    ours = r"(^|[/\\])loadcap(\.exe)?['\"]?$" if rule.pattern is None else "loadcap"
    return rule.kind in ("allow", None) and misses(rule, new, old) and not re.search(ours, str(text))


def changed(command, new):
    """The commands of a line that are others in the new line: the heavy ones."""
    return [c for c, n in zip(parse(command), parse(new)) if c.words and command[c.start:c.end] != new[n.start:n.end]]


def _rule_words(text, tool="Bash"):
    """`xcodebuild -scheme "My App"` in a rule: without the quotes, as parse() gives the words of a command."""
    if re.search("[\"']" if tool == "PowerShell" else r"[\"'\\]", text):
        import shlex
        words = shlex.shlex(text, posix=True)
        words.whitespace_split, words.commenters = True, ""
        if tool == "PowerShell":
            words.escape = ""               # (a backslash is one in a path)
        try:
            return list(words)
        except ValueError:
            pass                            # (a quote that is not closed)
    return text.split()


# Where an administrator sets rules
MANAGED = {"claude": ["/etc/claude-code", "/Library/Application Support/ClaudeCode"], "codex": ["/etc/codex"]}
if sys.platform == "darwin":                # (what a device management profile sets: for the computer, and for the user)
    MANAGED["profile"] = ["/Library/Managed Preferences/%scom.anthropic.claudecode.plist" % d for d in ("", os.environ.get("USER", "") + "/")]
if os.name == "nt":
    MANAGED = {"claude": [os.path.join(os.environ.get("ProgramFiles", "C:\\Program Files"), "ClaudeCode")],
               "codex": [os.path.join(os.environ.get("ProgramData", "C:\\ProgramData"), "OpenAI", "Codex")]}


def _claude_rules(cwd, queued=False, tool="Bash"):
    """The words of each rule for a shell command. queued: instead the rules that name loadcap."""
    import glob
    base = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    files = [os.path.join(base, n) for n in ("settings.json", "remote-settings.json")]          # (the second from Anthropic's server)
    for d in MANAGED["claude"]:
        files += [os.path.join(d, "managed-settings.json")] + glob.glob(os.path.join(glob.escape(d), "managed-settings.d", "*.json"))
    home = os.path.realpath(os.path.expanduser("~"))
    for d in _rule_dirs(cwd) + [d for d in _session or [cwd] if os.path.realpath(d) == home]:       # (a session in the home folder)
        files += [os.path.join(d, ".claude", n) for n in ("settings.json", "settings.local.json")]
    # (in a Git worktree Claude Code has the second in the main checkout, "Yes, and don't ask again" too)
    files += [os.path.join(d, ".claude", "settings.local.json") for d in dict.fromkeys(map(_repository, _session or [cwd]))
              if os.path.realpath(d) != home]
    sandboxed, outside, found = False, [], []
    for path in dict.fromkeys(files):
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                found.append((path, json.load(f)))
    for path in [p for p in MANAGED.get("profile", ()) if os.path.isfile(p)]:
        import plistlib
        with open(path, "rb") as f:
            found.append((path, plistlib.load(f)))
    for path, settings in found + [s for more in _more for s in more()]:
        if tool == "Bash" and not queued and {"policyHelper", "policyHelpers"} & set(settings):
            yield Rule([None]).found("policyHelper", "ask", path)       # (a program of the administrator says the rules: any command)
        perms, sandbox = settings.get("permissions") or {}, settings.get("sandbox") or {}
        sandboxed = sandboxed or sandbox.get("enabled") is True
        outside += [(r, path) for r in sandbox.get("excludedCommands") or []]
        for kind in ("allow", "ask", "deny"):
            for r in perms.get(kind) or []:
                m = re.match(tool + r"\((.*)\)$", r, re.S)
                if not m:
                    continue
                text = re.sub(r"\\([()\\])", r"\1", m.group(1))         # (`\(` in a rule is a bracket: so "don't ask again" saves it)
                text = text[:-2] if text.endswith(":*") else text
                rule = Rule(_rule_words(text, tool)).found(r, kind, path)
                if (behind_loadcap(rule) is not None) == queued:
                    rule.line = text
                    yield rule
    # A command that runs outside the sandbox (`docker *`) would be inside it behind `loadcap run`
    for r, path in outside if sandboxed and not queued else []:
        if behind_loadcap(r.split()) is None:
            yield Rule(_rule_words(r[:-2] if r.endswith(":*") else r)).found(r, "sandbox", path)


def _codex_patterns(text):
    """(words, how they are written, decision) of each prefix_rule() in a Codex rule file, which is Starlark, so Python can read it.
    What only running it would tell is None (any word), or [None] (any command) for the words."""
    import ast

    def literal(node):
        try:
            v = ast.literal_eval(node)
        except (ValueError, TypeError):
            return None
        return v if isinstance(v, (str, list, tuple)) else None

    def value(node):
        return names.get(node.id) if isinstance(node, ast.Name) else literal(node)

    def written(node):
        return " ".join((ast.get_source_segment(text, node) or "").split())
    try:
        nodes = list(ast.walk(ast.parse(text)))
    except (SyntaxError, ValueError):
        return [([None], "prefix_rule(...)", None)]
    bound = [n.arg for n in nodes if isinstance(n, ast.arg)]
    bound += [n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)]
    names = {n.targets[0].id: literal(n.value) for n in nodes
             if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name) and bound.count(n.targets[0].id) == 1}
    calls = [n for n in nodes if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "prefix_rule"]
    inside = {id(n) for call in calls for n in ast.walk(call)}
    for n in nodes:                         # (`HEAVY.append("cargo")`, `MORE = HEAVY`: that list may have more words by then)
        if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load) and id(n) not in inside and not isinstance(names.get(n.id), str):
            names.pop(n.id, None)
    out = []
    for call in calls:
        given = dict(zip(("pattern", "decision"), call.args), **{k.arg: k.value for k in call.keywords if k.arg})
        node, words = given.get("pattern"), None
        if isinstance(node, (ast.List, ast.Tuple)) and not any(isinstance(e, ast.Starred) for e in node.elts):
            words = [value(e) for e in node.elts]
        elif isinstance(node, ast.Name):
            words = value(node)
        known = isinstance(words, (list, tuple))
        shown = written(node) if isinstance(node, ast.List) else json.dumps(words, ensure_ascii=False)
        out.append((list(words), shown, value(given.get("decision"))) if known else ([None], written(call), None))
    if sum(getattr(n, "id", "") == "prefix_rule" for n in nodes) > len(calls):      # (`deny = prefix_rule`: called by another name)
        out.append(([None], "prefix_rule(...)", None))
    return out


def _codex_rules(cwd, queued=False):          # (all of them: has_rule() compares whole words from the start)
    import glob
    base = os.environ.get("CODEX_HOME") or os.path.join(os.path.expanduser("~"), ".codex")
    # (kind "ask" for a rule that could name any command, whatever it decides: `loadcap doctor` is to name it)
    for d in MANAGED["codex"]:
        path = os.path.join(d, "requirements.toml")
        if os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                if "prefix_rules" in f.read():      # (Python 3.9 can't read TOML)
                    yield Rule([None]).found("prefix_rules", "ask", path)
    for d in [base] + MANAGED["codex"] + [os.path.join(p, ".codex") for p in _rule_dirs(cwd)]:
        for path in glob.glob(os.path.join(glob.escape(d), "rules", "*.rules")):
            patterns = _codex_patterns(read_text(path))
            for words, text, decision in patterns:
                decision = "prompt" if words == [None] else str(decision)
                kind = {"forbidden": "deny", "prompt": "ask"}.get(decision, "allow")
                rule = Rule(words).found(text, kind, path)
                # (["/bin/zsh", "-lc", "cargo build > log"]: so Codex saves "don't ask again" for a line that it can't take apart)
                rule.line = rule[2] if len(rule) == 3 and rule[1] in ("-lc", "-c") and isinstance(rule[2], str) else None
                yield rule


def _lower(word, first):
    """A word of a rule on Windows, where `Cargo.EXE` is cargo and `./x` is `.\\x`. (Codex: also a list of words, one of which it
    is, or None)"""
    if isinstance(word, (list, tuple)):
        return [_lower(w, first) for w in word]
    word = word and word.lower()
    return re.sub(r"\.(exe|com|bat|cmd)$", "", word.replace("/", "\\")) if first and word else word


def windows_names(program):
    """How a rule may name the program that a command names so, in the form that _lower() gives a rule. `.\\bin\\X.bat`: x, .\\bin\\x and
    bin\\x, and with .bat too, for a rule such as `.\\bin\\x.bat*`. (`x` alone comes from the PATH: a rule for `.\\x` is for another one.)"""
    word = program.lower().replace("/", "\\")
    ways = [word.rpartition("\\")[2], word]
    if "\\" in word and not re.match(r"\\|[a-z]:", word):
        bare = re.sub(r"^(\.\\+)+", "", word)
        ways += [bare, ".\\" + bare]
    return list(dict.fromkeys(way for w in ways for way in (_lower(w, True), w)))


def _on_windows(rules):
    return lambda cwd, queued=False: (Rule(_lower(w, n == 0) for n, w in enumerate(rule)) for rule in rules(cwd, queued))


# (gemini.py adds its own)
RULES = {"codex": _codex_rules, "claude": _claude_rules, "codex-windows": _on_windows(_codex_rules),
         "claude-windows": _on_windows(lambda cwd, queued: _claude_rules(cwd, queued, "PowerShell"))}


def rules_for(agent, cwd, *spellings, texts=()):
    """The permission rules of the user that name this command. With one it stays as it is: behind `loadcap run`
    a deny rule would no longer match, an allow rule would turn into a prompt (Claude Code), and a command
    allowed outside the sandbox would run inside it (both). texts: the command as it is written, for rules with a pattern."""
    for rule in RULES[agent](cwd or "/"):
        if rule == ["*"] or not (rule or rule.pattern):
            continue
        if rule.pattern and any(fits(rule.pattern, t) for t in list(texts) + [" ".join(s) for s in spellings]):
            yield rule
            continue
        if not rule:                        # (a regular expression has no words)
            continue
        if isinstance(rule[0], str) and "*" in rule[0]:         # `Bash(*docker*)`, `Bash(dock*)`
            head = rule[0].partition("*")[0]
            if any((not ASSIGN.match(s[0]) and os.path.basename(s[0]) in " ".join(rule)) or (head and s[0].startswith(head))
                   for s in spellings if s):
                yield rule
        elif any(s and _same_prefix(rule, s) for s in spellings):
            yield rule


def _names(word, quoted=False):
    """How a word of a command or a rule can be meant: with the home folder put in, a program without its folder. quoted: also what is in a quote."""
    ways = {w for way in (word, with_home(word), os.path.expanduser(word)) for w in [way] + (way.split() if quoted else [])}
    return {re.sub(r"\.exe$", "", w.lower()) for way in ways for w in (way, re.split(r"[/\\]", way)[-1]) if w}


def _heads(r):
    """How a word of a rule begins, up to a `*`, in each way that it can be written."""
    head = r.partition("*")[0]
    return [h.lower() for h in (head, with_home(head), os.path.expanduser(head))]


def _like(r, names):
    """Can this word of a rule be the word with these names? r: None is any, a list one of several, `b*` how it begins."""
    if r is None or isinstance(r, (list, tuple)):
        return r is None or any(_like(x, names) for x in r)
    return any(n.startswith(h) for h in _heads(r) for n in names) if "*" in r else bool(_names(r) & names)


def may_mean(rule, words):
    """Could a deny or ask rule mean this command, however the agent reads the two? words: of shell_line.py. rules_for() finds the rules that
    surely do; but each agent knows other ways to write the same command, Claude Code puts in the values of variables, and a rule that is missed
    is one that the hook gets around. So it is the other way round here: no only where a word of the rule isn't in the command at all, or, when a
    variable in it could have that word, where another one stands in front of the variable. (`npm publish` is none for `npm run build`.)"""
    words = [w for w in words if w.text]    # (an empty one is none for Claude Code either)
    names, text = [_names(w.text, True) for w in words], rule.pattern if rule.line is None else rule.line
    parts = [list(rule)]
    if isinstance(text, str):               # (`cd web && cargo build > log`: in Claude Code also each command in it)
        text = re.sub(r"\d*[<>]+&?\s*\S*", " ", text.replace(":*", " *"))
        parts = [_rule_words(t) for t in [text] + (re.split(r"[;&|\n]+", text) if rule.line else [])]
    for part in parts:
        if not part or part == ["*"]:
            continue
        inside = [c.lower() for r in part if isinstance(r, str) for c in r.split("*")[1:]]          # (`c*ld`: the `ld`)
        if all(any(_like(r, n) for n in names) for r in part) and all(any(c in w for n in names for w in n) for c in inside):
            return True
        while part and isinstance(part[0], str) and ASSIGN.match(part[0]):
            part = part[1:]
        # (one that begins with a `*` fits the new line too)
        if not part or all(w.static for w in words) or isinstance(part[0], str) and part[0][:1] == "*":
            continue
        for i in range(len(words)):
            for n, r in enumerate(part[:len(words) - i]):
                if n and not words[i + n].static:
                    front = re.match(r"[^$*?\[{~=]*", words[i + n].text).group().lower()        # (`make -j$(nproc)` isn't `make deploy`)
                    if not isinstance(r, str) or any(h.startswith(front) or "*" in r and front.startswith(h) for h in _heads(r)):
                        return True
                    break
                if not _like(r, names[i + n]):
                    break
                if isinstance(r, str) and "*" in r:
                    return True
            else:
                if len(part) <= len(words) - i:         # (`CI=1 cargo build`, and the command is `CI=$X cargo build`)
                    return True
    return False


def has_rule(agent, cwd, *spellings):
    return any(True for _ in rules_for(agent, cwd, *spellings))
