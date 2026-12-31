"""The hook's reader of PowerShell lines (loadcap/agents/hooks/powershell_line.py), everywhere. That a changed line does the
same in a real PowerShell is in test_powershell_real.py."""
import json
import os
import re
import socket
import shutil
import subprocess
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "loadcap", "agents", "hooks"))
import git_bash  # noqa: E402
import powershell_line as ps  # noqa: E402
import pre_tool_use as hook  # noqa: E402
from hook_tools import agree, program, put  # noqa: E402

EXE = "C:\\Users\\me\\.local\\bin\\loadcap.exe"
SETTINGS = {"max_cpu_cores": None, "max_ram_gb": None, "ram_headroom_gb": 2, "backends": {"mac": True}}


@pytest.mark.parametrize("windows, url, error, waits", [(True, "", ConnectionRefusedError, 0.1), (True, "http://192.0.2.1:80", socket.timeout, 3.0),
                                                        (False, "", socket.timeout, 3.0)])
def test_a_heavy_command_does_not_wait_while_loadcap_is_off(monkeypatch, windows, url, error, waits):
    """Windows needs 2 s to say that nobody listens on a port of this machine; a program that does listen is reached at once."""
    asked = []

    def nobody(_address, timeout):
        asked.append(timeout)
        raise socket.timeout()
    monkeypatch.setattr(hook, "WINDOWS", windows)
    monkeypatch.setattr(socket, "create_connection", nobody)
    monkeypatch.setenv("LOADCAP_URL", url)
    with pytest.raises(OSError) as e:
        hook.coordinator_settings()
    assert e.type is error and asked == [waits]


@pytest.fixture
def pc(tmp_path, home, monkeypatch):
    """A folder of programs, as a Windows PATH has them, and a project."""
    tools, project = tmp_path / "tools", tmp_path / "project"
    for d in (tools, project, project / "web"):
        d.mkdir()
    for n in ("cargo.exe", "dotnet.exe", "cmake.exe", "git.exe", "npm.ps1", "npm.cmd", "npx.ps1", "npx.cmd", "mvn.cmd", "docker.exe",
              "ninja.ps1", "conda.exe", "Cargo.EXE"):       # (the last one is a second file only where upper and lower case differ)
        (tools / n).write_text("")
    (project / "gradlew.bat").write_text("")
    (project / "web" / "package.json").write_text(json.dumps({"scripts": {"build": "next build", "lint": "eslint ."}}))
    monkeypatch.setenv("PATH", str(tools))
    monkeypatch.setenv("PATHEXT", ".COM;.EXE;.BAT;.CMD")
    monkeypatch.setattr(ps, "is_seven", lambda: False)
    monkeypatch.setattr(hook, "find_loadcap", lambda: EXE)
    monkeypatch.setattr(hook, "coordinator_settings", lambda: SETTINGS)
    monkeypatch.setattr(hook, "lease_size", lambda cpu, ram, st: (4, 3.5))
    return project


def change(line, pc, folder="web"):
    """The changed line with `loadcap run ... --` as RUN (or RUN-q); None: left alone."""
    try:
        new = ps.rewrite(line, str(pc / folder), hook, env={})
    except ps.Unsure:
        return None
    if new is None:
        return None
    return re.sub(re.escape(EXE) + r" run (-q )?(--)?", lambda m: "RUN-q"[:5 if m.group(1) else 3] + ("" if m.group(2) else "-nodash "), new)


@pytest.mark.parametrize("line, want", [
    ("npm run build", "RUN npm run build"),
    ("cargo build --release", "RUN cargo build --release"),
    ("Cargo.EXE build", "RUN Cargo.EXE build"),
    ("cd ..\\web; npm run build", "cd ..\\web; RUN npm run build"),
    ("git status; cargo test\r\ngit diff --stat", "git status; RUN cargo test\r\ngit diff --stat"),
    ("cargo build | Select-Object -Last 20", "RUN-q cargo build | Select-Object -Last 20"),
    ("cargo build 2>$null", "RUN-q cargo build 2>$null"),
    ("cargo build > out.txt; Get-Content out.txt", "RUN-q cargo build > out.txt; Get-Content out.txt"),
    ("dotnet build /p:Configuration=Release 'My App.csproj'", "RUN dotnet build /p:Configuration=Release 'My App.csproj'"),
    ('cmake --build "out dir" --config Release -j 8', 'RUN cmake --build "out dir" --config Release -j 8'),
    ("..\\gradlew.bat assembleDebug", "RUN ..\\gradlew.bat assembleDebug"),
    ("npx next build", "RUN npx next build"),
    ("cargo build;", "RUN cargo build;"),
    ("cargo build; npm run build", "RUN cargo build; RUN npm run build"),
    ("cargo build | cargo test", "cargo build | RUN-q cargo test"),     # (never two: each could wait for the other)
    # what agents write around a build
    ("$env:CI = '1'; npm run build", "$env:CI = '1'; RUN npm run build"),
    ("$env:CI=1; $env:RUSTFLAGS=\"-D warnings\"; cargo test", "$env:CI=1; $env:RUSTFLAGS=\"-D warnings\"; RUN cargo test"),
    ("& cargo build", "& RUN cargo build"),
    ("cd ..; & \"HERE\\cargo.exe\" build --release", "cd ..; & RUN \"HERE\\cargo.exe\" build --release"),
    ("cargo build # why, and what (else)", "RUN cargo build # why, and what (else)"),
    ("cargo build; echo \"exit code: $LASTEXITCODE\"", "RUN cargo build; echo \"exit code: $LASTEXITCODE\""),
    ("cargo build; Write-Host $LASTEXITCODE", "RUN cargo build; Write-Host $LASTEXITCODE"),
    ("cargo build; exit $LASTEXITCODE", "RUN cargo build; exit $LASTEXITCODE"), ("cargo build; exit", "RUN cargo build; exit"),
    ("cargo build; if ($?) { cargo test }", "RUN cargo build; if ($?) { RUN cargo test }"),
    ("cargo build; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; cargo test", "RUN cargo build; if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }; RUN cargo test"),
    ("cd ..\\web; if ($?) { npm run build }", "cd ..\\web; if ($?) { RUN npm run build }"),
    ("cargo build; if (-not $?) { echo no; exit 1 } else { cd ../web; npm run build }", "RUN cargo build; if (-not $?) { echo no; exit 1 } else { cd ../web; RUN npm run build }"),
    # PowerShell would cut these in two behind our --
    ("dotnet publish -p:Configuration=Release", "RUN-nodash dotnet publish -p:Configuration=Release"),
    ("dotnet build -v:q | Out-String", "RUN-q-nodash dotnet build -v:q | Out-String"),
    # Windows PowerShell: only its message about the program differs
    ("cargo build 2>&1 | Select-Object -Last 20", "RUN-q cargo build 2>&1 | Select-Object -Last 20"),
    ("npx next build --profile=yes", "RUN npx next build --profile=yes"),
])
def test_heavy_commands_get_the_prefix_and_nothing_else_changes(pc, line, want):
    here = str(pc.parent / "tools").replace("/", "\\")
    if "HERE" in line and os.name != "nt":
        here = "../tools"
    assert change(line.replace("HERE", here), pc) == want.replace("HERE", here)


