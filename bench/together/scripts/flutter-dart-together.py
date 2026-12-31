#!/usr/bin/env python3
"""What happens when two dart or flutter commands run at the same time?

    python3 flutter-dart-together.py --list
    python3 flutter-dart-together.py pub-add-two flutter-test-same-folder --rounds 10
    python3 flutter-dart-together.py --all --json results.jsonl

Makes small projects in a new temporary folder and deletes only that. The packages come from pub.dev into a cache of its own. Needs flutter
(its own dart is used) on PATH. No simulator, emulator or browser is started. Both folders use the same Flutter SDK, as on your computer.
"""
import hashlib
import json
import os
import re
import shutil

from pairs import A, B, BASE, ENV, Run, alone, case, fresh, main, read, wipe, write

DART, APP = BASE + "/dart", BASE + "/app"
ENV.update(PUB_CACHE=BASE + "/pub", CI="true", FLUTTER_SUPPRESS_ANALYTICS="true")
MODELS = 40
TEST = '''import 'package:%s.dart';
void main() {
  for (var i = 0; i < %d; i++) {
    test('sum $i', () async {
      await Future.delayed(const Duration(milliseconds: 20));
      expect(i + 1, greaterThan(i));
    });
  }
}
'''


def prepare():
    alone("dart --disable-analytics", check=False)
    alone("flutter --disable-analytics", check=False)
    alone("flutter config --enable-web --no-enable-ios --no-enable-android --no-enable-macos-desktop", check=False)
    print("# " + " ".join(alone("flutter --version").out.split())[:300], flush=True)
    alone(["dart", "create", "-t", "package", DART], limit=600)
    alone("dart pub add json_annotation dev:build_runner dev:json_serializable dev:test", DART, limit=600)
    shutil.rmtree(DART + "/test")
    for i in range(MODELS):
        write(DART + "/lib/src/m%02d.dart" % i, "import 'package:json_annotation/json_annotation.dart';\npart 'm%02d.g.dart';\n@JsonSerializable()\nclass M%d {\n  %s\n"
              "  M%d(%s);\n  factory M%d.fromJson(Map<String, dynamic> j) => _$M%dFromJson(j);\n}\n"
              % (i, i, "\n  ".join("final int f%d;" % k for k in range(8)), i, ", ".join("this.f%d" % k for k in range(8)), i, i))
    dart_tests(DART, 60)
    shutil.copytree(DART, BASE + "/built")
    out = alone("dart run build_runner build", BASE + "/built", limit=600).out
    print("# " + re.sub(r"\s+", " ", read(DART + "/pubspec.yaml").split("dependencies:", 1)[1]), out.splitlines()[-1], flush=True)
    alone(["flutter", "create", "--platforms", "web", "--empty", APP], limit=600)
    flutter_tests(APP, 30)
    alone("flutter test", APP, limit=600)
    shutil.copytree(APP, BASE + "/web")
    alone("flutter build web", BASE + "/web", limit=900)


def dart_tests(folder, n):
    write(folder + "/test/sum_test.dart", TEST % ("test/test", n))


def flutter_tests(folder, n):
    write(folder + "/test/sum_test.dart", TEST % ("flutter_test/flutter_test", n))


def sums(folder, pattern=""):
    out = {}
    for d, _, names in os.walk(folder):
        for n in names:
            if re.search(pattern, n):
                with open(os.path.join(d, n), "rb") as f:
                    out[os.path.relpath(os.path.join(d, n), folder)] = hashlib.sha256(f.read()).hexdigest()
    return out


def compare(r, want, have):
    r.bad("files are missing", bool(set(want) - set(have)))
    r.bad("files have other contents", any(have[k] != want[k] for k in set(want) & set(have)))


# ---------------------------------------------------------------- packages
def packages(folder):
    """(the names in pubspec.yaml, in pubspec.lock, and those that Dart really finds)"""
    names = json.loads(read(folder + "/.dart_tool/package_config.json") or '{"packages": []}')["packages"]
    return read(folder + "/pubspec.yaml"), read(folder + "/pubspec.lock"), {p["name"] for p in names}


def add_two(r, tool, template):
    fresh(template, A)
    r.two(Run([tool, "pub", "add", "uuid"], A), Run([tool, "pub", "add", "money2"], A))
    if r.damaged:
        write(A + "/pubspec.yaml", re.sub(r"(?m)^  uuid:.*\n", "", read(A + "/pubspec.yaml")))
    spec, lock, found = packages(A)
    for name in ("uuid", "money2"):
        r.bad("a package is missing in pubspec.yaml", "\n  %s:" % name not in spec)
        r.bad("a package is missing in pubspec.lock", "\n  %s:" % name not in lock)
        r.bad("a package is missing in package_config.json", name not in found)


@case
def pub_add_two(r):
    """dart pub add of two different packages in one folder"""
    add_two(r, "dart", DART)


@case
def flutter_pub_add_two(r):
    """flutter pub add of two different packages in one folder"""
    add_two(r, "flutter", APP)


