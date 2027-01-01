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
    tests = [("test_windows.py", name) for name in sorted(parts.SECONDS) + ["test_short[%d]" % n for n in range(40)]]
    of = parts.divide(tests, 3)
    assert set(of) == {1, 2, 3}
    took = [sum(parts.SECONDS.get(name, parts.OTHERS) for (_, name), p in zip(tests, of) if p == part) for part in (1, 2, 3)]
    assert max(took) - min(took) <= 2, took


MANY = [("test_a.py", "test_%d" % n) for n in range(500)] + [("test_b.py", name) for name in sorted(parts.LONG)] \
    + [(file, "test_%d" % n) for file in sorted(parts.TOGETHER) for n in range(9)] + [("test_c.py", "test_%d" % n) for n in range(500)]


def test_what_belongs_together_is_in_one_part():
    of = parts.divide(MANY, 2)
    assert set(of) == {1, 2}
    for file in parts.TOGETHER:
        assert len({part for (f, _), part in zip(MANY, of) if f == file}) == 1


@pytest.mark.parametrize("tests, workers", [(MANY, 1), (MANY, 3), (MANY, 8), (MANY[:3], 8), ([], 2)])
def test_the_long_tests_start_first_and_none_is_lost(tests, workers):
    order = parts.longest_first(tests, workers)
    assert sorted(order) == list(range(len(tests)))
    if len(tests) < 100:
        return
    first, left = [], len(tests)
    for n in range(workers):            # (where the stretch of each worker begins: xdist's WorkStealingScheduling.check_schedule)
        first.append(len(tests) - left)
        left -= left // (workers - n)
    long = [i for i, (file, name) in enumerate(tests) if name in parts.LONG or file in parts.TOGETHER]
    begins = {order[at] for at in first}
    assert len(begins & set(long)) == min(workers, len(parts.LONG) + len(parts.TOGETHER))


def test_a_part_that_does_not_exist_is_an_error_and_not_an_empty_run():
    assert parts.which("3/3") == (3, 3)
    for text in ("0/3", "4/3", "2", "a/b", "1/2/3", ""):
        with pytest.raises(ValueError):
            parts.which(text)
    code, _, out = collected("--part", "4/3", "test_parts.py")
    assert code == 4 and "--part" in out, out


def test_the_long_tests_have_not_been_renamed():
    def there(file):
        with open(os.path.join(HERE, file), encoding="utf-8") as f:
            return set(re.findall(r"^def (test_\w+)", f.read(), re.M))
    assert set(parts.SECONDS) <= there("test_windows.py")
    assert set(parts.LONG) <= set().union(*(there(f) for f in os.listdir(HERE) if f.startswith("test_") and f != "test_windows.py"))
    assert all(there(file) for file in parts.TOGETHER)
