"""Which process is it, and is it still there (loadcap/process_id.py)."""
import subprocess
import time

from loadcap import process_id


def test_a_process_is_gone_only_when_it_has_verifiably_ended():
    p = subprocess.Popen(["sleep", "60"])
    born = process_id.birth(p.pid)
    assert process_id.known({"pid": p.pid, "birth": born}) == (p.pid, born) and not process_id.is_gone(p.pid, born)
    assert process_id.is_gone(p.pid, born + 1)          # the pid belongs to another process now
    for wrong in ({"pid": p.pid, "birth": born + 1}, {"pid": p.pid}, None, 7, {"pid": "x", "birth": "nan"}, {"pid": 1, "birth": 0}):
        assert process_id.known(wrong) == (None, None)
    p.kill()
    end = time.time() + 10
    while not process_id.is_gone(p.pid, born):          # (a zombie: nobody has waited for it yet)
        assert time.time() < end
        time.sleep(0.02)
    p.wait()
    assert process_id.is_gone(p.pid, born)
