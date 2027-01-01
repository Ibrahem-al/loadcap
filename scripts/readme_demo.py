"""The moving picture in docs/worktrees.md and on the website, made from the real output of real commands.

    (cd web && npm ci)                                  # once: one of the commands is `npm run build`
    python scripts/readme_demo.py record [--port 7873]  # writes docs/assets/readme-demo.json
    python scripts/readme_demo.py render                # writes site/assets/readme-demo-{light,dark}.svg from it
    python scripts/readme_demo.py still 3.5 out.svg     # one moment, to look at (add --dark)

`record` starts a throwaway coordinator, types `loadcap limits 50%`, makes three git worktrees of this repository in a
temporary folder and starts one command in each, a second apart, as three agents would. It keeps what they print and
when, how many cores loadcap gave each job, and when each got and gave them back. `render` only draws that, from the first
agent on. The command stays on top while its output moves up. A line of loadcap is wrapped at words, and the middle of its
message about the queue is left out ("..."); a line of the command that is too long is cut at the edge. Nothing else is
changed. It needs no packages beyond the dev extras.
"""
import argparse
import codecs
import json
import os
import re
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
PICTURES = os.path.join(ROOT, "site", "assets")     # (docs/worktrees.md shows the same files)
RECORDING = os.path.join(ROOT, "docs", "assets", "readme-demo.json")
LIMIT = "loadcap limits 50%"
APART = 1.0         # seconds from one agent's start to the next, at least: so that an eye can follow
JOBS = [  # (worktree, folder in it, the command): two of them fit into half of the computer, three don't
    ("limits", "tests/unit", "pytest -q test_limits.py"),
    ("cli", "tests/unit", "pytest -q test_cli.py test_order.py"),
    ("dashboard", "web", "npm run build"),       # the short one last: it waits
]

# ---- record

COLS = 56           # what fits at a letter size that can still be read on a phone


def write(path, text):
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def record(port):
    if not 16 <= os.cpu_count() < 24:
        sys.exit("this needs a machine with 16 to 23 cores: two commands of 4 cores have to fit into half of them, and three must not")
    if not os.path.isdir(os.path.join(ROOT, "web", "node_modules")):
        sys.exit("run this first: (cd web && npm ci)")
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    from instance import Instance
    tmp = os.path.realpath(tempfile.mkdtemp(prefix="loadcap-readme-"))
    os.environ["HOME"] = tmp
    try:
        with Instance(port=port) as inst:
            # (else the limit would also slow what agents outside of this recording are running on this Mac)
            urllib.request.urlopen(urllib.request.Request(inst.url + "/settings", b'{"throttle_agent_children": false}',
                                                          {"Content-Type": "application/json"}, method="PUT"), timeout=10).close()
            you, panes = run_all(inst, tmp)
            with urllib.request.urlopen(inst.url + "/state", timeout=10) as r:
                cores = int(json.load(r)["settings"]["max_cpu_cores"])
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if you["exit"] or any(p["exit"] or p["released"] is None for p in panes) or not any(p["queued"] is not None for p in panes):
        sys.exit("not kept: a command failed, or none had to wait\n" + json.dumps(panes, indent=1))
    text = json.dumps({"machine": os.cpu_count(), "cores": cores, "columns": COLS, "you": you, "panes": panes}, indent=1, ensure_ascii=False) + "\n"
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
    for name, folder, command in JOBS:
        tree = os.path.join(tmp, name)
        subprocess.check_call(git + ["worktree", "add", "-q", "--detach", tree], cwd=main)
        if folder == "web":
            os.symlink(os.path.join(ROOT, "web", "node_modules"), os.path.join(tree, "web", "node_modules"))
        env = inst.env(COLUMNS=str(COLS), PYTEST_ADDOPTS="-p no:cacheprovider", NO_COLOR="1",
                       NPM_CONFIG_UPDATE_NOTIFIER="false",       # (its news would come after the build and hide it)
                       PATH=tools + os.pathsep + os.environ["PATH"])
        env["PYTHONPATH"] = tree
        panes.append({"worktree": name, "cores": None, "command": "loadcap run -- " + command,
                      "started": None, "queued": None, "granted": None, "released": None, "ended": None, "exit": None, "output": [],
                      "_cwd": os.path.normpath(os.path.join(tree, folder)), "_env": env})
    you = {"command": LIMIT, "started": 0.0, "ended": None, "exit": None, "output": [], "_cwd": tmp, "_env": panes[0]["_env"]}
    t0 = time.monotonic()
    run_one(you, t0)
    threads = []
    for p in panes:
        p["started"] = round(time.monotonic() - t0, 2)
        threads.append(threading.Thread(target=run_one, args=(p, t0)))
        threads[-1].start()
        # the next one starts when this one has its answer, so that the order in the picture is the order in the queue
        while p["exit"] is None and (p["queued"] is None and p["granted"] is None or time.monotonic() - t0 < p["started"] + APART):
            look(inst, panes, t0)
    while any(t.is_alive() for t in threads):
        look(inst, panes, t0)
    look(inst, panes, t0)       # the last job's cores
    you, *panes = [{k: v for k, v in p.items() if k[0] != "_"} for p in [you] + panes]
    return you, panes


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
            p["cores"] = int(lease["cpu_cores"])


