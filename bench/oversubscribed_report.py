"""Turn the results of bench/oversubscribed.py into the tables and the chart of docs/benchmark.md.

    python bench/oversubscribed_report.py bench/results/oversubscribed-20261226 --svg docs/assets/benchmark-oversubscribed.svg

Prints Markdown: a summary (medians, with the lowest and highest run) and one row for every run.
Results from macOS get their own columns, and no chart.
"""
import argparse
import glob
import json
import math
import os
from statistics import median

SCENARIOS = [("grafana", "Grafana production build"), ("vscode", "VS Code type-check"),
             ("synthetic-17gb", "Synthetic, just over the RAM"), ("synthetic-24gb", "Synthetic, far over the RAM")]
MACOS_SCENARIOS = [("macos-excalidraw", "Excalidraw production build"), ("macos-synthetic", "Synthetic")]
MODES = [("at-once", "All at once"), ("loadcap", "loadcap, sizes declared"), ("loadcap-default", "loadcap, no sizes given")]


def load(folder):
    """{(scenario, mode): [(repetition, place in the order, result, file)]}"""
    out = {}
    for path in sorted(glob.glob(os.path.join(folder, "*.json"))):
        with open(path) as f:
            d = json.load(f)
        for n, r in enumerate(d["results"]):
            out.setdefault((d["scenario"], r["mode"]), []).append((d["repetition"], n, r, d))
    return {k: sorted(v, key=lambda x: x[0]) for k, v in out.items()}


def spread(values, digits=0):
    v = sorted(values)
    f = "%%.%df" % digits
    lo, mid, hi = (f % x for x in (v[0], median(v), v[-1]))
    return mid if lo == hi else "%s (%s-%s)" % (mid, lo, hi)


def done_words(runs):
    """Time until every job had succeeded; a run that never got there has no number, only the time it was given."""
    ok = [r["wall_until_all_succeeded_s"] for _, _, r, _ in runs if r["wall_until_all_succeeded_s"] is not None]
    missed = len(runs) - len(ok)
    words = spread(ok) + " s" if ok else ""
    return words + ("%snever in %d of %d runs" % ("; " if ok else "", missed, len(runs)) if missed else "")


