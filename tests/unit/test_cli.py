import pytest

from loadcap import cli, external_cap


def test_run_defaults_are_two_cores_and_two_gb():
    a = cli.build_parser().parse_args(["run", "--", "echo", "hi"])
    assert (a.cpu, a.ram, a.gpu) == (2.0, 2.0, False)
    assert a.cmd[-2:] == ["echo", "hi"]


def test_screen_command_is_gone():
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["screen", "shot"])


def test_version_flag(capsys):
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["--version"])
    assert "loadcap " in capsys.readouterr().out


def test_external_cap_reader(tmp_path):
    p = tmp_path / "cap.json"
    assert external_cap.read(str(p)) == (1.0, False)
    p.write_text('{"duty": 0.05, "bg": true, "expires": 9e12}')
    assert external_cap.read(str(p)) == (0.2, True)          # clamped to the floor
    p.write_text("not json")
    assert external_cap.read(str(p)) == (1.0, False)


def test_sysmon_sample_has_the_fields_the_guard_reads():
    from loadcap import sysmon
    s = sysmon.sample()
    for k in ("cpu_pct", "cores", "ram_total_gb", "ram_available_gb", "pressure", "swap_used_mb", "swap_total_mb"):
        assert k in s
    assert s["pressure"] in ("normal", "warn", "critical")