# ---- render: 830 units wide, as wide as GitHub shows a README

W, PAD, FONT, LINE = 830, 25, 23, 30
GAP = 12                                # between the agents' cores and yours
CELLS_Y, CELL_H, WAIT_Y = 52, 48, 142   # the computer's cores, and the place below it where a job waits
TOP = 202                               # where the first terminal begins
HOLD = 3.0          # how long the end stays before it starts again
CUT = re.compile(r"needs \d.*?; (?=held by)")   # of the message about the queue: the computer above shows the same
LIGHT = dict(bg="#eef5e6", panel="#ffffff", ink="#10231c", muted="#46594f", line="#cfdad0", lease="#00594b", leasefill="#c8f169",
             wait="#10231c", waitfill="#ffffff")
DARK = dict(bg="#15251f", panel="#0b1612", ink="#eaf2e8", muted="#a9bcb0", line="#3a5047", lease="#c8f169", leasefill="#1f4a3a",
            wait="#eaf2e8", waitfill="#0b1612")


def from_the_first_agent(rec):
    """The recording with the first agent's start as time 0. The limit was typed before; its time doesn't matter."""
    t0 = min(p["started"] for p in rec["panes"])
    panes = [dict(p, output=[[t - t0, text] for t, text in p["output"]],
                  **{k: p[k] - t0 for k in ("started", "queued", "granted", "released", "ended") if p[k] is not None}) for p in rec["panes"]]
    return dict(rec, panes=panes)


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
            out += [(kind, [(line[0][0], part)]) for part in textwrap.wrap(CUT.sub("... ", text), cols, break_on_hyphens=False)]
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
    rec = from_the_first_agent(rec)
    panes, cols = rec["panes"], rec["columns"]
    waiting = next(p for p in panes if p["queued"] is not None)
    film = Film(max(p["ended"] for p in panes) + HOLD, (waiting["queued"] + waiting["granted"]) / 2)
    body = computer(film, rec)
    y = TOP
    for n, p in enumerate(panes, 1):
        part, height = pane(film, n, p, cols, y)
        body += part
        y += height + 10
    height = y + 2
    css = ["text{font:500 20px system-ui,-apple-system,'Segoe UI',Roboto,'Helvetica Neue',Arial,sans-serif;fill:%(ink)s}"
           ".m text{font:%(font)dpx Menlo,Consolas,'DejaVu Sans Mono','Liberation Mono',monospace;white-space:pre}"
           ".m .cmd{font-weight:700}.m .wait{fill:%(wait)s}.m .own,.dim{fill:%(muted)s}.on{fill:%(lease)s}.wt{fill:%(wait)s}"
           ".b{font-weight:700}.h{font-size:24px}.cell{fill:none;stroke:%(line)s;stroke-width:1.5}"
           ".panel{fill:%(panel)s;stroke:%(line)s;stroke-width:1.5}"
           ".lease{fill:%(leasefill)s;stroke:%(lease)s;stroke-width:2}"
           ".queued{fill:%(waitfill)s;stroke:%(wait)s;stroke-width:2;stroke-dasharray:7 5}.edge{fill:none}" % dict(colours, font=FONT)]
    motion = "".join(film.css)
    if at is None:
        css.append("@media (prefers-reduced-motion:no-preference){%s}" % motion)
    else:
        css.append(motion + "*{animation-play-state:paused!important;animation-delay:-%.2fs!important}" % at)
    return ('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" width="%d" height="%d">\n<style>%s</style>\n'
            '<rect width="%d" height="%d" rx="10" fill="%s"/>\n%s\n</svg>\n' % (
                W, height, W, height, "\n".join(css), W, height, colours["bg"], "\n".join(body)))


