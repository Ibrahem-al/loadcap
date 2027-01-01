"""`.loadcap.json`: which entry is for a command, what a hostile file can't do, and `loadcap project`."""
import json
import os
import re
import time
from types import SimpleNamespace

import pytest

from loadcap import cli, project_file, run_cmd, run_limits, run_max_wait, run_memory, run_sizes, run_workers, sandbox_queue, slots_cmd, usual_sizes
from loadcap.core import Core, learned
from loadcap.db import DB
from test_run_retry import run, runs, world  # noqa: F401 (fixtures)

pc = project_file.commands
GOOD = {"npm run build": {"cpu": 4, "ram": "6GB", "max_ram": "10GB"}, "pytest": {"cpu": 6, "ram": 3}, "pytest tests/unit": {"cpu": 2},
        "npm run dev": "never", "./scripts/check.sh": {"cpu": 8, "ram": "512MB"}, "make": "heavy"}


@pytest.fixture
def repo(tmp_path, home, monkeypatch):
    r = tmp_path / "repo"
    (r / ".git").mkdir(parents=True)
    (r / "web").mkdir()
    (r / "scripts").mkdir()
    write(r, GOOD)
    monkeypatch.chdir(r)
    return r


def write(folder, entries):
    text = entries if isinstance(entries, (str, bytes)) else json.dumps({"commands": entries})
    (folder / pc.NAME).write_bytes(text if isinstance(text, bytes) else text.encode())


def entry(line, repo, cwd=None):
    return pc.match(stored(repo), line.split(), str(repo), str(cwd or repo), run_sizes.unwrap)


def test_the_script_for_windows_is_the_same_one(repo):
    write(repo, {"./gradlew build": {"cpu": 4}, "./gradlew.bat test": {"cpu": 2}, "./mvnw verify": {"slot": "db"}})
    assert entry("./gradlew.bat build --info", repo) == "./gradlew build" and entry("../mvnw.cmd verify", repo, repo / "web") == "./mvnw verify"
    assert entry("./gradlew.bat test", repo) == "./gradlew.bat test" and entry("web/gradlew.bat build", repo) is None
    if os.name == "nt":
        assert entry(".\\gradlew.bat build", repo) == "./gradlew build"


@pytest.mark.parametrize("line, want", [
    ("npm run build", "npm run build"), ("npm run build -- --mode x", "npm run build"), ("pnpm build", "npm run build"),
    ("yarn run build", "npm run build"), ("npm run build2", None), ("npm run", None), ("npm install", None), ("npm test", None),
    ("pytest", "pytest"), ("pytest -k a", "pytest"), ("uv run python3.12 -m pytest tests/unit -q", "pytest tests/unit"),
    (".venv/bin/pytest", "pytest"), ("/opt/x/pytest tests", "pytest"), ("pytest-watch", None), ("echo pytest", None),
    ("scripts/check.sh", None), ("./scripts/check.sh --all", "./scripts/check.sh"), ("bash scripts/check.sh", "./scripts/check.sh"),
    ("timeout 60 ./scripts/check.sh", "./scripts/check.sh"), ("bash -c x", None), ("/bin/check.sh", None),
])
def test_an_entry_is_for_every_command_that_begins_with_its_words(repo, line, want):
    if line == "scripts/check.sh":          # (the same file as with ./)
        want = "./scripts/check.sh"
    assert entry(line, repo) == want


@pytest.mark.parametrize("line, want", [
    ("npm run e2e -w web", "npm run e2e"), ("npm run -w web e2e", "npm run e2e"), ("npm -w web run e2e", "npm run e2e"),
    ("npm --prefix packages/web run e2e", "npm run e2e"), ("pnpm --filter=web e2e", "npm run e2e"), ("pnpm -C packages/web run e2e", "npm run e2e"),
    ("yarn workspace web e2e", "npm run e2e"), ("yarn --cwd packages/web e2e", "npm run e2e"), ("bun --filter web run e2e", "npm run e2e"),
    ("npm run --silent e2e", "npm run e2e"), ("npm run --if-x e2e", None), ("npm -w web install", None), ("npm -w", None),
    ("pnpm --filter shop e2e", "pnpm --filter shop e2e"), ("pnpm --filter shop e2e2", None), ("pnpm --filter web exec rm -rf x", None), ("yarn workspace web exec rm x", None),
])
def test_an_entry_for_a_script_is_for_the_packages_of_a_workspace_too(repo, line, want):
    write(repo, {"npm run e2e": {"slot": "db"}, "pnpm --filter shop e2e": {"slot": "shop"}, "npm run exec": "heavy"})      # (the exact one counts more)
    assert entry(line, repo) == want


@pytest.mark.parametrize("line, want", [
    ("xcodebuild test -scheme App", "xcodebuild test"), ("xcodebuild -scheme App -destination id=1 test", "xcodebuild test"),
    ("xcrun xcodebuild -scheme App clean test -quiet", "xcodebuild test"), ("xcodebuild -scheme App build", None), ("xcodebuild -scheme test build", None),
    ("xcodebuild -scheme UI test", "xcodebuild -scheme UI test"), ("xcodebuild", None),
    ("xcodebuild -exportArchive -archivePath a.xcarchive -exportPath test", None),
])
def test_the_action_of_xcodebuild_may_stand_anywhere(repo, line, want):
    write(repo, {"xcodebuild clean": {"ram": 1}, "xcodebuild test": {"slot": "simulator"}, "xcodebuild -scheme UI test": {"ram": 6}})
    assert entry(line, repo) == want


