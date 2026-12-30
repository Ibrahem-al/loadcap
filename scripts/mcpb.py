"""The release's MCP bundle (.mcpb) and the server.json that lists it in the MCP Registry.

    python scripts/mcpb.py stage DIR           # DIR gets the bundle's files; then: mcpb pack DIR <name>.mcpb
    python scripts/mcpb.py server-json FILE    # server.json: this version, FILE's release URL and sha256

The bundle holds the MCP front end only (standard library, nothing compiled). The version comes from
loadcap/__init__.py, so the files in the repository never need editing for a release. See
.github/workflows/release.yml.
"""
import ast
import hashlib
import json
import os
import shutil
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from loadcap import __version__  # noqa: E402
from loadcap.mcp_server import TOOLS  # noqa: E402

RELEASES = "https://github.com/Ibrahem-al/loadcap/releases/download"


def _write_json(path, doc):
    with open(path, "w", encoding="utf-8") as f:
        json.dump(doc, f, indent=2)
        f.write("\n")


def modules():
    """The files of the package that the server needs: what it imports, what that imports, and so on. An import inside of a
    function doesn't count: those are for `loadcap run` and `loadcap start`."""
    found, look = set(), ["__init__.py", "mcp_server.py"]
    while look:
        name = look.pop()
        if name in found:
            continue
        found.add(name)
        with open(os.path.join(ROOT, "loadcap", name), encoding="utf-8") as f:
            nodes = ast.parse(f.read()).body
        while nodes:
            n = nodes.pop()
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            nodes += ast.iter_child_nodes(n)        # (`try: from . import x`, too)
            if isinstance(n, ast.ImportFrom) and n.level:
                look += [m + ".py" for m in ([n.module] if n.module else [a.name for a in n.names])
                         if os.path.exists(os.path.join(ROOT, "loadcap", m + ".py"))]
    return sorted(found)


def stage(dest):
    package = os.path.join(dest, "server", "loadcap")
    os.makedirs(package)        # fails on a folder used before: nothing stale ends up in a bundle
    for name in modules():
        shutil.copyfile(os.path.join(ROOT, "loadcap", name), os.path.join(package, name))
    shutil.copyfile(os.path.join(ROOT, "packaging", "mcpb", "main.py"), os.path.join(dest, "server", "main.py"))
    # server.json links the same file on main
    shutil.copyfile(os.path.join(ROOT, "loadcap", "agents", ".claude-plugin", "icon.png"), os.path.join(dest, "icon.png"))
    for name in ("LICENSE", "NOTICE"):
        shutil.copyfile(os.path.join(ROOT, name), os.path.join(dest, name))
    with open(os.path.join(ROOT, "packaging", "mcpb", "manifest.json"), encoding="utf-8") as f:
        manifest = json.load(f)
    manifest["version"] = __version__
    manifest["tools"] = [{"name": t["spec"]["name"], "description": t["spec"]["description"]} for t in TOOLS]
    _write_json(os.path.join(dest, "manifest.json"), manifest)


def server_json(bundle, path=os.path.join(ROOT, "server.json")):
    with open(bundle, "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    with open(path, encoding="utf-8") as f:
        doc = json.load(f)
    doc["version"] = __version__
    package = doc["packages"][0]
    package["identifier"] = "%s/v%s/%s" % (RELEASES, __version__, os.path.basename(bundle))
    package["fileSha256"] = digest
    _write_json(path, doc)


def main(argv):
    if len(argv) != 2 or argv[0] not in ("stage", "server-json"):
        print(__doc__, file=sys.stderr)
        return 2
    (stage if argv[0] == "stage" else server_json)(argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
