"""docs/for-tool-makers.md: what other people's tools build on. If a test here fails, their tools break: change loadcap, not the test. (And the code on
that page, in each language, with a real coordinator.)"""
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from instance import Instance
from loadcap import cli, run_max_time, run_max_wait, run_memory
from real_runs import RUN, ask, gone, until

POSIX = pytest.mark.skipif(os.name == "nt", reason="written for sh, and about POSIX signals")
PAGE = (Path(__file__).resolve().parents[2] / "docs" / "for-tool-makers.md").read_text(encoding="utf-8")
STATUS = RUN[:-1] + ["status", "--json"]
USUAL = ("/opt/homebrew/bin/loadcap", "/usr/local/bin/loadcap", "/home/linuxbrew/.linuxbrew/bin/loadcap")
HOME = os.path.expanduser("~")          # (where rustup and Go keep their things)


# ------------------------------------------------------------------------------------------------- what stays as it is
def test_the_options_and_the_exit_codes():
    a = cli.build_parser().parse_args(["run", "--label", "x", "--cpu", "2", "--ram", "4", "--max-cpu", "3", "--max-ram", "8", "--max-time", "10m", "--max-wait",
                                       "5m", "--slot", "db", "--priority", "1", "--strict", "-q", "--", "npm", "test", "-q"])
    assert (a.label, a.cpu, a.ram, a.max_cpu, a.max_ram, a.max_time, a.max_wait) == ("x", 2, 4, 3, 8, 600, 300)
    assert (a.slot, a.priority, a.strict, a.quiet, a.cmd) == (["db"], 1, True, True, ["--", "npm", "test", "-q"])
    assert (run_max_wait.EX_NO_QUEUE, run_max_wait.EX_GAVE_UP, run_memory.EXIT, run_max_time.EXIT) == (69, 75, 122, 124)
    for action in ("pause", "resume", "stop", "cancel"):
        assert cli.build_parser().parse_args([action, "j_27bff4edf59e"]).job_id == ["j_27bff4edf59e"]


def test_the_version():
    out = subprocess.run(RUN[:-1] + ["--version"], stdout=subprocess.PIPE, universal_newlines=True).stdout
    assert re.match(r"loadcap \d+\.\d+\.\d+", out) and out.count("\n") == 1


@pytest.fixture(scope="module")
def inst():
    with Instance() as i:
        ask(i, "PUT", "/settings", {"max_cpu_cores": 2})
        yield i


def status(inst):
    p = subprocess.run(STATUS, env=inst.env(), stdout=subprocess.PIPE)
    return json.loads(p.stdout.decode("utf-8"))


def job(inst, label, kind="jobs"):
    return next((j for j in status(inst)[kind] if j["label"] == label), None)


def queue(inst, label, *command, **kw):
    return subprocess.Popen(RUN + ["--label", label, "--cpu", "2", "--ram", "0.1", "--"] + list(command), env=inst.env(), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, **kw)


@pytest.fixture
def busy(inst):
    """All cores are taken until busy() is called."""
    p = queue(inst, "busy", sys.executable, "-c", "import time; time.sleep(120)")
    until(lambda: (job(inst, "busy") or {}).get("state") == "running")

    def end():
        ask(inst, "POST", "/jobs/%s/cancel" % job(inst, "busy")["id"])
        p.communicate()
    yield end
    if p.poll() is None:
        end()


