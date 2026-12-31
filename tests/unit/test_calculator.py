"""site/how-many-coding-agents-at-once/: its numbers are the measured ones, and its table says what its own script computes."""
import json
import re
import shutil
import statistics
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PAGE = (REPO / "site/how-many-coding-agents-at-once/index.html").read_text(encoding="utf-8")
SUM = PAGE[PAGE.rindex("<script>") + len("<script>"):PAGE.index("const $ =")]      # the part without the page
JOBS = {name: (float(gb), float(busy)) for name, gb, busy in re.findall(r"(\w+): \{ gb: ([\d.]+), busy: ([\d.]+)", SUM)}
RESULTS = REPO / "bench" / "results"


def alone(pattern):
    """The runs of one job alone: its busy cores, and its peak memory (macOS) or how much more memory was in use (Linux)."""
    cores, gb = [], []
    for f in sorted(RESULTS.glob(pattern)):
        run = next(r for r in json.loads(f.read_text(encoding="utf-8"))["results"] if r["mode"] == "solo")
        cores.append(run["cpu_busy_core_s"] / run["wall_s"])
        gb.append(run["job_records"][0].get("peak_footprint_gb") or run["peak_ram_in_use_gb"] - run["ram_in_use_before_gb"])
    return statistics.mean(gb), statistics.mean(cores)


@pytest.mark.parametrize("job, pattern", [
    ("vite", "oversubscribed-macos-20261226/oversubscribed-macos-excalidraw-*.json"),
    ("large", "oversubscribed-20261231/oversubscribed-grafana-*.json"),
    ("types", "oversubscribed-20261231/oversubscribed-vscode-*.json"),
    ("swift", "oversubscribed-macos-20261226/trial/trial-swift-format.json"),
])
def test_sizes_are_the_measured_ones(job, pattern):
    gb, cores = alone(pattern)
    assert JOBS[job] == (pytest.approx(gb, abs=0.1), pytest.approx(cores, abs=0.06))


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_table_and_example_say_what_the_script_computes():
    rows = re.findall(r'<tr><th scope="row">(\d+) GB, (\d+) cores</th>(.*?)</tr>', PAGE)
    assert len(rows) == 7
    ask = [[int(ram), int(cores)] for ram, cores, _ in rows] + [[16, 8]]
    script = SUM + "console.log(JSON.stringify(%s.map(([m, c]) => ['vite', 'large', 'swift', 'types'].map((j) => fit(m, c, guess(m), JOBS[j].gb, JOBS[j].busy)))))" % json.dumps(ask)
    out = json.loads(subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True, timeout=60).stdout)
    for (_, _, cells), fits in zip(rows, out):
        assert re.findall(r"<td[^>]*>(.*?)</td>", cells) == [
            "1, just" if f["just"] else str(f["n"] or "none") + (", cores" if f["memory"] > f["processor"] else "") for f in fits]
    assert '<p class="big" id="big">%d builds at once</p>' % out[-1][0]["n"] in PAGE


TRANSLATIONS = sorted(REPO.glob("site/*/how-many-coding-agents-at-once/index.html"))


def without_words(page):
    """The part without the page, its sentences emptied."""
    return re.sub(r"'[^'\n]{25,}'", "''", page[page.rindex("<script>") + len("<script>"):page.index("const $ =")])


@pytest.mark.parametrize("path", TRANSLATIONS, ids=lambda p: p.parts[-3])
def test_translation_computes_and_shows_the_same(path):
    page = path.read_text(encoding="utf-8")
    assert without_words(page) == without_words(PAGE)
    tables = [re.findall(r'<th scope="row">(\d+) GB|<td data-l="[^"]*">(\d*)(, cores|，核心|（コア）)?', p[p.index('id="sizes"'):p.index('id="sources"')]) for p in (page, PAGE)]
    assert [(ram, n, bool(cores)) for ram, n, cores in tables[0]] == [(ram, n, bool(cores)) for ram, n, cores in tables[1]]


# As much of a page as the script touches. ask() fills in the form and gives back the texts; open() is a visit with a link.
STAND_IN = """
const vm = require('vm'), fs = require('fs');
function open(hash, page) {
  const els = {}, on = {}, all = [], defaults = { ram: '16', cores: '8', job: 'vite', gb: '4', busy: '3', agents: '4', used: '' };
  const make = (id) => ({ id, value: defaults[id], textContent: '', placeholder: '', firstChild: {}, validity: {}, style: { setProperty() {} },
    checkValidity() { return id === 'job' ? /^(vite|large|swift|types|own)$/.test(this.value) : this.value === '' || Number(this.value) >= 0; },
    append() {}, replaceChildren() {}, querySelectorAll: () => [], elements: { os: { value: 'mac' } },
    addEventListener(name, f) { on[id + ' ' + name] = f; } });
  const world = { URLSearchParams, navigator: { userAgent: 'Macintosh' }, location: { hash }, setTimeout() {}, addEventListener() {},
    history: { replaceState(a, b, url) { world.location.hash = url; } },
    document: { getElementById: (id) => (els[id] ??= make(id)), createElement: make, querySelectorAll: () => [] } };
  vm.runInNewContext(page, world);
  const texts = () => ({ hash: world.location.hash, need: els.need.firstChild.textContent,
    ...Object.fromEntries(['big', 'say', 'why', 'beyond', 'help', 'cmd', 'bar-c'].map((id) => [id, els[id].textContent])) });
  return { texts, ask(values) {
    for (const [id, v] of Object.entries(values)) id === 'os' ? (world.document.getElementById('calc').elements.os.value = v) : (world.document.getElementById(id).value = String(v));
    on['calc input']();
    return texts();
  } };
}
const page = fs.readFileSync(process.argv[1], 'utf8').split('<script>').pop().split('</script>')[0];
"""