def test_a_script_is_the_same_one_from_every_folder(repo):
    assert entry("../scripts/check.sh", repo, repo / "web") == "./scripts/check.sh"
    assert entry(str(repo / "scripts" / "check.sh"), repo, repo / "web") == "./scripts/check.sh"
    assert entry("./scripts/check.sh", repo, repo / "web") is None
    if os.name == "nt":
        assert entry(".\\scripts\\check.sh --all", repo) == entry("..\\scripts\\check.sh", repo, repo / "web") == "./scripts/check.sh"


def test_the_nearest_file_inside_the_repository_counts(repo, tmp_path, home, monkeypatch):
    assert pc.find(str(repo / "web")) == os.path.realpath(str(repo / pc.NAME))
    write(repo / "web", {})
    assert pc.find(str(repo / "web")) == os.path.realpath(str(repo / "web" / pc.NAME))
    # never above the repository's root, never without a repository, never in the home folder
    (repo / pc.NAME).unlink()
    write(tmp_path, GOOD)
    (tmp_path / "plain").mkdir()
    assert pc.find(str(repo)) is None and pc.find(str(tmp_path / "plain")) is None
    (home / ".git").mkdir()
    (home / "x").mkdir()
    write(home, GOOD)
    write(home / "x", GOOD)
    assert pc.find(str(home)) is None and pc.find(str(home / "x")) is None


@pytest.mark.parametrize("text, why", [
    ("{", "not valid JSON (line 1"), ("[" * 60000, "not valid JSON"), ("[]", "needs the form"), ('{"commands": []}', "needs the form"),
    (" " * 70000, "larger than 64 KB"), ('{"commands": {"a": "never", "a": "heavy"}}', "in it twice"),
    (json.dumps({"commands": {"c%d" % i: "never" for i in range(201)}}), "more than 200"),
    ({"a": {"cpu": "4"}}, "cpu must be"), ({"a": {"cpu": True}}, "cpu must be"), ({"a": {"cpu": -1}}, "cpu must be"),
    ('{"commands": {"a": {"ram": NaN}}}', "ram must be"), ('{"commands": {"a": {"ram": 1e999}}}', "ram must be"),
    ({"a": {"ram": "6 apples"}}, "ram must be"), ({"a": {"max_ram": 0}}, "max_ram must be"),          # 0 would be: no limit
    ({"a": {"ram": 8, "max_ram": 4}}, "more than max_ram"), ({"a": 4}, "must have sizes"), ({"a\u001b[2J": "never"}, "is not a command"),
    ({"a": {"cpu": 4, "max_cpu": 2}}, "cpu is more than max_cpu"), ({"a": {"slot": "Bad Name"}}, "slot must be a name"), ({"a": {"slot": ["x"]}}, "slot must be"),
    ({"a": {"slot": "x\n"}}, "slot must be"), ({"a": {"disk": "lots"}}, "disk must be"), ({"a": 4, "b": 4}, "and 1 more"), ({" ": "never"}, "is not a command"), ({"a": {"cpu": 2, "cmd": "rm -rf /"}}, "'cmd' is not known"),
    ('{"commands": {}, "url": "x"}', "'url' is not known"), ({"a": {"cpu": 10 ** 400}}, "cpu must be"), (b"\xff\xfe", "not UTF-8"),
], ids=lambda v: v if isinstance(v, str) and len(v) < 60 else "a long text" if isinstance(v, str) else None)      # (Windows takes no longer names)
def test_a_file_that_is_not_right_is_ignored_with_one_line(repo, capsys, text, why):
    write(repo, text)
    w = project_file.wanted(["a"])
    err = capsys.readouterr().err
    assert (w.max_ram, w.max_cpu, w.slot, w.disk, w.sources[0][0]) == (None, None, None, None, {})
    assert err.startswith("loadcap run: ignored ") and why in err and err.count("\n") == 1 and "\x1b" not in err
    project_file.wanted(["a"], quiet=True)
    assert not capsys.readouterr().err


def test_editors_get_the_same_rules_as_the_reader(repo):
    """docs/loadcap.schema.json: the same words, largest numbers and texts. "$schema" in the file doesn't matter to loadcap."""
    with open(os.path.join(os.path.dirname(__file__), "..", "..", "docs", "loadcap.schema.json"), encoding="utf-8") as f:
        schema = json.load(f)
    commands, (heavy, never, sizes) = schema["properties"]["commands"], schema["definitions"]["entry"]["oneOf"]
    assert (heavy["const"], never["const"]) == (pc.HEAVY, pc.NEVER)
    assert (commands["maxProperties"], commands["propertyNames"]["maxLength"]) == (pc.MAX_COMMANDS, pc.MAX_NAME)
    assert set(schema["properties"]) == {"$schema", "commands"} and set(sizes["properties"]) == set(pc.KEYS) | {"slot"}
    for key, most in pc.KEYS.items():
        number, text = sizes["properties"][key], None
        if "oneOf" in number:
            number, text = number["oneOf"]
        assert (number["maximum"], number["exclusiveMinimum"]) == (most, 0) and bool(text) == (key not in ("cpu", "max_cpu"))
        for size in ("6GB", "0.5 gb", "512MB", "512m", " 6 ", "6 apples", "-1GB", "", ".5GB", "6TB") if text else ():
            assert bool(re.search(text["pattern"], size)) == isinstance(pc._number(key, size), float), size
    for slot in ("test-db", "3000", "a" * 32, "a" * 33, "Bad", "-a", "a b", ""):
        assert bool(re.search(sizes["properties"]["slot"]["pattern"], slot)) == bool(pc.SLOT.match(slot)), slot
    write(repo, json.dumps({"$schema": schema["$id"], "commands": {"pytest": {"cpu": 6}}}))
    assert stored(repo) == {"pytest": {"cpu": 6.0}}