@POSIX
def test_the_answer_of_status_json(inst, busy, tmp_path):
    (tmp_path / "wt").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "wt")
    waits = queue(inst, "tests #1", "sh", "-c", "echo out; exit 1", cwd=str(tmp_path / "link"))
    until(lambda: (job(inst, "tests #1") or {}).get("position"))
    never = queue(inst, "never #2", "touch", str(tmp_path / "ran"))
    until(lambda: (job(inst, "never #2") or {}).get("position"))
    s = status(inst)
    assert (s["schema"], s["snapshot_status"], s["counts"]) == (1, "fresh", {"running": 1, "queued": 2})
    assert {"observed_at", "age_seconds"} <= set(s)
    fields = {"id", "label", "cwd", "state", "position", "reason", "max_cpu", "max_ram", "unwaited"}
    assert all(fields <= set(j) for j in s["jobs"])
    first, one, two = s["jobs"]
    assert (first["state"], first["position"], first["asked"]) == ("running", None, {"cpu_cores": 2.0, "ram_gb": 0.1}) and set(first["used"]) == {"cpu_cores", "ram_gb"}
    assert (one["state"], one["position"], two["position"]) == ("queued", 1, 2) and one["reason"].startswith("waiting for CPU cores")
    assert one["cwd"] == os.path.realpath(str(tmp_path / "wt"))         # (links resolved: the page says so)

    ask(inst, "POST", "/jobs/%s/cancel" % two["id"])
    assert (never.communicate()[0], never.returncode) == (b"", 1)       # (the same exit code as that of the tests below)
    busy()
    assert (waits.communicate()[0], waits.returncode) == (b"out\n", 1)
    assert not (tmp_path / "ran").exists()
    done, dropped = job(inst, "tests #1", "ended"), job(inst, "never #2", "ended")
    assert set(done) == {"id", "label", "cwd", "result", "started", "reason", "ended_at"}
    assert (done["id"], done["label"], done["cwd"], done["result"], done["started"]) == (one["id"], "tests #1", one["cwd"], "failed", True)
    assert (dropped["result"], dropped["started"]) == ("cancelled", False)
    assert re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$", done["ended_at"])


def test_only_the_newest_that_ended_are_in_it():
    jobs = [{"id": "j_%d" % n, "state": "finished", "label": "a\nb", "ended_at": n, "end_reason": "done", "waiter_pid": 7, "pid": 8} for n in range(30)]
    jobs += [{"id": "j_cloud", "state": "finished", "label": "x", "updated_at": 99, "end_reason": "unknown"}, {"id": "j_now", "state": "running", "label": "y"}]
    ended = cli._ended_json(jobs)
    assert [j["id"] for j in ended[:3]] == ["j_cloud", "j_29", "j_28"] and len(ended) == 20
    assert ended[0]["started"] is None and ended[0]["ended_at"] is None
    lost = {"id": "j_lost", "state": "finished", "label": "z", "end_reason": "unknown", "waiter_pid": 7}
    assert [cli._ended_json([dict(lost, **more)])[0]["started"] for more in ({}, {"pid": 8}, {"end_reason": "cancelled"})] == [None, True, False]
    assert (ended[1]["started"], ended[1]["label"], ended[1]["ended_at"]) == (True, "a b", "1970-01-01T00:00:29Z")


@POSIX
@pytest.mark.parametrize("name", ["SIGTERM", "SIGINT", "SIGHUP"])
def test_a_signal_while_it_waits_leaves_the_queue(inst, busy, name):
    p = queue(inst, "waits " + name, "true")
    until(lambda: job(inst, "waits " + name))
    p.send_signal(getattr(signal, name))
    out, _ = p.communicate()
    # (Ctrl-C ends it as it ends any program: a shell makes 130 of that)
    assert (out, p.returncode) == (b"", -signal.SIGINT if name == "SIGINT" else 128 + getattr(signal, name))
    assert job(inst, "waits " + name) is None and job(inst, "waits " + name, "ended")["started"] is False


@POSIX
def test_a_killed_group_takes_the_command_with_it(inst):
    """Many tools end what they started so: SIGTERM to the process group, and SIGKILL when that didn't help."""
    p = queue(inst, "stubborn", sys.executable, "-c", "import os, signal, time; signal.signal(15, signal.SIG_IGN); print(os.getpid(), flush=True); time.sleep(120)",
           start_new_session=True)
    pid = int(p.stdout.readline())
    os.killpg(p.pid, signal.SIGTERM)
    assert not gone(pid)
    os.killpg(p.pid, signal.SIGKILL)
    p.communicate()
    until(lambda: gone(pid), "the end of the command", 20)


