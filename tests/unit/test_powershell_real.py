"""The hook on Windows with a real PowerShell: a line that it has changed gives the same arguments, output, files and exit
code as before. The lines are made at random from the parts below; LOADCAP_PS_LINES=500 tries more of them."""
import json
import os
import random
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import pytest

if os.name != "nt":
    pytest.skip("Windows only", allow_module_level=True)

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOKS = os.path.join(ROOT, "loadcap", "agents", "hooks")
sys.path[:0] = [HOOKS, os.path.join(ROOT, "tests")]
import powershell_line as ps  # noqa: E402
import pre_tool_use as hook  # noqa: E402
from instance import Instance  # noqa: E402
from windows_tree import run as run_tree  # noqa: E402

LOADCAP = hook._which("loadcap.exe", [os.path.dirname(sys.executable), os.path.join(os.path.dirname(sys.executable), "Scripts")])
SHELLS = [s for s in ("powershell", "pwsh") if shutil.which(s)]
pytestmark = pytest.mark.skipif(not LOADCAP, reason="loadcap is not installed here as a command")
# Each tries every second line, so that two computers can share the longest tests (parts.py)
HALVES = pytest.mark.parametrize("shell, half", [(s, half) for s in SHELLS for half in (0, 1)])
# Says what it was given: its arguments, what came in, a line on stderr; its exit code is N of an argument exitN.
# (Not with Console.In: the .NET Framework waits for the handle to be ready before it reads. Codex, and so these tests, give a
# command NUL as its input, and behind Git Bash that handle never becomes ready, with loadcap or without.)
ARGS_EXE = r"""using System; using System.Text;
public class P {
  [System.Runtime.InteropServices.DllImport("kernel32.dll")] static extern IntPtr GetStdHandle(int n);
  public static int Main(string[] a) {
  var o = new UTF8Encoding(false); var w = new System.IO.StreamWriter(Console.OpenStandardOutput(), o); int rc = 0;
  foreach (var x in a) { w.WriteLine("[" + x + "]"); if (x.StartsWith("exit")) int.TryParse(x.Substring(4), out rc); }
  if (Console.IsInputRedirected) {
    var h = new Microsoft.Win32.SafeHandles.SafeFileHandle(GetStdHandle(-10), false);
    var r = new System.IO.StreamReader(new System.IO.FileStream(h, System.IO.FileAccess.Read), Console.InputEncoding, false);
    string l; while ((l = r.ReadLine()) != null) w.WriteLine("in: " + l); }
  w.Flush(); System.Threading.Thread.Sleep(150); Console.Error.WriteLine("an error line"); return rc; } }"""
PS1 = """$basedir=Split-Path $MyInvocation.MyCommand.Definition -Parent
if ($MyInvocation.ExpectingInput) { $input | & "$basedir/args.exe" $args } else { & "$basedir/args.exe" $args }
$ret=$LASTEXITCODE
exit $ret
"""     # (as npm, pnpm and yarn write them)

HEAVY = ["cargo build", "cargo.exe test", "dotnet publish", "cmake --build", "Cargo BUILD", "mvn package", "mvn.cmd test", "npx next build", "npx vite build",
         ".x\\gradlew assemble", ".\\gradlew assemble", ".\\gradlew.bat build", "./gradlew test"]
WORDS = ["--release", "-j 4", "-j8", "x", "a/b.c", "a\\b", ".\\src", "..", ".", "./x", "-p:Configuration=Release", "/p:X=1", "-Dfoo.bar=1", "-foo.bar", "-foo:bar",
         "-foo: bar", "--a=b", "--a=b.c", "--a:b", "/a:b", "a=b", "=b", "1.0", "010", "0x10", "1kb", "1e3", "007", "-1", "-1.5", "1", "42", "--", "--x-y", "-X", "'a b'", '"a b"',
         "'it''s'", '"say ""x"""', "'$x'", "'a;b'", "'a|b'", "'a&b'", "'%PATH%'", "'a^b'", "'!x!'", "'(a)'", "'a,b'", "a,b", "'a\\b c'", "'c:\\d e\\'", "''",
         "--name='a b'", '--name="a b"', "'-x'", "'--x'", "'\u00fc \u4e16'", "a@b", "x@1.2", "a+b", "a%b", "a^b", "a~b", "*.c", "true", "null", "exit3", "exit0",
         "exit1", "build:prod", "C:\\x\\y.z", "\\\\srv\\share", "'a`b'", "'#x'", "a:b", "@x"]