def tables(data):
    print("| Workload | How | Runs | Jobs that failed the first time | Killed by the OOM killer | First batch over after "
          "| Every job had succeeded after | Peak swap (GB) | Major page faults | Memory stall, full (s) |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    for sc, title in SCENARIOS:
        for mode, name in MODES:
            runs = data.get((sc, mode))
            if not runs:
                continue
            rs = [r for _, _, r, _ in runs]
            print("| %s | %s | %d | %d of %d | %d | %s s | %s | %s | %s | %s |" % (
                title, name, len(rs), sum(r["jobs_failed"] for r in rs), sum(r["jobs"] for r in rs),
                sum(r["oom_kills"] for r in rs), spread([r["wall_s"] for r in rs]), done_words(runs),
                spread([r["peak_swap_gb"] for r in rs], 1), spread([r["major_faults"] for r in rs]),
                spread([r["psi_full_s"] for r in rs])))
    print("\n| Workload | Rep. | Place | Mode | Batch (s) | OK | Failed | OOM kills | Timed out | All succeeded (s) | Restarts "
          "| Peak RAM (GB) | Peak swap (GB) | Swapped out / in (GB) | Major faults | PSI some / full (s) | At once | CPU (core-s) |")
    print("|" + "---|" * 18)
    for sc, _ in SCENARIOS:
        for mode in ["solo"] + [m for m, _ in MODES]:
            for rep, n, r, _ in data.get((sc, mode), []):
                done = r["wall_until_all_succeeded_s"]
                print("| %s | %d | %d | %s | %.1f | %d | %d | %d | %d | %s | %d | %.1f | %.2f | %.1f / %.1f | %d | %.1f / %.1f | %d | %.0f |" % (
                    sc, rep, n + 1, mode, r["wall_s"], r["jobs_ok"], r["jobs_failed"], r["oom_kills"], r["timed_out"],
                    "never" if done is None else "%.1f" % done, len(r["retries"]), r["peak_ram_in_use_gb"], r["peak_swap_gb"],
                    r["swapped_out_gb"], r["swapped_in_gb"], r["major_faults"], r["psi_some_s"], r["psi_full_s"],
                    r["max_jobs_at_once"], r["cpu_busy_core_s"]))


def macos_done(runs):
    """As done_words, with the time a run was given when it did not get there: it might have, later."""
    ok = [r["wall_until_all_succeeded_s"] for _, _, r, _ in runs if r["wall_until_all_succeeded_s"] is not None]
    late = "not within %.0f s in %d of %d runs" % (runs[0][3]["timeout_s"], len(runs) - len(ok), len(runs))
    return "; ".join(([spread(ok) + " s"] if ok else []) + ([late] if len(ok) < len(runs) else []))


def macos_tables(data):
    print("| Workload | How | Runs | Jobs not finished after the first batch | Every job had succeeded after | A tiny command took, median "
          "| ...slowest 5 % | ...worst | Memory pressure raised for | Peak compressed memory (GB held) | Decompressed (GB) | Swap growth (GB) |")
    print("|" + "---|" * 12)
    for sc, title in MACOS_SCENARIOS:
        for mode, name in [("solo", "One job alone")] + MODES:
            runs = data.get((sc, mode))
            if not runs:
                continue
            rs = [r for _, _, r, _ in runs]
            print("| %s | %s | %d | %d of %d | %s | %s ms | %s ms | %s ms | %s s | %s | %s | %s |" % (
                title, name, len(rs), sum(r["jobs_failed"] for r in rs), sum(r["jobs"] for r in rs), macos_done(runs),
                spread([r["probe"]["median_ms"] for r in rs]), spread([r["probe"]["p95_ms"] for r in rs]),
                spread([r["probe"]["worst_ms"] for r in rs]),
                spread([r["pressure_warn_s"] + r["pressure_critical_s"] for r in rs]),
                spread([r["peak_in_compressor_gb"] for r in rs], 1), spread([r["decompressions_gb"] for r in rs], 1),
                spread([r["swap_growth_gb"] for r in rs], 1)))
    print("\n| Workload | Rep. | Place | Mode | Batch (s) | OK | Failed | Given up | Failed by themselves or killed | All succeeded (s) | Restarts | At once "
          "| Free before (GB) | Swap before / peak (GB) | Swapped out / in (GB) | Decompressed (GB) | Pressure warn / critical (s) "
          "| Tiny command idle / median / p95 / worst (ms) | Over 1 s | CPU (core-s) |")
    print("|" + "---|" * 20)
    for sc, _ in MACOS_SCENARIOS:
        for mode in ["solo"] + [m for m, _ in MODES]:
            for rep, n, r, _ in data.get((sc, mode), []):
                p, done = r["probe"], r["wall_until_all_succeeded_s"]
                print("| %s | %d | %d | %s | %.1f | %d | %d | %d | %d | %s | %d | %d | %.1f | %.2f / %.2f | %.1f / %.1f | %.1f | %.0f / %.0f "
                      "| %.0f / %.0f / %.0f / %.0f | %d of %d | %.0f |" % (
                          sc[6:], rep, n + 1, mode, r["wall_s"], r["jobs_ok"], r["jobs_failed"], r["timed_out"], r["jobs_failed"] - r["timed_out"],
                          "no" if done is None else "%.1f" % done, len(r["retries"]), r["max_jobs_at_once"],
                          r["before"]["available_gb"], r["before"]["swap_gb"], r["peak_swap_gb"], r["swapouts_gb"], r["swapins_gb"],
                          r["decompressions_gb"], r["pressure_warn_s"], r["pressure_critical_s"], r["probe_idle_median_ms"],
                          p["median_ms"], p["p95_ms"], p["worst_ms"], p["over_1s"], p["probes"], r["cpu_busy_core_s"]))


STYLE = """
.bg{fill:#ffffff}.t{fill:#191919}.s{fill:#666666}.g{stroke:#e7e7e7}.b{stroke:#c2c2c2}
.at-once{fill:#f47230;stroke:#f47230}.loadcap{fill:#257de0;stroke:#257de0}.loadcap-default{fill:#00b894;stroke:#00b894}
@media (prefers-color-scheme: dark){
.bg{fill:#191919}.t{fill:#efefef}.s{fill:#9c9c9c}.g{stroke:#303030}.b{stroke:#474747}
.at-once{fill:#e76624;stroke:#e76624}.loadcap{fill:#338ced;stroke:#338ced}.loadcap-default{fill:#00a888;stroke:#00a888}}
text{font:13px system-ui,-apple-system,"Segoe UI",Helvetica,Arial,sans-serif}.h{font-size:16px;font-weight:600}.w{font-weight:600}
""".strip()


def chart(data, title):
    """One dot per run: seconds until every job of the batch had succeeded, failed jobs started again."""
    every = [r["wall_until_all_succeeded_s"] for (_, m), runs in data.items() if m != "solo" for _, _, r, _ in runs]
    limit = 60 * math.ceil(max(v for v in every if v is not None) / 60.0)
    x0, x1, never, right, row, lane = 190.0, 610.0 if None in every else 660.0, 645.0, 860, 34, 7
    out, y = [], 96
    px = lambda v: x0 + (x1 - x0) * v / limit
    groups = []
    for sc, name in SCENARIOS:
        rows = [(m, label, data[(sc, m)]) for m, label in MODES if (sc, m) in data]
        if rows:
            groups.append((name, rows))
    height = 96 + sum(24 + row * len(r) + 16 for _, r in groups) + 62
    ticks = range(0, limit + 1, 60)
    bottom = height - 62
    for t in ticks:
        out.append('<text class="s" x="%.1f" y="%d" text-anchor="middle">%d s</text>' % (px(t), bottom + 18, t))
    if None in every:
        out.append('<text class="s" x="%.1f" y="76" text-anchor="middle">never</text>' % never)
    out.append('<text class="s" x="%d" y="76" text-anchor="end">failed the first time</text>' % (right - 20))
    for name, rows in groups:
        n = rows[0][2][0][2]["jobs"]
        out.append('<text class="t w" x="20" y="%d">%s, %d jobs</text>' % (y + 14, name, n))
        y += 24
        for t in ticks:
            out.append('<line class="%s" x1="%.1f" x2="%.1f" y1="%d" y2="%d"/>' % (
                "b" if t == 0 else "g", px(t), px(t), y, y + row * len(rows)))
        for mode, label, runs in rows:
            cy = y + row / 2.0
            out.append('<text class="s" x="20" y="%.1f">%s</text>' % (cy + 4, label))
            for rep, _, r, _ in runs:
                done, clean = r["wall_until_all_succeeded_s"], r["jobs_failed"] == 0
                x = px(done) if done is not None else never
                dot = cy + lane * (rep - (len(runs) + 1) / 2.0)      # a lane per repetition: close runs do not hide each other
                tip = "%s, %s, run %d: %s; %d of %d jobs failed the first time" % (
                    name, label, rep, "never finished" if done is None else "%.0f s" % done, r["jobs_failed"], r["jobs"])
                if done is None:
                    mark = '<path class="%s" stroke-width="2.5" d="M%.1f %.1fl6 6m0 -6l-6 6"/>' % (mode, x - 3, dot - 3)
                else:
                    mark = '<circle class="%s" cx="%.1f" cy="%.1f" r="3" stroke-width="1.5"%s/>' % (
                        mode, x, dot, "" if clean else ' style="fill:none"')
                out.append("<g><title>%s</title>%s</g>" % (tip, mark))
            out.append('<text class="t" x="%d" y="%.1f" text-anchor="end">%d of %d</text>' % (
                right - 20, cy + 4, sum(r["jobs_failed"] for _, _, r, _ in runs), sum(r["jobs"] for _, _, r, _ in runs)))
            y += row
        y += 16
    return '\n'.join([
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 %d %d" role="img" aria-label="%s">' % (right, height, title),
        "<style>%s</style>" % STYLE, '<rect class="bg" width="100%" height="100%" rx="6"/>',
        '<text class="t h" x="20" y="28">%s</text>' % title,
        '<text class="s" x="20" y="50">Each mark is one run on a 4-core, 16 GB machine. Further left is better.</text>'] + out + [
        '<text class="s" x="20" y="%d">Filled: every job succeeded the first time. Hollow: failed jobs were started again.%s</text>' % (
            height - 16, " Cross: some job still had not succeeded." if None in every else ""), "</svg>", ""])


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("folder")
    ap.add_argument("--svg", default="")
    a = ap.parse_args()
    data = load(a.folder)
    if any(sc.startswith("macos-") for sc, _ in data):
        return macos_tables(data)
    tables(data)
    if a.svg:
        with open(a.svg, "w") as f:
            f.write(chart(data, "Seconds until every job of the batch had succeeded"))


if __name__ == "__main__":
    main()
