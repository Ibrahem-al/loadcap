"""The lock files say what is built into loadcap, and GitHub folds them up in a pull request, so nobody reads them. Each entry has to be
the package that its name says, from the place where such packages come from."""
import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
NPM, NIX = ROOT / "web/package-lock.json", ROOT / "flake.lock"


def foreign_npm(lock):
    """-> the entries that don't come from npm's registry under their own name and version, with a strong checksum"""
    wrong = []
    for path, p in lock["packages"].items():
        name = path.rpartition("node_modules/")[2]
        address = "https://registry.npmjs.org/%s/-/%s-%s.tgz" % (name, name.split("/")[-1], p.get("version"))
        if path and (p.get("resolved") != address or not re.fullmatch(r"sha512-[\w+/]{86}==", p.get("integrity", "")) or p.get("name", name) != name):
            wrong.append(path)
    return wrong


def foreign_nix(lock):
    """-> the inputs that are locked to another place than the one flake.nix asks for"""
    place = ("type", "owner", "repo", "url", "host", "dir")
    return [name for name, node in lock["nodes"].items() if name != lock["root"]
            and [node["locked"].get(k) for k in place] != [node["original"].get(k) for k in place]]


@pytest.mark.skipif(not NPM.exists(), reason="the sdist has no web/")
def test_the_dashboard_is_built_from_npms_own_packages():
    lock = json.loads(NPM.read_text(encoding="utf-8"))
    assert len(lock["packages"]) > 50
    assert foreign_npm(lock) == []
    # npm would read these instead, or take the packages from elsewhere
    assert not [f for f in ("web/npm-shrinkwrap.json", "web/.npmrc", ".npmrc") if (ROOT / f).exists()]


@pytest.mark.skipif(not NIX.exists(), reason="the sdist has no flake.lock")
def test_the_flake_is_locked_to_the_places_it_names():
    lock = json.loads(NIX.read_text(encoding="utf-8"))
    assert foreign_nix(lock) == []
    assert lock["nodes"]["nixpkgs"]["original"]["owner"] == "NixOS"


@pytest.mark.parametrize("change", [
    {"resolved": "https://example.com/react-18.3.1.tgz"},
    {"resolved": "https://registry.npmjs.org/raect/-/raect-18.3.1.tgz"},
    {"resolved": "https://registry.npmjs.org/react/-/react-18.3.0.tgz"},
    {"resolved": "git+ssh://git@github.com/someone/react.git#0123456"},
    {"resolved": "../elsewhere", "link": True},
    {"integrity": "sha1-AAAAAAAAAAAAAAAAAAAAAAAAAAA="},
    {"name": "raect"},
])
def test_a_package_from_elsewhere_is_noticed(change):
    good = {"version": "18.3.1", "resolved": "https://registry.npmjs.org/react/-/react-18.3.1.tgz", "integrity": "sha512-" + "A" * 86 + "=="}
    assert foreign_npm({"packages": {"": {}, "node_modules/a/node_modules/react": good}}) == []
    assert foreign_npm({"packages": {"": {}, "node_modules/react": dict(good, **change)}}) == ["node_modules/react"]


def test_an_input_from_elsewhere_is_noticed():
    wants = {"type": "github", "owner": "NixOS", "repo": "nixpkgs", "ref": "nixos-unstable"}
    got = {"type": "github", "owner": "someone", "repo": "nixpkgs", "rev": "0" * 40}
    assert foreign_nix({"root": "root", "nodes": {"root": {}, "nixpkgs": {"original": wants, "locked": got}}}) == ["nixpkgs"]
