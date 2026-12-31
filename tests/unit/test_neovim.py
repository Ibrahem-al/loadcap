
"""Run the Zed/Neovim integration in a real headless Neovim."""
import json
import os
import shutil
import subprocess
import textwrap

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
LUA_FILE = os.path.join(ROOT, "packaging", "integrations", "zed-nvim", "loadcap.lua")
NVIM = shutil.which("nvim")

pytestmark = pytest.mark.skipif(NVIM is None, reason="Neovim is not installed")


def _run_nvim(tmp_path, lua, status=None, install_loadcap=True):
    """Run Lua in a clean Neovim with only a fake loadcap executable available."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir(exist_ok=True)

    if install_loadcap:
        fake = fake_bin / "loadcap"
        fake.write_text(
            "#!/bin/sh\n"
            'echo called >> "$LOADCAP_TEST_MARKER"\n'
            'cat "$LOADCAP_TEST_STATUS"\n'
        )
        fake.chmod(0o755)

    status_file = tmp_path / "status"
    status_file.write_text(status or "")

    result_file = tmp_path / "result.json"
    marker = tmp_path / "called"

    harness = tmp_path / "test.lua"
    harness.write_text(textwrap.dedent(lua))

    env = {
        "HOME": str(tmp_path),
        "PATH": "%s:/usr/bin:/bin" % fake_bin,
        "LOADCAP_TEST_STATUS": str(status_file),
        "LOADCAP_TEST_MARKER": str(marker),
    }

    subprocess.run(
        [NVIM, "--clean", "--headless", "-l", str(harness)],
        cwd=ROOT,
        env=env,
        check=True,
        timeout=15,
    )

    return json.loads(result_file.read_text())


def test_run_builds_expected_commands(tmp_path):
    result = _run_nvim(
        tmp_path,
        """
        local plugin = dofile(LUA_FILE)
        local result = {
          list = plugin.run({"npm", "test"}),
          simple = plugin.run("npm test"),
          shell = plugin.run("cd app && npm test"),
          env = plugin.run("CI=1 npm test"),
        }
        vim.fn.writefile({vim.json.encode(result)}, RESULT_FILE)
        """.replace("LUA_FILE", json.dumps(LUA_FILE))
        .replace("RESULT_FILE", json.dumps(str(tmp_path / "result.json"))),
    )

    assert result["list"] == ["loadcap", "run", "--", "npm", "test"]
    assert result["simple"] == "loadcap run -- npm test"
    assert result["shell"] == "loadcap run -- sh -c 'cd app && npm test'"
    assert result["env"] == "loadcap run -- sh -c 'CI=1 npm test'"


@pytest.mark.parametrize(
    "status, expected",
    [
        ("loadcap 2 running, 1 waiting", "loadcap 2 running, 1 waiting"),
        ("loadcap idle", ""),
        ("loadcap off", ""),
    ],
)
def test_line_returns_loadcap_status(tmp_path, status, expected):
    result = _run_nvim(
        tmp_path,
        """
        local plugin = dofile(LUA_FILE)
        local initial = plugin.line()

        vim.wait(5000, function()
          return vim.fn.filereadable(MARKER) == 1
        end)

        -- Allow the asynchronous vim.system callback to update the status.
        vim.wait(100, function() return false end)

        local result = {initial = initial, line = plugin.line()}
        vim.fn.writefile({vim.json.encode(result)}, RESULT_FILE)
        """.replace("LUA_FILE", json.dumps(LUA_FILE))
        .replace("MARKER", json.dumps(str(tmp_path / "called")))
        .replace("RESULT_FILE", json.dumps(str(tmp_path / "result.json"))),
        status=status,
    )

    assert result["initial"] == ""
    assert result["line"] == expected
    assert (tmp_path / "called").exists()


def test_line_is_empty_when_loadcap_is_not_installed(tmp_path):
    result = _run_nvim(
        tmp_path,
        """
        local plugin = dofile(LUA_FILE)
        local result = plugin.line()
        vim.fn.writefile({vim.json.encode({line = result})}, RESULT_FILE)
        """.replace("LUA_FILE", json.dumps(LUA_FILE))
        .replace("RESULT_FILE", json.dumps(str(tmp_path / "result.json"))),
        install_loadcap=False,
    )

    assert result["line"] == ""