# --------------------------------------------------------------------------------------------------------- the code
# What each language gets around the code of the page: arguments LABEL FOLDER COMMAND..., CANCEL=FILE calls its cancel once that file is there.
MAIN = {
    "python": """
import sys, threading, time
def later():
    while not os.path.exists(os.environ["CANCEL"]):
        time.sleep(0.1)
    run.cancel()
run = Run(sys.argv[1], sys.argv[3:], sys.argv[2])
if os.environ.get("CANCEL"):
    threading.Thread(target=later).start()
code, started = run.wait(lambda text: print("show " + text, flush=True))
print("end", code, {None: "unknown", True: "started", False: "never"}[started])
""",
    "ts": """
const [label, cwd, ...command] = process.argv.slice(2);
const run = start(label, command, cwd, (text) => console.log("show " + text));
const later = () => existsSync(process.env.CANCEL!) ? run.cancel() : setTimeout(later, 100);
if (process.env.CANCEL) later();
const { code, started } = await run.done;
console.log("end", code, started == null ? "unknown" : started ? "started" : "never");
""",
    "go": """
package main

import ("context"; "fmt"; "os"; "time")

func later(cancel func()) {
	for {
		if _, err := os.Stat(os.Getenv("CANCEL")); err == nil { cancel(); return }
		time.Sleep(100 * time.Millisecond)
	}
}

func main() {
	ctx, cancel := context.WithCancel(context.Background())
	if os.Getenv("CANCEL") != "" { go later(cancel) }
	code, started, _ := Run(ctx, os.Args[1], os.Args[2], func(text string) { fmt.Println("show " + text) }, os.Args[3:]...)
	word := "unknown"
	if started != nil && *started { word = "started" } else if started != nil { word = "never" }
	fmt.Println("end", code, word)
}
""",
    "rust": """
fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let cancel = std::sync::Arc::new(AtomicBool::new(false));
    if let Ok(file) = std::env::var("CANCEL") {
        let later = cancel.clone();
        std::thread::spawn(move || {
            while !std::path::Path::new(&file).exists() { std::thread::sleep(Duration::from_millis(100)); }
            later.store(true, Ordering::Relaxed)
        });
    }
    let (code, started) = run(&args[0], &args[1], &args[2..], &cancel, |text| println!("show {text}")).unwrap();
    println!("end {} {}", code.unwrap(), match started { None => "unknown", Some(true) => "started", Some(false) => "never" });
}
""",
}


def code(language):
    return re.search(r"```%s\n(.*?)```" % language, PAGE, re.S).group(1)


def tool(name):
    return shutil.which(name) or pytest.skip("no " + name)


def built(folder, *command):
    p = subprocess.run(command, cwd=str(folder), env=dict(os.environ, HOME=HOME, CARGO_PROFILE_DEV_DEBUG="0"),          # (nobody debugs it here)
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True)
    assert p.returncode == 0, p.stdout


@pytest.fixture(scope="module", params=["python", "ts", "go", "rust"])
def program(request, tmp_path_factory):
    """The command line of a program with the code of the page in it."""
    language, folder = request.param, tmp_path_factory.mktemp(request.param)
    text = code(language)
    if language == "python":
        (folder / "a.py").write_text(text + MAIN["python"], encoding="utf-8")
        return [sys.executable, str(folder / "a.py")]
    if language == "ts":
        node = tool("node")
        if subprocess.run([node, "-p", "!!process.features.typescript"], stdout=subprocess.PIPE).stdout.strip() != b"true":
            pytest.skip("this Node doesn't run TypeScript")
        (folder / "a.mts").write_text(text + MAIN["ts"], encoding="utf-8")
        return [node, "--disable-warning=ExperimentalWarning", str(folder / "a.mts")]
    if language == "go":
        (folder / "a.go").write_text(text.replace("package queue", "package main"), encoding="utf-8")
        (folder / "main.go").write_text(MAIN["go"], encoding="utf-8")
        built(folder, tool("go"), "build", "-o", "a", "a.go", "main.go")
        return [str(folder / "a")]
    if not (os.environ.get("CI") or os.environ.get("LOADCAP_TEST_CARGO")):
        pytest.skip("fetches the crate serde_json: set LOADCAP_TEST_CARGO=1")
    cargo = tool("cargo")
    (folder / "src").mkdir()
    (folder / "src" / "main.rs").write_text(text + MAIN["rust"], encoding="utf-8")
    (folder / "Cargo.toml").write_text('[package]\nname = "a"\nversion = "0.0.0"\nedition = "2021"\n[dependencies]\nserde_json = "1"\n')
    if subprocess.run([cargo, "fetch"], cwd=str(folder), env=dict(os.environ, HOME=HOME)).returncode:
        pytest.skip("the crate serde_json can't be fetched")
    built(folder, cargo, "build", "-q", "--target-dir", "t")
    return [str(folder / "t" / "debug" / "a")]