def test_the_mark_that_windows_puts_in_front_of_utf8_does_not_matter(repo):
    write(repo, b"\xef\xbb\xbf" + json.dumps({"commands": {"pytest": {"cpu": 6}}}).encode())
    assert stored(repo) == {"pytest": {"cpu": 6.0}}


@pytest.mark.skipif(os.name == "nt", reason="links and named pipes")
def test_links_pipes_and_folders_are_not_opened(repo, tmp_path, capsys):
    f = repo / pc.NAME
    f.rename(tmp_path / "elsewhere.json")
    for make, why in ((lambda: f.symlink_to(tmp_path / "elsewhere.json"), "a link"), (lambda: f.symlink_to("gone"), "a link"),
                      (lambda: os.mkfifo(str(f)), "not a regular file"), (f.mkdir, "ignored")):
        make()
        assert project_file.wanted(["pytest"]).sources[0][0] == {}
        assert why in capsys.readouterr().err
        f.rmdir() if f.is_dir() else f.unlink()


def agree(repo):
    project_file._note(pc.read(str(repo / pc.NAME)).digest)


@pytest.fixture(autouse=True)
def loadcap_home(tmp_path, monkeypatch):
    monkeypatch.setenv("LOADCAP_HOME", str(tmp_path / "lc"))


def test_a_limit_counts_only_after_a_yes_to_this_very_text(repo, capsys):
    build = ["npm", "run", "build"]
    w = project_file.wanted(build, quiet=True)
    assert w.max_ram is None and w.sources[0][0] == {"cpu_cores": 4.0, "ram_gb": 6.0}       # (sizes count at once)
    assert not capsys.readouterr().err
    project_file.wanted(["echo"])
    assert capsys.readouterr().err == ("loadcap run: .loadcap.json also has 1 limit and 1 command to keep out of the queue. "
                                       "Ignored until you agree: loadcap project trust\n")
    project_file.wanted(build)
    assert not capsys.readouterr().err          # said once
    agree(repo)
    assert project_file.wanted(build).max_ram == 10
    write(repo, dict(GOOD, x="never"))
    assert project_file.wanted(build).max_ram is None and "2 commands to keep out" in capsys.readouterr().err


def test_trust_shows_all_of_a_command(repo, monkeypatch, capsys):
    """(`env X=aaaa... cargo build` counts for `cargo build`)"""
    name = "env X=%s cargo build" % ("a" * 100)
    write(repo, {name: "never"})
    assert pc.match({name: "never"}, ["cargo", "build"], str(repo), str(repo), run_sizes.unwrap) == name
    monkeypatch.setattr(project_file.sys.stdin, "isatty", lambda: False, raising=False)
    assert project_file.main(None, ["trust"]) == 1
    assert "'%s': the agents' hook won't queue it" % name in capsys.readouterr().out


