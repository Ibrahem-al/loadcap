"""Unit tests run with HOME and LOADCAP_HOME in temp folders: nothing here touches the real home folder,
the real agent instruction files, launchd/systemd or a coordinator on port 7777."""
import os
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="loadcap-unit-")
os.environ["LOADCAP_HOME"] = os.path.join(_TMP, "loadcap-home")
os.environ["LOADCAP_PORT"] = "7809"
for k in ("LOADCAP_URL", "LOADCAP_JOB_ID", "LOADCAP_SESSION_ID"):
    os.environ.pop(k, None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

import pytest  # noqa: E402


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home folder: ~ resolves to it for the duration of one test."""
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(h / ".config"))
    for k in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(k, raising=False)
    return h


@pytest.fixture(autouse=True)
def plain_ram(monkeypatch):
    """A test that says how much RAM is free means exactly that: how this Mac's memory is divided up plays no part."""
    from loadcap import sysmon
    monkeypatch.setattr(sysmon, "_ram_kinds", lambda: {})
