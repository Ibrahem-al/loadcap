"""`loadcap disk`: what it finds, what it leaves out, and that it only looks."""
import os
import shutil
import subprocess
import sys
import time
import urllib.error
from types import SimpleNamespace

import pytest

from loadcap import cli, disk_cmd
from loadcap.core import Core
from loadcap.db import DB

KB = 1024
LATER = 60.0            # (seconds; far more than any of these takes)


def fill(path, kb=64):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(os.urandom(kb * KB))
    return path


def job(path, last_at=1000.0, running=False):
    return {"path": str(path), "last_at": last_at, "running": running}


def knows(*jobs):
    """A coordinator that knows where these jobs ran."""
    return lambda *_: {"folders": list(jobs), "days": 30, "keep_disk_gb": 0}


def run(api, seconds=LATER, json=False):
    assert disk_cmd.main(SimpleNamespace(seconds=seconds, json=json), api) == 0


@pytest.fixture
def places(tmp_path, monkeypatch):
    """A home folder with projects. (It lies in the temporary folder: that doesn't count here.)"""
    monkeypatch.setattr(disk_cmd, "_temporary", lambda path: "/scratch/" in path.replace(os.sep, "/"))
    monkeypatch.setattr(disk_cmd, "gently", lambda: None)           # (this process goes on)
    home = tmp_path.resolve() / "home"
    home.mkdir()
    monkeypatch.setattr(disk_cmd.os.path, "expanduser", lambda p: str(home) if p == "~" else p)
    return home


def look(home, *jobs, seconds=LATER):
    until = time.monotonic() + seconds
    return disk_cmd.look(disk_cmd.gather(jobs, str(home), until), str(home), until)


def names(found, home):
    return [os.path.relpath(f["path"], str(home)).replace(os.sep, "/") for f in found]


def test_build_folders_by_their_tool_the_largest_first(places):
    app = places / "app"
    fill(app / "Cargo.toml", 1)
    fill(app / "target" / "debug" / "app", 300)
    fill(app / "web" / "package.json", 1)
    fill(app / "web" / "pnpm-lock.yaml", 1)
    fill(app / "web" / "node_modules" / "a" / "node_modules" / "b" / "x.js", 100)
    fill(app / "build" / "notes.txt", 500)          # nothing says that a tool made it
    fill(app / "docs" / "target" / "x", 500)
    copies, builds, skipped = look(places, job(app), job(app / "web"))
    assert (copies, skipped) == ([], 0) and names(builds, places) == ["app/target", "app/web/node_modules"]
    assert [b["how"] for b in builds] == ["cargo clean", "delete it; `pnpm install` brings it back"]
    assert builds[0]["whole"] and 300 * KB <= builds[0]["bytes"] < 400 * KB


@pytest.mark.parametrize("beside, inside, how", [
    (["pom.xml"], [], None), (["gradlew", "build.gradle"], [], "./gradlew clean"), ([], ["CMakeCache.txt"], "cmake --build build --target clean"),
    ([], ["meson-private/x"], "meson compile -C build --clean"),
    (["pubspec.yaml"], [], "flutter clean"), (["Makefile"], [], None),
    (["pyproject.toml"], ["lib/a.py", "bdist.linux-x86_64/x", "temp.linux-x86_64-cpython-313/x"], "delete it; the next build makes it again"),
    (["pyproject.toml"], ["Dockerfile"], None), (["setup.py"], ["lib/a.py", "notes.txt"], None), (["setup.py"], [], None)])
def test_what_made_a_build_folder(tmp_path, beside, inside, how):
    for f in inside:
        fill(tmp_path / f, 1)
    assert disk_cmd.advice("build", set(beside), str(tmp_path), str(tmp_path.parent)) == how