def test_only_a_person_at_a_terminal_can_agree(repo, capsys, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("asked without a terminal"))
    monkeypatch.setattr(project_file.sys.stdin, "isatty", lambda: False, raising=False)
    assert project_file.main(None, ["trust"]) == 1
    out = capsys.readouterr()
    assert "'npm run build': ended when it uses more than 10 GB" in out.out and "'npm run dev': the agents' hook" in out.out
    assert "needs a yes in a terminal" in out.err
    monkeypatch.setattr(project_file.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr(project_file.sys.stdout, "isatty", lambda: True, raising=False)
    for reply, rc in (("", 1), ("n", 1), ("y", 0)):
        monkeypatch.setattr("builtins.input", lambda _, r=reply: r)
        assert project_file.main(None, ["trust"]) == rc
        assert pc.agreed(pc.read(str(repo / pc.NAME))) is (rc == 0)


def choose(cmd, cpu=None, ram=None, learned=None):
    return run_sizes.choose(cpu, ram, learned, {"cpu_cores": 9.0, "ram_gb": 9.0}, "", (), project_file.wanted(cmd.split()).sources)


def test_the_order_is_command_line_project_learned(repo):
    known = {"cpu_cores": 3.0, "ram_gb": 5.0, "runs": 2}
    s = choose("npm run build", learned=known)
    assert s.line({}) == "loadcap run: asks the queue for 4 cores and 6 GB (from .loadcap.json)"
    assert s.guessed == ["cpu_cores", "ram_gb"]         # so the coordinator cuts them and never refuses them
    assert (choose("npm run build", cpu=1.0).cpu, choose("npm run build", cpu=1.0).ram) == (1.0, 6.0)
    part = choose("pytest tests/unit", learned=known)   # (what the file doesn't say comes from the next source)
    assert (part.cpu, part.ram) == (2.0, 5.0) and "from .loadcap.json; learned from" in part.line({})
    assert choose("npm run dev", learned=known).cpu == 3.0 and choose("make", learned=known).cpu == 3.0


def test_a_huge_request_is_cut_to_the_machine_and_the_users_caps(repo, tmp_path):
    write(repo, {"a": {"cpu": 1000, "ram": 16000}})
    c = Core(DB(str(tmp_path / "s.db")))
    c.mac = dict(c.mac, cores=8, ram_total_gb=16.0, ram_available_gb=12.0)
    c.update_settings({"max_cpu_cores": 4, "max_ram_gb": 5, "ram_headroom_gb": 2})
    s = run_sizes.choose(None, None, None, project=project_file.wanted(["a"]).sources)
    sid = c.register_session({"name": "x"})["session_id"]
    lease = c.request_lease({"session_id": sid, "backend": "mac", "cpu_cores": s.cpu, "ram_gb": s.ram, "guessed": s.guessed})
    assert lease["status"] == "granted" and (lease["cpu_cores"], lease["ram_gb"]) == (4, 5)


def test_a_memory_limit_can_only_get_lower(repo, monkeypatch):
    own = [None]
    monkeypatch.setattr(run_memory, "default", lambda *_: own[0])
    limit = lambda flag=None, ram=None, project=10.0: run_memory.Limit(flag, ram, ["x"], project=project)  # noqa: E731
    assert limit().gb == 10 and not limit().asked           # (not asked for: where it can't be held, the command runs all the same)
    assert limit().source == "max_ram in .loadcap.json"
    assert limit(ram=12).gb == 12                           # the user says that it needs more
    assert limit(flag=20.0).gb == 20 and limit(flag=0).gb is None
    own[0] = 8.0
    assert limit(ram=12, project=None).gb == 12 and limit(project=None).gb == 8     # (the project's `ram` never comes here)
    assert limit().gb == 8 and limit().source == run_memory.KEY and limit(project=3.0).gb == 3
    inner = limit()
    inner.nested()                                          # the default counts for the outer run only
    assert inner.gb == 10
    cpu = lambda flag=None, size=None, project=4.0: run_limits.Cpu(flag, size, project)     # noqa: E731
    assert (cpu().cores, cpu().source) == (4, "max_cpu in .loadcap.json") and not cpu().asked       # (8 is the user's own)
    assert cpu(size=6).cores == 6 and cpu(flag=20.0).cores == 20 and cpu(flag=0).cores is None
    assert (cpu(project=12.0).cores, cpu(project=12.0).source) == (8, run_memory.CPU_KEY)


# ------------------------------------------------------------------------------------------- loadcap project
class Api(object):
    """GET /sizes?keys= for commands that were measured in a folder."""

    def __init__(self, folder, **sizes):
        self.known = {run_sizes.job_fields(k.split(), str(folder))["size_keys"][0]: v for k, v in sizes.items()}

    state = {"mac": {"cores": 18, "ram_total_gb": 64.0}, "settings": {"ram_headroom_gb": 8}}

    def __call__(self, method, path):
        if path == "/state":
            return self.state
        keys = path.split("keys=")[1].split(",")
        return {"on": True, "learned": next((self.known[k] for k in keys if k in self.known), None)}


@pytest.fixture
def checked(repo, capsys):
    """What `loadcap project check` prints."""
    def check(api, cwd=repo, rc=0):
        assert project_file.check(api, str(cwd)) == rc
        return capsys.readouterr().out
    return check


def stored(repo):
    return pc.read(str(repo / pc.NAME)).commands


def known(cpu, ram, n=3):
    return {"cpu_cores": cpu, "ram_gb": ram, "runs": n}


def test_check_compares_with_what_was_measured(repo, checked, monkeypatch):
    (repo / "package.json").write_text('{"scripts": {"build": "x"}}')
    api = Api(repo, **{"npm run build": known(3.0, 5.0), "pytest": known(6.0, 4.5, 1)})
    out = checked(api, repo / "web")
    assert "'npm run build': 4 cores and 6 GB, ended above 10 GB (ignored until you agree: loadcap project trust); learned here from 3 runs: 3 cores and 5 GB\n" in out
    assert "learned here from 1 run: 6 cores and 4.5 GB <- too low: memory\n" in out
    assert project_file._compared({"cpu": 1.0, "ram": 1.0, "max_ram": 1.5}, known(2.0, 2.0)).endswith("2 cores and 2 GB")     # (the least)
    assert project_file._compared({"max_ram": 4.0}, known(2.0, 5.0)).endswith("too low: max_ram")
    assert "'npm run dev': never" in out and "'make': sizes as loadcap knows them; not measured" in out and "not measured here yet" in out

    def away(*_):
        raise OSError("refused")
    monkeypatch.setattr(project_file.service, "sandboxed", lambda: False)
    assert "the coordinator doesn't answer (`loadcap start`)" in checked(away)
    monkeypatch.setattr(project_file.service, "sandboxed", lambda: True)        # (it may well run, and can't be started there)
    out = checked(away)
    assert "not compared with earlier runs: that needs a terminal outside this agent's sandbox" in out and "loadcap start" not in out
    write(repo, {"a": {"cpu": 0}, "b": {"what": 1}, "pytest": {"cpu": 2}})
    out = checked(api, rc=1)
    assert "wrong: 'a': cpu must be" in out and "wrong: 'b': 'what' is not known" in out
    assert out.endswith("the whole file is not used until this is repaired\n")       # (and no entry is listed as if it counted)
    (repo / pc.NAME).unlink()
    checked(api, rc=1)


def test_a_command_held_to_some_cores_is_compared_with_its_runs_under_that_limit(repo, checked, monkeypatch):
    """Such a run starts fewer workers and is remembered apart (run_workers.py). The limit: the file's, or the user's for every run."""
    monkeypatch.setattr(os, "cpu_count", lambda: 18)
    monkeypatch.setattr(os, "sched_getaffinity", lambda _: range(18), raising=False)
    api = Api(repo)
    for words, n in ((["cargo", "build"], 4), (["go", "build", "./..."], 3)):
        under = run_workers.Workers(n, words, str(repo)).size_word()
        api.known[run_sizes.job_fields(words, str(repo), under)["size_keys"][0]] = known(float(n), 5.0)
    write(repo, {"cargo build": "heavy", "go build ./...": {"max_cpu": 3}})
    assert checked(api).count("not measured here yet") == 2                 # (nobody has agreed to max_cpu)
    project_file._note(pc.read(str(repo / pc.NAME)).digest)
    with open(os.path.join(project_file.service.home(), "config.json"), "w") as f:
        f.write('{"job_max_cpu_cores": 4}')
    out = checked(api)
    assert "'cargo build': sizes as loadcap knows them; learned here from 3 runs: 4 cores and 5 GB" in out
    assert "held to 3 cores; learned here from 3 runs: 3 cores and 5 GB" in out
    (repo / pc.NAME).unlink()
    assert project_file.init(api, str(repo)) == 0
    assert stored(repo) == {"cargo build": {"cpu": 4.0, "ram": 5.0}}


def test_init_shows_and_writes_what_was_measured_and_never_overwrites(repo, capsys, tmp_path):
    f = repo / pc.NAME
    before = f.read_text()
    api = Api(repo, **{"pnpm build": known(3.0, 5.5), "cargo build": known(9.0, 8.0), "./scripts/check.sh": known(2.0, 2.0)})
    assert project_file.init(api, str(repo)) == 1 and f.read_text() == before
    capsys.readouterr()
    f.unlink()
    (repo / "package.json").write_text('{"scripts": {"build": "x", "a b": "y"}}')
    (repo / "scripts" / "check.sh").write_text("")
    assert project_file.init(api, str(repo / "web")) == 0
    assert f.read_text().strip() in capsys.readouterr().out
    assert stored(repo) == {"pnpm build": {"cpu": 3.0, "ram": 5.5}, "cargo build": {"cpu": 9.0, "ram": 8.0}, "./scripts/check.sh": {"cpu": 2.0, "ram": 2.0}}
    f.unlink()
    failed = Api(repo, **{"cargo build": dict(known(2.0, 2.5, 1), minimum=True)})
    assert project_file.init(failed, str(repo)) == 1 and not f.exists()
    assert project_file.init(Api(repo), str(repo)) == 1 and not f.exists() and "a run of 10 s or more that ends well" in capsys.readouterr().out
    assert project_file.init(api, str(tmp_path)) == 1


@pytest.mark.parametrize("file, command", [("Cargo.toml", "cargo build --release"), ("go.mod", "go test ./..."), ("pyproject.toml", "pytest"),
                                           ("CMakeLists.txt", "cmake --build build"), ("package.json", "npm run build"), ("README", "npm run build")])
def test_init_shows_an_example_that_fits_the_project(repo, capsys, file, command):
    (repo / pc.NAME).unlink()
    if (repo / "package.json").exists():
        (repo / "package.json").unlink()
    (repo / file).write_text("{}")
    assert project_file.init(Api(repo), str(repo)) == 1
    assert '"%s": {"cpu": 4, "ram": "6GB"}' % command in capsys.readouterr().out


def test_init_does_not_take_the_small_client_of_a_daemon_for_the_whole_build(repo, monkeypatch):
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    (repo / pc.NAME).unlink()
    assert project_file.init(Api(repo, **{"./gradlew build": known(2.0, 2.0), "./gradlew test": known(3.0, 9.0)}), str(repo)) == 0
    assert stored(repo) == {"./gradlew build": {"cpu": 6.0, "ram": 6.0}, "./gradlew test": {"cpu": 6.0, "ram": 9.0}}


@pytest.mark.parametrize("wrapper, cpu, ram", [("sccache", 6, 8), ("", 1, 1)])
def test_project_sizes_cargo_as_run_does_with_and_without_sccache(repo, monkeypatch, capsys, wrapper, cpu, ram):
    monkeypatch.setattr(os, "cpu_count", lambda: 12)
    monkeypatch.setenv("RUSTC_WRAPPER", wrapper)
    monkeypatch.delenv("CARGO_BUILD_RUSTC_WRAPPER", raising=False)
    (repo / pc.NAME).unlink()
    api = Api(repo, **{"cargo build": known(1.0, 1.0)})
    assert project_file.explain(api, ["cargo", "build"], str(repo)) == 0
    out = capsys.readouterr().out
    assert project_file.init(api, str(repo)) == 0
    assert stored(repo)["cargo build"] == {"cpu": cpu, "ram": ram}
    assert "cores:    %d (" % cpu in out and "memory:   %d GB (" % ram in out


def test_check_says_which_entries_the_hook_does_not_queue(repo, checked):
    write(repo, {n: "heavy" for n in ("docker push", "npx tsx a.ts", "nix build", "npm run gne", "./scripts/chekc.sh", "npm run gen", "make", "docker",
                                      "docker build", "task build", "npm run e2e", "./scripts/check.sh")})
    (repo / "package.json").write_text('{"scripts": {"gen": "node g.js"}}')
    (repo / "web" / "package.json").write_text('{"scripts": {"e2e": "node e.js"}}')
    (repo / "scripts" / "check.sh").write_text("")

    def said(cwd):
        return dict(line.strip().split(": ", 1) for line in checked(Api(repo), cwd).splitlines()[1:])
    out = said(repo)
    for name in ("docker push", "npx tsx a.ts", "nix build"):
        assert "the agents' hook doesn't queue it: write `loadcap run` in front" in out["'%s'" % name]
    assert "queue it: no such script" in out["'npm run gne'"] and "queue it: no such script" in out["'npm run e2e'"]
    assert "there is no such file" in out["'./scripts/chekc.sh'"]
    assert {out["'%s'" % n] for n in ("npm run gen", "make", "docker", "docker build", "task build", "./scripts/check.sh")} == {"sizes as loadcap knows them; not measured here yet"}
    assert "no such script" not in said(repo / "web")["'npm run e2e'"]


def test_check_when_two_entries_name_the_same_command(repo, checked):
    write(repo, {"npm run build": "never", "npm run-script build": {"cpu": 3}, "npm run e2e": "never", "pnpm e2e": {"cpu": 2}})
    (repo / "package.json").write_text('{"scripts": {"build": "next build", "e2e": "node e.js"}}')
    agree(repo)                 # (the first one counts)
    out = checked(Api(repo))
    assert "'npm run-script build': 3 cores" in out and "'pnpm e2e': 2 cores" in out


@pytest.mark.parametrize("name", ["check.sh", "check.py"])
def test_init_only_sizes_the_script_that_ran(repo, name):
    (repo / pc.NAME).unlink()
    (repo / "bin").mkdir()
    for folder in ("bin", "scripts"):
        (repo / folder / name).touch()
    command = "./bin/" + name
    api = Api(repo, **{command: known(6.0, 7.0)})
    assert project_file.init(api, str(repo)) == 0
    assert stored(repo) == {command: {"cpu": 6.0, "ram": 7.0}}


def test_a_script_is_measured_under_every_way_to_start_it(repo, checked):
    for name in ("check.sh", "gen.py"):
        (repo / "scripts" / name).write_text("")
    api = Api(repo, **{"bash scripts/check.sh": known(3.0, 2.0), "./scripts/check.sh": known(2.0, 4.0, 1), "python ./scripts/gen.py": known(5.0, 2.0),
                       "pnpm build": known(6.0, 7.0)})
    write(repo, {"./scripts/check.sh": {"cpu": 2}, "npm run build": {"cpu": 8}})
    out = checked(api)
    assert "learned here from 4 runs: 3 cores and 4 GB <- too low: cores" in out and "learned here from 3 runs: 6 cores and 7 GB;" in out
    (repo / pc.NAME).unlink()
    assert project_file.init(api, str(repo)) == 0
    assert stored(repo) == {"./scripts/check.sh": {"cpu": 3.0, "ram": 4.0}, "./scripts/gen.py": {"cpu": 5.0, "ram": 2.0}, "pnpm build": {"cpu": 6.0, "ram": 7.0}}


def test_check_in_a_package_also_compares_with_what_was_measured_there(repo, checked):
    api = Api(repo / "web", **{"npm run build": known(5.0, 5.0), "./scripts/check.sh": known(9.0, 9.0)})        # (another check.sh)
    out = checked(api, repo / "web")
    assert "learned here from 3 runs: 5 cores and 5 GB <- too low: cores" in out and "9 cores" not in out
    assert "learned here" not in checked(api)


def test_one_filtered_test_does_not_set_the_size_of_the_suite(repo, capsys):
    """...in `loadcap project`, and `init` writes none for it."""
    f = repo / pc.NAME
    f.unlink()
    api = Api(repo, pytest=dict(known(2.0, 2.0, 1), similar=True))
    assert project_file.explain(api, ["pytest"], str(repo)) == 0
    out = capsys.readouterr().out
    assert "cores:    4 (usual for pytest)" in out and "memory:   4 GB (usual for pytest)" in out
    assert project_file.init(api, str(repo)) == 1 and not f.exists()
    api = Api(repo, **{"pytest": dict(known(2.0, 2.0, 1), similar=True), "cargo build": known(9.0, 8.0)})
    assert project_file.init(api, str(repo)) == 0
    assert list(stored(repo)) == ["cargo build"] and "single file" not in capsys.readouterr().out
    assert project_file._compared({"cpu": 1.0}, dict(known(3.0, 2.0, 1), similar=True)).startswith("learned here from 1 similar run: 3 cores")
    f.unlink()
    assert project_file.init(Api(repo, pytest=known(6.0, 4.0)), str(repo)) == 0
    assert "With `pytest` in it, agents also wait for their turn when they test a single file" in capsys.readouterr().out


def test_init_finds_what_maven_and_go_are_started_with(repo):
    (repo / pc.NAME).unlink()
    (repo / "pom.xml").write_text("")
    (repo / "go.mod").write_text("")
    api = Api(repo, **{"./mvnw clean verify": known(3.0, 5.5), "go test ./...": known(9.0, 8.0)})
    assert project_file.init(api, str(repo)) == 0
    assert set(stored(repo)) == {"./mvnw clean verify", "go test ./..."}


def test_the_coordinator_says_what_it_learned_about_one_command(tmp_path):
    c = Core(DB(str(tmp_path / "s.db")))
    key = "a" * 32
    c.db.insert("command_sizes", {"key": key, "name": "npm", "data": json.dumps(learned.add_run(None, 4.0, 3.0, True)),
                                  "updated_at": time.time()})
    assert c.sizes_for([key])["learned"]["ram_gb"] == 5.0
    assert c.sizes_for(["b" * 32])["learned"] is None and c.sizes_for(["'; --"])["learned"] is None


# ------------------------------------------------------------------------------- slot, disk and max_cpu in `loadcap run`
def lines(err):
    return [x for x in err.splitlines() if ".loadcap.json" in x]


def test_the_projects_slot_and_disk_go_with_the_lease(repo, world, run):        # noqa: F811
    write(repo, {"sh": {"slot": "sim", "disk": 0.001}})
    world.free()
    assert run()[:2] == (5, 1)
    mine = world.mine("leases")[-1]
    assert list(mine["slots"]) == ["sim"] and mine["disk_gb"] == 0.001
    assert run("--slot", "db", "--disk", "0")[:2] == (5, 2)         # (what somebody types counts instead)
    mine = world.mine("leases")[-1]
    assert list(mine["slots"]) == ["db"] and not mine["disk_gb"]


def test_waiting_for_the_projects_disk_space_names_the_file_once(capsys):
    """A colleague's number is too much for this computer, and "ask for less with --disk" is said to somebody who typed none."""
    def limit(typed, file=900):
        return run_max_wait.Limit(SimpleNamespace(slot=[], disk=typed, max_wait=None, strict=False, session=None), ["x"], None, None, file)
    waits = {"reason": "waiting for disk space: 165 GB free on /, needs 900 GB"}
    mine = limit(None)
    assert mine.files_disk({"reason": "waiting for CPU cores"}) is None
    assert mine.files_disk({"reason": "waiting for disk space: 3 GB free on /, 5 GB kept free"}) is None       # (the user's own setting)
    assert mine.files_disk(waits) == "loadcap run: .loadcap.json asks for 900 GB of free disk space; with --disk 0 this run doesn't wait for it"
    assert mine.files_disk(waits) is None
    assert limit(None).files_disk({"reason": "waiting for disk space: asked for 900 GB, but / has 500 GB in all: waiting can't help"})
    assert limit(900).files_disk(waits) is None and limit(0).files_disk(waits) is None and limit(None, None).files_disk(waits) is None


def test_where_nobody_can_hold_the_projects_slot_the_command_does_not_start(repo, world, run, runs, monkeypatch):      # noqa: F811
    write(repo, {"sh": {"slot": "sim"}})
    outer = {"id": "l_1", "cpu_cores": 2, "ram_gb": 2, "gpu": False}
    monkeypatch.setattr(run_cmd.run_nested, "outer_lease", lambda ask: outer)
    rc, ran, err = run("-q")
    assert (rc, ran) == (69, 0) and "the slot sim in .loadcap.json can't be confirmed inside a loadcap job" in err
    assert "Give the outer command the slot: loadcap run --slot sim -- ..." in err
    outer["slots"] = {"sim": None}
    assert run("-q")[:2] == (5, 1)
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)
    monkeypatch.setattr(sandbox_queue, "connect", lambda: None)
    rc, ran, err = run("-q")
    assert (rc, ran) == (69, 1) and "NOT started. Run `loadcap start`, then the same command again. Without `loadcap run` it runs all the same" in err and "Leave out" not in err
    runs[0] -= 1             # (world counts the calls of its own ensure_up)


