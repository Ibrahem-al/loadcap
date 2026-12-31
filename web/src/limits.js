// What limits jobs now, and why a job waits: pure functions on GET /state, for the owner's own page only (controls.jsx imports
// this, and the public build leaves that out). The rows and words are those of `loadcap limits` (loadcap/limits_cmd.py);
// tests/unit/test_dashboard_limits.py compares the two on the same state.
import { arr, isNum, obj, plural, ramAsked, ramLimit, ramRoom } from './format.js';

const txt = (x) => (typeof x === 'string' ? x : '');
const round1 = (x) => Math.round(x * 10) / 10;

export const CAPS = ['max_cpu_cores', 'max_ram_gb', 'max_mac_jobs'];
export const LIVE = ['cpu_cap_pct', 'jobs_cap_pct'];           // the live CPU target: there is one, of one of these two kinds
// What a new target counts at first. On a busy machine one for the whole computer nearly stops builds.
export const FIRST_KIND = 'jobs_cap_pct';
export const WHAT = { max_cpu_cores: 'CPU cores', max_ram_gb: 'Memory', max_mac_jobs: 'Jobs at once', ram_headroom_gb: 'Memory kept free',
  keep_disk_gb: 'Disk kept free', start_below_pct: 'New jobs start below', cpu_cap_pct: 'Live CPU target', jobs_cap_pct: 'Live CPU target, jobs only' };
const FREE = { ram_headroom_gb: 1, keep_disk_gb: 1 };           // these keep something free: a higher number is the stricter one
const inGb = (key) => /_gb$/.test(key);
export const amount = (key, v) => (!v && !FREE[key] ? 'no limit' : !v && key === 'keep_disk_gb' ? 'off'
  : key === 'max_ram_gb' ? ramLimit(v) : `${round1(v)}${inGb(key) ? ' GB' : /_pct$/.test(key) ? '%' : ''}`);

// ---- situations
export const SITUATIONS = { active: 'while you are at the computer', battery: 'on battery' };
export const HOURS = /^\d\d:\d\d-\d\d:\d\d$/;
export function whenWords(name) {
  return SITUATIONS[name] || (HOURS.test(name) ? `from ${name.split('-').join(' to ')}` : `when ${name}`);
}
export function capsWords(caps) {
  const c = obj(caps);
  return [c.max_cpu_cores ? plural(c.max_cpu_cores, 'CPU core') : null, c.max_ram_gb ? `${ramLimit(c.max_ram_gb)} of memory` : null,
    c.max_mac_jobs ? `${plural(c.max_mac_jobs, 'job')} at once` : null, c.cpu_cap_pct ? `live CPU target ${c.cpu_cap_pct}%` : null,
    c.jobs_cap_pct ? `live CPU target ${c.jobs_cap_pct}%, jobs only` : null].filter(Boolean).join(', ');
}

// ---- the table
const heldOf = (state) => arr(state.leases).filter((l) => l && l.status === 'granted' && l.backend === 'mac');
const waitingOf = (state) => arr(state.queue).filter((l) => l && l.backend === 'mac' && l.status !== 'granted');
const total = (list, f) => list.reduce((n, x) => n + (isNum(x[f]) ? x[f] : 0), 0);
const sum = (list, f) => round1(total(list, f));
// slots of a lease: {name: value or null}, or a list of names
export const slotNames = (l) => (Array.isArray(obj(l).slots) ? l.slots.filter((n) => typeof n === 'string') : Object.keys(obj(obj(l).slots)));