def computer(film, rec):
    """The cores of the computer: those that loadcap gives out, who holds them and who waits for some, and those it doesn't."""
    panes, cell = rec["panes"], (W - 2 * PAD - GAP) / rec["machine"]
    yours = PAD + rec["cores"] * cell + GAP
    out = ['<text x="%d" y="35" class="b h">%d agents, 1 computer</text>' % (PAD, len(panes)),
           '<text x="%d" y="35" text-anchor="end" class="dim">%d cores</text>' % (W - PAD, rec["machine"])]
    for i in range(rec["cores"]):
        out.append('<rect class="cell" x="%.1f" y="%d" width="%.1f" height="%d"/>' % (PAD + i * cell, CELLS_Y, cell, CELL_H))
    out += ['<rect class="panel" x="%.1f" y="%d" width="%.1f" height="%d" rx="6"/>' % (yours, CELLS_Y, W - PAD - yours, CELL_H),
            '<text x="%.1f" y="%d" text-anchor="middle" class="b">yours</text>' % ((yours + W - PAD) / 2, CELLS_Y + 31),
            '<text x="%d" y="%d" class="dim">%d for the agents</text>' % (PAD, CELLS_Y + CELL_H + 25, rec["cores"]),
            '<text x="%.1f" y="%d" class="dim">%d kept for you: %s</text>' % (
                yours, CELLS_Y + CELL_H + 25, rec["machine"] - rec["cores"], escape(rec["you"]["command"]))]
    blocks, taken = [], []      # taken: (first core, how many, from, until)
    for p in sorted(panes, key=lambda p: p["granted"]):
        first = next(i for i in range(rec["cores"]) if all(
            i + p["cores"] <= a or i >= a + n or p["granted"] >= until for a, n, _, until in taken))
        taken.append((first, p["cores"], p["granted"], p["released"]))
        n = panes.index(p) + 1
        home, start = PAD + first * cell, p["granted"] if p["queued"] is None else p["queued"]
        box = 'x="2" y="2" width="%.1f" height="%d" rx="6"' % (p["cores"] * cell - 4, CELL_H - 4)
        text = '<text x="%.1f" y="31" text-anchor="middle" class="b %%s">agent %d</text>' % (p["cores"] * cell / 2, n)
        places = [(0, "translate(%.1fpx,%dpx)" % (home, CELLS_Y))]
        inner = '<rect class="lease" %s/>%s' % (box, text % "on")
        if p["queued"] is not None:
            places = [(0, "translate(%.1fpx,%dpx)" % (home, WAIT_Y)), (p["granted"], places[0][1])]
            inner = '<g %s><rect class="queued" %s/>%s</g><g %s>%s</g>' % (
                film.shown(0, p["granted"]), box, text % "wt", film.shown(p["granted"]), inner)
            inner = inner.replace('style="visibility:visible"', "")
            free = rec["cores"] - sum(q["cores"] for q in panes if q is not p and q["granted"] <= p["queued"] < q["released"])
            out.append('<g %s><text x="%.1f" y="%d" class="b">waits for %d cores, %s free</text></g>' % (
                film.shown(p["queued"], p["granted"]), home + p["cores"] * cell + 14, WAIT_Y + 31, p["cores"],
                "%d is" % free if free == 1 else "%d are" % free))
            before = max((q for q in panes if q is not p and q["released"] <= p["granted"]), key=lambda q: q["released"])
            out.append('<g %s><text x="%d" y="%d" class="b">agent %d is done, agent %d starts</text></g>' % (
                film.shown(p["granted"] + 0.5, min(p["granted"] + 3, p["released"])), PAD, WAIT_Y + 31, panes.index(before) + 1, n))
        # (a child that says "visible" would show in a hidden parent, so the time in the picture is an opacity)
        life = film.steps("opacity", [(0, 0 if start > 0 else 1), (start, 1), (p["released"], 0)])
        # (one that waited comes first in the file: on its way to its cores it passes behind the others)
        blocks.insert(0 if p["queued"] is not None else len(blocks),
                      "<g %s><g %s>%s</g></g>" % (life, film.steps("transform", places, "ease-in-out"), inner))
    return out + blocks


