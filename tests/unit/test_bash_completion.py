import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(sys.platform == "win32" or not BASH, reason="needs Bash on Unix")
ROOT = Path(__file__).resolve().parents[2]


def complete(tmp_path, script):
    stub = tmp_path / "loadcap"
    stub.write_bytes(b"""#!/bin/sh
if [ "$*" = status ]; then
    echo 'Active jobs (2):'
    echo "  ${TEST_JOB:-j_ab12}  running         pid=123     build"
    echo '  j_cd34  queued          pid=-       test'
    exit 0
fi
echo "$COLUMNS $*" >> "$CALLS"
exec python -m loadcap "$@"
""")
    stub.chmod(0o755)
    calls = tmp_path / "calls"
    env = dict(os.environ, PATH=os.pathsep.join([str(tmp_path), str(Path(sys.executable).parent), os.environ["PATH"]]),
               CALLS=str(calls), TEST_JOB="j_ab12")
    setup = """
source packaging/integrations/shell/loadcap.bash || exit 1
reply() {
    COMP_WORDS=(loadcap "$@")
    COMP_CWORD=$#
    _loadcap
    echo "${COMPREPLY[*]}"
}
"""
    result = subprocess.run([BASH, "--norc", "-c", setup + script], cwd=ROOT, env=env, text=True, capture_output=True)
    assert result.returncode == 0, result.stderr
    return result.stdout.splitlines(), calls.read_text().splitlines() if calls.exists() else []


def test_commands_and_options_read_each_help_once(tmp_path):
    replies, calls = complete(tmp_path, """
reply limi
reply stop-a
reply run --max
reply run --ra
reply status --li
reply unknown --
""")
    assert replies[:2] == ["limits", "stop-after-save"]
    assert set(replies[2].split()) == {"--max-cpu", "--max-ram", "--max-time", "--max-wait"}
    assert replies[3:] == ["--ram", "--line", ""]
    assert calls == ["200 --help", "200 run --help", "200 status --help"]


def test_job_ids_are_live(tmp_path):
    replies, _ = complete(tmp_path, """
for action in cancel pause resume stop stop-after-save priority; do
    reply "$action" ''
done
export TEST_JOB=j_ab56
reply cancel j_a
""")
    assert replies == ["j_ab12 j_cd34"] * 6 + ["j_ab56"]


def test_command_after_separator(tmp_path):
    replies, _ = complete(tmp_path, """
unset -f _command_offset
loadcap_test_build() { :; }
reply run -- loadcap_test_b
reply run -- make --max
_command_offset() { COMPREPLY=("offset=$1"); }
reply run --cpu 2 -- make --pri
""")
    assert replies == ["loadcap_test_build", "", "offset=5"]


def test_options_after_metavar_are_completed(tmp_path):
    replies, calls = complete(tmp_path, """
reply awake -
reply leftovers -
""")
    assert set(replies[0].split()) == {"-h", "--help", "--minutes", "-m", "--off", "--status"}
    assert set(replies[1].split()) == {"-h", "--help", "--stop", "--yes", "-y", "--json"}
    assert calls == ["200 --help", "200 awake --help", "200 leftovers --help"]


def test_empty_command_cache_recovers_when_loadcap_appears_on_path(tmp_path):
    bin_dir = tmp_path / "empty_bin"
    bin_dir.mkdir()
    awk = shutil.which("awk")
    assert awk
    (bin_dir / "awk").symlink_to(awk)
    replies, calls = complete(tmp_path, f"""
saved_path=$PATH
PATH={bin_dir}
reply limi
PATH=$saved_path
reply limi
reply limi
""")
    assert replies == ["", "limits", "limits"]
    assert calls == ["200 --help"]