// The caps as they count now. An older coordinator doesn't say it: then the permanent ones.
export function capsNow(state) {
  const s = obj(state.settings), n = obj(obj(state.limits).now);
  return Object.fromEntries(CAPS.map((k) => [k, isNum(n[k]) ? n[k] : isNum(s[k]) ? s[k] : 0]));
}
// The live target of this kind as it counts now, in percent; 0: none
export function liveNow(state, key) {
  const n = obj(obj(state.limits).now)[key], c = obj(state.cpu_cap);
  return (isNum(n) ? n : key === 'cpu_cap_pct' ? c.limit_pct : obj(c.jobs).limit_pct) || 0;
}
// What is free on the volume of the home folder (an older coordinator doesn't say it: null)
export const diskFree = (state) => (isNum(obj(state.mac).disk_free_gb) ? `${state.mac.disk_free_gb} GB free` : null);
// Can the memory limit of this job be changed while it runs? (Only that of a command, and not on Windows)
export const canLimitRam = (state, job) => isCommand(job) && obj(state.limits).job_ram !== false;
export const keepIsDefault = (state) => obj(state.settings).ram_headroom_gb === obj(state.limits).default_headroom_gb;

export function limitRows(state) {
  const s = obj(state.settings), m = obj(state.mac), lim = obj(state.limits), now = capsNow(state), held = heldOf(state);
  const jobs = Object.fromEntries(arr(state.jobs).filter(Boolean).map((j) => [j.id, j]));
  const uses = held.map((l) => obj(obj(jobs[l.job_id]).use));
  const used = (f) => { const seen = uses.filter((u) => isNum(u[f])); return seen.length ? sum(seen, f) : null; };
  // `most`: what the machine itself allows. A cap above it changes nothing, so it isn't what limits
  const byRule = (key) => (obj(lim.by)[key] ? `your rule ${whenWords(lim.by[key])}${s[key] ? `; at all times ${amount(key, s[key])}` : ''}` : null);
  const cap = (key, more, most = null, otherwise = 'not set') => {
    const v = now[key] || null, over = v != null && most != null && v > most, rule = obj(lim.by)[key];
    const source = rule ? byRule(key) : over ? `${otherwise} (you set ${amount(key, v)})` : v ? 'set by you' : otherwise;
    return { key, what: WHAT[key], gb: inGb(key), limit: over || v == null ? most : v, source, rule: !!rule, used: null, ...more };
  };
  const room = ramRoom(m.ram_total_gb, s.ram_headroom_gb, now.max_ram_gb), ram = total(held, 'ram_gb');
  const rows = [
    cap('max_cpu_cores', { asked: sum(held, 'cpu_cores'), used: used('used_cpu_cores') }, isNum(m.cores) ? m.cores : null, 'all this machine has'),
    cap('max_ram_gb', { asked: ramAsked(ram, room ?? now.max_ram_gb, round1(ram)), used: used('used_ram_gb') },
      room, 'all but the memory kept free'),
    cap('max_mac_jobs', { asked: held.length }),
    { key: 'ram_headroom_gb', what: WHAT.ram_headroom_gb, gb: true, asked: null, used: null, limit: s.ram_headroom_gb, floor: true,
      usedWords: isNum(m.ram_available_gb) ? `${m.ram_available_gb.toFixed(1)} GB free` : null, source: keepIsDefault(state) ? 'default for this machine' : 'set by you' },
  ];
  const gpus = held.filter((l) => l.gpu).length;
  if (gpus || (isNum(s.mac_gpu_slots) && s.mac_gpu_slots !== 1)) {
    rows.push({ key: 'mac_gpu_slots', what: 'GPU jobs at once', asked: gpus, used: null, limit: s.mac_gpu_slots, source: s.mac_gpu_slots === 1 ? 'default' : 'set by you' });
  }
  const names = new Set([...held, ...waitingOf(state)].flatMap(slotNames));
  for (const n of [...names].sort()) {
    const c = obj(obj(s.slots)[n]);
    rows.push({ key: `slot:${n}`, what: `Slot ${n}`, asked: held.filter((l) => slotNames(l).includes(n)).length, used: null,
      limit: arr(c.values).length || c.places || 1, source: c.values || c.places ? 'set by you' : 'default' });
  }
  if (s.keep_disk_gb > 0) rows.push({ key: 'keep_disk_gb', what: WHAT.keep_disk_gb, gb: true, asked: null, used: null, limit: s.keep_disk_gb, floor: true,
    usedWords: diskFree(state), source: 'set by you' });
  // (only shown here: `loadcap limits --start-below` sets it)
  if (s.start_below_pct > 0) rows.push({ key: 'start_below_pct', what: WHAT.start_below_pct, pct: true, asked: null, used: obj(state.cpu_cap).others_pct ?? null,
    limit: s.start_below_pct, source: 'set by you' });
  for (const key of LIVE) {
    const v = liveNow(state, key), use = key === 'cpu_cap_pct' ? m.cpu_pct : obj(obj(state.cpu_cap).jobs).used_pct;
    if (v > 0) rows.push({ key, what: WHAT[key], pct: true, asked: null, used: isNum(use) ? Math.round(use) : null, limit: v, source: byRule(key) || 'set by you', rule: !!byRule(key) });
  }
  const rpm = obj(state.heat).limit_rpm;
  if (rpm > 0) {
    const fans = arr(m.fans).filter((f) => f && isNum(f.rpm)).map((f) => f.rpm);
    rows.push({ key: 'fan_limit', what: 'Fan speed', rpm: true, asked: null, used: fans.length ? Math.max(...fans) : null, limit: rpm,
      source: fans.length ? 'set by you' : 'set by you; no effect without fan readings' });
  }
  return rows.map((r) => ({ ...r, full: !r.floor && isNum(r.asked) && isNum(r.limit) && r.asked >= r.limit }));
}

