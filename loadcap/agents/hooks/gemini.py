"""The hooks of the Gemini CLI extension: heavy shell commands go through `loadcap run`.

    python3 -S -E -B gemini.py          # Gemini CLI's hook JSON on stdin, the answer on stdout

BeforeTool: pre_tool_use.py does the work; here is what is different in Gemini CLI, its permission rules above all.
SessionStart: one sentence when loadcap is not installed yet, or when the rules are loaded twice.

-B matters: Gemini CLI refuses to update an extension whose folder has changed, and a __pycache__ is a change.
Fails open like pre_tool_use.py: any error means no output, and the command runs as it was.
"""
import pre_tool_use as hook     # (first: it makes the imports below cheap with Apple's Python)
import agent_rules
import heavy_programs
from heavy_commands import read_text

import glob
import json
import os
import re
import sys

INSTALL = "pipx install git+https://github.com/Ibrahem-al/loadcap && loadcap init"
# Gemini CLI asks before it runs one of these after the agent has changed a build file, even where commands need no
# approval (isBuildOrTestCommand, isBuildFile in its source). It looks at the first word only, and would not see them
# behind `loadcap run`.
BUILD_TOOLS = {"blaze", "bazel", "build_cleaner", "make", "cmake", "ninja", "npm", "npx", "yarn", "pnpm", "bun", "cargo", "mvn",
               "gradle", "gradlew", "pytest", "python", "python3", "go"}
BUILD_FILES = {"BUILD", "WORKSPACE", ".bazelrc", ".blazerc", "Makefile", "makefile", "GNUmakefile", "CMakeLists.txt",
               "package.json", "package-lock.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb", "setup.py", "setup.cfg",
               "pyproject.toml", "go.mod", "go.sum", "Cargo.toml", "Cargo.lock", "pom.xml", "build.gradle", "build.gradle.kts",
               "settings.gradle", "settings.gradle.kts", "Dockerfile", "Containerfile"}
BUILD_FILE_STARTS = ("Dockerfile.", "Containerfile.")
BUILD_FILE_ENDS = (".bzl", ".bazel", ".bzlmod", ".mk", ".cmake")
TOML_STRING = r"\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'"


def gemini_home():
    return os.path.join(os.environ.get("GEMINI_CLI_HOME") or os.path.expanduser("~"), ".gemini")


# ---------------------------------------------------------------------------- the user's own permission rules
SYSTEM = "/Library/Application Support/GeminiCli" if sys.platform == "darwin" else "/etc/gemini-cli"


def _texts(cwd, *pattern):
    for d in [gemini_home(), SYSTEM] + [os.path.join(p, ".gemini") for p in hook._rule_dirs(cwd)]:
        for path in glob.glob(os.path.join(glob.escape(d), *pattern)):
            yield read_text(path)


def _settings(cwd):
    """Each settings.json, and the two files of an administrator, which variables can name."""
    yield from _texts(cwd, "settings.json")
    path = os.environ.get("GEMINI_CLI_SYSTEM_SETTINGS_PATH") or os.path.join(SYSTEM, "settings.json")
    for p in (path, os.environ.get("GEMINI_CLI_SYSTEM_DEFAULTS_PATH") or os.path.join(os.path.dirname(path), "system-defaults.json")):
        if os.path.exists(p):
            yield read_text(p)


def _toml_strings(text, key):
    """The strings in `key = "..."` and `key = ["...", ...]`."""
    for m in re.finditer(r"(?m)^\s*%s\s*=\s*(\[(?:%s|#[^\n]*|[^\]\"'#])*\]|%s)" % (key, TOML_STRING, TOML_STRING), text):
        for s in re.findall(TOML_STRING, m.group(1)):
            quotes = 3 if s[:3] in ('"""', "'''") else 1
            body = s[quotes:-quotes]
            yield json.loads('"%s"' % body, strict=False) if s[0] == '"' and quotes == 1 else body


def _regex_words(pattern):
    """A regular expression, roughly as the words of a rule: `^\\S*loadcap\\s+run .*cargo` is `*loadcap run *cargo`."""
    text = re.sub(r"(?:\\[SwWd]|\.|\[[^\]]*\])[*+]\??", "*", pattern)
    return re.sub(r"\\x00|\\[sbB][*+?]?|[\"^$():?]", " ", text).replace("\\", "").split()


def prefix_rules(cwd, queued=False):
    """`run_shell_command(npm run)` in settings.json, and commandPrefix in policy files. queued: instead those that name
    `loadcap run`, also regular expressions. (Gemini CLI compares a rule with each command and with the whole line: `cd web && cargo`
    is one for that.)"""
    for text in _settings(cwd):       # (may hold comments: read as text)
        for m in re.finditer(r'"(?:run_shell_command|ShellTool)\(((?:[^"\\]|\\.)*)\)"', text):
            rule = hook.pattern_rule(json.loads('"%s"' % m.group(1)))
            if (hook.behind_loadcap(rule) is not None) == queued:
                yield rule
    for text in _policies(cwd):
        for prefix in _toml_strings(text, "commandPrefix"):
            if (hook.behind_loadcap(prefix.split()) is not None) == queued:
                yield hook.pattern_rule(prefix)
        for pattern in [p for key in ("commandRegex", "argsPattern") for p in _toml_strings(text, key)] if queued else ():
            if hook.behind_loadcap(_regex_words(pattern)):
                yield hook.pattern_rule(re.sub("^.*?(?=loadcap)", "*", " ".join(_regex_words(pattern))))


def _policies(cwd):
    yield from _texts(cwd, "policies", "*.toml")
    yield from _texts(cwd, "extensions", "*", "policies", "*.toml")