@pytest.mark.parametrize("line", [
    # not heavy, or not there
    "npm run lint", "git status", "cargo --version", "make -j8", "Get-ChildItem", "",
    # another language than plain words
    "& 'C:\\x\\cargo.exe' build", ". .\\env.ps1; cargo build", "cargo build $args", ". cargo build", "& $x build", "&", "&& & cargo build", "& ; cargo build",
    # these variables change which program it is, or what happens to loadcap itself
    "$env:PATH = 'C:\\x'; cargo build", "$env:Path=\"C:\\x\"; cargo build", "$env:PYTHONPATH = 'src'; cargo build", "$env:LOADCAP_URL='x'; cargo build",
    "$env:CI = $true; cargo build", "$env:CI = \"$x\"; cargo build", "$env:CI = '1' + 'x'; cargo build", "$env:CI; cargo build", "$env:CI += '1'; cargo build",
    "$CI = '1'; cargo build", "cargo build $env:X", "cargo build | $env:CI = '1'",
    # an `if` about anything else, or one that isn't whole
    "if (Test-Path x) { cargo build }", "if ($?) { cargo build", "if ($?) cargo build", "cargo build }", "if ($?) { cargo build } | Out-String", "if ($?) { cargo build } cargo test",
    "if ($?) { if ($?) { cargo build } }", "if ($?) { cargo build } elseif ($?) { x }", "if ($?) { cargo build } else { echo x } else { echo y }", "if ($?) { cargo build | }",
    "cd ..; if ($?) { cd web }; npm run build", "cargo build; exit $x", "cargo build $LASTEXITCODE", "cargo build; echo \"$x\"",
    "cargo build (Get-Location)", "cargo build @flags", "if ($true) { cargo build }", "cargo build --% x", "cargo `\n build",
    "cargo build &", "Start-Process cargo build", "\"cargo\" build", "cargo build \"$x\"", "cargo build \"a`tb\"",
    "cargo build 'a", "cargo build a'b'", "cargo build 'a'b", "cargo build [x]", "x=1 cargo build", "return cargo build", "cargo build !",
    "@'\ncargo build\n'@", "cargo build | ForEach-Object { $_ }", "cargo build\n| Out-Null", "| cargo build", "cargo build |",
    "&& cargo build", "cargo build ;; && x", "cargo build <in.txt", "cargo build >", "cargo build 1>&2", "cargo build > $x",
    "cargo build 2>$null:x",
    # typographic characters that PowerShell takes for quotes, dashes and spaces
    "cargo build \u201ca b\u201d", "cargo build \u2013release", "cargo\u00a0build", "cargo build 'it\u2019s'",
    # the place of a name may change before it is used
    ".\\activate.ps1; cargo build", "conda activate x; cargo build", "Set-Alias cargo git; cargo build", "ni alias:cargo; cargo build",
    "Import-Module x; cargo build", "iex x; cargo build",
    # the program could be given other arguments than without loadcap
    "npm run build -- --mode x", "npm run build --x=1", "npm run build 1.0", "npm run build 010", "npm run build a,b", "npm run build 'a&b'",
    "mvn package '-Dx=a b'", "cargo build ''", "cargo build 'a\\'", "cargo build 'say \"hi\"'", "cargo build *.rs", "cargo build ~/x",
    "ninja", ".\\cargo build", "npm run build -p:x=y",
    # Windows PowerShell has no && and ||
    "git pull && cargo build", "cargo build || echo failed",
    # the errors of a script's own programs
    "npm run build 2>$null", "npm run build *>$null",
    # Windows PowerShell writes the program's name and the line into redirected errors
    "cargo build 2>err.txt", "cargo build *> all.txt", "npm run build 2>&1", "npm run build 2>&1 | Select-Object -Last 20", "cargo build 2>&1 | Select-Object -First 9", "cargo build > a.txt 2>&1",
    # it is ended early
    "cargo build | Select-Object -First 5", "cargo build | select -Index 1", "cargo build | git x",
])
def test_everything_else_is_left_alone(pc, line):
    assert change(line, pc) is None