@pytest.fixture
def use(inst, program, tmp_path):
    """use(label, command..., more variables) -> the running program, with loadcap on its PATH."""
    return lambda label, *command, **env: subprocess.Popen(program + [label, str(tmp_path)] + list(command), env=with_loadcap(inst, tmp_path, **env),
                                                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


def with_loadcap(inst, folder, **env):
    tools = folder / "tools"
    if not tools.exists():
        tools.mkdir()
        (tools / "loadcap").write_text("#!/bin/sh\nexec '%s' -c '%s' \"$@\"\n" % (RUN[0], RUN[2].replace("'", '"')))
        (tools / "loadcap").chmod(0o755)
    return dict(inst.env(), PATH="%s:%s" % (tools, os.environ["PATH"]), **env)


@POSIX
def test_the_code_shows_the_wait_and_tells_never_started_from_failed(inst, busy, use, tmp_path):
    fails, never = use("setup #1", "sh", "-c", "sleep 3; exit 1"), use("setup #2", "touch", str(tmp_path / "ran"))
    seen = []
    reader = threading.Thread(target=lambda: seen.extend(iter(fails.stdout.readline, "")))
    reader.start()
    until(lambda: seen and job(inst, "setup #2"), lambda: "its place, and saw %r" % seen)
    assert re.match(r"show waits, number (1: waiting for .*|2)$", seen[0])
    ask(inst, "POST", "/jobs/%s/cancel" % job(inst, "setup #2")["id"])
    assert never.communicate()[0].splitlines()[-1] == "end 1 never" and not (tmp_path / "ran").exists()
    busy()
    reader.join(30)
    fails.communicate()
    assert "show running\n" in seen and seen[-1] == "end 1 started\n"


@POSIX
def test_the_codes_cancel_lets_the_command_clean_up(inst, use, tmp_path):
    p = use("setup #3", "sh", "-c", "trap 'echo cleaned; exit 9' TERM; touch up; while :; do sleep 0.1; done", CANCEL=str(tmp_path / "up"))
    out, err = p.communicate(timeout=60)
    assert [line for line in out.splitlines() if not line.startswith("show ")] == ["cleaned", "end 9 started"], err


@POSIX
@pytest.mark.skipif(any(map(os.path.exists, USUAL)), reason="loadcap is installed here, where the code would find it")
def test_the_code_without_loadcap(inst, program, tmp_path):
    env = dict(inst.env(), PATH="/usr/bin:/bin", HOME=str(tmp_path))
    p = subprocess.run(program + ["setup #4", str(tmp_path), "sh", "-c", "echo out; exit 3"], env=env, stdout=subprocess.PIPE, universal_newlines=True)
    assert p.stdout.splitlines() == ["out", "end 3 unknown"]


@POSIX
def test_the_code_for_sh(inst, tmp_path):
    script, env = code("sh") + 'queued "setup #5" sh -c \'echo "$1"; exit 7\' x "two  words"\n', with_loadcap(inst, tmp_path)
    for path in (env["PATH"], "/usr/bin:/bin"):
        if path != env["PATH"] and shutil.which("loadcap", path=path):
            continue
        p = subprocess.run(["/bin/sh", "-c", script], env=dict(env, PATH=path), stdout=subprocess.PIPE, universal_newlines=True)
        assert (p.stdout, p.returncode) == ("two  words\n", 7)
    assert job(inst, "setup #5", "ended")["result"] == "failed"