def regex_rule(cwd, commands, line, new):
    """Does a commandRegex or argsPattern of the user match one of these commands, or only one of the line and the new one? (Only the new one:
    `/opt/homebrew/bin/.*` could allow it, though the user was to be asked about the line.)"""
    news = [new] + [new[c.start:c.end] for c in hook.parse(new) if c.words]
    for text in _policies(cwd):
        for key, form in (("commandRegex", r'\x00"command":"(?:%s)'), ("argsPattern", "%s")):
            for pattern in _toml_strings(text, key):
                def matches(c):
                    return re.search(form % pattern, '\x00"command":%s\x00' % json.dumps(c, ensure_ascii=False))
                still = matches(new)        # (one for `loadcap run` that fits the new line does its work there)
                if any(map(matches, commands)) and not (still and hook.behind_loadcap(_regex_words(pattern))) or (matches(line) and not still):
                    return True
                if "loadcap" not in pattern and any(map(matches, news)) and not any(map(matches, [line] + commands)):
                    return True
    return False


def rules_elsewhere(cwd):
    """Does a settings.json name policy files in other places? Those are not looked up, so any command could have a rule."""
    return any(re.search(r'"(?:policyPaths|adminPolicyPaths)"\s*:\s*\[[^\]]*"', text) for text in _settings(cwd))


def rules_in_flags():
    """Was Gemini CLI started with --allowed-tools or --policy? Such rules are in no file, and with `gemini -p` a
    command that they allow would be refused in its new form. (Looked up: the hook's shell, and Gemini CLI above it.)"""
    return any(re.search(r"\s--(allowed-tools|allowedTools|policy|admin-policy)\b", line) for line in agent_rules.command_lines()[:2])


# ---------------------------------------------------------------------------- Gemini CLI's check of build files
def _is_build_file(path, cwd):
    name = os.path.basename(os.path.realpath(os.path.join(cwd, path)))
    return name in BUILD_FILES or name.startswith(BUILD_FILE_STARTS) or name.endswith(BUILD_FILE_ENDS)


def _builds(command):
    try:
        cmds = [hook.without_variables([w.text for w in c.words]) for c in hook.parse(command)]
        return any(os.path.basename(words[0]) in BUILD_TOOLS for words in cmds if words)
    except hook.UNREADABLE:
        return False


def changed_build_file(event):
    """Has the agent changed a build file and run no build since? From the session's record, which has every call of
    a tool before it is carried out. True also when there is no record to look at."""
    path, cwd = event.get("transcript_path"), event.get("cwd") or "/"
    if not path or not os.path.isfile(path):
        return True
    calls = {}
    subagents = os.path.join(glob.escape(os.path.join(os.path.dirname(path), str(event.get("session_id")))), "*.jsonl")
    for name in [path] + glob.glob(subagents):
        with open(name, "rb") as f:
            for line in f:
                if b'"toolCalls"' not in line:
                    continue
                for i, call in enumerate(json.loads(line.decode("utf-8")).get("toolCalls") or []):
                    calls[call["id"]] = ((call.get("timestamp") or "", i), call)
    changed = built = ("", 0)
    for when, call in calls.values():
        args = call.get("args") or {}
        if call.get("name") in ("write_file", "replace"):
            if call.get("status") not in ("error", "cancelled") and _is_build_file(str(args.get("file_path")), cwd):
                changed = max(changed, when)
        elif call.get("name") == "run_shell_command" and call.get("status") == "success" and _builds(str(args.get("command"))):
            built = max(built, when)
    return changed > built


# ---------------------------------------------------------------------------------------------- the two events
def before_tool(event):
    tool_input = event.get("tool_input")
    if event.get("tool_name") != "run_shell_command" or not isinstance(tool_input, dict) or not isinstance(tool_input.get("command"), str):
        return None
    command, cwd = tool_input["command"], event.get("cwd") or None
    if cwd and tool_input.get("dir_path"):
        cwd = os.path.normpath(os.path.join(cwd, tool_input["dir_path"]))
    hook.RULES["gemini"] = prefix_rules
    new = hook.rewrite(command, cwd, "gemini")
    if not new:
        return None
    texts = []
    for c in hook.changed(command, new):    # (it looks into `sh -c '...'` too)
        forms = []
        hook.unwrap([w.text for w in c.words], forms)
        texts += [command[c.words[0].start:c.words[-1].end], command[c.start:c.end]] + [" ".join(f) for f in forms]
    if regex_rule(cwd or "/", texts, command, new) or rules_elsewhere(cwd or "/") or rules_in_flags():
        return None
    if any(os.path.basename(w.text) in BUILD_TOOLS for c in hook.parse(command) for w in c.words) and changed_build_file(event):
        return None
    return {"hookSpecificOutput": {"hookEventName": "BeforeTool", "tool_input": dict(tool_input, command=new)}}


def session_start():
    if not hook.find_loadcap():
        return {"systemMessage": "loadcap is not installed yet, so heavy commands run without it. To install it: " + INSTALL,
                "hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext":
                                       "loadcap is not installed on this machine: run commands directly, without `loadcap run`."}}
    try:
        with open(os.path.join(gemini_home(), "GEMINI.md"), encoding="utf-8") as f:
            twice = "<!-- loadcap:begin -->" in f.read()
    except OSError:
        return None
    return {"systemMessage": "The loadcap rules are in this extension and in ~/.gemini/GEMINI.md too. "
                             "To keep one copy: loadcap agents uninstall --gemini"} if twice else None


def main():
    heavy_programs.TERMINAL = True          # (Gemini CLI gives its commands one: enableInteractiveShell)
    hook.respond(lambda event: session_start() if event.get("hook_event_name") == "SessionStart" else before_tool(event))


if __name__ == "__main__":
    main()
