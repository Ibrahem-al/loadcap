"""The script in docs/own-queue.md, which people put in the place of their own lock."""
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.skipif(os.name == "nt", reason="a script for sh")

PAGE = Path(__file__).resolve().parents[2] / "docs" / "own-queue.md"


@pytest.fixture
def heavy(tmp_path):
    """heavy(argument..., installed=, CI=...) -> (exit code, what it printed). loadcap is a script that says how it was called."""
    script, tools = tmp_path / "heavy", tmp_path / "tools"
    script.write_text(re.search(r"```sh\n(#!/bin/sh\n.*?)```", PAGE.read_text(encoding="utf-8"), re.S).group(1))
    tools.mkdir()
    (tools / "loadcap").write_text('#!/bin/sh\necho "queued: $*"\nshift 2\nexec "$@"\n')
    for f in (script, tools / "loadcap"):
        f.chmod(0o755)

    def run(*args, installed=True, **env):
        # (a folder with sh alone: a loadcap that is installed on this computer isn't found)
        bare = tmp_path / "bare"
        bare.mkdir(exist_ok=True)
        if not (bare / "sh").exists():
            (bare / "sh").symlink_to(shutil.which("sh"))
        p = subprocess.run([str(script)] + list(args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True,
                           env=dict(env, PATH="%s%s" % ("%s:" % tools if installed else "", bare)))
        return p.returncode, p.stdout
    return run


def test_the_command_goes_through_loadcap_with_its_words_and_exit_code(heavy):
    assert heavy("sh", "-c", 'echo "$1"; exit 7', "x", "two  words") == (7, 'queued: run -- sh -c echo "$1"; exit 7 x two  words\ntwo  words\n')


@pytest.mark.parametrize("how", [{"CI": "true"}, {"installed": False}])
def test_on_ci_and_without_loadcap_it_runs_directly(heavy, how):
    assert heavy("sh", "-c", "echo ran; exit 7", **how) == (7, "ran\n")


def test_without_a_command_it_says_how(heavy):
    assert heavy() == (2, "usage: heavy <command>\n")
