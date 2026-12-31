"""The rules that the workflows in .github/ keep. They are read as text: the tests need no YAML package."""
import re
from pathlib import Path

import pytest

GITHUB = Path(__file__).resolve().parents[2] / ".github"
FILES = sorted(GITHUB.glob("workflows/*.yml")) + sorted(GITHUB.glob("actions/*/action.yml"))
pytestmark = pytest.mark.skipif(not FILES, reason="the sdist has no .github/")


def permissions(text, indent):
    """The first `permissions:` block at this depth, without its comments."""
    pad = " " * indent
    block = re.search(r"^%spermissions:.*\n((?:%s  .*\n)+)" % (pad, pad), text, re.M)
    return dict(re.findall(r"^\s+([\w-]+): (\w+)", block.group(1), re.M)) if block else None


def jobs(text):
    """{name: its lines}"""
    parts = re.split(r"^  ([\w-]+):\n", text.split("\njobs:\n", 1)[1], flags=re.M)
    return dict(zip(parts[1::2], parts[2::2]))


def scripts(text):
    """The `run:` commands: one line, or the block below it."""
    for m in re.finditer(r"^( *)(- )?run: (.*)\n((?:\1 +.*\n|\n)*)", text, re.M):
        yield m.group(4) if m.group(3).startswith("|") else m.group(3)


@pytest.mark.parametrize("path", [p for p in FILES if p.parent.name == "workflows"], ids=lambda p: p.name)
def test_a_workflow_can_only_read_unless_a_job_says_more(path):
    assert permissions(path.read_text(encoding="utf-8"), 0) == {"contents": "read"}


def test_each_job_of_a_release_has_the_permissions_it_uses():
    found = {name: permissions(job, 4) for name, job in jobs((GITHUB / "workflows/release.yml").read_text(encoding="utf-8")).items()}
    assert found == {
        "build": {"contents": "read"},
        "github-release": {"contents": "write"},
        "mcp-bundle": {"contents": "read"},
        "mcp-registry": {"contents": "write", "id-token": "write"},
        "pypi": {"contents": "read", "id-token": "write"},
    }


def test_only_the_jobs_that_publish_the_vscode_extension_get_an_identity():
    found = {name: permissions(job, 4) for name, job in jobs((GITHUB / "workflows/vscode.yml").read_text(encoding="utf-8")).items()}
    publishes = {"contents": "read", "id-token": "write"}
    assert found == {"package": None, "try": None, "marketplace": publishes, "open-vsx": publishes}


def test_the_job_that_runs_the_agents_cannot_write_and_the_one_that_writes_runs_none():
    found = jobs((GITHUB / "workflows/agents.yml").read_text(encoding="utf-8"))
    assert {name: permissions(job, 4) for name, job in found.items()} == {"trial": None, "issue": {"contents": "read", "issues": "write"}}
    assert "other_agents_trial" not in found["issue"] and "token" not in found["trial"].lower()


@pytest.mark.parametrize("name, command", [("release.yml", "gh release create"), ("vscode.yml", "publish --oidc")])
def test_the_commands_of_a_release_take_values_from_variables(name, command):
    found = list(scripts((GITHUB / "workflows" / name).read_text(encoding="utf-8")))
    assert any(command in s for s in found)
    assert not [s for s in found if "${{" in s]


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem if p.stem != "action" else p.parent.name)
def test_actions_of_others_are_named_by_commit(path):
    used = re.findall(r"^\s*(?:- )?uses: (\S+)", path.read_text(encoding="utf-8"), re.M)
    assert used
    assert not [u for u in used if not u.startswith(("./", "actions/")) and not re.search(r"@[0-9a-f]{40}$", u)]