@pytest.mark.parametrize("line, want", [
    ("cargo build 2>&1 | Select-Object -Last 20", "RUN-q cargo build 2>&1 | Select-Object -Last 20"),
    ("npm run build 2>&1 | Select-Object -Last 20", "RUN-q npm run build 2>&1 | Select-Object -Last 20"),
    ("git pull && cargo build || echo failed", "git pull && RUN cargo build || echo failed"),
    ("npm run build 2>&1", None), ("npm run build 2>$null | Out-String", None), ("npm run build 2>err.txt", None),
    ("npm run build > out.txt", None), ("npm run build > $null", "RUN-q npm run build > $null"), ("cargo build > out.txt", "RUN-q cargo build > out.txt"),
])
def test_powershell_seven_can_do_more(pc, monkeypatch, line, want):
    monkeypatch.setattr(ps, "is_seven", lambda: True)
    assert change(line, pc) == want


def test_a_package_script_that_cannot_be_read_keeps_no_other_command_out(pc):
    put(pc / "web" / "package.json", {"scripts": {"icons": "(cd icons && node make.js)", "build": "vite build"}})
    assert change("npm run icons; npm run build", pc) == "npm run icons; RUN npm run build"
    assert change("npm run icons", pc) is None


def test_a_path_with_a_space_is_called_with_an_ampersand():
    assert ps.call("C:\\a\\loadcap.exe") == "C:\\a\\loadcap.exe"
    assert ps.call("C:\\it's me\\loadcap.exe") == "& 'C:\\it''s me\\loadcap.exe'"
    assert ps.call("C:\\O\u2019Brien\\loadcap.exe") == "& 'C:\\O\u2019\u2019Brien\\loadcap.exe'"


def test_commands_with_a_permission_rule_are_left_alone(pc, home):
    settings = home / ".claude" / "settings.json"
    for rule, left in (("PowerShell(cargo build *)", True), ("PowerShell(CARGO.exe:*)", True), ("PowerShell(*cargo*)", True), ("PowerShell(cargo test)", False),
                       ("PowerShell(*)", False), ("Bash(cargo build)", False)):
        for kind in ("allow", "ask", "deny"):
            put(settings, {"permissions": {kind: [rule]}})
            assert (change("cargo build --release", pc) is None) == left, (rule, kind)
    settings.unlink()
    (pc / "web" / ".git").mkdir()
    assert change("cd web; cargo build", pc, "")
    put(pc / ".claude" / "settings.json", {"permissions": {"deny": ["PowerShell(cargo build:*)"]}})
    assert change("cd web; cargo build", pc, "") is None        # (a repository of its own, but the session is in this project)


def test_a_rule_counts_for_every_form_of_the_command_and_for_the_whole_session(pc, home, codex):
    """As strict as the hook for sh (test_agent_hook.py)."""
    def rule(folder, r):
        put(folder / ".claude" / "settings.json", {"permissions": {"deny": ["PowerShell(%s)" % r]}})
    for r, line in (("car*", "cargo build"), ("npx:*", "npx vite build"), ("vite build", "npx vite build"),
                    ('dotnet build "My App\\App.csproj"', "dotnet build 'my app\\App.csproj' -c Release")):
        rule(home, "git push")
        assert change(line, pc), line
        rule(home, r)
        assert change(line, pc) is None, (r, line)
        assert change("mvn package", pc), r
    (home / ".claude" / "settings.json").unlink()
    for r in ("cd web; Cargo build", "cd web; cargo *"):        # (one for the whole line)
        rule(home, r)
        assert change("cd web; cargo build", pc) is None and change("cargo build", pc) and change("cd web; mvn package", pc), r
    (home / ".claude" / "settings.json").unlink()
    # after a `cd` of its own the agent is in another repository, and the rules of its project still count
    (pc / "web" / ".git").mkdir()
    rule(pc, "cargo build:*")
    put(pc / ".codex" / "rules" / "a.rules", 'prefix_rule(pattern=["cargo", "build"], decision="forbidden")')
    for agent in ("claude", "codex"):
        assert ps.rewrite("cargo build", str(pc / "web"), hook, agent, env={}), agent
        assert ps.rewrite("cargo build", str(pc / "web"), hook, agent, env={"CLAUDE_PROJECT_DIR": str(pc)}) is None, agent


@pytest.mark.parametrize("command", ["cargo build --release", "dotnet build 'My App.csproj'", "cargo build 2>$null", "npx vite build"])
def test_a_rule_cut_from_the_text_of_a_command_keeps_it_out(pc, home, command):
    lines = [front + command + back for front in ("", "cd ../web; ", "git status\n") for back in ("", "; git diff")]
    settings = home / ".claude" / "settings.json"
    assert all(change(line, pc) for line in lines)
    for i in range(1, len(command) + 1):
        put(settings, {"permissions": {"deny": ["PowerShell(%s*)" % command[:i]]}})
        assert [line for line in lines if change(line, pc)] == [], command[:i]
    put(settings, {"permissions": {"deny": ["PowerShell(cargo publish*)", "PowerShell(dotnet p*)", "PowerShell(npx vitest*)"]}})
    assert all(change(line, pc) for line in lines)


