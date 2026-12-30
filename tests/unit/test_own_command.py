"""GET /settings names the loadcap command that is certain to know --approx-cpu/--approx-ram, or none."""
import os
import subprocess
import sys

import pytest

from loadcap import cli, own_command


@pytest.fixture
def venv(tmp_path, monkeypatch):
    """What an installation in a virtual environment looks like, with this package in it."""
    lib, scripts = tmp_path / "v" / "lib" / "site-packages", tmp_path / "v" / "bin"
    (lib / "loadcap").mkdir(parents=True)
    scripts.mkdir()
    (lib / "loadcap" / "cli.py").write_text(open(cli.__file__).read())
    (scripts / "loadcap").write_text("#!%s\n" % sys.executable)
    monkeypatch.setattr(own_command, "HERE", str(lib / "loadcap"))
    monkeypatch.setattr(own_command.sysconfig, "get_path", lambda n: str(lib if n == "purelib" else scripts))
    monkeypatch.setattr(own_command.sys, "prefix", str(tmp_path / "v"))
    monkeypatch.setattr(own_command.sys, "base_prefix", "/usr")
    own_command._seen.clear()
    yield lib, scripts
    own_command._seen.clear()


def test_an_installed_loadcap_names_its_own_command(venv):
    assert own_command.approx_command() == os.path.realpath(str(venv[1] / "loadcap"))


def test_a_version_without_the_options_installed_over_a_running_coordinator_is_not_named(venv):
    assert own_command.approx_command()
    (venv[0] / "loadcap" / "cli.py").write_text("# 0.2.1\n")
    assert own_command.approx_command() is None
    (venv[0] / "loadcap" / "cli.py").unlink()
    assert own_command.approx_command() is None


def test_a_clone_is_named_only_when_the_command_imports_it(venv, tmp_path, monkeypatch):
    clone = tmp_path / "clone" / "loadcap"
    clone.mkdir(parents=True)
    (clone / "cli.py").write_text(open(cli.__file__).read())
    monkeypatch.setattr(own_command, "HERE", str(clone))
    assert own_command.approx_command() is None         # `python -m` in a clone, beside an installed loadcap
    (venv[0] / "loadcap" / "cli.py").unlink()
    (venv[0] / "loadcap").rmdir()
    assert own_command.approx_command() is None
    (venv[0] / "_loadcap.pth").write_text(str(clone.parent) + "\n")         # pip install -e
    assert own_command.approx_command()


def test_a_shared_folder_of_commands_counts_only_for_the_python_that_owns_the_command(venv, monkeypatch):
    monkeypatch.setattr(own_command.sys, "base_prefix", own_command.sys.prefix)
    assert own_command.approx_command()
    (venv[1] / "loadcap").write_text("#!/usr/bin/some-other-python\n")
    assert own_command.approx_command() is None


def test_it_is_not_a_setting(tmp_path):
    from loadcap.core import Core
    from loadcap.db import DB
    c = Core(DB(str(tmp_path / "s.db")))
    c.update_settings({"approx_command": "/x", "stall_steps": 7})
    assert "approx_command" not in c.settings() and not c.db.q("SELECT * FROM settings WHERE key='approx_command'")
    assert "approx_command" not in str(c.public_snapshot()) and "approx_command" not in str(c.build_state())


def test_get_settings_has_it_and_put_does_not(tmp_path):
    import json
    import urllib.request
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from instance import Instance
    with Instance() as inst:
        with urllib.request.urlopen(inst.url + "/settings") as r:
            assert "approx_command" in json.load(r)
        req = urllib.request.Request(inst.url + "/settings", b'{"stall_steps": 5, "approx_command": "/x"}',
                                     {"Content-Type": "application/json"}, method="PUT")
        with urllib.request.urlopen(req) as r:
            assert "approx_command" not in json.load(r)


def test_the_options_exist_and_only_the_ram_guess_is_in_the_help():
    a = cli.build_parser().parse_args(["run", "--approx-cpu", "4", "--approx-ram", "3.5", "--", "x"])
    assert (a.approx_cpu, a.approx_ram, a.cpu, a.ram) == (4.0, 3.5, None, None)
    out = subprocess.run([sys.executable, "-m", "loadcap", "run", "--help"], stdout=subprocess.PIPE, cwd=os.path.dirname(
        os.path.dirname(os.path.abspath(cli.__file__)))).stdout.decode()
    assert "--approx-ram" in out and "--approx-cpu" not in out