BEFORE = ["", "", "", "echo hi; ", "cd sub; ", "cd ..; ", "git --version; ", "args.exe exit2; ", "echo 'a b' | ", "echo a b | ", "args.exe one\r\n", "mkdir made > $null; ",
          "Get-Location | Out-Null; ", "args.exe && ", "args.exe exit1 && ", "args.exe exit1 || ", "& ", "cd sub; & ", "$env:CI = '1'; ", "$env:CI=1; $env:X=\"a b\"; & ",
          "args.exe exit3; if ($?) { echo not here } else { ", "cd ..; if ($?) { ", "args.exe exit2; if ($LASTEXITCODE -ne 0) { & "]
AFTER = ["", "", "", "; echo done", " | Select-Object -Last 2", " | Out-String", " 2>$null", " > out.txt", " > out.txt; Get-Content out.txt", " >> out.txt", " *>$null",
         " 2>&1", " 2>err.txt", " 2>&1 | Select-Object -Last 3", " && echo yes", " || echo no", "; args.exe exit4", " | Out-Null", " | Sort-Object", " >'o u t.txt'",
         " | Tee-Object out.txt", "\necho next", " | args.exe last", " | Select-Object -First 1",
         " # why", "; echo \"code $LASTEXITCODE\"", "; echo $?", "; exit $LASTEXITCODE", "; if ($?) { echo yes }", "; if (-not $?) { echo no; exit 7 }; echo on",
         "; if ($LASTEXITCODE -eq 0) { echo yes } else { echo \"no: $LASTEXITCODE\" }", " 2>&1 | Out-String", " 2>&1 | Out-File out.txt", " 2>&1 | Tee-Object out.txt"]
# Windows PowerShell 5.1 puts the name of the program and the line in front of what it reads from stderr
RECORD = re.compile(r"(?m)^\S[^\n]* : (an error line) *\n(At [^\n]*:\d+ char:\d+ *\n(\+ [^\n]*\n)+)?")


@pytest.fixture(scope="module")
def tools(tmp_path_factory):
    d = tmp_path_factory.mktemp("tools")
    src = d / "args.cs"
    src.write_text(ARGS_EXE, encoding="utf-8")
    subprocess.run(["powershell", "-NoProfile", "-Command", "Add-Type -TypeDefinition (Get-Content -Raw args.cs) -OutputAssembly args.exe "
                    "-OutputType ConsoleApplication"], cwd=str(d), check=True, timeout=120)
    for n in ("cargo", "dotnet", "cmake"):
        shutil.copy(str(d / "args.exe"), str(d / (n + ".exe")))
    for n in ("mvn", "npx"):
        (d / (n + ".cmd")).write_text('@"%~dp0args.exe" %*\r\n')
    (d / "npx.ps1").write_text(PS1)
    return d


@pytest.fixture(scope="module")
def coordinator():
    with Instance() as inst:
        import urllib.request
        urllib.request.urlopen(urllib.request.Request(inst.url + "/settings", json.dumps({"ram_headroom_gb": 0}).encode(),
                                                      {"Content-Type": "application/json"}, method="PUT"), timeout=10)
        yield inst


@pytest.fixture
def env(tools, coordinator, monkeypatch):
    e = coordinator.env()
    e.pop("PYTHONPATH", None)
    e["PATH"] = str(tools) + os.pathsep + e["PATH"]
    monkeypatch.setenv("PATH", e["PATH"])
    monkeypatch.setattr(hook, "find_loadcap", lambda: LOADCAP)
    monkeypatch.setattr(hook, "coordinator_settings", lambda: {"finds_sizes": True})
    monkeypatch.setattr(hook, "lease_size", lambda *a: (1, 0.1))
    monkeypatch.setattr(hook, "has_rule", lambda *a: False)
    return e


