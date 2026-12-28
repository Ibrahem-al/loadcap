"""The fan monitor on Linux, on recorded hwmon trees. (The words for the thermal state: docs/faq.md.)"""
import errno
import json
import os
import subprocess
import sys
import threading
import time

import pytest

from loadcap import app, cli, hwmon

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
# as `grep . /sys/class/hwmon/hwmon*/*` prints them
LAPTOP = {
    "hwmon0": {"name": "acpitz", "temp1_input": "97000", "temp1_crit": "98000"},
    "hwmon1": {"name": "nvme", "temp1_input": "82850", "temp1_crit": "84850", "temp1_label": "Composite"},
    "hwmon2": {"name": "thinkpad", "fan1_input": "2711", "fan2_input": "0", "temp1_input": "61000", "temp1_label": "CPU"},
    "hwmon3": {"name": "coretemp", "temp1_input": "61000", "temp1_max": "100000", "temp1_crit": "100000", "temp1_label": "Package id 0",
               "temp2_input": "85000", "temp2_max": "100000", "temp2_crit": "100000", "temp2_label": "Core 0"},
}
DESKTOP = {
    "hwmon0": {"name": "k10temp", "temp1_input": "88000", "temp1_label": "Tctl", "temp2_input": "61000", "temp2_label": "Tdie"},
    "hwmon1": {"name": "nct6798", "fan1_input": "1180", "fan1_min": "600", "fan2_input": "845", "fan2_min": "0", "temp1_input": "120000"},
    "hwmon2": {"name": "amdgpu", "fan1_input": "0", "fan1_min": "0", "fan1_max": "3300", "device/power/runtime_status": "active"},
}


@pytest.fixture
def tree(tmp_path_factory):
    def make(chips):
        root = tmp_path_factory.mktemp("hwmon")
        for chip, files in chips.items():
            for name, text in files.items():
                path = root / chip / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text + "\n")
        return str(root)
    return make


def read(root):
    got = hwmon.sample(root)
    assert abs(got.pop("ts") - time.time()) < 5
    return got


def test_a_laptop_and_a_desktop(tree):
    assert read(tree(LAPTOP)) == {
        "fans": [{"rpm": 2711, "min": 0, "max": 0}, {"rpm": 0, "min": 0, "max": 0}],
        "thermal": "fair",      # core 0 is 15 degrees below its limit; the disk and the board don't count
        "ok": True, "fans_known": 2}
    assert read(tree(DESKTOP)) == {
        "fans": [{"rpm": 1180, "min": 0, "max": 0}, {"rpm": 845, "min": 0, "max": 0}, {"rpm": 0, "min": 0, "max": 3300}],
        "ok": True, "fans_known": 3}    # no thermal state: the chip reports no critical temperature


@pytest.mark.parametrize("files, low, high", [({}, 0, 0), ({"fan1_max": "0"}, 0, 0), ({"fan1_max": "18750"}, 0, 18750),
                                              ({"fan1_min": "1200", "fan1_max": "6800"}, 1200, 6800)])
def test_a_minimum_counts_only_below_a_maximum(tree, files, low, high):
    """On its own it is an alarm limit (it87, nct6775), and the core would refuse every fan limit under it."""
    chip = {"name": "it8620", "fan1_input": "2636", "fan1_min": "18750"}
    root = tree({"hwmon0": {**chip, **files}})
    assert read(root) == {"fans": [{"rpm": 2636, "min": low, "max": high}], "ok": True, "fans_known": 1}


@pytest.mark.parametrize("below, word", [(20.1, "nominal"), (20, "fair"), (10.1, "fair"), (10, "serious"), (0.1, "serious"),
                                         (0, "critical"), (-5, "critical")])
def test_the_thermal_state_follows_the_distance_to_critical(tree, below, word):
    chip = {"name": "coretemp", "temp1_input": str(int(100000 - below * 1000)), "temp1_crit": "100000"}
    assert read(tree({"hwmon0": chip}))["thermal"] == word


@pytest.mark.parametrize("crit", [None, "0", "-1000", "255000"])
def test_without_a_critical_temperature_there_is_no_thermal_state(tree, crit):
    chip = {"name": "k10temp", "temp1_input": "99000"}
    if crit is not None:
        chip["temp1_crit"] = crit
    root = tree({"hwmon0": chip})
    assert read(root) == {"fans": [], "ok": True, "fans_known": 0}
    assert not hwmon.present(root)
    assert app.core.fan_sample(json.dumps(hwmon.sample(root)))
    try:
        assert app.core.mac_view()["thermal"] is None
    finally:
        app.core.fans = None


@pytest.mark.parametrize("files", [{"fan2_label": "Pump speed"}, {"fan2_label": "AIO_PUMP"}, {"fan2_fault": "1"}])
def test_a_pump_and_a_fan_with_a_fault_do_not_count(tree, files):
    chip = {"name": "board", "fan1_input": "900", "fan1_label": "CPU fan", "fan1_fault": "0", "fan2_input": "4800"}
    assert read(tree({"hwmon0": {**chip, **files}})) == {"fans": [{"rpm": 900, "min": 0, "max": 0}], "ok": True, "fans_known": 1}