// What the live CPU targets do now, in the words of `loadcap cap`; also one that is off while jobs are still slowed
export function liveWords(state) {
  const both = obj(state.cpu_cap), out = [];
  for (const [key, c] of [['cpu_cap_pct', both], ['jobs_cap_pct', obj(both.jobs)]]) {
    if (liveNow(state, key) > 0) { if (txt(c.action)) out.push(`Live CPU target now: ${c.action}.`); }
    else if (c.active) out.push(`${WHAT[key]}: off, but jobs are still slowed.`);
  }
  if (liveNow(state, 'cpu_cap_pct') > 0 && both.others_pct >= liveNow(state, 'cpu_cap_pct')) out.push('To give the jobs a share of their own, let the target count loadcap\u2019s jobs only.');
  return out;
}

// Why a job runs slower than it could, in the sense of `loadcap status` (job_words.slowed); null: it isn't slowed
export function slowedWords(job, state) {
  const j = obj(job), t = isNum(j.throttle) ? Math.round(j.throttle) : 0;
  if (t <= 0 || j.state === 'finished') return null;
  return (obj(obj(state).heat).level || 0) >= t ? { short: `Slowed (fans) · level ${t}`, long: 'Slowed to keep the fans under your limit' }
    : { short: 'Slowed (CPU target)', long: 'Slowed for your live CPU target. The Limits card in Now says how much' };
}

// "limits_locked" in config.json, in the words of `loadcap limits`; null: not locked
export function lockWords(state) {
  const l = obj(state.limits);
  return l.locked ? `Locked in config.json${l.lock_problem ? ` (${l.lock_problem})` : ''}: they can be made stricter, not looser.` : null;
}

// What keeps every new job waiting now, whatever its size
export function nothingStarts(state) {
  const out = [], g = obj(state.guard);
  if (obj(obj(state.settings).backends).mac === false) out.push('local jobs are switched off in the settings');
  if (g.status === 'tripped') out.push(`the memory guard is active${g.reason ? `: ${g.reason}` : ''}`);
  if (obj(state.heat).status === 'over') out.push('the fans are over your limit');
  return out;
}

