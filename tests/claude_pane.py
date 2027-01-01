"""By hand: the tests of /loadcap-queue, the plugin's pane, in Claude Code's own test kit. No login, no model.

    python tests/claude_pane.py                          # with the `claude` in PATH (2.1.287 or newer)
    python tests/claude_pane.py --claude /path/to/claude

It runs `claude plugin validate` and tests/pane/pane.test.ts on a copy of the plugin, with a home folder of its own."""
import argparse
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--claude", default=shutil.which("claude"), help="the program (default: the one in PATH)")
    claude = ap.parse_args().claude
    if not claude:
        sys.exit("claude must be in PATH")
    with tempfile.TemporaryDirectory(prefix="loadcap-pane-") as top:
        plugin = os.path.join(top, "plugin")
        shutil.copytree(os.path.join(os.path.dirname(HERE), "loadcap", "agents"), plugin, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(os.path.join(HERE, "pane"), os.path.join(plugin, "tests"))
        env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE" and not k.startswith(("CLAUDE_CODE_", "ANTHROPIC_"))}
        env.update(HOME=top, CLAUDE_CONFIG_DIR=os.path.join(top, ".claude"), DISABLE_AUTOUPDATER="1", CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC="1")
        # (a program that was killed has a status below 0, so no max())
        sys.exit(any([subprocess.run([claude, "plugin", what, plugin], env=env, cwd=top, timeout=300).returncode for what in ("validate", "test")]))


if __name__ == "__main__":
    main()