PYTEST = ".\\.venv\\Scripts\\python.exe -m pytest"


@pytest.mark.parametrize("rule, line, left", [
    (".\\gradlew.bat *", ".\\gradlew.bat build", True), (".\\gradlew.bat:*", ".\\Gradlew build", True), ("./gradlew.bat *", "./gradlew.bat build", True),
    (".\\gradlew.bat*", ".\\gradlew.bat build", True), (".\\gradlew *", "./gradlew.bat build", True), ("gradlew *", ".\\gradlew.bat build", True),
    ("..\\gradlew.bat *", "..\\gradlew.bat build", True), ("HERE\\gradlew.bat *", "HERE\\gradlew.bat build", True),
    (".\\gradlew.bat clean *", ".\\gradlew.bat build", False), ("..\\gradlew.bat *", ".\\gradlew.bat build", False),
    (".\\cargo *", "cargo build", False), (".\\cargo.exe *", "cargo build", False),             # (the one in the PATH is another program)
    (PYTEST + " *", PYTEST, True), (PYTEST[2:] + " *", PYTEST, True), ("pytest *", PYTEST, True),
    (".\\.venv\\Scripts\\python.exe -m build *", PYTEST, False),
    ("./tools/cargo *", "npx ./tools/cargo build", True),
])
def test_a_rule_can_name_a_program_by_its_path(pc, home, codex, rule, line, left):
    """Wherever the command stands in the line."""
    for path in (pc / "web" / "gradlew.bat", pc / "web" / "Gradlew.bat", pc / ".venv" / "Scripts" / "python.exe", pc / "web" / ".venv" / "Scripts" / "python.exe"):
        put(path, "")
    here = str(pc / "web").replace("/", "\\")
    rule, line = rule.replace("HERE", here), line.replace("HERE", here)
    lines = [line, "git status; " + line, "git status\n" + line] + ([] if here in line else ["cd ..; cd web; " + line, "cd ../web\n" + line])
    assert all(change(s, pc) for s in lines), "it is queued without the rule"
    for kind in ("deny", "ask", "allow"):
        put(home / ".claude" / "settings.json", {"permissions": {"allow": ["PowerShell"], kind: ["PowerShell(%s)" % rule]}})
        assert [change(s, pc) is None for s in lines] == [left] * len(lines), kind


def test_a_rule_that_allows_only_the_new_line_keeps_the_command_out(pc, home):
    """Claude Code would ask about `cargo build`, and must not stop asking because of what the hook writes."""
    for kind, rule, left in (("allow", EXE[:-len("loadcap.exe")] + "*", True), ("allow", "* Run *", True), ("deny", "* run *", False), ("allow", "*", False),
                             ("allow", EXE + ":*", False)):
        put(home / ".claude" / "settings.json", {"permissions": {kind: ["PowerShell(%s)" % rule]}})
        assert [change(s, pc) is None for s in ("cargo build", "git status; cargo build")] == [left] * 2, (kind, rule)


@pytest.mark.parametrize("pattern, left", [
    ('["./gradlew.bat"]', True), ('[".\\\\gradlew.bat"]', True), ('[["mvn", "./Gradlew.bat"], "build"]', True), ('["gradlew"]', True),
    ('["./gradlew.bat", "clean"]', False), ('["./cargo.exe"]', False), ('[TOOL]', True), ('["./gradlew.bat", TASK]', True)])
def test_a_rule_of_codex_can_name_a_program_by_its_path(codex, home, pattern, left):
    put(codex / "web" / "gradlew.bat", "")
    lines = ["./gradlew.bat build", "cd ../web; ./gradlew.bat build"]
    assert all(for_codex(s, codex) for s in lines) and for_codex("cargo build", codex)
    put(home / ".codex" / "rules" / "default.rules", "prefix_rule(pattern=%s, decision='forbidden')\n" % pattern)
    assert [for_codex(s, codex) is None for s in lines] == [left] * len(lines)
    assert (for_codex("cargo build", codex) is None) == (pattern == "[TOOL]")


def test_the_hook_can_be_switched_off(pc):
    assert ps.rewrite("cargo build", str(pc), hook, env={"LOADCAP_HOOK": "off"}) is None


# --------------------------------------------------------------------------------------------- Codex: which shell is not known
@pytest.fixture
def codex(pc, home, monkeypatch, tmp_path):
    """loadcap.exe on the PATH, and a Codex without a sandbox that closes 127.0.0.1."""
    exe = tmp_path / "tools" / "loadcap.exe"
    exe.write_text("")
    monkeypatch.setattr(hook, "find_loadcap", lambda: str(exe))
    monkeypatch.setattr(ps, "is_seven", lambda: True)
    (home / ".codex").mkdir()
    return pc


def for_codex(line, pc, folder="web"):
    try:
        new = ps.rewrite(line, str(pc / folder), hook, "codex", env={})
    except ps.Unsure:
        return None
    return new and re.sub(r"loadcap run (-q )?(--(?= ))?", lambda m: "RUN-q"[:5 if m.group(1) else 3] + ("" if m.group(2) else "-nodash "), new)


