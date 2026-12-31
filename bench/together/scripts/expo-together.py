#!/usr/bin/env python3
"""What happens when two Expo commands (React Native, Metro) run at the same time?

    python3 expo-together.py --list
    python3 expo-together.py export-same-folder start-same-port --rounds 10
    python3 expo-together.py --all --json results.jsonl

Installs Expo from npm into a new temporary folder and deletes only that. No simulator, phone or browser is started, and no account is needed.
Needs node and npm. Uses the ports 8821 to 8829.
"""
import json
import os

from pairs import A, B, BASE, ENV, Build, Server, Text, case, change, clone, get, main, npm, write

WEB, BUILDS = BASE + "/web", {}
ENV.update(EXPO_NO_TELEMETRY="1", EXPO_OFFLINE="1", CI="1")
SCREENS = 60


def prepare():
    npm(WEB, "expo", "react", "react-dom", "react-native", "react-native-web", type="commonjs", main="index.js")
    write(WEB + "/app.json", json.dumps({"expo": {"name": "shop", "slug": "shop", "platforms": ["ios", "android", "web"]}}))
    write(WEB + "/index.js", "import { registerRootComponent } from 'expo';\nimport App from './App';\nregisterRootComponent(App);\n")
    for i in range(SCREENS):
        write(WEB + "/screens/S%d.js" % i, "import { Text, View } from 'react-native';\nexport default ({ n = %d }) => <View style={{ margin: %d }}><Text>screen {n}</Text></View>;\n" % (i, i))
    write(WEB + "/App.js", "".join("import S%d from './screens/S%d';\n" % (i, i) for i in range(SCREENS))
          + "export default () => <>%s</>;\nexport const shop = 'shop page';\nconsole.log(shop);\n" % "".join("<S%d />" % i for i in range(SCREENS)))
    for platform in ("web", "ios"):
        BUILDS[platform] = Build(WEB, "npx expo export --platform %s --output-dir dist" % platform, "dist", loose=platform == "ios")


@case
def export_two_folders(r):
    """expo export --platform web in two folders"""
    BUILDS["web"].play(r, (A, B))


@case
def export_same_folder(r):
    """expo export --platform web twice in one folder"""
    BUILDS["web"].play(r, (A, A))


@case
def export_ios_two_folders(r):
    """expo export --platform ios in two folders (only the JavaScript bundle, no Xcode)"""
    BUILDS["ios"].play(r, (A, B))


@case
def export_two_platforms(r):
    """expo export for web and for ios in one folder, both into dist"""
    both(r, ("dist", "dist"))


@case
def export_two_platforms_own_output(r):
    """the same, each with its own --output-dir"""
    both(r, ("dist-web", "dist-ios"))


def both(r, outs):
    clone(WEB, A)
    runs = [BUILDS[p].run(A) for p in ("web", "ios")]
    for one, out in zip(runs, outs):
        one.cmd = one.cmd[:-1] + [out]
    r.two(*runs)
    if r.damaged:
        BUILDS["ios"].spoil(A, outs[1])
    for p, out in zip(("web", "ios"), outs):
        BUILDS[p].check(r, A, out)


def start(r, folders, ports):
    clone(WEB, *dict.fromkeys(folders))
    for f in dict.fromkeys(folders):
        change(f + "/App.js", "shop page", "mine-" + os.path.basename(f))
    servers = []
    for f, port in zip(folders, ports):
        servers.append((Server("npx expo start --localhost --port %d" % port, f, delay=r.delay if servers else 0), f, port))
        if r.how != "together":
            check(r, *servers.pop()).stop()
    for one in servers:
        check(r, *one)


def check(r, s, folder, port):
    up = s.says(r"Waiting on http://[\w.]+:%d" % port, 40)
    r.bad("a server did not start", not up)
    r.note("the second one ended with exit code %s" % s.p.returncode, s.ended())
    if up:
        page = get("http://127.0.0.1:%d/index.bundle?platform=web&dev=true" % port, 60) or get("http://localhost:%d/index.bundle?platform=web&dev=true" % port, 10) or ""
        r.bad("the bundle is not this folder's", "mine-" + os.path.basename(folder if not r.damaged else "/x") not in page)
    if r.wrong:
        r.runs.append(Text(s.out))
    return s


@case
def start_same_port(r):
    """expo start in two folders, the same port (as with the default 8081)"""
    start(r, (A, B), (8821, 8821))


@case
def start_two_ports(r):
    """expo start in two folders, a port for each"""
    start(r, (A, B), (8821, 8822))


@case
def start_same_folder(r):
    """expo start twice in one folder, two ports"""
    start(r, (A, A), (8821, 8822))


@case
def export_beside_start(r):
    """expo export beside expo start in one folder"""
    clone(WEB, A)
    change(A + "/App.js", "shop page", "shop page mine-a")
    s = Server("npx expo start --localhost --port 8821", A)
    check(r, s, A, 8821)
    if r.how != "together":
        s.stop()
    change(A + "/App.js", "shop page mine-a", "shop page")
    one = BUILDS["web"].run(A)
    one.work()
    r.runs.append(one)
    r.bad("the export failed", bool(one.code))
    if r.damaged:
        BUILDS["web"].spoil(A)
    BUILDS["web"].check(r, A)
    r.bad("the server ended", r.how == "together" and s.ended())


if __name__ == "__main__":
    main(__doc__, step=0.3, prepare=prepare)