def does(shell, line, env, folder, tools):
    """What a line does, run as Claude Code runs it: (exit code, stdout, stderr, files). The folder is made for it, and gone
    afterwards: both runs of a line are to have the same one, because messages show its name."""
    work = folder / "sub"
    for d in (folder, work, folder / ".x", work / ".x"):
        d.mkdir(parents=True, exist_ok=True)
        (d / "gradlew.bat").write_text('@"%s" %%*\r\n' % (tools / "args.exe"))
    p = run_tree([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", line], cwd=str(work), env=env, stdin=subprocess.DEVNULL,
                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
    err = b"\n".join(ln for ln in p.stderr.replace(b"\r\n", b"\n").split(b"\n") if not ln.startswith(b"loadcap run: "))
    # (the errors of other commands quote the line that they are in; Windows PowerShell only)
    err = re.sub(rb"At line:\d+ char:\d+\n\+ .*\n\+ +~+\n", b"", err)
    files = {str(f.relative_to(folder)): f.read_bytes() for f in folder.rglob("*") if f.is_file() and f.name != "gradlew.bat"}
    shutil.rmtree(str(folder))
    if shell == "powershell" and "2>&1" in line:
        def plain(b):
            text = b.decode("utf-16" if b[:2] == b"\xff\xfe" else "utf-8", "surrogateescape").replace("\r\n", "\n")
            return RECORD.sub(r"\1\n", text)
        return p.returncode, plain(p.stdout), plain(err), {n: plain(b) for n, b in files.items()}
    return p.returncode, p.stdout, err, files


def changed(line, folder, seven):
    old, ps.is_seven = ps.is_seven, lambda: seven
    try:
        return ps.rewrite(line, folder, hook, env={})
    except ps.Unsure:
        return None
    finally:
        ps.is_seven = old


@HALVES
def test_a_changed_line_does_the_same(shell, half, env, tools, tmp_path):
    want, rnd = int(os.environ.get("LOADCAP_PS_LINES") or 60), random.Random(int(os.environ.get("LOADCAP_PS_SEED") or 1))
    known = tmp_path / "known" / "sub"
    for d in (known, known.parent, known / ".x", known.parent / ".x"):
        d.mkdir(parents=True, exist_ok=True)
        (d / "gradlew.bat").write_text("")
    lines, made = {}, 0
    while len(lines) < want and made < want * 400:
        made += 1
        one = [rnd.choice(HEAVY)] + [rnd.choice(WORDS) for _ in range(rnd.choice((0, 1, 1, 1, 2, 2, 3)))]
        line = rnd.choice(BEFORE) + " ".join(one) + rnd.choice(AFTER)
        line += " }" * (line.count("{") - line.count("}"))
        new = changed(line, str(known), shell == "pwsh")
        if new:
            lines[line] = new
    assert len(lines) == want, (len(lines), made)

    def both(item):
        n, (line, new) = item
        a, b = (does(shell, x, env, tmp_path / str(n), tools) for x in (line, new))
        return None if a == b else "%r\n  -> %r\n  plain   %r\n  loadcap %r" % (line, new, a, b)
    with ThreadPoolExecutor(4) as pool:
        bad = [x for x in pool.map(both, list(enumerate(lines.items()))[half::2]) if x]
    print("%s: %d lines compared, of %d made" % (shell, len(range(half, want, 2)), made))
    assert not bad, "%d of %d differ:\n%s" % (len(bad), len(range(half, want, 2)), "\n".join(bad[:60]))


@HALVES
@pytest.mark.skipif(not shutil.which("npm"), reason="npm is not installed")
def test_real_npm_does_the_same(shell, half, env, tools, tmp_path, monkeypatch):
    monkeypatch.setattr(sys.modules["heavy_commands"], "_package_script", lambda *a: ("npm", 1, 1))
    lines = ["npm run build", "npm run fails", "npm run build | Select-Object -Last 1", "npm run fails; echo after", "npm run build > out.txt", "npm run build > $null", "npm run build 2>&1 | Out-String",
             "npm run build:x", "npm.cmd run build", "npm run -s build x y-z ./q", "npm run build -- --mode x", "npm run fails -- --a=b c/d; if (-not $?) { echo no }", "npm run fails 2>&1 | Out-String",
             "& npm run build; exit $LASTEXITCODE", "$env:CI = '1'; & npm run build -- --mode x", "npm run -s build; if ($?) { npm run build -- --a=b x | Out-String }",
             "echo a | npm run build -- --mode x"]

    def run(k, line):
        folder = tmp_path / k
        (folder / "sub").mkdir(parents=True)
        (folder / "sub" / "package.json").write_text(json.dumps({"name": "x", "version": "1.0.0", "scripts": {
            "build": "args.exe built", "build:x": "args.exe other", "fails": "args.exe exit3"}}))
        return does(shell, line, env, folder, tools)
    made = [(n, line, changed(line, str(tmp_path), shell == "pwsh")) for n, line in enumerate(lines)]
    npm = shutil.which("npm.ps1", path=env["PATH"]) or os.path.join(os.path.dirname(shutil.which("npm", path=env["PATH"])), "npm.ps1")
    with open(npm, encoding="utf-8") as f:
        keeps = "$MyInvocation.Statement" in f.read()               # (npm from 10.9 on)
    left = {lines[-1]} | ({lines[4]} if shell == "pwsh" else {ln for ln in lines if "2>&1" in ln})
    assert {line for _, line, new in made if not new} == left | (set() if keeps else {ln for ln in lines if " -- " in ln})

    def both(item):
        n, line, new = item
        a, b = run(str(n), line), run(str(n), new)
        return None if a == b else (line, a, b)
    with ThreadPoolExecutor(4) as pool:
        bad = [x for x in pool.map(both, [item for item in made if item[2]][half::2]) if x]
    assert not bad


def test_the_script_answers_claude_code_and_the_changed_line_runs(env, tools, coordinator, tmp_path):
    event = {"tool_name": "PowerShell", "tool_input": {"command": "cargo build 'a b' exit5", "timeout": 1000}, "cwd": str(tmp_path), "permission_mode": "default"}
    e = dict(env, LOADCAP_URL=coordinator.url, CLAUDE_CODE_SESSION_ATTENDED="1", PATH=env["PATH"] + os.pathsep + os.path.dirname(LOADCAP))

    def ask(**more):
        p = run_tree([sys.executable, "-S", "-E", os.path.join(HOOKS, "pre_tool_use.py"), "claude", "loadcap:hook:3"], input=json.dumps(dict(event, **more)).encode(),
                     env=e, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=30)
        assert p.returncode == 0 and not p.stderr, p.stderr
        return json.loads(p.stdout.decode())["hookSpecificOutput"] if p.stdout else None
    got = ask()
    assert got["updatedInput"]["timeout"] == 1000 and "permissionDecision" not in got
    line = got["updatedInput"]["command"]
    assert line.endswith(" -- cargo build 'a b' exit5") and "loadcap.exe" in line
    p = run_tree(["powershell", "-NoProfile", "-Command", line + "; exit $LASTEXITCODE"], env=e, cwd=str(tmp_path), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, timeout=60)
    assert (p.returncode, p.stdout.split()) == (5, [b"[build]", b"[a", b"b]", b"[exit5]"])
    assert "loadcap.exe" not in ask(tool_name="Bash")["updatedInput"]["command"]        # (Git Bash gets a line of its own: test_git_bash_real.py)
    assert ask(permission_mode="dontAsk") is None and ask(tool_input={"command": "cargo --version"}) is None


def test_powershell_reads_a_quoted_text_as_it_was(tmp_path):
    """Also the typographic quotes, which end a text in PowerShell as the plain one does."""
    text = "O'Brien, O\u2019Brien, \u2018a\u201a \u201bb"
    script = tmp_path / "say.ps1"
    script.write_text("[int[]][char[]]%s -join ' '" % ps.quote(text), encoding="utf-8-sig")
    for shell in SHELLS:
        out = subprocess.run([shell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)], stdout=subprocess.PIPE, timeout=120).stdout
        assert "".join(chr(int(n)) for n in out.split()) == text, shell
