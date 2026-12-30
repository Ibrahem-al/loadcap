"""Tests divided among several computers (parts.py): together they run every test, and none twice."""
import os
import re
import subprocess
import sys

import pytest

import parts

HERE = os.path.dirname(os.path.abspath(__file__))


def collected(*args):
    p = subprocess.run([sys.executable, "-m", "pytest", "-q", "--collect-only", "-p", "no:cacheprovider", *args], cwd=HERE,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=120)
    return p.returncode, [line for line in p.stdout.splitlines() if "::" in line], p.stdout


def test_the_parts_together_are_the_whole():
    files = ["test_run_all.py", "test_usual_sizes.py", "test_parts.py"]
    code, whole, out = collected(*files)
    assert code == 0 and len(whole) > 10, out
    got = []
    for n in (1, 2):
        code, some, out = collected("--part", "%d/2" % n, *files)
        assert code == 0 and some and some == [t for t in whole if t in some], out      # (in the same order)
        got += some
    assert sorted(got) == sorted(whole)


def test_the_parts_take_equally_long():
    names = sorted(parts.SECONDS) + ["test_short[%d]" % n for n in range(40)]
    of = parts.divide(names, 3)
    assert set(of) == {1, 2, 3}
    took = [sum(parts.SECONDS.get(n, parts.OTHERS) for n, p in zip(names, of) if p == part) for part in (1, 2, 3)]
    assert max(took) - min(took) <= 2, took


def test_a_part_that_does_not_exist_is_an_error_and_not_an_empty_run():
    assert parts.which("3/3") == (3, 3)
    for text in ("0/3", "4/3", "2", "a/b", "1/2/3", ""):
        with pytest.raises(ValueError):
            parts.which(text)
    code, _, out = collected("--part", "4/3", "test_parts.py")
    assert code == 4 and "--part" in out, out


def test_the_long_tests_have_not_been_renamed():
    with open(os.path.join(HERE, "test_windows.py"), encoding="utf-8") as f:
        there = set(re.findall(r"^def (test_\w+)", f.read(), re.M))
    assert set(parts.SECONDS) <= there
