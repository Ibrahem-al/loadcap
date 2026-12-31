"""What a system cannot do yet (system.UNSUPPORTED: Windows) is refused in words, and nothing offers it. Runs everywhere."""
import pytest

from loadcap import cli, doctor, init_asks, run_cmd, run_memory, service, system
from loadcap.check import NOTE, OK
from made_up import coordinator


@pytest.fixture(autouse=True)
def windows(home, monkeypatch):
    monkeypatch.setattr(system, "UNSUPPORTED", {k: "%s: not here yet" % k for k in ("leftovers", "awake")})
    return home


def test_a_memory_limit_that_windows_does_not_take_is_never_dropped_in_silence(monkeypatch, capfd):
    class NoLimit(Exception):
        pass
    started = []

    def start(cmd, env, own_group, max_bytes=None):
        if max_bytes:
            raise NoLimit("no job object")
        started.append(cmd)
        return type("Proc", (), {"wait": lambda self: 7, "pid": 1})()
    for name, value in (("WINDOWS", True), ("NoLimit", NoLimit), ("start", start)):
        monkeypatch.setattr(system, name, value, raising=False)
    monkeypatch.setattr(run_memory.sys, "platform", "win32")          # (on Linux the kernel would be asked)
    asked, default = run_memory.Limit(8, None, ["x"]), run_memory.Limit(None, None, ["x"])
    assert run_cmd._call(["x"], asked) == 69 and not started
    assert capfd.readouterr().err == "loadcap run: --max-ram cannot be held here, so the command was not run: no job object\n"
    default.gb = 8.0            # (config.json)
    assert run_cmd._call(["x"], default) == 7 and started and default.report() == {}
    assert capfd.readouterr().err == "loadcap run: the memory limit is NOT held now: Windows has not taken the limit (no job object)\n"


def test_what_is_said_when_windows_has_refused_memory():
    limit, gb = run_memory.Limit(8, None, ["node"]), run_memory.GB
    top = [("node.exe", 11, 7 * gb), ("node.exe", 12, gb // 100)]
    limit.how = type("Memory", (), {"over": lambda self, rc: {"asked": True, "top": top}})()
    assert limit.ended(1) == 122 and limit.report()["memory_limit_gb"] == 8
    words = limit.words({"asked": True, "top": top})
    assert "'node' asked for more than the 8 GB it may use (--max-ram)" in words and "most of it: node.exe 7 GB (pid 11)\n" in words
    assert "most of it" not in limit.words({"asked": True, "top": top[1:]})


def test_what_used_most_is_named_in_sizes_that_say_something():
    """`hostname.exe 0.00049 GB`"""
    limit, mb = run_memory.Limit(0.001, None, ["x"]), 1 << 20
    assert "most of it" not in limit.words({"asked": True, "top": [("hostname.exe", 11, mb // 2)]})
    words = limit.words({"asked": True, "top": [("a", 1, 7488 * mb), ("b", 2, 420 * mb), ("c", 3, 50 * mb), ("d", 4, 9 * mb)]})
    assert "most of it: a 7.3 GB (pid 1), b 0.41 GB (pid 2), c 50 MB (pid 3)\n" in words


def test_leftovers(capsys):
    with pytest.raises(cli.UsageError, match="leftovers: not here yet"):
        cli.cmd_leftovers(cli.build_parser().parse_args(["leftovers"]))


@pytest.mark.parametrize("option", [[], ["--file"], ["--write"]])
def test_the_hook_for_other_agents(monkeypatch, home, option):
    """Also where the hook of Claude Code and Codex works: this one needs sh and signal.alarm."""
    monkeypatch.setattr(system, "UNSUPPORTED", {"hook_command": "hook_command: not here yet"})
    monkeypatch.setattr("sys.stdin", None)
    for agent in ("cline", "copilot", "crush", "kilo", "opencode", "pi", "qwen"):
        with pytest.raises(cli.UsageError, match="hook: hook_command: not here yet"):
            cli.cmd_hook(cli.build_parser().parse_args(["hook", agent] + option))
    assert not (home / ".cline").exists() and not (home / ".config").exists() and not (home / ".copilot").exists()


def test_shims(monkeypatch, home, capsys):
    monkeypatch.setattr(system, "UNSUPPORTED", {"shims": "shims: not here yet"})
    for words in ([], ["add", "cargo"], ["remove"]):
        args = cli.build_parser().parse_args(["shims"] + words)
        assert args.fn(args) == 1
        assert capsys.readouterr() == ("", "loadcap shims: shims: not here yet\n")


def test_awake():
    with pytest.raises(cli.UsageError, match="awake: not here yet"):
        cli.cmd_awake(cli.build_parser().parse_args(["awake"]))


def test_init_does_not_ask(home, monkeypatch):
    (home / ".codex").mkdir()
    monkeypatch.setattr("sys.stdin", None)      # (never looked at: select() knows only sockets on Windows)
    assert init_asks.new_agents() == ["codex"] and not init_asks.somebody_there() and init_asks.ask() == []


@pytest.mark.parametrize("there", [True, False])
def test_doctor_looks_for_the_start_at_login(monkeypatch, there):
    monkeypatch.setattr(service, "is_default", lambda: True)
    monkeypatch.setattr(system, "login_there", lambda home: there)
    state, _, words = doctor.check_service()
    assert (state, "is among the programs" in words, "loadcap init" in words) == (OK if there else NOTE, there, not there)


def test_the_dashboard_knows_what_not_to_offer(tmp_path):
    """(web/scripts/check-controls.mjs has the page's side)"""
    core = coordinator(tmp_path / "q.db")
    assert core.build_state()["server"]["unsupported"] == {k: "%s: not here yet" % k for k in ("leftovers", "awake")}
    assert "unsupported" not in core.public_snapshot()["server"]
