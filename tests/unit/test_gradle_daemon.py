"""A Gradle build on a small computer where the daemon of the last build holds the memory that this one will use."""
import os
import subprocess
import sys

import pytest

from loadcap.core import gradle
from test_learned_sizes import GUESS, ask, clock, core, lease  # noqa: F401

pytestmark = pytest.mark.skipif(os.name == "nt", reason="there the daemon ends with its job")
IDLE = {(50, 1.0): ("9.9.4", [(50, 1.0, 70.0), (51, 2.0, 30.0)])}


@pytest.fixture
def small(core, monkeypatch, tmp_path):  # noqa: F811
    """5 GB, 1.06 GB of them free, as measured with detekt on Linux: the two daemons hold 3.4 GB."""
    core.mac.update(cores=2, ram_total_gb=4.79, ram_available_gb=1.06)
    monkeypatch.setattr("loadcap.core.alone.ALONE_AFTER_S", 0)
    monkeypatch.setattr(gradle, "LOOK_EVERY_S", 0)
    monkeypatch.setattr(gradle, "proc_footprint", lambda pid: 1.7 * gradle.GB)
    monkeypatch.setattr(gradle, "daemons", lambda: IDLE)
    wrapper = tmp_path / "app" / "gradle" / "wrapper"
    wrapper.mkdir(parents=True)
    (wrapper / "gradle-wrapper.properties").write_text("distributionUrl=https\\://services.gradle.org/distributions/gradle-9.9.4-bin.zip\n")
    (tmp_path / "app" / "lib").mkdir()

    def build(name="gradlew", folder="app/lib"):
        """A build that has asked twice: what a daemon does is known from the second look on."""
        job = core.create_job({"session_id": core.sid, "backend": "mac", "label": "x", "cwd": str(tmp_path / folder), "size_keys": ["a" * 32],
                               "size_name": name})["job_id"]
        r = ask(core, job_id=job, **dict(GUESS, ram_gb=4.5))
        core.schedule()
        return core.db.one("SELECT * FROM leases WHERE id=?", (r["lease_id"],))
    return build


def test_a_build_starts_beside_the_idle_daemon_that_it_will_use(small):
    row = small()
    assert row["status"] == "granted" and row["alone"] == 0.3       # (a fifth of the headroom; half of that is where the guard steps in)


@pytest.mark.parametrize("name, becomes", [("gradlew", "granted"), ("npm", "queued")])
def test_a_build_does_not_wait_for_the_guard_that_tripped_for_its_daemon(small, core, monkeypatch, name, becomes):  # noqa: F811
    monkeypatch.setattr("loadcap.core.alone.ALONE_AFTER_S", 30)
    for _ in range(3):
        core.guard_tick(dict(core.mac, swap_used_mb=0, pressure="normal"))
    assert core.guard["status"] == "tripped"
    assert small(name)["status"] == becomes
    core.guard_tick(dict(core.mac, ram_available_gb=0.5))
    assert not core._stops


def test_another_program_still_waits(small):
    row = small("npm")
    assert row["status"] == "queued" and "other programs leave 0.7 GB" in row["reason"]


def test_a_daemon_of_another_gradle_version_does_not_count(small, monkeypatch):
    monkeypatch.setattr(gradle, "daemons", lambda: {(50, 1.0): ("8.14", [(50, 1.0, 70.0)])})
    assert small()["status"] == "queued"


def test_a_busy_daemon_does_not_count(small, monkeypatch):
    spent = iter(range(70, 10000, 5))
    monkeypatch.setattr(gradle, "daemons", lambda: {(50, 1.0): ("9.9.4", [(50, 1.0, 70.0), (51, 2.0, float(next(spent)))])})
    assert small()["status"] == "queued"


def test_some_memory_must_be_free_all_the_same(small, core):  # noqa: F811
    core.mac["ram_available_gb"] = 0.7
    row = small()
    assert row["status"] == "queued" and "needs 0.5 GB, and other programs leave 0.4 GB" in row["reason"]
    assert "such as the idle Gradle daemon with its 3.4 GB" in row["reason"]


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a Mac's own Python must not be started under another name")
def test_a_running_daemon_is_found_with_its_version(tmp_path):
    """(a stand-in that is called java, with the words of a real one)"""
    java = tmp_path / "java"
    java.symlink_to(sys.executable)
    p = subprocess.Popen([str(java), "-c", "import sys; print(1, flush=True); sys.stdin.read()", gradle.GRADLE, "9.9.4"], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE)
    try:
        p.stdout.readline()
        mine = [d for (pid, _start), d in gradle.daemons().items() if pid == p.pid]
        assert mine[0][0] == "9.9.4" and mine[0][1][0][0] == p.pid and gradle.held_gb([p.pid]) > 0
    finally:
        p.communicate()