def test_cmake_build_folders_with_any_name(tmp_path):
    fill(tmp_path / "CMakeLists.txt", 1)
    fill(tmp_path / "cmake-build-debug" / "CMakeCache.txt", 1)
    fill(tmp_path / "cmake-build-debug" / "_deps" / "sub" / "CMakeCache.txt", 1)
    fill(tmp_path / "my build" / "CMakeCache.txt", 1)
    fill(tmp_path / "in-source" / "CMakeCache.txt", 1)
    fill(tmp_path / "in-source" / "CMakeLists.txt", 1)
    found = dict(disk_cmd.find(str(tmp_path), time.monotonic() + LATER))
    assert found == {
        str(tmp_path / "cmake-build-debug"): "cmake --build cmake-build-debug --target clean",
        str(tmp_path / "my build"): "cmake --build %s --target clean" % disk_cmd.system.command_line(["my build"]),
    }


def test_a_folder_with_the_source_in_it_is_no_build_folder(tmp_path):
    """`cmake ./src` writes its cache beside src: deleted by hand, the source would go too."""
    fill(tmp_path / "native" / "src" / "CMakeLists.txt", 1)
    fill(tmp_path / "out" / "x", 1)
    for folder in ("native", "out"):
        (tmp_path / folder / "CMakeCache.txt").write_text("# x\nCMAKE_HOME_DIRECTORY:INTERNAL=%s\n" % (tmp_path / "native" / "src").as_posix(),
                                                          encoding="utf-8")
    assert disk_cmd.find(str(tmp_path), time.monotonic() + LATER) == [(str(tmp_path / "out"), "cmake --build out --target clean")]


@pytest.mark.skipif(os.name == "nt", reason="no such names there")
def test_the_name_of_a_cmake_folder_is_shown_as_text(tmp_path):
    fill(tmp_path / "a\x1b[2Kb" / "CMakeCache.txt")
    (_, how), = disk_cmd.find(str(tmp_path), time.monotonic() + LATER)
    assert how == "cmake --build 'a [2Kb' --target clean"


def test_the_cache_of_zig(tmp_path):
    """It only grows."""
    fill(tmp_path / "build.zig", 1)
    fill(tmp_path / ".zig-cache" / "o" / "x", 1)
    assert disk_cmd.find(str(tmp_path), time.monotonic() + LATER) == [(str(tmp_path / ".zig-cache"), "delete it; `zig build` makes it again")]


@pytest.mark.parametrize("folder, marker, how", [
    ("_build", "mix.exs", "delete it; `mix compile` makes it again"),
    ("_build", "dune-project", "dune clean"),
    (".dart_tool", "pubspec.yaml", "delete it; `dart pub get` or `flutter pub get` makes it again"),
    (".angular", "angular.json", "ng cache clean"),
    (".stack-work", "stack.yaml", "stack purge"),
    ("dist-newstyle", "cabal.project", "cabal clean"),
])
def test_build_folders_of_elixir_ocaml_dart_angular_and_haskell(tmp_path, folder, marker, how):
    fill(tmp_path / marker, 1)
    fill(tmp_path / folder / "x", 1)
    assert disk_cmd.find(str(tmp_path), time.monotonic() + LATER) == [(str(tmp_path / folder), how)]


@pytest.mark.parametrize("folder, marker", [
    ("_build", "conf.py"),
    ("_build", None),
    (".dart_tool", None),
    (".angular", None),
    (".stack-work", None),
    ("dist-newstyle", None),
])
def test_those_build_folders_without_their_marker_are_not_found(tmp_path, folder, marker):
    if marker:
        fill(tmp_path / marker, 1)
    fill(tmp_path / folder / "x", 1)
    assert disk_cmd.find(str(tmp_path), time.monotonic() + LATER) == []


def test_build_folder_with_both_mix_and_dune_uses_first_match(tmp_path):
    fill(tmp_path / "mix.exs", 1)
    fill(tmp_path / "dune-project", 1)
    fill(tmp_path / "_build" / "x", 1)
    assert disk_cmd.find(str(tmp_path), time.monotonic() + LATER) == [
        (str(tmp_path / "_build"), "delete it; `mix compile` makes it again")
    ]


@pytest.mark.parametrize("lock, how", [("pnpm-lock.yaml", "pnpm install"), ("yarn.lock", "yarn install"), ("bun.lock", "bun install"),
                                       ("package-lock.json", "npm install"), ("README.md", "npm install")])
