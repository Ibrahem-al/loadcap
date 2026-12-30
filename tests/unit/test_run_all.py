"""Validate suite filters without starting a coordinator."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_all


@pytest.fixture
def selected(monkeypatch):
    calls = []

    def fake_run(name, argv, inst):
        calls.append(name)
        return 0, 0, "", ""

    monkeypatch.setattr(run_all, "run", fake_run)
    monkeypatch.setattr(run_all, "MAC", False)
    monkeypatch.setattr(run_all, "ON_WINDOWS", ("smoke", "smoke-leak", "e2e", "mac-only"))
    monkeypatch.setattr(run_all, "SUITES", {
        "smoke": ([], True, True, False),
        "smoke-leak": ([], False, True, False),
        "e2e": ([], True, True, False),
        "mac-only": ([], True, False, False),
    })
    monkeypatch.delenv("LOADCAP_TEST_LOGS", raising=False)
    return calls


@pytest.mark.parametrize("args", [["smkoe"], ["smoke", "smkoe"]])
def test_unknown_filter_stops_before_any_suite(args, selected, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_all.py", *args])
    assert run_all.main() == 2
    assert selected == []
    err = capsys.readouterr().err
    assert "smkoe" in err and "--list" in err


@pytest.mark.parametrize("args", [[], ["smoke"], ["-j", "1", "mok"]])
def test_all_and_partial_filters(args, selected, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["run_all.py", *args])
    assert run_all.main() == 0
    assert selected == (["smoke", "smoke-leak"] if args else ["smoke", "smoke-leak", "e2e"])


def test_known_but_skipped_suite(selected, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_all.py", "mac-only"])
    assert run_all.main() == 0
    assert selected == []
    assert "macOS only" in capsys.readouterr().out


def test_list_does_not_run_suites(selected, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["run_all.py", "--list"])
    assert run_all.main() == 0
    assert selected == []
    assert capsys.readouterr().out.splitlines() == list(run_all.SUITES)
