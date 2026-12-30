"""Run every test suite, each against its own isolated coordinator (temp home, a free port, never 7777).

    python tests/run_all.py                 # everything that runs on this platform
    python tests/run_all.py smoke e2e       # only these suites
    python tests/run_all.py -j 3            # three at a time (each suite has its own coordinator and home)
    python tests/run_all.py --list

Exit code 0 only if every selected suite passed. `make test` runs this plus the pytest unit tests.
"""
import concurrent.futures
import os
import platform
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
from instance import Instance, clean_env  # noqa: E402

PY = sys.executable
PKG = os.path.join(ROOT, "loadcap")
MAC = platform.system() == "Darwin"

# name: (argv, needs an instance, on Linux, needs node). On Linux: True = required, "experimental" = run but
# not counted (these suites exercise macOS process semantics and have not been proven on Linux CI yet).
# An instance has relaunch off, as a fresh install does, unless the suite is in RELAUNCH.
SUITES = {
    # longest first: with -j, shorter suites fill the tail while the longest ones run
    "e2e-client": ([PY, os.path.join(HERE, "e2e_local.py"), "--part", "client"], True, True, False),
    "review-fixes-4": ([PY, os.path.join(HERE, "test_review_fixes.py"), "--part", "4/4"], False, True, False),
    "e2e-guard": ([PY, os.path.join(HERE, "e2e_local.py"), "--part", "guard"], True, True, False),
    "review-fixes-3": ([PY, os.path.join(HERE, "test_review_fixes.py"), "--part", "3/4"], False, True, False),
    "e2e-pause": ([PY, os.path.join(HERE, "e2e_local.py"), "--part", "pause"], True, True, False),
    "review-fixes-http": ([PY, os.path.join(HERE, "test_review_fixes.py"), "--part", "http"], False, True, False),
    "e2e-relaunch": ([PY, os.path.join(HERE, "e2e_local.py"), "--part", "relaunch"], True, True, False),
    "review-fixes-1": ([PY, os.path.join(HERE, "test_review_fixes.py"), "--part", "1/4"], False, True, False),
    "relaunch-stale": ([PY, os.path.join(HERE, "harness", "harness_relaunch_stale.py"), PKG], False, True, False),
    "review-fixes-2": ([PY, os.path.join(HERE, "test_review_fixes.py"), "--part", "2/4"], False, True, False),
    "selftest": ([PY, os.path.join(PKG, "selftest.py")], True, True, False),
    "fast-throttle": ([PY, os.path.join(HERE, "test_fast_throttle.py")], False, True, False),
    "client-items6": ([PY, os.path.join(HERE, "harness", "test_client_items6.py"), PKG], False, True, False),
    "client-items5": ([PY, os.path.join(HERE, "harness", "test_client_items5.py"), PKG], False, True, False),
    "smoke": ([PY, os.path.join(HERE, "smoke_api.py")], True, True, False),
    "client-items4": ([PY, os.path.join(HERE, "harness", "test_client_items4.py"), PKG], False, True, False),
    "relay-compat": ([PY, os.path.join(HERE, "harness", "test_relay_compat.py"), PKG], False, True, True),
    "client-items3": ([PY, os.path.join(HERE, "harness", "test_client_items3.py"), PKG], False, True, False),
    "client-items": ([PY, os.path.join(HERE, "harness", "test_client_items.py"), PKG], False, True, False),
    "client-items-urllib": ([PY, os.path.join(HERE, "harness", "test_client_items_urllib.py"), PKG], False, True, False),
    "smoke-leak": ([PY, os.path.join(HERE, "harness", "harness_smoke_leak.py")], False, True, False),
}

# Windows (experimental): the others need signals, fcntl or /bin/sh. tests/unit/test_windows.py has what is special to it.
ON_WINDOWS = {"smoke"}
RELAUNCH = {"e2e-client", "e2e-guard", "e2e-pause", "e2e-relaunch"}      # suites that exercise the coordinator relaunching a job from its resume_cmd


def run(name, argv, needs_instance):
    t0 = time.time()
    inst = None
    env = clean_env()
    try:
        if needs_instance:
            inst = Instance(allow_relaunch=name in RELAUNCH).start()
            env = clean_env(LOADCAP_URL=inst.url, LOADCAP_HOME=inst.home)
            if name in RELAUNCH:
                env["LOADCAP_ALLOW_RELAUNCH"] = "1"     # (e2e starts a second coordinator of its own)
        p = subprocess.run(argv, cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        out, rc = p.stdout, p.returncode
    finally:
        if inst is not None:
            inst.cleanup()
    tail = "\n".join(out.strip().splitlines()[-3:])
    return rc, time.time() - t0, out, tail


def main():
    args, jobs = [], 1
    rest = iter(sys.argv[1:])
    for a in rest:
        if a == "-j":
            jobs = max(1, int(next(rest, "1")))
        elif not a.startswith("-"):
            args.append(a)
    if "--list" in sys.argv:
        for n in SUITES:
            print(n)
        return 0
    unknown = [a for a in args if not any(a in name for name in SUITES)]
    if unknown:
        print("Unknown suite: %s. Use --list to see available suites." % ", ".join(unknown), file=sys.stderr)
        return 2
    chosen = []
    for n, (argv, inst, linux, node) in SUITES.items():
        if args and not any(a in n for a in args):
            continue
        if os.name == "nt" and n not in ON_WINDOWS:
            print("skip  %-20s (POSIX only)" % n)
            continue
        if not MAC and not linux:
            print("skip  %-20s (macOS only)" % n)
            continue
        if node and not shutil.which("node"):
            print("skip  %-20s (needs node)" % n)
            continue
        chosen.append((n, argv, inst, (not MAC) and linux == "experimental"))
    failed, soft = [], []
    logdir = os.environ.get("LOADCAP_TEST_LOGS")
    pool = concurrent.futures.ThreadPoolExecutor(jobs)
    running = {pool.submit(run, n, argv, inst): (n, experimental) for n, argv, inst, experimental in chosen}
    for done in concurrent.futures.as_completed(running):
        n, experimental = running[done]
        rc, secs, out, tail = done.result()
        word = "PASS" if rc == 0 else ("XFAIL" if experimental else "FAIL")
        print("%s  %-20s %5.1fs  %s" % (word, n, secs, tail.splitlines()[-1] if tail else ""), flush=True)
        if logdir:
            os.makedirs(logdir, exist_ok=True)
            with open(os.path.join(logdir, n + ".log"), "w") as f:
                f.write(out)
        if rc != 0 and experimental:
            soft.append(n)
            print(out[-3000:])
        elif rc != 0:
            failed.append(n)
            if "-v" in sys.argv or not logdir:
                print(out[-4000:])
    print("\n%d/%d suites passed%s%s" % (len(chosen) - len(failed) - len(soft), len(chosen),
                                        "" if not failed else "; FAILED: " + ", ".join(failed),
                                        "" if not soft else "; not counted (experimental on this OS): " + ", ".join(soft)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
