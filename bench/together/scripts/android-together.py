#!/usr/bin/env python3
"""What happens when two Android builds with Gradle run at the same time?

    python3 android-together.py --list
    python3 android-together.py assemble-two-folders-first-key --rounds 10
    python3 android-together.py --all --json results.jsonl

Makes a small app (Kotlin and Java) in a new temporary folder and deletes only that. Gradle's and Android's own folders (GRADLE_USER_HOME,
ANDROID_USER_HOME) lie in it too; its Gradle daemons are stopped at the end. Needs gradle on PATH, JAVA_HOME and ANDROID_HOME with a
platform and build-tools (name them with ANDROID_PLATFORM and ANDROID_BUILD_TOOLS). No emulator and no device is used.
"""
import glob
import os
import re
import shutil
import zipfile

from pairs import A, B, BASE, ENV, HOME, Run, alone, case, fresh, main, wipe, write

APP, KEYS = BASE + "/app", HOME + "/.android"
PLATFORM, TOOLS = os.environ.get("ANDROID_PLATFORM", "37"), os.environ.get("ANDROID_BUILD_TOOLS", "36.0.0")
AGP = os.environ.get("ANDROID_PLUGIN", "9.5.3")
ENV.update(GRADLE_USER_HOME=HOME + "/.gradle", ANDROID_USER_HOME=KEYS, JAVA_TOOL_OPTIONS="-Duser.home=" + HOME)      # (Java doesn't look at HOME)
APK = "/app/build/outputs/apk/debug/app-debug.apk"
CLASSES = 150


def gradle(*tasks):
    return ["gradle", "--console=plain", "--quiet"] + list(tasks)


def prepare():
    write(APP + "/settings.gradle", 'pluginManagement { repositories { google(); mavenCentral(); gradlePluginPortal() } }\n'
          'dependencyResolutionManagement { repositories { google(); mavenCentral() } }\nrootProject.name = "shop"\ninclude ":app"\n')
    write(APP + "/build.gradle", 'plugins { id "com.android.application" version "%s" apply false }\n' % AGP)
    write(APP + "/gradle.properties", "org.gradle.jvmargs=-Xmx1g\norg.gradle.workers.max=2\nandroid.useAndroidX=true\n")
    write(APP + "/app/build.gradle", 'plugins { id "com.android.application" }\nandroid {\n  namespace = "org.example.shop"\n  compileSdk = %s\n  buildToolsVersion = "%s"\n'
          '  defaultConfig { applicationId = "org.example.shop"; minSdk = 26; targetSdk = 36; versionCode = 1; versionName = "1" }\n'
          '}\ndependencies { testImplementation "junit:junit:4.13.2" }\n' % (PLATFORM, TOOLS))
    write(APP + "/app/src/main/AndroidManifest.xml", '<manifest xmlns:android="http://schemas.android.com/apk/res/android">\n'
          '  <application android:label="@string/name" />\n</manifest>\n')
    write(APP + "/app/src/main/res/values/strings.xml", '<resources><string name="name">Shop</string></resources>\n')
    for i in range(CLASSES):
        write(APP + "/app/src/main/java/org/example/shop/J%d.java" % i, "package org.example.shop;\npublic class J%d { public static int n() { return %d; } }\n" % (i, i))
        write(APP + "/app/src/main/java/org/example/shop/K%d.kt" % i, "package org.example.shop\nclass K%d(val a: Int) { fun n(): Int = a + J%d.n() }\n" % (i, i))
    for i in range(20):
        write(APP + "/app/src/test/java/org/example/shop/T%dTest.java" % i, "package org.example.shop;\nimport static org.junit.Assert.assertEquals;\n"
              "public class T%dTest { @org.junit.Test public void n() { assertEquals(%d, new K%d(0).n()); } }\n" % (i, i, i))
    print("# AGP %s, %s, %s" % (AGP, " ".join(re.findall(r"Gradle \S+", alone("gradle --version").out)[:1]), re.search(r"openjdk.*", alone("java -version").out).group(0)), flush=True)
    alone(gradle("assembleDebug", "testDebugUnitTest"), APP, limit=1200)
    shutil.copy(APP + APK, BASE + "/expected.apk")
    wipe(APP + "/app/build", APP + "/build", APP + "/.gradle")


def inside(apk):
    """{name: checksum} of what is in an app"""
    try:
        with zipfile.ZipFile(apk) as z:
            return {i.filename: i.CRC for i in z.infolist() if not i.filename.startswith("META-INF/")}
    except (OSError, zipfile.BadZipFile):
        return {}


