// Fails if any control endpoint string leaked into the public bundle.
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';
const dir = fileURLToPath(new URL('../../relay/dist/', import.meta.url));
const banned = ['/pause-all', '/resume-all', '/resume', '/pause', '/settings', '/notes', '/publish',
  '/cancel', '/priority', 'stop-after-epoch', '/stream', 'EventSource', 'makeMockState', 'Mock mode', 'Preview public snapshot', 'Your controls', 'Pause all', 'Only visible on this Mac', 'Session controls', 'Note to this session', 'Publish to public site',
  // local-only fan/heat/caps settings and job notes (item 90)
  'fan_limit', 'fan_max_rpm', 'max_cpu_cores', 'max_ram_gb', 'max_mac_jobs', 'mac_gpu_slots', 'slowed (fans)', 'Fan limit', 'Thermal state', 'one local job at a time',
  // item 120: local-only publish toggle, fan-readings state, Mac-jobs note
  'publish_pre_2026_11_30', 'Include records from before', 'Fan readings unavailable', 'keeps its place',
  // item 123: local-only job details, caps and queue wording on the running/queue board
  'Job id', 'Checkpoint folder', 'Resume command', 'Working folder', 'checkpoint_dir', 'resume_cmd', 'Process id', 'your setting', 'your cap',
  'fans over your limit', 'job slot', 'GPU slots', 'no job limit', 'Stop after epoch',
  // local-only stop-after-save action and live CPU-% cap
  'stop-after-save', 'Stop after next save', 'Live CPU target', 'cpu_cap_pct',
  // the limits, rules by situation, asked and used, slots, disk, and how to start a first job (limits.js, limits.jsx)
  'limit_rules', 'Change limits', 'Queue totals', 'Rules by situation', 'at the computer', 'used_cpu_cores', 'over_cpu_cores', 'max_cpu', 'max_ram',
  'kept free (in', 'Held by “', 'keep_disk_gb', 'start_below_pct', 'disk_gb', 'slot:', '.slots', 'Locked in config', 'over_ram_gb', 'A command shows up here', 'loadcap agents install',
  'NOT held now', 'max_cpu_problem', 'max_ram_problem', 'the guard stops such jobs', '/jobs?state=',
  // the limits of one job, and the free disk space
  'Limit this job', '/limits', 'lim-job"', 'disk_free_gb'];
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