def test_the_projects_disk_and_limit_are_no_reason_not_to_run(repo, world, run, runs, monkeypatch):      # noqa: F811
    """...as for the user's own defaults: only an option on the command line is."""
    write(repo, {"sh": {"disk": 10, "max_cpu": 4}})
    agree(repo)
    # (Linux with systemd holds a CPU limit without a coordinator: then there is nothing to say)
    monkeypatch.setattr(cli.run_limits.Cpu, "by_kernel", lambda self: False)
    monkeypatch.setattr(run_cmd.run_nested, "outer_lease", lambda ask: {"id": "l_1", "cpu_cores": 2, "ram_gb": 2, "gpu": False})
    rc, ran, err = run()
    assert (rc, ran) == (5, 1)
    disk, cpu = lines(err)
    assert "disk in .loadcap.json) can't be checked inside a loadcap job" in disk and "max_cpu in .loadcap.json can't be held inside" in cpu
    monkeypatch.setattr(run_cmd, "ensure_up", lambda: False)
    monkeypatch.setenv("LOADCAP_OFFLINE", "1")      # (`loadcap run` sets it there: not for the tests after this one)
    monkeypatch.setattr(sandbox_queue, "connect", lambda: SimpleNamespace(outer={"cpu_cores": 2, "ram_gb": 2, "gpu": False}))
    rc, ran, err = run()
    assert (rc, ran) == (5, 2) and "can't be checked in this agent's sandbox" in err
    runs[0] -= 1


