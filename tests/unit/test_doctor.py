import json
import os
import sqlite3

import pytest

from loadcap import agents, cli, doctor, install, service


@pytest.fixture
def relay_home(home, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(home))
    monkeypatch.delenv("LOADCAP_DB", raising=False)
    monkeypatch.delenv("LOADCAP_RELAY_TOKEN", raising=False)
    return home


def _token(home, mode=0o600):
    p = home / "relay.token"
    p.write_text("secret")
    os.chmod(p, mode)
    return p


def test_doctor_is_a_cli_command():
    assert cli.build_parser().parse_args(["doctor"]).fn is cli.cmd_doctor


def test_a_down_coordinator_is_a_problem(monkeypatch):
    monkeypatch.setattr(service, "healthy", lambda **kw: False)
    c = doctor.check_coordinator()
    assert c.status == doctor.PROBLEM and "loadcap start" in c.hint


def test_a_version_mismatch_is_a_warning(monkeypatch):
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(doctor, "_server_version", lambda: "9.9.9")
    c = doctor.check_coordinator()
    assert c.status == doctor.WARNING and "9.9.9" in c.detail and doctor.__version__ in c.detail


def test_a_matching_version_is_ok(monkeypatch):
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    monkeypatch.setattr(doctor, "_server_version", lambda: doctor.__version__)
    assert doctor.check_coordinator().status == doctor.OK


def test_port_used_by_something_else_is_a_problem(monkeypatch):
    monkeypatch.setattr(doctor, "_port_busy", lambda port: True)
    monkeypatch.setattr(service, "healthy", lambda **kw: False)
    c = doctor.check_port()
    assert c.status == doctor.PROBLEM and "LOADCAP_PORT" in c.hint


def test_port_used_by_loadcap_is_ok(monkeypatch):
    monkeypatch.setattr(doctor, "_port_busy", lambda port: True)
    monkeypatch.setattr(service, "healthy", lambda **kw: True)
    assert doctor.check_port().status == doctor.OK


def test_a_free_port_is_ok(monkeypatch):
    monkeypatch.setattr(doctor, "_port_busy", lambda port: False)
    assert doctor.check_port().status == doctor.OK


def test_relay_without_a_site_is_ok(relay_home):
    cs = doctor.check_relay({"public_site_url": ""})
    assert [c.status for c in cs] == [doctor.OK]


def test_relay_site_must_be_https(relay_home):
    _token(relay_home)
    cs = doctor.check_relay({"public_site_url": "http://relay.example"})
    assert any(c.status == doctor.PROBLEM and "https" in c.detail for c in cs)


def test_relay_token_must_exist(relay_home):
    cs = doctor.check_relay({"public_site_url": "https://relay.example"})
    assert any(c.status == doctor.PROBLEM and "missing" in c.detail for c in cs)


def test_relay_token_mode_must_be_600(relay_home):
    _token(relay_home, 0o644)
    cs = doctor.check_relay({"public_site_url": "https://relay.example"})
    assert any(c.status == doctor.WARNING and "644" in c.detail for c in cs)


def test_relay_token_with_mode_600_is_ok(relay_home):
    _token(relay_home)
    cs = doctor.check_relay({"public_site_url": "https://relay.example"})
    assert all(c.status == doctor.OK for c in cs)


def test_relay_token_from_the_environment_needs_no_file(relay_home, monkeypatch):
    monkeypatch.setenv("LOADCAP_RELAY_TOKEN", "from-env")
    cs = doctor.check_relay({"public_site_url": "https://relay.example"})
    assert all(c.status == doctor.OK for c in cs)


def test_settings_are_read_from_the_database_when_the_coordinator_is_down(relay_home, monkeypatch):
    monkeypatch.setattr(service, "healthy", lambda **kw: False)
    con = sqlite3.connect(str(relay_home / "state.db"))
    con.execute("CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT)")
    con.execute("INSERT INTO settings VALUES (?, ?)", ("public_site_url", json.dumps("https://relay.example")))
    con.commit()
    con.close()
    assert doctor._settings() == {"public_site_url": "https://relay.example"}


