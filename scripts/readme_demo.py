"""The moving picture at the top of the README and on the website, made from the real output of real commands.

    (cd web && npm ci)                                  # once: one of the commands is `npm run build`
    python scripts/readme_demo.py record [--port 7873]  # writes docs/assets/readme-demo.json
    python scripts/readme_demo.py render                # writes site/assets/readme-demo-{light,dark}.svg from it
    python scripts/readme_demo.py still 3.5 out.svg     # one moment, to look at (add --dark)

`record` starts a throwaway coordinator that gives out 8 cores, makes three git worktrees of this repository in a
temporary folder and starts one command in each, as three agents would. It keeps what they print and when, and when
each job got and gave back its cores. `render` only draws that. A line of loadcap is wrapped at words; a line of the
command that is too long is cut at the edge. Nothing else is changed. It needs no packages beyond the dev extras.
"""
import argparse
import codecs
import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import urllib.request
from xml.sax.saxutils import escape

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PICTURES = os.path.join(ROOT, "site", "assets")     # (the README shows the same files)
RECORDING = os.path.join(ROOT, "docs", "assets", "readme-demo.json")
CORES = 8
JOBS = [  # (worktree, folder in it, cores, the command)
    ("leftovers", ".", 4, "pytest -q -k leftovers"),
    ("doctor", ".", 4, "pytest -q -k doctor"),
    ("dashboard", "web", 4, "npm run build"),       # the short one last: it waits for one of the others
]

# ---- record

