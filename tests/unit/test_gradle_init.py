"""packaging/integrations/ide/loadcap.init.gradle in a real Gradle, with a made-up loadcap. Without a `gradle` in PATH it is skipped."""
import json
import os
import shutil
import subprocess
import sys

import pytest

from real_runs import until

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
IDE = os.path.join(HERE, "packaging", "integrations", "ide")
# says "started" after a second, and writes down when it began, let the build go and saw the end of its stdin
LOADCAP = """#!/bin/sh
echo "asked $*" >>"$LOG"
sleep 1
echo go >>"$LOG"
echo started
cat >/dev/null
echo given back >>"$LOG"
"""
# The process of the build ends only when the place has been given back (20 s at most, then "over" comes first): one that gives it back only
# by ending is noticed. `gradle` itself doesn't wait for that process, so the test waits for "over": it would write into the next one's log.
BUILD = """tasks.register('compileIt') { doLast {
    def log = new File(System.getenv('LOG'))
    log << 'compiled\\n'
    Runtime.runtime.addShutdownHook(new Thread({
        for (int i = 0; i < 200 && log.text.contains('asked') && !log.text.contains('given back'); i++) Thread.sleep(100)
        log << 'over\\n'
    } as Runnable))
} }
"""


@pytest.fixture(scope="module")
def gradle(tmp_path_factory):
    """-> gradle(arguments...): what the made-up loadcap and the build wrote down, and what Gradle said. One project, and one home of Gradle's:
    in a new one the first build takes the longest."""
    if sys.platform == "win32" or not shutil.which("gradle"):
        pytest.skip("needs gradle, and a shell")
    top = tmp_path_factory.mktemp("gradle")
    for name, text in {
            "bin/loadcap": LOADCAP, "shop/settings.gradle": "rootProject.name = 'shop'\n",
            "shop/build.gradle": BUILD}.items():
        (top / name).parent.mkdir(exist_ok=True)
        (top / name).write_text(text)
    (top / "bin/loadcap").chmod(0o755)
    log = top / "log"

    def run(*args, **more):
        log.write_text("")
        env = dict({k: v for k, v in os.environ.items() if not k.startswith("LOADCAP")}, LOG=str(log), LOADCAP_PORT="1",
                   # (each Java process here lives for seconds: translating its code as well as it can takes longer than that code then saves)
                   JAVA_TOOL_OPTIONS="-XX:TieredStopAtLevel=1 -XX:+UseSerialGC",
                   GRADLE_USER_HOME=str(top / "home"), PATH="%s%s%s" % (top / "bin", os.pathsep, os.environ["PATH"]), **more)
        done = subprocess.run(["gradle", "--no-daemon", "--offline", "--configuration-cache", "-I", os.path.join(IDE, "loadcap.init.gradle"), *args],
                              cwd=str(top / "shop"), env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, universal_newlines=True, timeout=300)
        assert done.returncode == 0, done.stdout
        if "compiled" in log.read_text():
            until(lambda: "over\n" in log.read_text(), "the end of the build's process")
        return log.read_text().splitlines(), done.stdout
    return run


# (Three tests, for four builds: on GitHub's Macs each one takes up to 30 s, and CI ends the whole process of a test that takes 120 s.)
def test_a_build_waits_for_its_place_and_gives_it_back(gradle):
    first, _ = gradle("compileIt")
    assert first[0].startswith("asked run --label gradle compileIt --cpu ") and first[0].endswith(" --ram 6 -- sh -c echo started; cat >/dev/null")
    assert first[1:] == ["go", "compiled", "given back", "over"]
    again, said = gradle("compileIt")           # (then Gradle doesn't read the script)
    assert "Reusing configuration cache" in said and again == first


def test_a_build_without_heavy_tasks_does_not_ask(gradle):
    assert gradle("tasks")[0] == []


def test_inside_a_job_the_place_is_there_already(gradle):
    """`loadcap run -- gradle compileIt`"""
    assert gradle("compileIt", LOADCAP_JOB_ID="j_1", LOADCAP_RUN="%d:s_1" % os.getpid())[0] == ["compiled", "over"]


def test_the_tasks_for_vs_code_go_through_the_queue():
    with open(os.path.join(IDE, "tasks.json"), encoding="utf-8") as f:
        tasks = json.load(f)["tasks"]
    assert tasks and all(t["command"] == "loadcap" and t["args"][:2] == ["run", "--"] for t in tasks)
