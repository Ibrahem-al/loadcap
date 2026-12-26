# Benchmark

`bench.py` runs N synthetic jobs (`workload.py`: hold some RAM, keep some cores busy for a while) twice:
all started at once, then started through `loadcap run` against its own isolated coordinator (temp home,
port 7880 by default; never 7777). It records wall time, the most jobs running at once, peak RAM growth,
peak and mean system CPU, the highest 1-minute load average and peak swap growth, and writes a JSON file
with the machine's specs to `results/`.

```bash
python bench/bench.py --jobs 6 --ram-gb 1.5 --cpus 2 --seconds 20 --cap-cores 6
```

It refuses to start when the jobs would need more than half of the RAM that is free at that moment
(`--max-share` changes that, at your own risk: the "all at once" run can then push the machine into swap).
Only results that were actually measured are committed; each file says when and on what machine.

## More jobs than the memory can hold

`oversubscribed.py` measures the case loadcap is made for, on a throwaway Linux machine or a GitHub macOS runner only: it
runs the machine out of memory on purpose. `machine_macos.py` is what it reads on macOS. `oversubscribed_report.py` turns its result files into the tables and the chart. Results, method
and limits: [docs/benchmark.md](../docs/benchmark.md).