def test_no_fans_is_not_a_failed_read(tree, tmp_path):
    root = tree({"hwmon0": {"name": "coretemp", "temp1_input": "40000", "temp1_crit": "100000"}})
    assert read(root) == {"fans": [], "thermal": "nominal", "ok": True, "fans_known": 0}
    assert hwmon.present(root)
    assert read(str(tmp_path / "gone")) == {"fans": [], "ok": False, "fans_known": 0}
    empty = tmp_path / "virtual-machine"
    empty.mkdir()
    assert not hwmon.present(str(empty)) and not hwmon.present(str(tmp_path / "gone"))


def test_a_fan_that_cannot_be_read(tree, monkeypatch):
    root = tree({"hwmon0": {"name": "nct6775", "fan1_input": "900", "fan2_input": "800"}})
    real, code = open, []

    def fails(path, *args, **kw):
        if str(path).endswith("fan2_input"):
            raise OSError(code[0], "read")
        return real(path, *args, **kw)

    monkeypatch.setattr("builtins.open", fails)
    code[:] = [errno.EIO]
    assert read(root) == {"fans": [{"rpm": 900, "min": 0, "max": 0}], "ok": False, "fans_known": 2}
    code[:] = [errno.ENODATA]       # switched off in the driver: no fan
    assert read(root) == {"fans": [{"rpm": 900, "min": 0, "max": 0}], "ok": True, "fans_known": 1}


def test_a_sleeping_graphics_card_is_not_read(tree, monkeypatch):
    root = tree({"hwmon0": {"name": "amdgpu", "fan1_input": "0", "device/power/runtime_status": "suspended"},
                 "hwmon1": {"name": "dell_smm", "fan1_input": "2500"}})
    real = open

    def watched(path, *args, **kw):
        assert not str(path).endswith("hwmon0/fan1_input"), "the read wakes the card"
        return real(path, *args, **kw)

    monkeypatch.setattr("builtins.open", watched)
    assert read(root) == {"fans": [{"rpm": 2500, "min": 0, "max": 0}], "ok": True, "fans_known": 1}


def test_the_core_takes_its_lines(tree):
    assert app.core.fan_sample(json.dumps(hwmon.sample(tree(LAPTOP))))
    try:
        view = app.core.mac_view()
        assert view["fans"] == [{"rpm": 2711, "max": None}, {"rpm": 0, "max": None}] and view["thermal"] == "fair"
    finally:
        app.core.fans = None


@pytest.mark.skipif(not hasattr(os, "fork"), reason="POSIX")
def test_the_process_ends_with_its_parent_and_with_its_reader(tree):
    command = [sys.executable, "-m", "loadcap.hwmon", "--root", tree(DESKTOP), "--interval", "0.05"]
    start = "import os, subprocess, sys; subprocess.run(sys.argv[1:] + [str(os.getpid())])"
    parent = subprocess.Popen([sys.executable, "-c", start] + command, stdout=subprocess.PIPE, text=True, cwd=ROOT)
    try:
        lines = [json.loads(parent.stdout.readline()) for _ in range(3)]
        assert [line["fans"][0]["rpm"] for line in lines] == [1180] * 3
    finally:
        parent.kill()
        parent.wait()
    # The monitor holds the other end of the pipe: the lines end when it does.
    rest = threading.Thread(target=parent.stdout.read, daemon=True)
    rest.start()
    rest.join(timeout=10)
    assert not rest.is_alive()
    parent.stdout.close()
    monitor = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=ROOT)
    monitor.stdout.readline()
    monitor.stdout.close()
    assert monitor.wait(timeout=10) == 0 and monitor.stderr.read() == ""
    monitor.stderr.close()


def test_which_monitor_is_started(monkeypatch, tmp_path):
    helper = tmp_path / "fanwatch"
    monkeypatch.setattr(app, "FANWATCH", str(helper))
    there = [True]
    monkeypatch.setattr(app.hwmon, "present", lambda: there[0])
    monkeypatch.setattr(app.sys, "platform", "linux")
    assert app.fan_monitor() == [sys.executable, "-m", "loadcap.hwmon"]
    there[0] = False
    assert app.fan_monitor() is None
    there[0] = True
    monkeypatch.setattr(app.sys, "platform", "darwin")
    assert app.fan_monitor() is None
    helper.write_text("")
    assert app.fan_monitor() == [str(helper)]


@pytest.mark.parametrize("fans, note", [([{"rpm": 900, "max": None}], False), ([], True), (None, True)])
def test_the_command_says_when_there_are_no_readings(monkeypatch, capsys, fans, note):
    monkeypatch.setattr(cli, "api", lambda method, path, body=None: {"mac": {"fans": fans}} if path == "/state" else body)
    with pytest.raises(SystemExit) as end:
        cli.main(["fan", "quiet"])
    assert end.value.code == 0
    assert ("no fan readings" in capsys.readouterr().out) is note