def pub_get(r, folders):
    fresh(DART, *dict.fromkeys(folders))
    for f in folders:
        wipe(f + "/.dart_tool")
    wipe(BASE + "/pub2")
    r.two(*(Run("dart pub get --enforce-lockfile", f, PUB_CACHE=BASE + "/pub2") for f in folders))
    if r.damaged:
        wipe(*(BASE + "/pub2/hosted/pub.dev/" + n for n in os.listdir(BASE + "/pub2/hosted/pub.dev") if n.startswith("json_annotation")))
    want = {k: v for k, v in sums(BASE + "/pub/hosted/pub.dev").items() if k.split("/")[0] in os.listdir(BASE + "/pub2/hosted/pub.dev") and not k.startswith(".")}
    have = sums(BASE + "/pub2/hosted/pub.dev")
    compare(r, want, have)
    for f in folders:
        r.bad("a package that the project needs is not in the cache", any(
            p["rootUri"].startswith("file:") and not os.path.isdir(p["rootUri"][7:]) for p in json.loads(read(f + "/.dart_tool/package_config.json"))["packages"]))


@case
def pub_get_two_folders_empty_cache(r):
    """dart pub get in two folders at once, the shared cache (~/.pub-cache) is empty"""
    pub_get(r, (A, B))


@case
def pub_get_same_folder_empty_cache(r):
    """dart pub get twice in one folder, the cache is empty"""
    pub_get(r, (A, A))


# ---------------------------------------------------------------- tests
def suite(r, tool, template, folders, n):
    fresh(template, *dict.fromkeys(folders))
    put = dart_tests if tool == "dart" else flutter_tests
    for f, k in zip(folders, n):
        put(f, k)
    if r.damaged:
        write(folders[1] + "/test/sum_test.dart", read(folders[1] + "/test/sum_test.dart").replace("greaterThan(i)", "greaterThan(i == 7 ? 9 : i)"))
    r.two(*(Run([tool, "test", "--reporter", "expanded"], f) for f in folders))
    for run, k in zip(r.runs, n if folders[0] != folders[1] else n[1:] * 2):
        r.bad("a run reports success with another number of tests", run.code == 0 and "+%d: All tests passed!" % k not in run.out)
        r.note("a command said that it waits for another flutter", "Waiting for another flutter command" in run.out)


@case
def dart_test_two_folders(r):
    """dart test in two folders"""
    suite(r, "dart", DART, (A, B), (60, 61))


@case
def dart_test_same_folder(r):
    """dart test twice in one folder"""
    suite(r, "dart", DART, (A, A), (60, 60))


@case
def flutter_test_two_folders(r):
    """flutter test in two folders"""
    suite(r, "flutter", APP, (A, B), (30, 31))


@case
def flutter_test_same_folder(r):
    """flutter test twice in one folder"""
    suite(r, "flutter", APP, (A, A), (30, 30))


# ---------------------------------------------------------------- generated code
def runner(r, folders):
    fresh(DART, *dict.fromkeys(folders))
    r.two(*(Run("dart run build_runner build", f) for f in folders))
    if r.damaged:
        os.unlink(folders[1] + "/lib/src/m07.g.dart")
    for f in folders:
        compare(r, sums(BASE + "/built/lib", r"\.g\.dart$"), sums(f + "/lib", r"\.g\.dart$"))
        r.bad("dart analyze finds errors afterwards", bool(alone("dart analyze --no-fatal-warnings lib", f, check=False).code))


@case
def build_runner_two_folders(r):
    """dart run build_runner build in two folders (json_serializable, 40 classes)"""
    runner(r, (A, B))


@case
def build_runner_same_folder(r):
    """dart run build_runner build twice in one folder"""
    runner(r, (A, A))


# ---------------------------------------------------------------- flutter build
def web(r, folders):
    fresh(APP, *dict.fromkeys(folders))
    r.two(*(Run("flutter build web", f) for f in folders))
    if r.damaged:
        os.unlink(folders[1] + "/build/web/main.dart.js")
    for f in folders:
        want, have = sums(BASE + "/web/build/web"), sums(f + "/build/web")
        for name in ("flutter_bootstrap.js", "flutter_service_worker.js", ".last_build_id", "version.json"):     # (carry a number of the build)
            want.pop(name, None), have.pop(name, None)
        compare(r, want, have)


@case
def flutter_build_two_folders(r):
    """flutter build web in two folders"""
    web(r, (A, B))


@case
def flutter_build_same_folder(r):
    """flutter build web twice in one folder"""
    web(r, (A, A))


@case
def flutter_test_beside_build(r):
    """flutter test beside flutter build web in one folder"""
    fresh(APP, A)
    r.two(Run("flutter build web", A), Run("flutter test --reporter expanded", A))
    if r.damaged:
        os.unlink(A + "/build/web/main.dart.js")
    r.bad("the build is not complete", sums(A + "/build/web", r"^main\.dart\.js$") != sums(BASE + "/web/build/web", r"^main\.dart\.js$"))
    r.bad("not all tests ran", "+30: All tests passed!" not in r.runs[1].out)


@case
def flutter_test_beside_clean(r):
    """flutter clean beside flutter test in one folder"""
    fresh(APP, A)
    alone("flutter test", A)
    r.two(Run("flutter test --reporter expanded", A), Run("flutter clean" if not r.damaged else "false", A))
    r.bad("not all tests ran", "+30: All tests passed!" not in r.runs[0].out)


if __name__ == "__main__":
    main(__doc__, step=0.4, prepare=prepare)
