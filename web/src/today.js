// What the queue did today, and how many builds fit at once: pure functions on GET /state, for the owner's own page only
// (today.jsx). They count as `loadcap report` and the end of `loadcap init` do; tests/unit/test_dashboard_today.py compares them.
import { arr, isNum, obj } from './format.js';
import { capsNow } from './limits.js';
import { endOf, sentUntil } from './older.js';

export const AT_ONCE_S = 3;                 // `loadcap run` itself needs a moment: a shorter wait is none (report.AT_ONCE_S)
const TESTS = ['test job 1', 'test job 2'];         // of `loadcap doctor` (job_words.TEST_LABELS)
const NEVER_RAN = ['cancelled', 'stopped', 'refused', 'not_started'];
export const BUILD = { command: 'npm run build', cpu_cores: 4, ram_gb: 4 };          // (as in usual_sizes.py)

export const ofDoctor = (j) => !!j && TESTS.includes(j.label);
// The jobs of `loadcap run`, without the two test jobs of `loadcap doctor`: nobody's work.
const ofRun = (state) => arr(state.jobs).filter((j) => j && j.backend === 'mac' && j.waiter_pid != null && !ofDoctor(j));

export function midnight(now) {
  const d = new Date(now);
  d.setHours(0, 0, 0, 0);
  return d.getTime() / 1000;
}

const ran = (j) => isNum(j.wait_s) || isNum(j.run_s) || j.relaunches > 0;
// how long it was in the queue; null: not over yet, or not known (report.waited)
export function waited(j) {
  if (isNum(j.wait_s)) return j.wait_s;
  return j.state === 'finished' && !ran(j) && NEVER_RAN.includes(j.end_reason) ? Math.max(0, j.ended_at - j.created_at) : null;
}

// since: a time in seconds (midnight). whole: does the state have all of them? It leaves out older finished jobs.
export function todayOf(state, since) {
  const jobs = ofRun(state).filter((j) => j.created_at > since);
  const waits = jobs.map(waited).filter((w) => w != null && w >= AT_ONCE_S);
  return {
    jobs: jobs.length,
    ran: jobs.filter(ran).length,
    still: jobs.filter((j) => j.state !== 'finished' && j.state !== 'paused' && !ran(j)).length,
    waited: waits.length,
    wait_s: waits.reduce((a, b) => a + b, 0),
    longest_s: Math.max(0, ...waits),
    failed: jobs.filter((j) => j.state === 'finished' && j.end_reason === 'failed').length,
    whole: !state.jobs_left_out || sentUntil(state) <= since,
  };
}

// The newest finished jobs, whenever they ended
export const lastOf = (state, n) => ofRun(state).filter((j) => j.state === 'finished').sort((a, b) => endOf(b) - endOf(a)).slice(0, n);

// How many builds of the usual size start at once now, and what one asks for (first_day._fit); null: not known. Only while no
// job has a lease: the stream doesn't say what is free, but then it is what the machine has, less the limits.
export function buildsThatFit(state) {
  const m = obj(state.mac), caps = capsNow(state);
  if (!isNum(m.cores) || !isNum(m.ram_available_gb)) return null;
  const free = Math.min(m.ram_available_gb - (obj(state.settings).ram_headroom_gb || 0), caps.max_ram_gb || Infinity);
  const cores = Math.min(BUILD.cpu_cores, m.cores);
  const n = Math.floor(Math.min(Math.min(m.cores, caps.max_cpu_cores || m.cores) / cores, free / BUILD.ram_gb));
  return { n: Math.max(0, Math.min(n, caps.max_mac_jobs || n)), cores, ram: BUILD.ram_gb };
}
