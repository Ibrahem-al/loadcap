// Fails if any control endpoint string leaked into the public bundle.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
const dir = new URL('../../relay/dist/', import.meta.url).pathname;
const banned = ['/pause-all', '/resume-all', '/resume', '/pause', '/settings', '/notes', '/publish',
  '/cancel', '/priority', 'stop-after-epoch', '/stream', 'EventSource', 'makeMockState', 'Mock mode', 'Preview public snapshot', 'Your controls', 'Pause all', 'Only visible on this Mac', 'Session controls', 'Note to this session', 'Publish to public site',
  // local-only fan/heat/caps settings and job notes (item 90)
  'fan_limit', 'fan_max_rpm', 'max_cpu_cores', 'max_ram_gb', 'max_mac_jobs', 'mac_gpu_slots', 'slowed (fans)', 'Fan limit', 'Thermal state', 'one Mac job at a time',
  // item 120: local-only publish toggle, fan-readings state, Mac-jobs note
  'publish_pre_2026_11_30', 'Include records from before', 'Fan readings unavailable', 'keeps its place',
  // item 123: local-only job details, caps and queue wording on the running/queue board
  'Checkpoint folder', 'Resume command', 'Working folder', 'checkpoint_dir', 'resume_cmd', 'Process id', 'your setting', 'your cap',
  'fans over your limit', 'job slot', 'GPU slots', 'no job limit', 'Stop after epoch',
  // local-only stop-after-save action and live CPU-% cap
  'stop-after-save', 'Stop after next save', 'Live CPU cap', 'cpu_cap_pct'];
const files = [];
const walk = (d) => readdirSync(d).forEach((f) => { const p = join(d, f); statSync(p).isDirectory() ? walk(p) : files.push(p); });
walk(dir);
let bad = 0;
for (const f of files) {
  const txt = readFileSync(f, 'utf8');
  for (const b of banned) if (txt.includes(b)) { console.error(`LEAK ${b} in ${f}`); bad++; }
}
console.log(bad ? `FAILED (${bad})` : `OK: ${files.length} files clean`);
process.exit(bad ? 1 : 0);