@pytest.mark.parametrize("line, want", [
    ("npm run build", "RUN npm run build"),
    ("npx next build", "RUN npx next build"),
    ("cargo build --release && git status", "RUN cargo build --release && git status"),
    ("git pull && cargo build || echo failed", "git pull && RUN cargo build || echo failed"),
    ("cd ..\\web; npm run build", "cd ..\\web; RUN npm run build"),
    ("cd ..; cd web; npm run build; echo done", "cd ..; cd web; RUN npm run build; echo done"),
    ("git status\ncargo test", "git status\nRUN cargo test"),
    ("git status;\ncargo test", "git status;\nRUN cargo test"),
    ("cargo build | Select-Object -Last 20", "RUN-q cargo build | Select-Object -Last 20"),
    ("cargo build > out.txt", "RUN-q cargo build > out.txt"),
    ("dotnet build 'My App\\My App.csproj'", "RUN dotnet build 'My App\\My App.csproj'"),
    ('cmake --build "C:\\my projects\\out" -j 8', 'RUN cmake --build "C:\\my projects\\out" -j 8'),
    ("..\\gradlew.bat assembleDebug", "RUN ..\\gradlew.bat assembleDebug"),
    ("npm ci && npm run build", "npm ci && RUN npm run build"),
    ("cargo build; cargo test", "RUN cargo build; cargo test"),       # (for cmd the second is no command)
    ("cargo build 2>&1 | Select-Object -Last 20", "RUN-q cargo build 2>&1 | Select-Object -Last 20"),
    ("dotnet build -p:X=y", "RUN-nodash dotnet build -p:X=y"),
    ("cargo test; echo \"exit: $LASTEXITCODE\"", "RUN cargo test; echo \"exit: $LASTEXITCODE\""),
    # lines that only PowerShell can read
    ("$env:CI = '1'; npm run build", "$env:CI = '1'; RUN npm run build"), ("$env:CI=1; npm run build", "$env:CI=1; RUN npm run build"),
    ("& cargo build", "& RUN cargo build"), ("cargo build; if ($?) { cargo test }", "RUN cargo build; if ($?) { RUN cargo test }"),
])
def test_codex_a_line_that_can_be_changed_whatever_shell_runs_it(codex, line, want):
    assert for_codex(line, codex) == want


@pytest.mark.parametrize("line", [
    # cmd: `a; b` is one command
    "git status; cargo build", "npm ci; npm run build", "git pull && git status; cargo build", "cd web; git status; cargo build",
    # one of the shells ends a string elsewhere, or reads something in it
    "cargo build 'it''s'", 'cargo build "say ""x"""', "echo '\"' && cargo build", "echo 'a && b' && cargo build", "cargo build '%PATH%'",
    "cargo build 'a^b'", "cargo build 'a`b'", "cargo build '$x'", "cargo build 'a;b'", "cargo build '!x!'", "echo \"it's\" && cargo build",
    'cargo build "my dir\\"', "cd C:\\; cargo build", "cd web\\ ; cargo build", "cargo build a\\\ncargo test", "echo \\\\; cargo build",
    # shell words of bash that are plain ones for PowerShell
    "time cargo build", "cargo build *>$null", "cargo build 3> x",
    # what only one version of PowerShell keeps the same
    "cargo build 2>err.txt", "npm run build > out.txt", "npm run build 2>$null",
    # and all that is left alone for Claude Code too
    "npm run build -- --mode x", "cargo build $args",
    "cargo --version", "cargo build &", "set CI=1&& cargo build", "CI=1 cargo build", "cargo build | cargo test | x",
    'powershell -Command "cargo build"', 'cmd /c "npm run build"', "bash -lc 'cargo build'", "cmd /c npm run build",
])
def test_codex_every_other_line_is_left_alone(codex, line):
    assert for_codex(line, codex) is None


def test_codex_without_powershell_seven(codex, monkeypatch):
    monkeypatch.setattr(ps, "is_seven", lambda: False)
    assert for_codex("git pull && cargo build", codex) is None and for_codex("cargo build", codex) == "RUN cargo build"


@pytest.mark.parametrize("first", ["", "loadcap", "loadcap.cmd", "loadcap.ps1", "loadcap.exe"])
def test_codex_starts_loadcap_by_its_name_only_when_that_is_this_one(codex, tmp_path, monkeypatch, first):
    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.setenv("PATH", str(other) + os.pathsep + os.environ["PATH"])
    if first:
        (other / first).write_text("")
    assert (for_codex("cargo build", codex) is None) == bool(first)


@pytest.mark.parametrize("name", ["loadcap.exe", "loadcap.cmd"])
def test_codex_a_loadcap_in_the_folder_of_the_line_is_not_started(codex, name):
    """cmd looks there before the PATH. (Claude Code's line has the whole path.)"""
    assert for_codex("cd .. && cargo build", codex) == "cd .. && RUN cargo build"
    (codex / name).write_text("")
    assert for_codex("cd .. && cargo build", codex) is None and for_codex("cargo build", codex, "") is None
    assert for_codex("cargo build", codex) == "RUN cargo build"


def test_codex_loadcap_is_not_on_the_path(codex, tmp_path):
    os.remove(str(tmp_path / "tools" / "loadcap.exe"))
    assert for_codex("cargo build", codex) is None


