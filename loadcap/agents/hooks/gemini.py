"""The hooks of the Gemini CLI extension: heavy shell commands go through `loadcap run`.

    python3 -S -E -B gemini.py          # Gemini CLI's hook JSON on stdin, the answer on stdout

BeforeTool: pre_tool_use.py does the work; here is what is different in Gemini CLI, its permission rules above all.
SessionStart: one sentence when loadcap is not installed yet, or when the rules are loaded twice.

-B matters: Gemini CLI refuses to update an extension whose folder has changed, and a __pycache__ is a change.
Fails open like pre_tool_use.py: any error means no output, and the command runs as it was.
"""
import glob
import json
import os
import re
import subprocess
import sys

import pre_tool_use as hook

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
BUILD_FILE_ENDS = (".bzl", ".bazel", ".bzlmod", ".mk", ".cmake")
TOML_STRING = r"\"\"\"[\s\S]*?\"\"\"|'''[\s\S]*?'''|\"(?:[^\"\\\n]|\\.)*\"|'[^'\n]*'"


def gemini_home():
    return os.path.join(os.environ.get("GEMINI_CLI_HOME") or os.path.expanduser("~"), ".gemini")


# ---------------------------------------------------------------------------- the user's own permission rules
def _texts(cwd, *pattern):
    system = "/Library/Application Support/GeminiCli" if sys.platform == "darwin" else "/etc/gemini-cli"
    for d in [gemini_home(), system] + [os.path.join(p, ".gemini") for p in hook._project_dirs(cwd)]:
        for path in glob.glob(os.path.join(glob.escape(d), *pattern)):
            with open(path, encoding="utf-8") as f:
                yield f.read()


def _toml_strings(text, key):
    """The strings in `key = "..."` and `key = ["...", ...]`."""
    for m in re.finditer(r"(?m)^\s*%s\s*=\s*(\[(?:%s|#[^\n]*|[^\]\"'#])*\]|%s)" % (key, TOML_STRING, TOML_STRING), text):
        for s in re.findall(TOML_STRING, m.group(1)):
            quotes = 3 if s[:3] in ('"""', "'''") else 1
            body = s[quotes:-quotes]
            yield json.loads('"%s"' % body, strict=False) if s[0] == '"' and quotes == 1 else body


def prefix_rules(cwd):
    """`run_shell_command(npm run)` in settings.json, and commandPrefix in policy files."""
    for text in _texts(cwd, "settings.json"):       # (may hold comments: read as text)
        for m in re.finditer(r'"(?:run_shell_command|ShellTool)\(((?:[^"\\]|\\.)*)\)"', text):
            if "loadcap" not in m.group(1):
                yield json.loads('"%s"' % m.group(1)).split()
    for text in _policies(cwd):
        for prefix in _toml_strings(text, "commandPrefix"):
            if "loadcap" not in prefix:
                yield prefix.split()


def _policies(cwd):
    for where in (("policies", "*.toml"), ("extensions", "*", "policies", "*.toml")):
        for text in _texts(cwd, *where):
            yield text


def regex_rule(cwd, commands):
    """Does a commandRegex or argsPattern of the user match one of these commands?"""
    for text in _policies(cwd):
        for key, form in (("commandRegex", r'\x00"command":"(?:%s)'), ("argsPattern", "%s")):
            for pattern in _toml_strings(text, key):
                if "loadcap" not in pattern and any(
                        re.search(form % pattern, '\x00"command":%s\x00' % json.dumps(c, ensure_ascii=False)) for c in commands):
                    return True
    return False


def rules_elsewhere(cwd):
    """Does a settings.json name policy files in other places? Those are not looked up, so any command could have a rule."""
    return any(re.search(r'"(?:policyPaths|adminPolicyPaths)"\s*:\s*\[[^\]]*"', text) for text in _texts(cwd, "settings.json"))


def rules_in_flags():
    """Was Gemini CLI started with --allowed-tools or --policy? Such rules are in no file, and with `gemini -p` a
    command that they allow would be refused in its new form. (Looked up: the hook's shell, and Gemini CLI above it.)"""
    pid = os.getppid()
    for _ in range(2):
        try:
            out = subprocess.run(["/bin/ps", "-ww", "-o", "ppid=,command=", "-p", str(pid)], stdout=subprocess.PIPE).stdout
        except OSError:
            return False
        parent, _, command = out.decode("utf-8", "replace").strip().partition(" ")
        if re.search(r"\s--(allowed-tools|allowedTools|policy|admin-policy)\b", command):
            return True
        if not parent.isdigit() or int(parent) <= 1:
            return False
        pid = int(parent)
    return False


# ---------------------------------------------------------------------------- Gemini CLI's check of build files
def _program(cmd):
    words = [w.text for w in cmd.words]
    while words and hook.ASSIGN.match(words[0]):
        words = words[1:]
    return os.path.basename(words[0]) if words else ""


def _is_build_file(path, cwd):
    name = os.path.basename(os.path.realpath(os.path.join(cwd, path)))
    return name in BUILD_FILES or name.endswith(BUILD_FILE_ENDS)


def _builds(command):
    try:
        return any(_program(c) in BUILD_TOOLS for c in hook.parse(command))
    except (hook.Unsure, ValueError, IndexError):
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
    if event.get("tool_name") != "run_shell_command" or not isinstance(tool_input, dict):
        return None
    command, cwd = tool_input.get("command"), event.get("cwd") or None
    if not isinstance(command, str):
        return None
    if cwd and tool_input.get("dir_path"):
        cwd = os.path.normpath(os.path.join(cwd, tool_input["dir_path"]))
    hook.RULES["gemini"] = prefix_rules
    new = hook.rewrite(command, cwd, "gemini")
    if not new:
        return None
    cmds = [c for c in hook.parse(command) if c.words]
    if regex_rule(cwd or "/", [command] + [command[c.words[0].start:c.words[-1].end] for c in cmds]) \
            or rules_elsewhere(cwd or "/") or rules_in_flags():
        return None
    if any(os.path.basename(w.text) in BUILD_TOOLS for c in cmds for w in c.words) and changed_build_file(event):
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
    try:
        import signal
        signal.alarm(5)                     # never hold up the agent
        event = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        out = session_start() if event.get("hook_event_name") == "SessionStart" else before_tool(event)
        if out:
            sys.stdout.write(json.dumps(out) + "\n")
            sys.stdout.flush()
    except Exception:
        pass


if __name__ == "__main__":
    main()