def pane(film, n, p, cols, y):
    rows = rows_of(p, cols)
    show = max(2, sum(kind == "wait" for kind, _ in rows))      # lines below the command: what it waits for can be read whole
    height = 40 + (1 + show) * LINE + 8
    frame = 'x="12" y="%d" width="%d" height="%d" rx="8"' % (y, W - 24, height)
    out = ['<rect class="panel" %s/>' % frame,
           '<text x="%d" y="%d"><tspan class="b">agent %d</tspan><tspan class="dim" dx="12">worktree %s</tspan></text>' % (
               PAD, y + 29, n, escape(p["worktree"]))]
    states = [("running", "on", p["granted"], p["ended"]), ("done" if p["exit"] == 0 else "exit %d" % p["exit"], "dim", p["ended"], None)]
    if p["queued"] is not None:
        out.append('<g %s><rect class="queued edge" %s/></g>' % (film.shown(p["queued"], p["granted"]), frame))
        second = [p["queued"] + i for i in range(1 + int(p["granted"] - p["queued"]))]      # it counts, so one sees that time passes
        states = [("waiting %d s" % i, "wt", t, end) for i, (t, end) in enumerate(zip(second, second[1:] + [p["granted"]]))] + states
    for word, colour, start, end in states:
        out.append('<g %s><text x="%d" y="%d" text-anchor="end" class="b %s">%s</text></g>' % (
            film.shown(start, end), W - PAD, y + 29, colour, word))
    command, rows = rows[0], rows[1:]
    shifts = [(0, 0)] + [(pieces[0][0], -LINE * (i + 1 - show)) for i, (_, pieces) in enumerate(rows) if i + 1 > show]
    last = {}
    for t, v in shifts:
        last[t] = v
    shifts = [(t, "translateY(%dpx)" % v) for t, v in sorted(last.items())]
    out.append('<g class="m">' + line_of(film, command, y + 60) + '</g>')
    out.append('<clipPath id="c%d"><rect x="14" y="%d" width="%d" height="%d"/></clipPath>' % (n, y + 38 + LINE, W - 28, show * LINE + 4))
    out.append('<g class="m" clip-path="url(#c%d)"><g %s>' % (n, film.steps("transform", shifts)))
    out += [line_of(film, row, y + 60 + (i + 1) * LINE) for i, row in enumerate(rows)]
    out.append("</g></g>")
    return out, height


def line_of(film, row, y):
    kind, pieces = row
    spans = "".join("<tspan %s>%s</tspan>" % (film.shown(t), escape(text)) for t, text in pieces)
    return '<text class="%s" x="%d" y="%d">%s</text>' % (kind, PAD, y, spans)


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