def test_a_package_of_a_workspace_gets_the_command_of_the_workspace(places, lock, how):
    """`npm install` fails there on what pnpm, yarn and bun write as workspace:*, when node_modules is deleted already."""
    fill(places / "yarn.lock", 1)           # above the project: not its own
    fill(places / "mono" / lock, 1)
    fill(places / "mono" / "packages" / "web" / "package.json", 1)
    fill(places / "mono" / "packages" / "web" / "node_modules" / "x")
    fill(places / "mono" / "android" / "gradlew", 1)
    fill(places / "mono" / "android" / "app" / "build.gradle", 1)
    fill(places / "mono" / "android" / "app" / "build" / "x")
    found = {os.path.basename(path): how for path, how in disk_cmd.find(str(places / "mono"), time.monotonic() + LATER)}
    assert found == {"node_modules": "delete it; `%s` brings it back" % how, "build": os.path.join("..", "gradlew") + " clean"}


@pytest.mark.skipif(not shutil.which("git"), reason="needs git")
def test_worktrees_come_first_with_their_build_folders(places, capsys):
    def git(*args):
        subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com"] + list(args), check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    repo = places / "repo"
    fill(repo / "Cargo.toml", 1)
    git("init")
    git("add", ".")
    git("commit", "-m", "x", "--no-gpg-sign")
    git("worktree", "add", "-b", "one", str(places / "wt" / "one"))
    git("worktree", "add", "--detach", str(places / "wt" / "two"))
    fill(places / "wt" / "one" / "target" / "x", 200)
    fill(places / "wt" / "one" / "notes", 50)
    fill(repo / "target" / "x", 20)
    copies, builds, _ = look(places, job(repo))         # (no job ran in the worktrees: git names them)
    assert names(copies, places) == ["wt/one", "wt/two"] and names(builds, places) == ["wt/one/target", "repo/target"]
    assert copies[0]["bytes"] >= builds[0]["bytes"] + 50 * KB and copies[0]["last_at"] == 0
    run(knows(job(repo)))
    out = capsys.readouterr().out
    first, others = out.split("Other build folders")
    assert "MB of it in target" in first and "target\n" in others and os.path.join("wt", "one") not in others         # (each is counted once)
    assert "`git worktree remove` deletes ignored files such as .env without asking" in first


def test_a_copy_in_a_temporary_folder(places):
    copy = places / "scratch" / "copy"
    fill(copy / "src", 80)
    old = time.time() - 3 * 86400
    for f in (copy / "src", copy):
        os.utime(str(f), (old, old))
    copies, builds, _ = look(places, job(copy, running=True))
    assert names(copies, places) == ["scratch/copy"] and builds == []
    assert copies[0]["running"]


def test_the_home_folder_and_folders_that_are_gone_are_not_searched(places):
    fill(places / "Cargo.toml", 1)
    fill(places / "target" / "x")
    assert look(places, job(places), job(places.parent), job(places / "gone")) == ([], [], 0)


def test_links_are_not_followed_and_shared_files_free_nothing(places):
    app, other = places / "app", places / "other"
    big = fill(other / "store" / "big", 900)
    fill(app / "package.json", 1)
    fill(app / "node_modules" / "own", 40)
    try:
        os.link(str(big), str(app / "node_modules" / "shared"))         # as pnpm does
        os.symlink(str(other), str(app / "node_modules" / "link"))
        os.symlink(str(other / "store"), str(app / ".next"))
    except OSError:
        pytest.skip("no links here")
    os.link(str(app / "node_modules" / "own"), str(app / "node_modules" / "own2"))      # both names are in it: counted once
    _, builds, _ = look(places, job(app))
    assert names(builds, places) == ["app/node_modules"] and 40 * KB <= builds[0]["bytes"] < 80 * KB


def test_another_volume_is_not_entered(places, monkeypatch):
    fill(places / "app" / "Cargo.toml", 1)
    fill(places / "app" / "target" / "x")
    monkeypatch.setattr(disk_cmd, "_same_volume", lambda st, dev: False)
    assert look(places, job(places / "app"))[1] == []