def test_agent_rules_are_reported_per_agent(home):
    agents.install(["codex"], say=lambda *_: None)
    cs = {c.name: c for c in doctor.check_agents()}
    assert cs["agent codex"].status == doctor.OK and "rules block" in cs["agent codex"].detail
    assert cs["agent claude"].status == doctor.OK and "not detected" in cs["agent claude"].detail


def test_a_detected_agent_without_the_block_is_a_warning(home):
    (home / ".gemini").mkdir()
    cs = {c.name: c for c in doctor.check_agents()}
    assert cs["agent gemini"].status == doctor.WARNING
    assert "agents install --gemini" in cs["agent gemini"].hint


def _helper_dirs(tmp_path, monkeypatch):
    src, dst = tmp_path / "src", tmp_path / "bin"
    src.mkdir()
    dst.mkdir()
    for h in install.HELPERS:
        (src / (h + ".swift")).write_text("// source")
    monkeypatch.setattr(install, "SRC", str(src))
    monkeypatch.setattr(install, "bin_dir", lambda: str(dst))
    return src, dst


def test_missing_helpers_are_a_warning(tmp_path, monkeypatch):
    _helper_dirs(tmp_path, monkeypatch)
    c = doctor.check_helpers()
    assert c.status == doctor.WARNING and "missing" in c.detail


def test_stale_helpers_are_a_warning(tmp_path, monkeypatch):
    _src, dst = _helper_dirs(tmp_path, monkeypatch)
    for h in install.HELPERS:
        p = dst / h
        p.write_text("")
        os.utime(p, (1, 1))
    c = doctor.check_helpers()
    assert c.status == doctor.WARNING and "older than their sources" in c.detail


def test_fresh_helpers_are_ok(tmp_path, monkeypatch):
    src, dst = _helper_dirs(tmp_path, monkeypatch)
    for h in install.HELPERS:
        os.utime(src / (h + ".swift"), (1, 1))
        (dst / h).write_text("")
    assert doctor.check_helpers().status == doctor.OK


def test_missing_swiftc_is_a_warning(monkeypatch):
    monkeypatch.setattr(doctor.shutil, "which", lambda name: None)
    assert doctor.check_swiftc().status == doctor.WARNING


def test_a_missing_memory_pressure_source_is_a_warning(tmp_path, monkeypatch):
    monkeypatch.setattr(doctor, "PSI_MEMORY", str(tmp_path / "absent"))
    assert doctor.check_memory_pressure().status == doctor.WARNING


def test_a_readable_memory_pressure_source_is_ok(tmp_path, monkeypatch):
    p = tmp_path / "memory"
    p.write_text("some avg10=0.00 avg60=0.00 avg300=0.00 total=0\n")
    monkeypatch.setattr(doctor, "PSI_MEMORY", str(p))
    assert doctor.check_memory_pressure().status == doctor.OK


def test_no_service_installed_is_a_warning(home, monkeypatch):
    monkeypatch.setattr(service, "is_mac", lambda: False)
    monkeypatch.setattr(service, "unit_path", lambda: str(home / "loadcap.service"))
    c = doctor.check_service()
    assert c.status == doctor.WARNING and "install" in c.hint


def test_a_loaded_service_is_ok(home, monkeypatch):
    monkeypatch.setattr(service, "is_mac", lambda: True)
    plist = home / "agent.plist"
    plist.write_text("")
    monkeypatch.setattr(service, "plist_path", lambda: str(plist))
    monkeypatch.setattr(service, "launchd_loaded", lambda: True)
    assert doctor.check_service().status == doctor.OK


def test_exit_status_is_1_only_for_problems(monkeypatch, capsys):
    monkeypatch.setattr(doctor, "checks", lambda: [doctor.Check(doctor.WARNING, "x", "warn", "")])
    assert doctor.run() == 0
    assert capsys.readouterr().out.startswith("warning x")
    monkeypatch.setattr(doctor, "checks", lambda: [doctor.Check(doctor.PROBLEM, "x", "bad", "fix it")])
    assert doctor.run() == 1
    out = capsys.readouterr().out
    assert out.startswith("problem x") and "-> fix it" in out
