import plistlib

from loadcap import install, service


def test_plist_is_valid_and_points_at_this_python(home):
    d = plistlib.loads(install.plist_text().encode())
    assert d["Label"] == service.LABEL
    assert d["ProgramArguments"][1:] == ["-m", "loadcap.server"]
    assert d["KeepAlive"] is True and d["RunAtLoad"] is True
    assert d["StandardOutPath"].endswith("coordinator.log")


def test_service_file_survives_a_homebrew_upgrade(home, tmp_path, monkeypatch):
    keg = tmp_path / "Cellar" / "loadcap" / "0.1.0" / "libexec" / "bin"
    keg.mkdir(parents=True)
    (keg / "python").write_text("")
    monkeypatch.setattr(service.sys, "executable", str(keg / "python"))
    assert str(keg / "python") in install.plist_text()              # no opt link: the path as it is
    (tmp_path / "opt").mkdir()
    (tmp_path / "opt" / "loadcap").symlink_to(tmp_path / "Cellar" / "loadcap" / "0.1.0")
    for text in (install.plist_text(), install.unit_text()):
        assert "Cellar" not in text and str(tmp_path / "opt/loadcap/libexec/bin/python") in text


def test_unit_file_runs_the_server(home):
    text = install.unit_text()
    assert "ExecStart=" in text and "-m loadcap.server" in text and "KillMode=process" in text


def test_service_is_not_installed_for_a_non_default_instance(home, monkeypatch):
    monkeypatch.setenv("LOADCAP_PORT", "7809")
    assert install.install_service(load=False).startswith("skipped")


def test_install_without_loading_writes_the_service_file(home, monkeypatch):
    monkeypatch.delenv("LOADCAP_PORT", raising=False)
    monkeypatch.delenv("LOADCAP_HOME", raising=False)
    msg = install.install_service(load=False)
    assert msg.startswith("wrote"), msg
    path = service.plist_path() if service.is_mac() else service.unit_path()
    assert str(home) in path
    first = open(path).read()
    install.install_service(load=False)             # idempotent
    assert open(path).read() == first


def test_compile_helpers_skips_cleanly_without_swiftc(home, monkeypatch):
    monkeypatch.setattr(install.shutil, "which", lambda name: None)
    out = install.compile_helpers(say=lambda *_: None)
    assert set(out) == set(install.HELPERS) and all(v.startswith("skipped") for v in out.values())


def test_service_is_not_loaded_onto_a_port_someone_else_uses(home, monkeypatch):
    import socket
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    try:
        monkeypatch.delenv("LOADCAP_HOME", raising=False)
        monkeypatch.delenv("LOADCAP_PORT", raising=False)
        monkeypatch.setattr(service, "port", lambda: srv.getsockname()[1])
        monkeypatch.setattr(service, "healthy", lambda *a, **k: False)
        msg = install.install_service(load=True)
        assert msg.startswith("skipped: port") and "already used" in msg, msg
    finally:
        srv.close()


def test_unit_file_keeps_a_path_with_spaces_as_one_argument(home, monkeypatch):
    import shlex
    monkeypatch.setattr(service, "server_argv", lambda: ["/opt/my venv/bin/python", "-m", "loadcap.server"])
    line = next(ln for ln in install.unit_text().splitlines() if ln.startswith("ExecStart="))
    assert shlex.split(line[len("ExecStart="):]) == ["/opt/my venv/bin/python", "-m", "loadcap.server"]
    assert install._sd_quote("50%") == '"50%%"' and install._sd_quote("a$b") == '"a$$b"'