def in_page(path, script):
    out = subprocess.run(["node", "-e", STAND_IN + script, str(path)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_what_helps_fits_what_runs_out_first():
    ask = [dict(ram=16, cores=8, agents=4), dict(ram=64, cores=8, agents=8), dict(ram=64, cores=8, agents=40),
           dict(ram=8, cores=8, job="large", agents=1), dict(ram=64, cores=18, agents=2)]
    memory, cores, both, one, all_fit = in_page(
        REPO / "site/how-many-coding-agents-at-once/index.html", "console.log(JSON.stringify(%s.map((v) => open('', page).ask(v))))" % json.dumps(ask))
    assert memory["why"].startswith("Memory is the limit") and "one more fits" in memory["help"] and "2 builds at a time" in memory["need"]
    for r in cores, both:       # freeing memory would be the wrong advice
        assert r["why"].startswith("The cores are the limit") and "more memory" in r["help"].replace("more of it", "more memory") and "Or free" not in r["help"]
    assert one["big"] == "1 build at once, just" and "do not need a queue" in one["say"] and "you do not need it" in one["need"]
    assert "measured on 3 cores. With 18," in all_fit["why"]
    assert "skip this part" in all_fit["help"] and "you do not need it" in all_fit["need"]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("path", [REPO / "site/how-many-coding-agents-at-once/index.html"] + TRANSLATIONS, ids=lambda p: p.parts[-3])
def test_a_link_opens_with_the_same_answer(path):
    pairs, texts, junk = in_page(path, """
const pairs = [], texts = [];
for (const ram of [4, 16, 48, 128]) for (const cores of [1, 8, 64]) for (const job of ['vite', 'types', 'own'])
  for (const agents of [1, 3, 20]) for (const used of ['', 0, 5.5, ram]) for (const os of ['mac', 'linux']) {
    const sent = open('', page).ask({ ram, cores, job, gb: 0.5, busy: 9, agents, used, os }), got = open(sent.hash, page).texts();
    texts.push(Object.values(sent).join(' '));
    if (JSON.stringify(sent) !== JSON.stringify(got)) pairs.push([sent, got]);
  }
console.log(JSON.stringify([pairs, texts, open('#ram=lots&job=nothing&agents=-3&os=beos', page).texts()]));""")
    assert pairs == []
    assert len(texts) == 864 and not [t for t in texts if re.search(r"NaN|undefined|Infinity|null", t)]
    assert "16" in junk["bar-c"] and "2" in junk["big"]     # what makes no sense in a link leaves the example


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("path", [REPO / "site/how-many-coding-agents-at-once/index.html"] + TRANSLATIONS, ids=lambda p: p.parts[-3])
def test_example_without_the_script_is_what_the_script_writes(path):
    page = path.read_text(encoding="utf-8")
    texts = in_page(path, "console.log(JSON.stringify(open('', page).texts()))")
    for name in "big", "say", "why", "beyond", "help":
        assert re.search(r'<p[^>]* id="%s">(.*?)</p>' % name, page).group(1) == texts[name]


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_very_small_and_very_large_numbers():
    small, crowd, full, own, missing = in_page(REPO / "site/how-many-coding-agents-at-once/index.html", """
const asks = [{ ram: 2, cores: 2, agents: 1 }, { ram: 16, agents: 999 }, { ram: 32, cores: 10, job: 'swift', agents: 9 },
  { ram: 4096, cores: 1024, job: 'own', gb: 300, busy: 100, agents: 5 }, { ram: '' }];
console.log(JSON.stringify(asks.map((v) => open('', page).ask(v))));""")
    assert small["big"] == "Not even one build fits" and "measured on" not in small["why"]
    assert "at most 0" not in crowd["help"] and crowd["help"].startswith("Free 1.9 GB")
    assert "141 MB" in crowd["say"]             # hundreds of open agents are not free
    assert "cores are full already" in full["help"]
    assert "measured on" not in own["why"]      # their own number, not ours
    assert missing["big"] == "A number is missing" and not missing["help"] and not missing["need"] and not missing["why"]