// What keeps jobs waiting and may not go away by itself, for the top of Now: sentences. Disk space as in `loadcap status` (run_wait.DISK_TIP)
export function waitNotes(state) {
  const disk = waitingOf(state).map((l) => txt(l.reason)).filter((r) => /^waiting for disk space: (?!.*waiting can't help$)/.test(r)).map((r) => r.slice(24));
  const once = (list) => [...new Map(list.map((r) => [r.replace(/^\S+ [GM]B free /, ''), r])).values()];     // (what is free changes between two looks)
  const why = once(disk).length === 1 ? once(disk) : once(disk.map((r) => r.split(',')[0]));
  return [...nothingStarts(state).map((w) => `Nothing new starts now: ${w}.`),
    disk.length ? `${disk.length === 1 ? '1 job waits' : `${disk.length} jobs wait`} for disk space: ${why.join(' and ')}. Free some space: it may not come back by itself. \u201cloadcap disk\u201d shows what takes most.` : null].filter(Boolean);
}

// ---- why a job waits
const NEEDS = [
  ['jobs', /^(?:one (?:Mac )?job at a time|at most \d+ (?:Mac )?jobs? at a time)/],
  ['cpu_cores', /^waiting for CPU cores/],
  ['ram_gb', /^(?:waiting for RAM|would leave -?[\d.]+ GB free)/],
  ['gpu', /GPU is in use by another session$/],
];
// Which jobs hold what lease l waits for: only those whose end gives some of it back, the largest first
export function holdersOf(l, state) {
  const need = (NEEDS.find(([, re]) => re.test(txt(obj(l).reason))) || [])[0];
  if (!need) return [];
  const has = (g) => (need === 'jobs' ? 1 : need === 'gpu' ? (g.gpu ? 1 : 0) : g[need] || 0);
  return heldOf(state).filter((g) => has(g) > 0).sort((a, b) => has(b) - has(a))
    .map((g) => ({ lease: g, amount: need === 'cpu_cores' ? plural(round1(g.cpu_cores), 'core') : need === 'ram_gb' ? `${round1(g.ram_gb)} GB` : null }));
}

// ---- paused and stopped jobs, in the words of `loadcap status` (run_wait.paused_parts, job_words.after_stop)
export function agoWords(s) {
  const t = Math.max(0, Math.floor(s));
  if (t < 60) return `${t} s`;
  if (t < 3600) return `${Math.floor(t / 60)} min`;
  return t < 86400 ? `${Math.floor(t / 3600)} h ${Math.floor((t % 3600) / 60)} min` : `${Math.floor(t / 86400)} d ${Math.floor((t % 86400) / 3600)} h`;
}
const PAUSED_BY = { user: ' by hand', heat: ' by the fan limit', sleep: ' for the computer\u2019s sleep', guard: ' by the memory guard' };
const listed = (p) => (p.length > 1 ? `${p.slice(0, -1).join(', ')} and ${p[p.length - 1]}` : p[0]);
// "10 cores and 2 GB": what a paused job keeps from the others. p: jobs[].paused
export function keepsWords(p) {
  const slots = arr(p.slots);
  return listed([p.cpu_cores ? plural(round1(p.cpu_cores), 'core') : null, p.ram_gb ? `${round1(p.ram_gb)} GB` : null,
    slots.length ? `the slot${slots.length === 1 ? '' : 's'} ${slots.join(', ')}` : null].filter(Boolean)) || '';
}
// now: in milliseconds, as everywhere on the page
export function pausedWords(p, now) {
  const keeps = keepsWords(p);
  return `Paused${PAUSED_BY[p.by] || ''}${p.since ? ` ${agoWords(now / 1000 - p.since)} ago` : ''}${keeps ? `, keeps ${keeps}` : ''}${p.by === 'heat' || p.by === 'sleep' ? ', goes on by itself' : ''}.`
    + (p.waiting ? ` ${p.waiting === 1 ? '1 job waits' : `${p.waiting} jobs wait`} for it.` : '');
}
const neverStarted = (j) => j.waiter_pid != null && !j.pid && j.run_s == null && !j.runs_directly && !j.relaunches;
export const isCommand = (j) => obj(j).waiter_pid != null;      // of `loadcap run`: nobody is left who could start it again
// Can Resume start this stopped job again? A command only by the coordinator, if the user has allowed that in config.json; the
// agent session of any other job is asked to.
export function canStartAgain(j, state) {
  return !isCommand(j) || (obj(obj(obj(state).server).relaunch).allowed === true && !!j.resume_cmd);
}
export function stoppedWords(j, state) {
  const again = canStartAgain(j, state);
  if (neverStarted(j)) return again ? 'Never started. Resume starts it' : 'Never started: run the command again';
  return again ? `Its process has ended. Resume ${isCommand(j) ? 'starts it again' : 'has it started again'}` : 'Its process has ended: to repeat it, run the command again';
}

// ---- one job
// Far more than asked: the coordinator says so (core/real_use.py), here and in `loadcap status` and `loadcap top`
export function overUse(use) {
  const u = obj(use), out = [];
  if (u.over_cpu_cores > 0) out.push({ what: 'cores', short: `Uses about ${plural(u.over_cpu_cores, 'core')}, asked for ${round1(u.asked_cpu_cores)}`, flag: `--cpu ${u.over_cpu_cores}` });
  if (u.over_ram_gb > 0) out.push({ what: 'memory', short: `Uses ${round1(u.used_ram_gb)} GB of memory, asked for ${round1(u.asked_ram_gb)}`, flag: `--ram ${u.over_ram_gb}` });
  return out;
}
// What the owner has to know about a job that runs, in the words of `loadcap status` and `loadcap run`: [{key, short, long}]
export function jobNotes(job, state) {
  const j = obj(job), u = obj(j.use), out = [];
  if (j.state === 'finished') return out;
  if (j.max_cpu && txt(j.max_cpu_problem)) out.push({ key: 'cpu', short: 'CPU limit not held', long: `The CPU limit is NOT held now: ${j.max_cpu_problem}` });
  if (j.max_ram && txt(j.max_ram_problem)) out.push({ key: 'max_ram', short: 'Memory limit not held', long: `The memory limit is NOT held now: ${j.max_ram_problem}` });
  // (core/unwaited.py)
  if (j.unwaited === 'run_gone') out.push({ key: 'alone', short: 'Nobody gets its result', long: 'Its loadcap run is gone, so nobody gets its result. Cancel ends it' });
  if (j.unwaited === 'agent_gone') out.push({ key: 'alone', short: 'Its agent has ended', long: 'The agent that started it has ended. If nobody needs it, Cancel ends it' });
  // (the guard's own rule, core/over_use.py: over_ram_gb, and a sixteenth of the machine's memory more than asked)
  const much = Math.max(1, (obj(obj(state).mac).ram_total_gb || 0) / 16);
  if (u.over_ram_gb > 0 && u.used_ram_gb >= (u.asked_ram_gb || 0) + much) out.push({ key: 'ram', short: null, long: 'When memory runs short, the guard stops such jobs first' });
  return out;
}
export function sizeWords(cores, ram) {
  return [isNum(cores) ? plural(round1(cores), 'core') : null, isNum(ram) ? `${round1(ram)} GB` : null].filter(Boolean).join(', ');
}
// {asked, used, limit}: words, or null for what isn't known or says nothing new
export function useWords(job) {
  const j = obj(job), u = obj(j.use);
  if (!isNum(u.asked_cpu_cores)) return null;
  const pos = (v) => (isNum(v) && v > 0 ? v : null);
  return { asked: sizeWords(u.asked_cpu_cores, u.asked_ram_gb), used: sizeWords(u.used_cpu_cores, u.used_ram_gb) || null,
    limit: sizeWords(pos(j.max_cpu), pos(j.max_ram)) || null };
}

// ---- changing a limit
// The waiting jobs that a permanent limit would refuse for good. (A size that loadcap guessed is cut to the limit instead.)
export function wouldRefuse(state, patch) {
  const s = { ...obj(state.settings), ...patch }, total = obj(state.mac).ram_total_gb;
  if (patch.ram_headroom_gb === null) s.ram_headroom_gb = obj(state.limits).default_headroom_gb;
  const most = Math.min(s.max_ram_gb || Infinity, isNum(total) ? total - s.ram_headroom_gb : Infinity);
  return waitingOf(state).filter((l) => {
    const guessed = txt(l.guessed).split(',');
    return (s.max_cpu_cores && l.cpu_cores > s.max_cpu_cores && !guessed.includes('cpu_cores')) || (l.ram_gb > most && !guessed.includes('ram_gb'));
  });
}
// The settings that bring back what counted before `patch` (rule: the situation it was for, or null)
export function undoPatch(before, patch, rule = null) {
  const s = obj(before.settings);
  if (rule) {
    const old = obj(s.limit_rules)[rule];
    return { limit_rules: { [rule]: old ? Object.fromEntries([...CAPS, ...LIVE].map((k) => [k, old[k] || 0])) : null } };
  }
  return Object.fromEntries(Object.keys(patch).map((k) => [k, k === 'ram_headroom_gb' && keepIsDefault(before) ? null : s[k] ?? 0]));
}
// What to tell after a change: what counts now and where it comes from, and what the user may not expect
export function changeWords(before, after, patch, rule = null) {
  const b = limitRows(before), a = limitRows(after), s = obj(after.settings), out = [];
  const show = (r, k) => (r && r.limit != null ? amount(r.key, r.limit) : r || LIVE.includes(k) ? 'no limit' : 'off');
  const keys = rule ? [...CAPS, ...LIVE].filter((k) => obj(obj(before.settings).limit_rules)[rule]?.[k] || obj(obj(s.limit_rules)[rule])[k]) : Object.keys(patch);
  if (rule) {
    const r = arr(obj(after.limits).rules).find((x) => x && x.when === rule);
    out.push(r ? `Rule ${whenWords(rule)}: ${capsWords(r.caps)}. ${r.in_force ? 'In force' : r.in_force === false ? 'Not now' : 'Not in force'}: ${r.why}.` : `Rule ${whenWords(rule)}: removed.`);
  }
  for (const k of keys) {
    const x = a.find((r) => r.key === k), was = b.find((r) => r.key === k);
    // (a rule that isn't in force now changes nothing yet)
    if (!rule || !patch || show(x, k) !== show(was, k)) out.push(`${WHAT[k]}: ${show(x, k)} now in force${x ? ` (${x.source})` : ''}${show(x, k) === show(was, k) ? '' : `, was ${show(was, k)}`}.`);
    const mine = obj(obj(s.limit_rules)[rule])[k];
    // (a target for the whole computer holds the jobs under it too)
    const always = k === 'jobs_cap_pct' ? Math.min(...LIVE.map((x) => s[x] || Infinity)) : s[k];
    if (rule && mine && always && mine >= always) out.push(`This rule limits nothing further for ${WHAT[k]}: your limit at all times is ${amount(k, always)}, and the smallest one counts.`);
  }
  const target = obj(rule ? obj(s.limit_rules)[rule] : s);
  if (patch && keys.includes('jobs_cap_pct') && target.jobs_cap_pct) out.push(`${rule ? 'While it lasts, the' : 'The'} jobs together get at most ${target.jobs_cap_pct}% of the computer, whatever your other programs use. Jobs that run already are slowed too.`);
  if (patch && keys.includes('cpu_cap_pct') && target.cpu_cap_pct) out.push(`While ${rule ? 'it lasts and ' : ''}the whole computer uses more than ${target.cpu_cap_pct}%, loadcap slows its jobs, also those that run already.`);
  const over = a.filter((r) => keys.includes(r.key) && CAPS.includes(r.key) && r.limit != null && r.asked > r.limit);
  if (over.length) out.push('Running jobs are over it now. They run on; new jobs wait until enough of them have ended.');
  const refused = arr(after.leases).filter((l) => l && l.status === 'refused' && waitingOf(before).some((w) => w.id === l.id));
  if (refused.length) out.push(`Refused, as ${refused.length === 1 ? 'it' : 'they'} can never start now: ${refused.map((l) => leaseLabel(after, l)).join(', ')}.`);
  return out;
}
export function leaseLabel(state, l) {
  const j = arr(state.jobs).find((x) => x && x.id === l.job_id);
  return `“${txt(j && j.label) || 'a job'}”`;
}