def classes(apk):
    """How many of the app's own classes are really in it"""
    try:
        with zipfile.ZipFile(apk) as z:
            dex = b"".join(z.read(n) for n in z.namelist() if n.endswith(".dex"))
    except (OSError, zipfile.BadZipFile):
        return 0
    return len(set(re.findall(rb"Lorg/example/shop/[JK]\d+;", dex)))


def signer(r, folder):
    v = alone([ENV["ANDROID_HOME"] + "/build-tools/%s/apksigner" % TOOLS, "verify", "--print-certs", folder + APK], check=False)
    r.bad("the app's signature is not valid", bool(v.code))
    found = re.search(r"SHA-256 digest: (\w+)", v.out)
    return found.group(1) if found else None


def check_apk(r, folder):
    want, have = inside(BASE + "/expected.apk"), inside(folder + APK)
    r.bad("there is no complete app", set(have) != set(want))
    r.bad("classes are missing in the app", bool(have) and classes(folder + APK) != 2 * CLASSES)
    r.bad("the app's contents are different from a build alone", set(have) == set(want) and have != want)


def assemble(r, folders, *tasks):
    fresh(APP, *dict.fromkeys(folders))
    tasks = tasks or ("assembleDebug", "assembleDebug")
    r.two(*(Run(gradle(t), f) for f, t in zip(folders, tasks)))
    if r.damaged:
        shutil.copy(folders[0] + APK, BASE + "/whole.apk")
        with zipfile.ZipFile(BASE + "/whole.apk") as old, zipfile.ZipFile(folders[0] + APK, "w") as new:
            for n in old.namelist():
                new.writestr(n, old.read(n).replace(b"Lorg/example/shop/K7;", b"Lorg/example/shop/X7;"))
    for f in dict.fromkeys(folders):
        check_apk(r, f)


@case
def assemble_two_folders(r):
    """gradle assembleDebug in two folders"""
    assemble(r, (A, B))


@case
def assemble_two_folders_first_key(r):
    """the same on a computer without ~/.android/debug.keystore: both make the key that signs debug builds"""
    wipe(KEYS)
    assemble(r, (A, B))
    a, b = signer(r, A), signer(r, B)
    r.bad("the two apps are signed with different keys", a != b)
    again = alone(gradle("assembleDebug", "--rerun-tasks"), A, check=False)
    r.bad("the next build alone fails", bool(again.code))
    r.bad("the next build alone signs with another key", signer(r, A) != a)


@case
def assemble_same_folder(r):
    """gradle assembleDebug twice in one folder"""
    assemble(r, (A, A))
    r.note("both commands succeeded, and classes were missing", not any(x.code for x in r.runs) and classes(A + APK) != 2 * CLASSES)
    again = alone(gradle("assembleDebug"), A, check=False)
    r.note("the next build alone failed", again.code)
    r.note("after the next build alone, which succeeded, classes were missing", not again.code and classes(A + APK) != 2 * CLASSES)
    r.note("after the next build alone, which succeeded, all classes were there, in other files or another order", not again.code
           and classes(A + APK) == 2 * CLASSES and inside(A + APK) != inside(BASE + "/expected.apk"))
    if inside(A + APK) != inside(BASE + "/expected.apk"):
        alone(gradle("clean", "assembleDebug"), A)
        r.note("gradle clean assembleDebug repaired it", inside(A + APK) == inside(BASE + "/expected.apk"))


@case
def assemble_beside_unit_tests(r):
    """gradle assembleDebug beside gradle testDebugUnitTest in one folder"""
    assemble(r, (A, A), "assembleDebug", "testDebugUnitTest")
    reports = glob.glob(A + "/app/build/test-results/testDebugUnitTest/*.xml")
    r.bad("not all 20 test classes have a report", len(reports) != 20)


@case
def unit_tests_two_folders(r):
    """gradle testDebugUnitTest in two folders"""
    fresh(APP, A, B)
    if r.damaged:
        os.unlink(B + "/app/src/test/java/org/example/shop/T7Test.java")
    r.two(*(Run(gradle("testDebugUnitTest"), f) for f in (A, B)))
    for f in (A, B):
        r.bad("not all 20 test classes have a report", len(glob.glob(f + "/app/build/test-results/testDebugUnitTest/*.xml")) != 20)


if __name__ == "__main__":
    main(__doc__, step=0.3, prepare=prepare, end=lambda: alone("gradle --stop", check=False))