def test_an_older_coordinator_does_not_know_the_projects_disk(capsys):
    limit = run_max_wait.Limit(SimpleNamespace(slot=[], disk=None, max_wait=None, strict=False, session=None), ["x"], None, None, 5)
    assert limit.confirmed({"status": "granted", "disk_gb": 5}) and not capsys.readouterr().err
    assert limit.confirmed({"status": "granted"}) and "an older version" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["a", "port-3000", "A", "-a", "a_b", "a" * 32, "a" * 33, "", "a\n"])
def test_a_slot_has_the_same_names_in_the_file_and_on_the_command_line(name):
    assert bool(pc.SLOT.match(name)) == slots_cmd.is_name(name)


def test_loadcaps_own_file_is_right():
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), pc.NAME)
    file = pc.read(path)
    assert file.commands and not file.problems and not file.needs_a_yes()
    # an entry is for every command that begins with its words, and one test file is quick: the hook must not queue it
    assert pc.match(file.commands, "python -m pytest tests/unit/test_db.py".split(), "/r", "/r", run_sizes.unwrap) is None


@pytest.mark.parametrize("words", ["chekc", "show", "check --json", "init --force", "npm run build"])
def test_a_command_needs_two_dashes_in_front_so_that_a_mistyped_word_is_not_taken_for_one(repo, capsys, words):
    args = cli.build_parser().parse_args(["project"] + words.split())
    assert args.fn(args) == 2
    out = capsys.readouterr()
    assert not out.out and "usage: loadcap project [check" in out.err and words.split()[0] in out.err