def test_nothing_is_asked_of_a_network_volume_that_may_be_gone(places, monkeypatch):
    """Any question to a dead one can hang without end."""
    away = os.path.join(os.sep, "Volumes", "nas", "app")
    for name in ("stat", "lstat"):
        def asked(path, *args, _real=getattr(os, name), **kw):
            return pytest.fail("asked " + path) if str(path).startswith(os.path.dirname(away)) else _real(path, *args, **kw)
        monkeypatch.setattr(os, name, asked)
    monkeypatch.setattr(disk_cmd, "remote", lambda path: path.startswith(away))
    run(knows(job(away)))


def test_it_says_that_it_did_not_look_at_a_network_volume(places, monkeypatch, capsys):
    """All of /mnt/c in WSL is one: "none found" was all that people with their projects there read."""
    monkeypatch.setattr(disk_cmd, "remote", lambda path: "nas" in path)
    line = "Not looked at: 1 folder on a network volume."
    for name in ("nas", "app"):
        run(knows(job(places / name)))
        assert (line in capsys.readouterr().out) == (name == "nas")


@pytest.mark.parametrize("code, words", [
    (404, "The coordinator is older than this command, so"),
    (500, "The coordinator doesn't answer, so"),
    (None, "The coordinator doesn't answer, so")])
def test_an_older_coordinator_is_not_called_silent(places, monkeypatch, capsys, code, words):
    (places / "app").mkdir(exist_ok=True)
    monkeypatch.chdir(places / "app")

    def api(*_):
        raise urllib.error.HTTPError("/disk", code, "", {}, None) if code else ConnectionError("refused")
    run(api)
    out = capsys.readouterr().out
    assert words in out and ("`loadcap shutdown`, then `loadcap start`" in out) == ("older" in words)


def test_when_the_time_is_up_it_does_not_say_that_there_is_nothing(places, capsys):
    for seconds, up in ((-1, True), (LATER, False)):
        run(knows(job(places / "app")), seconds)
        out = capsys.readouterr().out
        assert ("The time was up" in out, "\nNo worktrees" in out, out[0] == "\n") == (up, not up, False)


def test_when_the_time_is_up_it_says_at_least(places, monkeypatch):
    fill(places / "app" / "Cargo.toml", 1)
    fill(places / "app" / "target" / "x")
    assert look(places, job(places / "app"), seconds=-1) == ([], [], 1)
    monkeypatch.setattr(disk_cmd, "FOLDER_S", -1.0)
    assert [b["whole"] for b in look(places, job(places / "app"))[1]] == [False]


def test_one_big_folder_does_not_take_the_time_of_the_others(places, monkeypatch):
    for n in range(10):
        fill(places / ("p%d" % n) / "Cargo.toml", 1)
        fill(places / ("p%d" % n) / "target" / "x", 1)
    given, real = [], disk_cmd.weigh
    monkeypatch.setattr(disk_cmd, "weigh", lambda path, until, known=None: given.append(until - time.monotonic()) or real(path, until, known))
    look(places, *[job(places / ("p%d" % n)) for n in range(10)], seconds=20.0)
    assert len(given) >= 10 and given[0] <= 6.1 and given[9] > given[0]