@pytest.mark.skipif(os.name == "nt" or not shutil.which("bash"), reason="with a real bash; on Windows: test_windows_codex.py")
@pytest.mark.parametrize("line", [
    "cargo build", "cargo build --release && echo yes", "cargo build exit3 || echo no", "cd ../web; cargo build 'a b' \"c d\" e/f", "echo one\ncargo test -j 4",
    "cargo build | cat", "cargo build > out.txt && cat out.txt", "cargo build --name='a b' /p:X=1 ../x", "cargo build C:\\my\\dir 'C:\\my dir\\x'", "cargo build; echo done",
])
def test_codex_a_changed_line_does_the_same_in_bash(codex, tmp_path, line):
    new = ps.rewrite(line, str(codex / "web"), hook, "codex", env={})
    assert "loadcap run" in new
    fake = tmp_path / "bash"
    for name, text in (("cargo", 'printf "[%s]" "$PWD" "$@"; echo; for a in "$@"; do case "$a" in exit*) exit "${a#exit}";; esac; done'),
                       ("loadcap", 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"')):
        program(fake / name, "#!/bin/sh\n%s\n" % text)

    def does(text):
        p = subprocess.run(["bash", "-c", text], cwd=str(codex / "web"), env={"PATH": "%s:/usr/bin:/bin" % fake}, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        return p.returncode, p.stdout, p.stderr
    before = does(line)
    assert b"[build]" in before[1] or b"[test]" in before[1]
    assert does(new) == before


ELEVATED, MXC = 'its sandbox "elevated"', 'its sandbox "mxc"'


@pytest.mark.parametrize("config, why", [
    ("", None), ('model = "x"\n[windows]\nallow_mxc = false', None),
    ('[windows]\nsandbox = "elevated"', ELEVATED), ("[windows] # mine\nsandbox='mxc' # x", MXC), ('windows.sandbox = "elevated"', ELEVATED),
    ('[windows]\nsandbox = "unelevated"', None), ("[features]\nelevated_windows_sandbox = true", ELEVATED), ("[features]\nprefer_mxc = true", MXC),
    ('[features]\nprefer_mxc = true\n[windows]\nsandbox = "unelevated"', None),
    ('sandbox_mode = "danger-full-access"\n[windows]\nsandbox = "elevated"', None),
    ('[sandbox_workspace_write]\nnetwork_access = true\n[windows]\nsandbox = "elevated"', None),
    ('sandbox_mode = "read-only"\n[sandbox_workspace_write]\nnetwork_access = true\n[windows]\nsandbox = "elevated"', ELEVATED),
    ('[projects."C:\\\\x"]\nsandbox = "elevated"', None), ('#[windows]\n#sandbox = "elevated"', None),
    ('default_permissions = "mine"', 'the permissions "mine"'),
    # the same settings in the other ways that TOML has
    ('[windows]\n"sandbox" = "elevated"', ELEVATED), ('windows = {sandbox="elevated"}', ELEVATED), ("['windows']\n'sandbox'='mxc'", MXC),
    ('"windows" . "sandbox" = "elevated"', ELEVATED), ('[ windows ]\r\nsandbox = """elevated"""\r\n', ELEVATED),
    ('windows = { x = [1, {sandbox = "mxc"}], sandbox = "elevated" }', ELEVATED),
    ('sandbox_workspace_write = { writable_roots = ["C:\\\\x"], network_access = true }\nwindows.sandbox = "mxc"', None),
    ('notify = [\n  "a", # ]\n  "[windows]",\n]\n[windows]\nsandbox = "elevated"', ELEVATED),
    ('x = """\n[windows]\nsandbox = "elevated"\n"""', None), ('[[windows]]\nsandbox = "elevated"', None),
    ('[[skills.config]]\npath = "x"\n[[skills.config]]\n[windows]\nsandbox = "elevated"', ELEVATED),
    ('[windows]\nsandbox = "elevated"\n[mcp_servers.x]\nstartup = 1.5\nenv = { A = "b" }\nat = 2026-01-02T03:04:05Z', ELEVATED),
    ('[windows]\nsandbox = "elevated"\nbroken = "', ELEVATED), ("[windows", None), ("a = {", None),
])
def test_codex_sandboxes_that_close_the_way_to_the_queue(codex, home, config, why):
    (home / ".codex" / "config.toml").write_text(config)
    assert ps.out_of_reach(ps.codex_config()) == why
    assert (for_codex("cargo build", codex) is None) == bool(why)


def test_codex_rules_of_the_user(codex, home):
    for rule, left in (('["cargo", "build"]', True), ('["Cargo.EXE"]', True), ('[["npm", "cargo.exe"], ["test", "build"]]', True), ('["cargo", "test"]', False)):
        put(home / ".codex" / "rules" / "default.rules", "prefix_rule(pattern=%s, decision='allow')\n" % rule)
        assert (for_codex("cargo build --release", codex) is None) == left, rule


@pytest.fixture
def as_windows(monkeypatch):
    monkeypatch.setitem(sys.modules, "pre_tool_use", hook)
    monkeypatch.setattr(hook, "os", type("Windows", (), dict({k: getattr(os, k) for k in dir(os) if k[:2] != "__"}, name="nt")))
    monkeypatch.setattr(hook, "WINDOWS", True)
    monkeypatch.setattr(hook, "git_bash", git_bash, raising=False)
    monkeypatch.setenv("CLAUDE_CODE_SESSION_ATTENDED", "1")


@pytest.mark.parametrize("agent", ["codex", "claude"])
def test_loadcap_is_started_when_it_is_not_running(codex, as_windows, monkeypatch, tmp_path, agent):
    """...but no program from the PATH, which can have a folder of the project in it, and that PATH isn't passed on."""
    started = []

    def settings(_timeout=3.0):
        if not started:
            raise ConnectionRefusedError()
        return SETTINGS

    def start(argv, **how):
        started.append((argv, how))
    monkeypatch.setattr(hook, "coordinator_settings", settings)
    monkeypatch.setattr(subprocess, "Popen", start)
    monkeypatch.setattr(sys, "executable", str(tmp_path / "python" / "python.exe"))
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "lc"))
    monkeypatch.setenv("SYSTEMROOT", str(tmp_path / "Windows"))
    (tmp_path / "lc" / "run").mkdir(parents=True)
    event = {"tool_name": "Bash" if agent == "codex" else "PowerShell", "tool_input": {"command": "cargo build"}, "cwd": str(codex),
             "permission_mode": "default", "session_id": "s"}
    assert "couldn't be started" in hook.answer(agent, event)["systemMessage"] and not started
    exe = program(tmp_path / "python" / "Scripts" / "loadcap.exe")
    assert hook.answer(agent, event)["hookSpecificOutput"]["updatedInput"]["command"].endswith("run -- cargo build")
    (argv, how), = started
    assert argv == [str(exe), "start"] and how["cwd"] == str(tmp_path / "lc" / "run") and how["creationflags"] == hook.NO_WINDOW
    assert how["env"]["PATH"].split(os.pathsep) == [str(exe.parent), os.path.expanduser("~/.local/bin"),
                                                    str(tmp_path / "Windows" / "System32"), str(tmp_path / "Windows")]


@pytest.mark.parametrize("agent, tool", [("codex", "Bash"), ("claude", "PowerShell")])
def test_it_says_what_a_command_waits_for(codex, as_windows, monkeypatch, agent, tool):
    asked = []

    def get(path, _timeout):
        asked.append(path)
        return {"waits": True, "reason": "r", "ahead": 1, "holder": {"label": "big build", "for_s": 200}}
    monkeypatch.setattr(hook, "_get", get)
    out = hook.answer(agent, {"tool_name": tool, "tool_input": {"command": "cargo build | Out-String"}, "cwd": str(codex), "permission_mode": "default"})
    assert out["systemMessage"] == "loadcap: this command may wait for its turn: 'big build' has run for 3 min, and 1 job is ahead in the queue."
    assert asked == ["/leases/ahead?cpu_cores=4&ram_gb=3.5&guessed=1"] and "run -q -- cargo" in out["hookSpecificOutput"]["updatedInput"]["command"]


def test_loadcap_is_not_installed(codex, monkeypatch):
    monkeypatch.setattr(hook, "find_loadcap", lambda: None)
    for agent in ("codex", "claude"):
        with pytest.raises(hook.NotInstalled):
            ps.rewrite("cargo build", str(codex), hook, agent, env={})
        assert ps.rewrite("git status", str(codex), hook, agent, env={}) is None


@pytest.mark.parametrize("agent, tool", [("codex", "Bash"), ("claude", "PowerShell")])
def test_the_answer_on_windows(codex, as_windows, agent, tool):
    event = {"tool_name": tool, "tool_input": {"command": "cargo build"}, "cwd": str(codex), "permission_mode": "default"}
    out = hook.answer(agent, event)["hookSpecificOutput"]
    assert out["updatedInput"]["command"].endswith(" -- cargo build") and out.get("permissionDecision") == ("allow" if agent == "codex" else None)
    other = hook.answer(agent, dict(event, tool_name={"Bash": "PowerShell"}.get(tool, "Bash")))
    # (Codex calls every shell Bash. Claude Code's Bash is Git Bash: test_git_bash.py)
    assert other is None if agent == "codex" else other["hookSpecificOutput"]["updatedInput"]["command"].endswith(" -- cargo build")


@pytest.mark.parametrize("change", [change, for_codex])
def test_every_line_that_is_changed_can_be_changed_back(codex, change, monkeypatch):
    """Whatever stands around it, the prefix is put in front of a command and nothing else is touched."""
    import random
    rnd, n = random.Random(7), 0
    if change is not for_codex:
        monkeypatch.setattr(hook, "find_loadcap", lambda: EXE)
    parts = ["cargo build", "git status", "'x'", "--a=\"b c\"", ";", "|", "&&", "||", "2>&1", ">", "out.txt", "2>$null", "\n", "$x", "(", "{", "`", "echo", "-j", "4",
             "\"q\"", "npm run build", "Out-Null", "&", "#", ",", "'", "if ($?) {", "}", "} else {", "$env:A = '1'", "exit 1"]
    for k in range(6000):
        line = " ".join(rnd.choice(parts) for _ in range(rnd.randint(1, 7)))
        new = change(line, codex)
        if new is not None:
            n += 1
            assert new.replace("RUN-q ", "").replace("RUN ", "") == line and "RUN" in new
            code = " ".join(ln.split("#")[0] for ln in line.split("\n"))
            assert "`" not in code and "," not in code and "(" not in code.replace("if ($?) {", ""), line
            assert code.count("{") == code.count("}"), line
    assert n > 100, n


def test_an_activated_environment_comes_before_the_path(pc, home):
    scripts = pc / "web" / ".venv" / "Scripts"
    lines = (".\\.venv\\Scripts\\Activate.ps1; pytest -q", ". .\\.venv\\Scripts\\Activate.ps1; pytest -q", "& .\\.venv\\Scripts\\activate; pytest -q",
             ".venv\\Scripts\\activate; pytest -q")
    assert [change(line, pc) for line in lines] == [None] * 4
    for name in ("Activate.ps1", "python.exe", "pytest.exe"):
        put(scripts / name, "")
    assert [change(line, pc) for line in lines] == [line.replace("pytest", "RUN pytest") for line in lines]
    assert change("if ($?) { .\\.venv\\Scripts\\Activate.ps1 }; pytest -q", pc) is None       # (maybe, maybe not)
    assert change("pytest -q", pc) is None
    assert change(".venv\\Scripts\\pytest -x tests", pc) == "RUN .venv\\Scripts\\pytest -x tests"
    assert change(".venv; pytest -q", pc) is None


def test_npm_gets_its_two_dashes(pc):
    """PowerShell takes the first `--` away from a script. npm's own of 10.9 and later looks at the line again."""
    line = "npm run build -- --mode x"
    assert change(line, pc) is None
    put(pc.parent / "tools" / "npm.ps1", "if ($MyInvocation.Statement) { }")
    assert change(line, pc) == "RUN " + line
    assert change("echo a | npm run build", pc) == "echo a | RUN-q npm run build"
    assert change("echo a | " + line, pc) is None       # (it looks only when nothing is piped into it)


@pytest.mark.parametrize("rule, line, left", [
    ("cargo test *", "git status; if ($?) { cargo test --release }", True), ("cargo test", "git status; if ($?) { cargo test }", True),
    ("& cargo *", "git status; & cargo build", True), ("cargo build", "& cargo build", True), ("cargo build *", "$env:CI = '1'; & cargo build --release", True),
    ("dotnet build -p:X=*", "dotnet build -p:X=1", True), ("cargo fmt *", "cargo build; if ($?) { cargo test }", False),
])
def test_a_rule_counts_in_these_lines_too(pc, home, rule, line, left):
    for kind in ("allow", "ask", "deny"):
        put(home / ".claude" / "settings.json", {"permissions": {kind: ["PowerShell(%s)" % rule]}})
        assert (change(line, pc) is None) == left, kind


def test_never_in_a_project_file(pc, home, monkeypatch, tmp_path):
    """...once the user agreed to it, and not where a rule of theirs names the command behind `loadcap run`."""
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "lc"))
    (pc / ".git").mkdir()
    put(pc / ".loadcap.json", {"commands": {"npm run build": "never", "cargo build": {"cpu": 2}}})
    assert change("npm run build", pc) and change("cargo build", pc)
    agree(pc, tmp_path / "lc", monkeypatch)
    assert change("npm run build", pc) is None and change("cargo build", pc)
    put(home / ".claude" / "settings.json", {"permissions": {"deny": ["PowerShell(*loadcap* run * NPM run *)"]}})
    assert change("npm run build", pc)