def test_explain_says_where_each_size_is_from_and_runs_nothing(repo, capsys, monkeypatch):
    api = Api(repo, **{"pytest tests/unit": known(3.0, 5.0)})
    monkeypatch.setattr(cli, "api", api)

    def said(*words):
        args = cli.build_parser().parse_args(["project", "--"] + list(words))
        assert args.fn(args) == 0
        return capsys.readouterr().out
    out = said("pytest", "tests/unit")
    assert "cores:    2 (from .loadcap.json)" in out and "memory:   5 GB (learned from 3 earlier runs)" in out and "limit:    none" in out
    out = said("npm", "run", "build")
    assert "limit:    none" in out and "10 GB, ignored until you agree" in out
    agree(repo)
    assert "limit:    10 GB (max_ram in .loadcap.json)" in said("npm", "run", "build")
    assert "leaves it alone\n" in said("npm", "run", "dev")
    write(repo, {"npm run ios": {"cpu": 2, "max_cpu": 3, "max_ram": 8, "slot": "simulator", "disk": "20GB"}})
    out = said("npm", "run", "ios")
    assert "slot:     simulator (from .loadcap.json)" in out and "waits until 20 GB are free" in out and "limit:    none" in out
    assert "max_cpu in .loadcap.json: 3 cores, ignored" in out and "max_ram in .loadcap.json: 8 GB, ignored" in out
    assert project_file.check(api, str(repo)) == 0
    assert "2 cores, held to 3 cores and ended above 8 GB (ignored until you agree: loadcap project trust), waits for 20 GB of free " \
           "disk, slot simulator; not measured" in capsys.readouterr().out
    agree(repo)
    assert "limit:    3 cores (max_cpu in .loadcap.json) and 8 GB (max_ram in .loadcap.json)" in said("npm", "run", "ios")
    api.state = dict(api.state, limits={"now": {"max_cpu_cores": 1, "max_ram_gb": 1.5}})       # (what `loadcap run` would get)
    out = said("npm", "run", "ios")
    assert "cores:    1 (from .loadcap.json: 2; cut to your queue totals (loadcap limits))" in out and "memory:   1.5 GB (the default" in out
    out = said("check")             # (the plain default is cut too)
    assert "cores:    1 (the default; no earlier run of 10 s or more known: 2; cut to your queue totals (loadcap limits))" in out
    assert "memory:   1.5 GB (the default; no earlier run of 10 s or more known: 2 GB; cut to your queue totals (loadcap limits))" in out
    del api.state["limits"]
    out = said("check")             # (a command of that name)
    assert "none for this command" in out and "cores:    2 (the default" in out