def test_the_command_says_all_of_it_and_deletes_nothing(places, monkeypatch, capsys, tmp_path):
    core = Core(DB(str(tmp_path / "c.db")))
    core.update_settings({"keep_disk_gb": 5})
    app = places / "app"
    fill(app / "Cargo.toml", 1)
    x = fill(app / "target" / "x", 2048)
    sid = core.register_session({"name": "a"})["session_id"]
    jid = core.create_job({"session_id": sid, "label": "b", "cwd": str(app)})["job_id"]
    core.create_job({"session_id": sid, "label": "no folder"})
    monkeypatch.setattr(cli, "api", lambda method, path: core.disk_view())

    def said():
        assert cli.cmd_disk(cli.build_parser().parse_args(["disk"])) == 0
        return capsys.readouterr().out
    out = said()
    assert "(new jobs wait below 5 GB)" in out and "a loadcap job is running in this project: leave it" in out
    core.db.update("jobs", "id", jid, {"state": "finished", "ended_at": time.time() - 7200})
    out = said()
    assert "2 MB  ~%sapp%starget" % (os.sep, os.sep) in out and "last job here 2 h 0 min ago" in out and "cargo clean" in out
    assert out.rstrip().endswith("Nothing was deleted.") and x.exists()
    assert ("Windows doesn't delete files that are in use" in out) == disk_cmd.system.WINDOWS
    core.db.update("jobs", "id", jid, {"ended_at": time.time() - 40 * 86400})
    assert core.disk_view()["folders"] == []

    def down(method, path):
        raise ConnectionError("refused")
    monkeypatch.setattr(cli, "api", down)
    monkeypatch.chdir(app)
    out = said()
    assert "only this project is looked at" in out and "cargo clean" in out


def test_git_is_asked_before_the_priority_is_lowered(places, monkeypatch):
    """It has 5 s to answer: on a busy computer it could miss that at the lowest priority, and its worktrees would be missing."""
    fill(places / "app" / "x")
    done = []
    monkeypatch.setattr(disk_cmd, "worktrees", lambda root: done.append("git") or [])
    monkeypatch.setattr(disk_cmd, "gently", lambda: done.append("gently"))
    run(knows(job(places / "app")))
    assert done == ["git", "gently"]


def test_no_seconds():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["disk", "--seconds", "0"])
    assert cli.build_parser().parse_args(["disk"]).seconds == 20


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS's background priority")
def test_it_does_not_go_to_the_background_of_macos():
    """There a busy Mac leaves it next to nothing: `loadcap disk` took minutes and found nothing."""
    code = "import os; from loadcap import disk_cmd; print(os.getpriority(4, 0)); disk_cmd.gently(); print(os.getpriority(4, 0), os.getpriority(0, 0)); " \
           "disk_cmd.gently(); disk_cmd.gently()"
    before, after, nice = map(int, subprocess.run([sys.executable, "-c", code], stdout=subprocess.PIPE, check=True).stdout.split())
    assert after == before and nice >= 10       # (1 before: the tests are at background priority themselves)


def test_disk_json_reports_all_folders_and_notes(places, capsys):
    import json

    app = places / "app"
    fill(app / "Cargo.toml", 1)
    for i in range(12):
        fill(app / "target" / ("xx%d" % i), 10)
    args = cli.build_parser().parse_args(["disk", "--json"])
    assert disk_cmd.main(args, knows(job(app))) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1 and data["complete"] is True
    assert len(data["folders"]) == 1
    folder = data["folders"][0]
    assert folder["kind"] == "build"
    assert folder["path"] == str(app / "target")
    assert folder["bytes"] >= 120 * KB
    assert folder["whole"] is True
    assert folder["written"] > 0 and folder["last_job"] == 1000.0
    assert folder["running"] is False and folder["how"] == "cargo clean"
    assert data["notes"] == []


def test_disk_json_reports_null_last_job(places, capsys):
    import json

    app = places / "app"
    fill(app / "Cargo.toml", 1)
    fill(app / "target" / "x", 10)
    args = cli.build_parser().parse_args(["disk", "--json"])
    assert disk_cmd.main(args, knows(job(app, last_at=0))) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1 and data["complete"] is True
    assert any(f["last_job"] is None and f["how"] == "cargo clean" for f in data["folders"])


def test_disk_json_marks_incomplete_when_time_is_up(places, capsys):
    import json

    app = places / "app"
    fill(app / "Cargo.toml", 1)
    fill(app / "target" / "x", 10)
    args = cli.build_parser().parse_args(["disk", "--json", "--seconds", "0.001"])
    assert disk_cmd.main(args, knows(job(app))) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["schema"] == 1 and data["complete"] is False
    assert isinstance(data["folders"], list)
    assert any("The time was up" in n for n in data["notes"])