COLS = 58           # what fits at a letter size that can still be read on a phone


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def record(port):
    if os.cpu_count() < CORES:
        sys.exit("this needs a machine with at least %d cores" % CORES)
    if not os.path.isdir(os.path.join(ROOT, "web", "node_modules")):
        sys.exit("run this first: (cd web && npm ci)")
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    from instance import Instance
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="loadcap-readme-"))
    os.environ["HOME"] = tmp
    try:
        with Instance(port=port) as inst:
            put = urllib.request.Request(inst.url + "/settings", json.dumps({"max_cpu_cores": CORES}).encode(),
                                         {"Content-Type": "application/json"}, method="PUT")
            urllib.request.urlopen(put, timeout=10).close()
            panes = run_all(inst, tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if any(p["exit"] or p["released"] is None for p in panes) or not any(p["queued"] is not None for p in panes):
        sys.exit("not kept: a command failed, or none had to wait\n" + json.dumps(panes, indent=1))
    text = json.dumps({"cores": CORES, "columns": COLS, "panes": panes}, indent=1, ensure_ascii=False) + "\n"
    if tmp in text or os.path.basename(os.path.expanduser("~" + os.environ.get("USER", ""))) in text:
        sys.exit("not kept: a folder of this machine is in the output\n" + text)
    write(RECORDING, text)


def run_all(inst, tmp):
    git = ["git", "-c", "advice.detachedHead=false"]
    main = os.path.join(tmp, "main")
    subprocess.check_call(git + ["clone", "-q", ROOT, main])        # (a clone: `worktree add` would write into this one)
    tools = os.path.join(tmp, "bin")
    os.mkdir(tools)
    for name in ("loadcap", "pytest"):
        write(os.path.join(tools, name), '#!/bin/sh\nexec "%s" -m %s "$@"\n' % (sys.executable, name))
        os.chmod(os.path.join(tools, name), 0o755)
    panes = []
    for name, folder, cores, command in JOBS:
        tree = os.path.join(tmp, name)
        subprocess.check_call(git + ["worktree", "add", "-q", "--detach", tree], cwd=main)
        if folder == "web":
            os.symlink(os.path.join(ROOT, "web", "node_modules"), os.path.join(tree, "web", "node_modules"))
        env = inst.env(COLUMNS=str(COLS), PYTEST_ADDOPTS="-p no:cacheprovider", NO_COLOR="1",
                       NPM_CONFIG_UPDATE_NOTIFIER="false",       # (its news would come after the build and hide it)
                       PATH=tools + os.pathsep + os.environ["PATH"])
        env["PYTHONPATH"] = tree
        panes.append({"worktree": name, "cores": cores, "command": "loadcap run --cpu %d --ram 2 -- %s" % (cores, command),
                      "started": None, "queued": None, "granted": None, "released": None, "ended": None, "exit": None, "output": [],
                      "_cwd": os.path.normpath(os.path.join(tree, folder)), "_env": env})
    t0 = time.monotonic()
    threads = []
    for p in panes:
        p["started"] = round(time.monotonic() - t0, 2)
        threads.append(threading.Thread(target=run_one, args=(p, t0)))
        threads[-1].start()
        # the next one starts when this one has its answer, so that the order in the picture is the order in the queue
        while p["queued"] is None and p["granted"] is None and p["exit"] is None:
            look(inst, panes, t0)
    while any(t.is_alive() for t in threads):
        look(inst, panes, t0)
    look(inst, panes, t0)       # the last job's cores
    return [{k: v for k, v in p.items() if k[0] != "_"} for p in panes]


def run_one(p, t0):
    proc = subprocess.Popen(["/bin/sh", "-c", p["command"]], cwd=p["_cwd"], env=p["_env"], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    decode = codecs.getincrementaldecoder("utf-8")("replace").decode
    while True:
        data = os.read(proc.stdout.fileno(), 65536)
        if not data:
            break
        t = round(time.monotonic() - t0, 2)
        if p["output"] and t - p["output"][-1][0] < 0.1:
            p["output"][-1][1] += decode(data)      # (a test prints its dots one by one: no eye can tell them apart)
        else:
            p["output"].append([t, decode(data)])
    p["exit"] = proc.wait()
    p["ended"] = round(time.monotonic() - t0, 2)


def look(inst, panes, t0):
    """Which job holds cores and which waits, from the coordinator itself."""
    time.sleep(0.05)
    with urllib.request.urlopen(inst.url + "/state", timeout=10) as r:
        state = json.load(r)
    now = round(time.monotonic() - t0, 2)
    folders = {j["id"]: j.get("cwd") for j in state["jobs"]}
    for lease in state["leases"]:
        for p in panes:
            if folders.get(lease["job_id"]) != p["_cwd"]:
                continue
            what = lease["status"] if lease["status"] in ("queued", "granted") else "released"
            if p[what] is None:
                p[what] = now


# ---- render: 830 units wide, as wide as GitHub shows a README

W, PAD, FONT, LINE = 830, 30, 22, 29
CELLS_Y, CELL, CELL_H = 42, 62, 46
WAIT_X = W - PAD - 4 * CELL
HOLD = 4.0          # how long the end stays before it starts again
LIGHT = dict(bg="#f1f4f4", panel="#ffffff", ink="#12181c", muted="#4b575f", line="#c6cfd3", lease="#0b6b7d", leasefill="#bfe3ea",
             wait="#7d5200", waitfill="#f7e3b5")
DARK = dict(bg="#0f1216", panel="#171b21", ink="#e8ebee", muted="#a2acb6", line="#3a434e", lease="#5cc8de", leasefill="#164753",
            wait="#e8b34b", waitfill="#44350f")


def rows_of(p, cols):
    """[(kind, [(time, text), ...])]: the lines of a pane as they fit into it, in pieces that appeared together."""
    out = [("cmd", [(p["started"], "$ " + p["command"])])]
    chars = [(t, c) for t, text in p["output"] for c in text]
    while chars:
        end = next((i for i, (_, c) in enumerate(chars) if c == "\n"), len(chars))
        line, chars = chars[:end], chars[end + 1:]
        text = "".join(c for _, c in line)
        if text.startswith("loadcap run:"):
            kind = "wait" if "queued" in text else "own"
            out += [(kind, [(line[0][0], part)]) for part in textwrap.wrap(text, cols, break_on_hyphens=False)]
        elif text.strip():
            pieces = []
            for t, c in line[:cols]:
                if pieces and t - pieces[-1][0] < 0.2:
                    pieces[-1][1] += c
                else:
                    pieces.append([t, c])
            out.append(("out", [tuple(x) for x in pieces]))
    return out


class Film(object):
    """Collects the animations. Without them (reduced motion) everything stands as at the moment `still`."""

    def __init__(self, length, still):
        self.length, self.still, self.css, self.names = length, still, [], {}

    def steps(self, prop, values, ease="step-end"):
        """The attributes of an element whose `prop` has the values [(from time, value), ...]; the first is for the start."""
        values = [values[0]] + [v for i, v in enumerate(values[1:]) if v[1] != values[i][1]]
        now = [v for t, v in values if t <= self.still or t == values[0][0]][-1]
        if len(values) == 1:
            return 'style="%s:%s"' % (prop, now)
        frames = []
        for i, (t, v) in enumerate(values):
            if i and ease != "step-end":        # (stand still until then, and take half a second)
                frames.append("%.2f%%{%s:%s}" % (100 * t / self.length, prop, values[i - 1][1]))
                t += 0.5
            frames.append("%.2f%%{%s:%s}" % (100 * t / self.length if i else 0, prop, v))
        frames.append("100%%{%s:%s}" % (prop, values[-1][1]))
        key = "".join(frames)
        if key not in self.names:
            self.names[key] = "a%d" % len(self.names)
            self.css.append("@keyframes %s{%s}.%s{animation:%s %.2fs %s infinite}" % (
                (self.names[key], key, self.names[key], self.names[key], self.length, ease)))
        return 'class="%s" style="%s:%s"' % (self.names[key], prop, now)

    def shown(self, start, end=None):
        values = [(0, "visible" if start <= 0 else "hidden")] + ([(start, "visible")] if start > 0 else [])
        return self.steps("visibility", values + ([(end, "hidden")] if end is not None else []))


def render(rec, colours, at=None):
    panes, cols = rec["panes"], rec["columns"]
    waiting = next(p for p in panes if p["queued"] is not None)
    film = Film(max(p["ended"] for p in panes) + HOLD, (waiting["queued"] + waiting["granted"]) / 2)
    body = queue(film, rec)
    y = CELLS_Y + CELL_H + 18
    for n, p in enumerate(panes):
        part, height = pane(film, n, p, cols, y)
        body += part
        y += height + 12
    height = y + 2
    css = ["text{font:500 20px system-ui,-apple-system,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;fill:%(ink)s}"
           ".m text{font:%(font)dpx Menlo,Consolas,'DejaVu Sans Mono','Liberation Mono',monospace;white-space:pre}"
           ".m .cmd{font-weight:700}.m .wait{fill:%(wait)s}.m .own,.dim{fill:%(muted)s}.on{fill:%(lease)s}.wt{fill:%(wait)s}"
           ".b{font-weight:700}.cell{fill:none;stroke:%(line)s;stroke-width:1.5}.panel{fill:%(panel)s;stroke:%(line)s;stroke-width:1.5}"
           ".lease{fill:%(leasefill)s;stroke:%(lease)s;stroke-width:2}"
           ".queued{fill:%(waitfill)s;stroke:%(wait)s;stroke-width:2;stroke-dasharray:7 5}" % dict(colours, font=FONT)]
    motion = "".join(film.css)
    if at is None:
        css.append("@media (prefers-reduced-motion:no-preference){%s}" % motion)
    else:
        css.append(motion + "*{animation-play-state:paused!important;animation-delay:-%.2fs!important}" % at)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d">\n<style>%s</style>\n'
            '<rect width="%d" height="%d" rx="10" fill="%s"/>\n%s\n</svg>\n' % (
                W, height, W, height, "\n".join(css), W, height, colours["bg"], "\n".join(body)))


def queue(film, rec):
    """The cores that loadcap gives out, who holds them, and who waits."""
    panes = rec["panes"]
    out = ['<text x="%d" y="28" class="dim">%d cores to share</text>' % (PAD, rec["cores"]),
           '<text x="%d" y="28" class="dim">waiting</text>' % WAIT_X]
    for i in range(rec["cores"]):
        out.append('<rect class="cell" x="%d" y="%d" width="%d" height="%d"/>' % (PAD + i * CELL, CELLS_Y, CELL, CELL_H))
    blocks, taken = [], []      # taken: (first core, how many, from, until)
    for p in sorted(panes, key=lambda p: p["granted"]):
        first = next(i for i in range(rec["cores"]) if all(
            i + p["cores"] <= a or i >= a + n or p["granted"] >= until for a, n, _, until in taken))
        taken.append((first, p["cores"], p["granted"], p["released"]))
        p = dict(p, n=panes.index(p) + 1)
        home, start = PAD + first * CELL, p["granted"] if p["queued"] is None else p["queued"]
        box = 'x="2" y="2" width="%d" height="%d" rx="6"' % (p["cores"] * CELL - 4, CELL_H - 4)
        text = '<text x="%d" y="31" text-anchor="middle" class="b %%s">agent %d</text>' % (p["cores"] * CELL / 2, p["n"])
        places = [(0, "translate(%dpx,%dpx)" % (home, CELLS_Y))]
        inner = '<rect class="lease" %s/>%s' % (box, text % "on")
        if p["queued"] is not None:
            places = [(0, "translate(%dpx,%dpx)" % (WAIT_X, CELLS_Y)), (p["granted"], places[0][1])]
            inner = '<g %s><rect class="queued" %s/>%s</g><g %s>%s</g>' % (
                film.shown(0, p["granted"]), box, text % "wt", film.shown(p["granted"]), inner)
            inner = inner.replace('style="visibility:visible"', "")
        # (a child that says "visible" would show in a hidden parent, so the time in the picture is an opacity)
        life = film.steps("opacity", [(0, 0 if start > 0 else 1), (start, 1), (p["released"], 0)])
        # (one that waited comes first in the file: on its way to its cores it passes behind the others)
        blocks.insert(0 if p["queued"] is not None else len(blocks),
                      "<g %s><g %s>%s</g></g>" % (life, film.steps("transform", places, "ease-in-out"), inner))
    return out + blocks


def pane(film, n, p, cols, y):
    rows = rows_of(p, cols)
    asks = 1 + sum(kind in ("wait", "own") for kind, _ in rows)     # the command and all that loadcap says stay readable together
    show = max(4 if len(rows) >= 4 else len(rows), asks)
    height = 40 + show * LINE + 12
    out = ['<rect class="panel" x="12" y="%d" width="%d" height="%d" rx="8"/>' % (y, W - 24, height),
           '<text x="%d" y="%d"><tspan class="b">agent %d</tspan><tspan class="dim" dx="12">worktree %s</tspan></text>' % (
               PAD, y + 29, n + 1, escape(p["worktree"]))]
    first = p["granted"] if p["queued"] is None else p["queued"]
    states = [("waiting", "wt", first, p["granted"])] if p["queued"] is not None else []
    states += [("running", "on", p["granted"], p["ended"]),
               ("done" if p["exit"] == 0 else "exit %d" % p["exit"], "dim", p["ended"], None)]
    for word, colour, start, end in states:
        out.append('<g %s><text x="%d" y="%d" text-anchor="end" class="b %s">%s</text></g>' % (
            film.shown(start, end), W - PAD, y + 29, colour, word))
    shifts = [(0, 0)] + [(pieces[0][0], -LINE * (i + 1 - show)) for i, (_, pieces) in enumerate(rows) if i + 1 > show]
    last = {}
    for t, v in shifts:
        last[t] = v
    shifts = [(t, "translateY(%dpx)" % v) for t, v in sorted(last.items())]
    out.append('<clipPath id="c%d"><rect x="14" y="%d" width="%d" height="%d"/></clipPath>' % (n, y + 38, W - 28, show * LINE + 4))
    out.append('<g class="m" clip-path="url(#c%d)"><g %s>' % (n, film.steps("transform", shifts)))
    for i, (kind, pieces) in enumerate(rows):
        spans = "".join("<tspan %s>%s</tspan>" % (film.shown(t), escape(text)) for t, text in pieces)
        out.append('<text class="%s" x="%d" y="%d">%s</text>' % (kind, PAD, y + 38 + 22 + i * LINE, spans))
    out.append("</g></g>")
    return out, height


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="what", required=True)
    sub.add_parser("record").add_argument("--port", type=int)
    sub.add_parser("render")
    still = sub.add_parser("still")
    still.add_argument("at", type=float)
    still.add_argument("out")
    still.add_argument("--dark", action="store_true")
    a = ap.parse_args()
    if a.what == "record":
        record(a.port)
        return
    with open(RECORDING, encoding="utf-8") as f:
        rec = json.load(f)
    if a.what == "still":
        write(a.out, render(rec, DARK if a.dark else LIGHT, a.at))
        return
    for name, colours in (("light", LIGHT), ("dark", DARK)):
        write(os.path.join(PICTURES, "readme-demo-%s.svg" % name), render(rec, colours))


if __name__ == "__main__":
    main()