def test_an_entry_without_sizes_leaves_the_usual_ones_as_they_are(repo, monkeypatch):
    """Only a slot for `pytest` made its integration tests ask for 2 cores and 2 GB instead of 4 and 4."""
    def sizes(line):
        cmd = line.split()
        s = run_sizes.choose(None, None, None, None, "", usual_sizes.usual(cmd, project_file.heavy(cmd, str(repo)), str(repo)), project_file.wanted(cmd).sources)
        return s.cpu, s.ram
    lines = ("pytest tests/integration", "npx playwright test tests/a.spec.ts", "./scripts/check.sh")
    write(repo, {})
    before = [sizes(line) for line in lines]
    assert before[0] == (4, 4) and before[1][1] == 4 and before[2] == (2, 2)
    write(repo, {"pytest": {"slot": "db"}, "npx playwright test": "heavy", "./scripts/check.sh": "heavy"})
    assert [sizes(line) for line in lines] == before and all(project_file.heavy(line.split(), str(repo)) for line in lines)
    write(repo, {"pytest": {"ram": 3}, "./scripts/check.sh": {"cpu": 8}})
    assert sizes(lines[0]) == (4, 3) and sizes(lines[2]) == (8, 2)


@pytest.mark.parametrize("action", ["check", "init", "trust"])
@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_project_action_help_shows_project_help_without_writing(tmp_path, monkeypatch, capsys, action, flag):
    from loadcap import cli

    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as expected:
        cli.main(["project", "--help"])
    expected_help = capsys.readouterr().out

    with pytest.raises(SystemExit) as exc:
        cli.main(["project", action, flag])
    assert exc.value.code == 0
    assert expected.value.code == 0
    assert capsys.readouterr().out == expected_help
    assert not (tmp_path / ".loadcap.json").exists()