@pytest.mark.parametrize("name", ["./gradlew build", ".\\gradlew build" if os.name == "nt" else "gradlew build"])
def test_never_for_a_script_of_the_project(pc, monkeypatch, tmp_path, name):
    """The file is the same on all systems, so it has the wrapper as `./gradlew`."""
    (pc / ".git").mkdir()
    put(pc / ".loadcap.json", {"commands": {name: "never"}})
    lines = [("", ".\\gradlew.bat build"), ("", ".\\gradlew build -x test"), ("", "./gradlew build"), ("web", "..\\gradlew.bat build")]
    assert all(change(line, pc, folder) for folder, line in lines)
    agree(pc, tmp_path / "lc", monkeypatch)
    assert [change(line, pc, folder) for folder, line in lines] == [None] * 4
    assert change(".\\gradlew.bat test", pc, "")


def test_an_entry_with_the_path_counts_before_one_without(pc, monkeypatch, tmp_path):
    """As in `loadcap run`: of two that match the same number of words, the first in the file."""
    (pc / ".git").mkdir()
    put(pc / ".loadcap.json", {"commands": {"./gradlew build": {"cpu": 2}, "gradlew build": "never"}})
    (pc / "web" / "gradlew.bat").write_text("")
    agree(pc, tmp_path / "lc", monkeypatch)
    assert change(".\\gradlew.bat build", pc, "") and change(".\\gradlew.bat build", pc, "web") is None


def test_a_rule_for_the_line_with_sizes_still_matches(pc, home):
    """The line of 0.5.0. An ask or deny rule that somebody wrote for it must not be passed by."""
    for rule in ("*loadcap* run * -- cargo build *", "*loadcap.exe run --approx-cpu * -- CARGO *"):
        put(home / ".claude" / "settings.json", {"permissions": {"deny": ["PowerShell(%s)" % rule]}})
        new = ps.rewrite("cargo build --release; npm run build", str(pc / "web"), hook, env={})
        assert new == "%s run --approx-cpu 4 --approx-ram '3.5' --label 'cargo build' -- cargo build --release; %s run -- npm run build" % (EXE, EXE)
