"""What `loadcap overlaps` reads out of a line that an agent has run. All lines are made up."""
import os
import subprocess
import sys

import pytest

from loadcap import past_line, project_file

HOOK = project_file.hook_part("pre_tool_use")


def look(line, cwd="/nowhere", **how):
    seen = past_line.look(line, str(cwd), HOOK, **how)
    return [h[0] for h in seen.hits], seen.hidden


# Each is also run by a real shell, with stand-ins for the tools: what is found must have run. Behind some: the line ends with an error.
FAILS = "it fails"
RAN = [
    ("cat > a.txt <<'EOF'\nit's cargo build\nEOF\ngo build ./...", ["go build"]),
    ("go build ./... && cat <<-E1 | grep x\n\tit's $(cargo build\n\tE1\nninja", ["go build", "ninja"]),
    ("git commit -m \"$(cat <<'EOF'\nRun cargo build; wait\nEOF\n)\" 2>/dev/null; ninja", ["ninja"]),
    ("sh <<'EOF'\ncd sub && ninja\nEOF", ["ninja"]),
    ("cat > ci.sh <<'EOF'\n#!/bin/bash\nset -e\nninja # not cargo build\n\"$@\"\nEOF\nchmod +x ci.sh && ./ci.sh go build ./...", ["ninja", "go build"]),
    ("cat > ci.sh <<'EOF'\nninja\nEOF\nbash -n ci.sh; cat ci.sh", []),
    ("for i in 1 2; do ninja; done", ["ninja", "ninja"]),
    ("for t in 'go build ./...' ls; do eval $t; done", ["go build"]), ("t='go build ./...'; $t", ["go build"]),
    ("for d in sub; do (cd \"$d\" && ninja) & done; wait", ["ninja"]),
    ("while true; do ninja; break; done", ["ninja"]),
    ("until true; do ninja; done", []),
    ("while ! ninja; do sleep 5; done", ["ninja"]),
    ("if ninja; then echo ok; else echo no; fi", ["ninja"]),
    ("if false; then ninja; fi", []),
    ("[ -f nothing ] && ninja; test -d nothing && go build ./...", [], FAILS),
    ("ls / && ninja", ["ninja"]), ("ls nothing && ninja", [], FAILS), ("ls nothing && ninja; echo", []), ("(exit 1) && ninja; echo", []),
    ("cd nothing || exit 1; ninja", [], FAILS), ("cd sub || exit 1; ninja", ["ninja"]), ("cd nothing || exit; ninja", [], FAILS), ("[ -d sub ] && exit; ninja", []),
    ("if [ ! -d nothing ]; then exit 0; fi; ninja", []), ("case x in x) exit;; esac; ninja", []), ("{ exit 0; }; ninja", []), ("while :; do exit; done; ninja", []),
    ("set -e; ls nothing; ninja", [], FAILS), ("set -euo pipefail\nls nothing | cat\nninja", [], FAILS), ("bash -ec 'ls nothing; ninja'; true", []), ("set -e; ls /; ninja", ["ninja"]),
    ("f() { [ -d nothing ] || return 0; ninja; }; f; go build ./...", ["go build"]), ("f() { shift; \"$@\"; }; f a ninja", ["ninja"]), ("set -- ninja; \"$@\"", ["ninja"]),
    ("for i in $(ls nothing); do ninja; done; echo", []), ("for f in *.nothing; do [ -f $f ] && ninja; done; echo", []), ("for i in $(seq 1); do ninja; done", ["ninja"]),
    ("ls nothing | while read -r f; do ninja; done", []), ("for ((i=0; i<0; i++)); do ninja; done", []), ("for i; do ninja; done", []),
    ("while true; do [ -d sub ] && break; ninja; done", []), ("for i in 1 2; do echo $i; break; done; ninja", ["ninja"]), ("exec 2>&1; ninja", ["ninja"]),
    ("bash -c '\"$@\"' _ ninja", ["ninja"]),
    ("cat > ci.sh <<'EOF'\nninja\nEOF\nprintf true | tee ci.sh; bash ci.sh", []), ("cat > ci.sh <<'EOF'\nninja\nEOF\nrm ci.sh; bash ci.sh; true", []),
    ("true || ninja", []),
    ("case a in b) ninja;; esac", []),
    ("(ninja) 2>&1 | tail -3", ["ninja"]),
    ("{ ninja; } > out.txt", ["ninja"]),
    ("echo \"took $(ninja | wc -l)\"", ["ninja"]),
    ("n=`ninja`; echo \"$((1 + 2)) ${n:-none}\"", ["ninja"]),
    ("D=sub; cd \"$D\" && ninja", ["ninja"]),
    ("cd \"$NOTHING_KNOWN\" && ninja", ["ninja"]),
    ("run() { nice \"$@\"; }; run go build ./...", ["go build"]),
    ("run() { ninja; }", []),
    ("CMD='go build ./...'; eval \"$CMD\"", ["go build"]),
    ("bash -c 'cd sub; ninja 2>&1 | tail'", ["ninja"]),
    ("time nice -n 5 env A=1 ninja", ["ninja"]),
    ("echo 'cargo build; ninja'; grep -c 'go build' /dev/null; echo ninja # ninja", []),
    ("exit 0; ninja", []),
    ("[[ a < b && -n x ]]; ninja", ["ninja"]),
    ("! ninja && go build ./...", ["ninja"], FAILS),
    ("((ninja; true); true)", ["ninja"]),
]


