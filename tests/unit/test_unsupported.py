"""What a system cannot do yet (system.UNSUPPORTED: Windows) is refused in words, and nothing offers it. Runs everywhere."""
import pytest

from loadcap import agents, check, cli, doctor, init_asks, run_memory, service, system
from loadcap.check import NOTE, OK

quiet = {"say": lambda *_: None}


@pytest.fixture(autouse=True)
def windows(home, monkeypatch):
    monkeypatch.setattr(system, "UNSUPPORTED", {k: "%s: not here yet" % k for k in ("hooks", "leftovers", "max_ram", "awake")})
    return home


def test_a_memory_limit_is_refused_and_the_default_is_left_out(monkeypatch, tmp_path, capfd):
    ran = tmp_path / "ran"
    cmd = ["sh", "-c", "echo x >> '%s'; exit 7" % ran]
    asked, default = run_memory.Limit(8, None, cmd), run_memory.Limit(None, None, cmd)
    assert cli._call(cmd, asked) == 69 and not ran.exists()
    assert "--max-ram cannot be held here, so the command was not run: max_ram: not here yet" in capfd.readouterr().err
    default.gb = 8.0            # (config.json)
    assert cli._call(cmd, default) == 7 and ran.exists() and default.report() == {}
    assert "no memory limit for this run: max_ram: not here yet" in capfd.readouterr().err


def test_leftovers(capsys):
    with pytest.raises(cli.UsageError, match="leftovers: not here yet"):
        cli.cmd_leftovers(cli.build_parser().parse_args(["leftovers"]))


def test_awake():
    with pytest.raises(cli.UsageError, match="awake: not here yet"):
        cli.cmd_awake(cli.build_parser().parse_args(["awake"]))


def test_init_does_not_ask(home, monkeypatch):
    (home / ".codex").mkdir()
    monkeypatch.setattr("sys.stdin", None)      # (never looked at: select() knows only sockets on Windows)
    assert init_asks.new_agents() == ["codex"] and not init_asks.somebody_there() and init_asks.ask() == []


def test_doctor_says_nothing_about_hooks(home):
    (home / ".codex").mkdir()
    assert check.agent("codex") == (NOTE, "does not know about loadcap yet: loadcap agents install --codex")
    agents.install(["codex"], **quiet)
    assert check.agent("codex") == (OK, "its instructions have loadcap's rules")


@pytest.mark.parametrize("there", [True, False])
def test_doctor_looks_for_the_start_at_login(monkeypatch, there):
    monkeypatch.setattr(service, "is_default", lambda: True)
    monkeypatch.setattr(system, "login_there", lambda home: there)
    state, _, words = doctor.check_service()
    assert (state, "is among the programs" in words, "loadcap init" in words) == (OK if there else NOTE, there, not there)
