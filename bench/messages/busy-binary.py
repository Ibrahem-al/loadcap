#!/usr/bin/env python3
""""Text file busy" (ETXTBSY): how often a test that writes a program and starts it fails, and which repairs help. Linux only.

    python3 bench/messages/busy-binary.py [seconds for each case]        # needs cargo's rustc and go for those cases, cc for the last part
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

SECONDS = float(sys.argv[1]) if len(sys.argv) > 1 else 5
HERE = Path(__file__).resolve().parent
work = Path(tempfile.mkdtemp())


def run(*cmd, **kw):
    return subprocess.run([str(c) for c in cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, **kw)


def main():
    print("system:", run("uname", "-sr").stdout.strip(), "cores", os.cpu_count())
    built = []
    if shutil.which("rustc"):
        print(run("rustc", "--version").stdout.strip())
        out = run("rustc", "-O", "-o", work / "rust", HERE / "busy-binary.rs")
        print(out.stdout)
        built.append(("rust", work / "rust"))
    if shutil.which("go"):
        print(run("go", "version").stdout.strip())
        shutil.copy(HERE / "busy-binary.go", work / "main.go")
        out = run("go", "build", "-o", work / "go-prog", "main.go", cwd=work)
        print(out.stdout)
        built.append(("go", work / "go-prog"))
    for name, program in built:
        for case in ("plain", "rename", "copy", "shell", "retry", "lock", "one-thread"):
            d = Path(tempfile.mkdtemp(dir=work))
            for repeat in range(3):
                print(name, run(program, case, d, SECONDS).stdout.strip(), flush=True)

    # the other kind: a program that runs is overwritten
    (work / "sleep.c").write_text("#include <unistd.h>\nint main(void) { sleep(60); return 0; }\n")
    old, new = work / "tool", work / "new"
    print(run("cc", "-o", new, work / "sleep.c").stdout)
    for how, cmd in {"cp": ["cp", new, old], "cp --remove-destination": ["cp", "--remove-destination", new, old], "install": ["install", new, old],
                     "mv": ["mv", work / "new2", old], "cc -o": ["cc", "-o", old, work / "sleep.c"], "go build -o": ["go", "build", "-o", old, "main.go"],
                     "curl -o": ["curl", "-sS", "-o", old, "file://%s" % new], "tar x": ["tar", "xf", work / "t.tar", "-C", work],
                     "shell >": ["sh", "-c", "cat %s > %s" % (new, old)]}.items():
        if not shutil.which(cmd[0]):
            continue
        if old.exists():
            old.unlink()
        shutil.copy(new, old), shutil.copy(new, work / "new2")
        run("tar", "cf", work / "t.tar", "-C", work, "tool")
        p = subprocess.Popen([str(old)])
        out = run(*cmd, cwd=work)
        fuser = run("fuser", "-v", old).stdout if how == "cp" else ""
        print("overwrite a running program with", json.dumps({"how": how, "exit": out.returncode, "said": out.stdout.strip()[-300:], "still runs": p.poll() is None}))
        if fuser:
            print(fuser)
            print("ls:", run("sh", "-c", "ls -l /proc/[0-9]*/exe 2>/dev/null | grep %s" % old).stdout.strip()[-300:])
        p.kill()
        p.wait()


main()