@pytest.mark.parametrize("line, found, well", [(r[0], r[1], r[2:] != (FAILS,)) for r in RAN])
def test_what_it_finds(line, found, well, tmp_path):
    (tmp_path / "sub").mkdir()
    assert look(line, tmp_path, well=well)[0] == found


@pytest.mark.skipif(os.name == "nt", reason="needs a POSIX shell")
@pytest.mark.parametrize("line, found, well", [(r[0], r[1], r[2:] != (FAILS,)) for r in RAN])
def test_what_it_finds_has_run(line, found, well, tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir(), (tmp_path / "sub").mkdir()
    for tool in ("cargo", "go", "ninja"):
        (bin_ / tool).write_text('#!/bin/sh\necho %s >> "$RAN"\n' % tool)
        (bin_ / tool).chmod(0o755)
    (tmp_path / "ran").write_text("")
    ended = subprocess.run(["bash", "-c", line], cwd=str(tmp_path), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30,
                   env={"PATH": "%s:/usr/bin:/bin" % bin_, "RAN": str(tmp_path / "ran"), "HOME": str(tmp_path),
                        "NOTHING_KNOWN": "."})         # (bash 5.3 refuses `cd ""`)
    assert sorted((tmp_path / "ran").read_text().split()) == sorted(f.split()[0] for f in found)
    assert well == (not ended.returncode)


def test_what_the_time_of_the_call_shows():
    """`[ -d web ] && ninja` took a minute: nothing else in it can take that long, so it ran."""
    for line in ("[ -d web ] && ninja", "cd web || exit 0; ninja; echo $?", "source .venv/bin/activate && ninja", "command -v x || exit; ninja 2>&1 | tail"):
        assert look(line, long=True) == (["ninja"], False) and look(line) == ([], True), line
    # (or something else took it)
    for line in ("npm ci && ninja; echo", "[ -d a ] && ninja; [ -d b ] && go build ./...; echo", "grep -rq x . && ninja; echo", "go build ./... && ninja; echo", "[ -d a ] || ninja"):
        assert look(line, long=True)[1] and "ninja" not in look(line, long=True)[0], line


@pytest.mark.parametrize("line, loose", [
    ("ninja &", True), ("nohup ninja > log 2>&1 &\necho $!", True), ("(cd / && ninja) & sleep 1", True), ("bash -c 'ninja &'", True), ("ninja & [ -f x ] && wait", True),
    ("ninja & wait", False), ("for i in 1 2; do ninja & done\nwait", False), ("sleep 5 & ninja", False), ("ninja &> log", False), ("ninja 2>&1 && ls", False)])
def test_what_was_left_running(line, loose):
    assert past_line.look(line, "/", HOOK).loose == loose


def test_a_script_that_is_not_in_the_line():
    assert [past_line.look(line, "/", HOOK).script for line in ("bash ci.sh", "./ci.sh --all", ". ./ci.sh", "curl x | bash", "ls ci.sh", "source .venv/bin/activate", "bash -c ls")] == [
        True] * 4 + [False] * 3


@pytest.mark.parametrize("line", [
    "timeout 600 ninja", "command ninja", "sudo ninja", "A=1 B='x y' ninja", "loadcap run -q --cpu 2 -- ninja", "~/.local/bin/loadcap run ninja",
    "bash -lc 'ninja'", "ninja >out.txt 2>&1 &", "cat <<< ninja; ninja", "diff <(ninja) /dev/null", "a=(1 2); ninja", "ls *(N); ninja", "$PY -c 1; ninja",
    "echo $'it\\'s'; ninja", "git commit -m \"$(cat <<'EOF'\nDon't (\nEOF\n)\"; ninja"])
def test_other_ways_to_start_one(line):
    assert look(line) == (["ninja"], False)


def test_a_command_behind_loadcap_run_is_known_as_one():
    assert [h[4] for h in past_line.look("ninja; loadcap run -- bash -c 'cd /; go build ./...'", "/", HOOK).hits] == [False, True]


@pytest.mark.parametrize("line", [
    "./our-queue -- ninja", "flock /tmp/lock ninja", "bash ci.sh ninja", "if [ -d x ]; then ninja; fi", "true || ninja", "case $1 in b) ninja;; esac",
    "npm run build",                                    # (the folder is gone)
    "npm test ')", "(ninja", "cat <<E\n$(ninja)\nE", "echo ninja | sh", "eval \"$(echo ninja)\"", "trap 'ninja' EXIT", "a=(go build); \"${a[@]}\"",
    "echo 'ninja' >> b.sh; bash b.sh", "while true; do [ -d x ] && break; exit; done; ninja", "for f in *.nothing; do ls $f; done; ninja", "break; ninja; echo", "cat > b.sh <<'E'\nexit\nE\ncat >> b.sh <<'E'\nninja\nE\nbash b.sh", "repeat 3 ninja", "$PM run build"])
def test_what_it_cannot_judge(line):
    assert look(line) == ([], True)


@pytest.mark.parametrize("line", [
    "ls", "git commit -m 'ninja'", "git log -- ninja", "ssh host ninja", "ssh host <<'E'\nninja\nE", "python3 - <<'E'\nninja\nE", "grep -rn 'npm test' .",
    "docker run image -- npm test", "echo 'not closed", "ninja --help", "swift build --help-hidden", "npm install", "cat ci.sh"])
def test_where_nothing_is(line):
    assert look(line) == ([], False)


def test_the_folder_goes_along(tmp_path):
    for d in ("web", "api", ".git"):
        (tmp_path / d).mkdir()
    (tmp_path / "web" / "package.json").write_text('{"scripts": {"build": "vite build"}}')
    for line in ("cd web && npm run build", "D=web; cd \"$D\" && npm run build", "for d in api web; do (cd $d && npm run build); done", "(cd api; ls); cd web; npm run build",
                 "cd api && cd \"$(git rev-parse --show-toplevel)/web\" && npm run build", "cd \"$PWD/web\"; npm run build", "pushd web; npm run build"):
        seen = past_line.look(line, str(tmp_path), HOOK)
        assert [(h[0], h[3]) for h in seen.hits] == [("npm run build", str(tmp_path / "web"))], line
    # (where it went is not known, or whether it went there)
    for line in ("cd \"$WHERE\" && npm run build", "[ -d web ] && cd web; npm run build", "cd web; popd; npm run build"):
        assert look(line, tmp_path) == ([], True), line


def test_what_else_ran():
    assert [past_line.look(line, "/", HOOK).others for line in ("cd / && ninja 2>&1 | tail -3; echo $?", "sleep 60; ninja", "bash ci.sh; ninja")] == [False, True, True]
    assert past_line.look("pytest tests/test_a.py", "/", HOOK).light and not past_line.look("pytest", "/", HOOK).light


@pytest.mark.parametrize("line", ["(" * 3000, "$(" * 3000, "`" * 3001, "{ " * 2000, "a " * 50000, "f() { f; f; }; f", "for i in 1 2 3 4 5 6 7 8 9; do " * 9 + "ls" + "; done" * 9,
                                  "if true; then " * 300 + "ls" + "; fi" * 300, "cd 'a\0b' && npm test", "bash -c 'a\\'", "\"$((", "a=(", "case x in", "<<", "$'", "((1", "[[ a"],
                         ids=lambda line: line[:20].replace("\0", "0"))         # (pytest puts the id into the environment: Windows has room for 32767 characters)
def test_no_line_is_too_strange(line):
    past_line.look(line, "/", HOOK)


def test_it_is_not_part_of_the_hook():
    """The hook writes into a line, so it may read only what it understands for sure."""
    names = subprocess.run([sys.executable, "-c", "import loadcap.project_file as p, sys; p.hook_part('pre_tool_use'); print('loadcap.past_line' in sys.modules)"],
                           stdout=subprocess.PIPE, cwd=os.path.dirname(os.path.dirname(past_line.__file__)), check=True).stdout
    assert names.strip() == b"False"
