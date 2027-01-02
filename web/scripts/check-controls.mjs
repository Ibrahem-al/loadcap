// Fails if a job offers a button the coordinator would refuse, if the queue names the wrong job as the one in the way, or if text is too faint
// in the light theme. Renders the real JobControls.
import { readFileSync } from 'node:fs';
import { createServer } from 'vite';
import React, { createElement as h } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const say = console.error;
console.error = (...a) => { if (!String(a[0]).includes('useLayoutEffect does nothing on the server')) say(...a); };
const vite = await createServer({ root: new URL('..', import.meta.url).pathname, server: { middlewareMode: true, hmr: false, ws: false }, appType: 'custom', logLevel: 'error', optimizeDeps: { noDiscovery: true } });
let bad = 0;
try {
  const { Ctx, Words } = await vite.ssrLoadModule('/src/ui.jsx');
  const { AttentionList, buildBoard, DetailPanel, History, JobFlags, jobMetrics, PausedList, plainQueueReason, QueueBoard, RunningNow, sessionHue } = await vite.ssrLoadModule('/src/Board.jsx');
  const { default: Overview, JobsTable, sessionStatus } = await vite.ssrLoadModule('/src/Overview.jsx');
  const { Header } = await vite.ssrLoadModule('/src/App.jsx');
  const controls = await vite.ssrLoadModule('/src/controls.jsx');
  const { ControlsRoot, CpuCapField, JobControls, queueWhy, SessionControls } = controls;
  // the text of a part of the page, for the owner
  const markup = (part, props, state) => renderToStaticMarkup(h(Ctx.Provider, { value: { state, controls, now: 1000000, sessionsById: {}, tabsById: {}, jobsById: {} } }, h(ControlsRoot, { mock: true }, h(part, props))));
  const text = (...args) => markup(...args).replace(/<[^>]*>/g, ' ').replace(/\s+/g, ' ');
  const says = (part, props, state, ...words) => { const t = text(part, props, state); return words.map((w) => t.includes(w)); };
  // the names of its buttons, as a screen reader lists them
  const buttons = (job, props, state = {}, part = JobControls) => {
    const html = renderToStaticMarkup(h(Ctx.Provider, { value: { state } }, h(ControlsRoot, { mock: true }, h(part, { job, ...props }))));
    return [...html.matchAll(/<button([^>]*)>(.*?)<\/button>/g)].map((m) => (/aria-label="([^"]*)"/.exec(m[1]) || [])[1] || m[2].replace(/<[^>]*>/g, ''));
  };
  // a part as a browser has it, without one: draw() gives what it returns now, and its handlers can be called. (React's own hooks do nothing
  // after the first drawing here, so these few stand in for them.)
  const hooks = React.__SECRET_INTERNALS_DO_NOT_USE_OR_YOU_WILL_BE_FIRED.ReactCurrentDispatcher;
  const live = (part, props, context, useLayoutEffect = () => {}) => {
    const kept = [];
    return () => {
      let n = 0;
      const effects = [], keep = (first) => { const i = n++; if (!(i in kept)) kept[i] = first(); return i; };
      const useState = (v) => { const i = keep(() => (typeof v === 'function' ? v() : v)); return [kept[i], (x) => { kept[i] = typeof x === 'function' ? x(kept[i]) : x; }]; };
      const useEffect = (f, on = []) => { const i = keep(() => null); if (!kept[i] || on.some((x, k) => x !== kept[i][k])) { kept[i] = on; effects.push(f); } };
      const before = hooks.current;
      hooks.current = { useState, useEffect, useLayoutEffect, useRef: (v) => useState({ current: v })[0], useCallback: (f) => f, useContext: () => context };
      try { const out = part(props); effects.forEach((f) => f()); return out; } finally { hooks.current = before; }
    };
  };
  const find = (tree, is) => (Array.isArray(tree) ? tree : [tree]).flatMap((e) => (e && e.props ? [...(is(e) ? [e] : []), ...find(e.props.children, is)] : []));
  // what a field of the settings shows after somebody typed a value, and the coordinator refused it or took it
  const typed = async (field, value, saved) => {
    const panel = live(controls.SettingsPanel, {}, { state: { settings: { mac_gpu_slots: 1, public_site_url: '' } }, call: async () => (saved ? {} : null), toast: () => {} });
    let own = null;
    const input = () => {
      const e = find(panel(), (x) => x.props.label === field || x.props.type === field)[0];
      if (typeof e.type === 'function') own ||= live(e.type, e.props, {});
      return own ? find(own(), (x) => x.type === 'input')[0] : e;
    };
    input().props.onChange({ target: { value } });
    input().props.onBlur();
    await new Promise((r) => setTimeout(r));
    return input().props.value;
  };
  // the streams that a tab has open: at first, in the background (also after the watchdog has looked), and in front again
  const streams = async () => {
    const { useLocalData } = await vite.ssrLoadModule('/src/data.js');
    const open = new Set(), was = { ...globalThis }, now = Date.now;
    let seen, watchdog;
    const tab = { hidden: false, addEventListener: (_, f) => { seen = f; } };
    Object.assign(globalThis, { document: tab, window: { location: { search: '' } }, fetch: () => new Promise(() => {}), setInterval: (f) => { watchdog = f; },
      EventSource: class { constructor() { open.add(this); } addEventListener() {} close() { open.delete(this); } } });
    try {
      live(useLocalData)();
      const n = [open.size];
      tab.hidden = true; seen?.(); n.push(open.size);
      Date.now = () => now() + 60000; watchdog(); n.push(open.size);
      tab.hidden = false; seen?.(); return [...n, open.size];
    } finally { Date.now = now; Object.assign(globalThis, { document: undefined, window: undefined, EventSource: undefined, fetch: was.fetch, setInterval: was.setInterval }); }
  };
  // what "Pause all" asks
  const pauseAll = (jobs) => {
    let asked;
    globalThis.window = { confirm: (q) => { asked = q; } };
    try { find(live(controls.GlobalButtons, {}, { state: { jobs } })(), (x) => x.props.children === 'Pause all')[0].props.onClick(); } finally { delete globalThis.window; }
    return asked;
  };
  // a command with a process on record, as `loadcap run` reports it
  const job = { id: 'j_1', label: 'build', backend: 'mac', state: 'running', pid: 123, can_stop_after_save: false, runs_directly: false };
  const direct = { ...job, runs_directly: true };
  const more = 'More actions for build';      // (the ⋯ menu; without onDetails only "Stop & free RAM" can put it there)
  const onDetails = () => {};
  // what its ⋯ menu offers
  const menu = (j, props) => find(live(JobControls, { job: j, onDetails, ...props }, { state: {} })(), (x) => x.props.items).flatMap((x) => x.props.items.map((it) => it.label));
  const waitsNow = { ...job, pid: null }, usesMuch = { ...job, waiter_pid: 9, use: { asked_ram_gb: 4, used_ram_gb: 11.3, over_ram_gb: 12 } };
  // the first job in the queue is paused: it holds up nobody, and the second one is next
  const wait = (n, state) => ({ job: { id: `j_${n}`, label: `job ${n}`, backend: 'mac', state, reason: state === 'paused' ? 'user' : null },
    lease: { id: `l_${n}`, job_id: `j_${n}`, backend: 'mac', status: 'queued', position: n, reason: 'waiting' } });
  const waits = [wait(1, 'paused'), wait(2, 'running'), wait(3, 'running')];
  const state = { jobs: waits.map((w) => w.job), queue: waits.map((w) => w.lease), leases: waits.map((w) => w.lease) };
  const line = buildBoard(state).queue.mac;
  // one that waits for a slot (the coordinator says held_back): not next, and the one behind it is
  const slot = [wait(1, 'running'), wait(2, 'running'), wait(3, 'running')];
  Object.assign(slot[0].lease, { held_back: true, reason: "waiting for the slot db, held by 'a'" });
  const slotState = { ...state, jobs: slot.map((w) => w.job), queue: slot.map((w) => w.lease), leases: slot.map((w) => w.lease) };
  const many = Array.from({ length: 12 }, (_, i) => wait(i + 1, i === 2 ? 'paused' : 'running'));
  const manyState = { ...state, jobs: many.map((w) => w.job), queue: many.map((w) => w.lease), leases: many.map((w) => w.lease) };
  // A focused row goes away. Only a queue that hides that job may take focus, even if another queue comes first.
  const afterRemoval = async (id) => {
    const html = markup(QueueBoard, { board: buildBoard(manyState) }, manyState);
    const cleanup = [], focused = [];
    const row = live(JobControls, { job: { ...job, id } }, { state: {} }, (f) => cleanup.push(f()))();
    row.props.onFocus({ target: { matches: () => true } });
    const button = (name, ids) => ({ dataset: { hiddenJobs: ids }, focus: () => focused.push(name) });
    const expand = [button('other', 'j_100'), button('local', /data-hidden-jobs="([^"]*)"/.exec(html)?.[1])];
    const body = {};
    globalThis.document = { body, activeElement: body, querySelector: (s) => s === '.q-more' ? expand[0] : null,
      querySelectorAll: (s) => s === '.q-more' ? expand : [] };
    globalThis.CSS = { escape: String };
    try {
      cleanup.forEach((f) => f?.());
      await Promise.resolve();
      return focused;
    } finally { delete globalThis.document; delete globalThis.CSS; }
  };
  const slotLine = buildBoard(slotState).queue.mac, ctx = { state: slotState, jobsById: {}, sessionsById: {} };
  const onDisk = (reason) => { const q = slotState.queue.map((l) => ({ ...l, held_back: true, reason: `waiting for disk space: ${reason}` })); return { ...slotState, queue: q, leases: q }; };
  const full = onDisk("asked for 999 GB, but / has 500 GB in all: waiting can't help"), low = onDisk('3 GB free on /, 5 GB kept free'), both = onDisk("asked for 498 GB and 5 GB kept free, but / has 500 GB in all: waiting can't help");
  const build = { ...job, max_cpu: 2, max_cpu_problem: 'it sits in a terminal', max_ram: 2, max_ram_problem: 'its watcher was ended', step: 0, use: { asked_cpu_cores: 1, asked_ram_gb: 4, used_ram_gb: 11.3, over_ram_gb: 12 } };
  const runs = { jobs: [build], leases: [{ id: 'l_1', job_id: 'j_1', backend: 'mac', status: 'granted', granted_at: 700 }] };
  const waited = { ...runs, jobs: [{ ...build, waiter_pid: 9, created_at: 100, running_since: 100, started_at: 700 }], leases: [{ ...runs.leases[0], granted_at: 690 }] };
  const ended = { jobs: Array.from({ length: 12 }, (_, i) => ({ id: `e_${i}`, label: 'build', backend: 'mac', state: 'finished', ended_at: 900 - i })), jobs_left_out: 1300 };
  // paused by hand while another job waits for it, and one whose process is over
  const holds = { ...job, state: 'paused', reason: 'user', exited: 0, waiter_pid: 9, resume_cmd: 'make', paused: { since: 280, by: 'user', cpu_cores: 10, ram_gb: 2, slots: [], waiting: 1 } };
  const over = { ...holds, id: 'j_2', label: 'old', exited: 1, paused: null };
  const jobsOf = (...jobs) => ({ jobs, leases: [], queue: [], server: { relaunch: { allowed: false } } }), allowed = { server: { relaunch: { allowed: true } } };
  const page = (...jobs) => { const st = jobsOf(...jobs), board = buildBoard(st); return [AttentionList, PausedList].map((part) => text(part, { board }, st).trim()); };
  const quiet = page({ ...holds, paused: { ...holds.paused, waiting: 0 } }, over), blocked = page(holds, over), lone = page(over);
  const views = (st, view) => { const html = renderToStaticMarkup(h(Ctx.Provider, { value: { state: st, now: 1000, sessionsById: {}, tabsById: {}, jobsById: {} } }, h(Overview, { view }))); return ['computers', 'results'].filter((v) => html.includes(`id="vtab-${v}"`)); };
  // the light theme's grey and amber as text on its darkest ground (--panel-2; amber with its own tint over it): 4.5:1 or more (WCAG AA)
  const css = readFileSync(new URL('../src/styles.css', import.meta.url), 'utf8');
  const rgb = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
  const lum = (c) => c.map((v) => v / 255).map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4)).reduce((sum, v, i) => sum + v * [0.2126, 0.7152, 0.0722][i], 0);
  const light = [...css.matchAll(/:root(?:\[data-theme="light"\]|:not\(\[data-theme\]\)) \{[^}]*\}/g)].join('\n');
  const faint = ['dim', 'watch'].flatMap((name) => [...light.matchAll(new RegExp(`--${name}: (#[0-9a-f]{6});`, 'g'))].map((m) => rgb(m[1]))
    .filter((c) => (lum(rgb('#f1f3f6').map((v, i) => (name === 'watch' ? 0.92 * v + 0.08 * c[i] : v))) + 0.05) / (lum(c) + 0.05) < 4.5).map((c) => `${name} ${c}`));
  const eight = Array.from({ length: 8 }, (_, i) => ({ id: `s_${i}`, name: i < 7 ? 'codex in shop' : 'gemini', status: 'active', created_at: i, last_heartbeat: 1000000, task: i ? 'x' : 'go vet ./...', holding: i ? 'the GPU box' : 'go vet ./...' }));
  const sessionsLong = markup(Overview, { view: 'sessions' }, { sessions: [{ ...eight[7], task: 'run api::webhooks::retries/after_a_mismatch', holding: '' }] });
  const hues = eight.map((s) => sessionHue(s.id, eight)), sessionsView = text(Overview, { view: 'sessions' }, { sessions: eight, queue: [{ session_id: 's_0', job_id: 'j_1' }] });
  // jobs of today, whatever day it is where this runs (the page's clock stands at 1000 s)
  const day = new Date(1000000).setHours(0, 0, 0, 0) / 1000;
  const oneRun = { id: 'j_5', backend: 'mac', waiter_pid: 1, label: 'npm test', state: 'finished', end_reason: 'done', created_at: day + 10, ended_at: day + 40, wait_s: 0, run_s: 30 };
  const lateRun = { ...oneRun, id: 'j_6', wait_s: 120 }, doctors = ['test job 1', 'test job 2'].map((label) => ({ ...oneRun, id: label, label }));
  for (const [what, got, want] of [
    ['a paused job that another one waits for', [blocked[0].includes('Needs you'), blocked[0].includes('Paused by hand 12 min ago, keeps 10 cores and 2 GB. 1 job waits for it.'),
      blocked[0].includes('Nothing needs you'), blocked[1].includes('build')], [true, true, false, false]],
    ['...when nobody waits for it', [quiet[0], quiet[1].includes('build')], ['✓ Nothing is running or waiting. Nothing needs you now. 1 job stays paused until you resume it.', true]],
    ['Now after `loadcap doctor` alone, after a first job, and while one runs', [[doctors, {}], [[oneRun], {}], [[oneRun, build], { leases: [{ id: 'l_1', job_id: 'j_1', backend: 'mac', status: 'granted' }] }]]
      .map(([list, more]) => says(Overview, { view: 'now' }, { settings: {}, jobs: list, ...more }, 'No jobs yet', 'Nothing is running or waiting.', 'Today', 'Running now', 'Nothing paused')),
      [[true, false, false, false, false], [false, true, true, false, false], [false, false, true, true, false]]],
    ['what Today says: none waited, two waited, one waits now', [[oneRun], [oneRun, lateRun, { ...lateRun, id: 'j_7' }], [oneRun, { ...oneRun, id: 'j_8', state: 'running', wait_s: null, run_s: null }]]
      .map((list) => /Today (.*?\.) (?:Without|Ended|\d+ ended)/.exec(text(controls.Today, {}, { settings: {}, jobs: list }))?.[1]),
      ['1 job has started, and did not have to wait.', '2 of 3 jobs waited their turn, 4 min in all, the longest 2 min.', '1 job has started, and did not have to wait. 1 waits now.']],
    ['...and of a job that was cancelled while it waited', says(controls.Today, {}, { settings: {}, jobs: [{ ...oneRun, end_reason: 'cancelled', wait_s: null, run_s: null }] }, '1 of 1 job waited its turn, 30 s.', 'did not run, waited 30 s'), [true, true]],
    ['a job that asks for more disk space than there is', [text(AttentionList, { board: buildBoard(full) }, full), text(QueueBoard, { board: buildBoard(full) }, full)].map((t) => [t.includes('Asked for 999 GB, but / has 500 GB in all. Cancel it and ask for less disk space.'), t.includes('Nothing needs you'), t.includes('jobs that wait for you')]),
      [[true, false, false], [false, false, true]]],
    ['...and one that would fit if less was kept free', says(AttentionList, { board: buildBoard(both) }, both, 'Cancel it and ask for less disk space, or keep less free (in Limits).'), [true]],
    ['a long queue', says(QueueBoard, { board: buildBoard(manyState) }, manyState, 'job 9', 'job 10', 'Show 3 more', '11 waiting · 1 place kept'), [true, false, true, true]],
    ['a hidden job and one that has disappeared', [await afterRemoval('j_10'), await afterRemoval('j_99')], [['local'], []]],
    ['a short one', says(QueueBoard, { board: buildBoard(slotState) }, slotState, 'job 3', 'more in the queue'), [true, false]],
    ['a job that the memory guard is stopping, and one that is only paused', [true, false].map((exit_after_save) => { const st = { ...runs, jobs: [{ ...job, state: 'pausing', reason: 'guard', exit_after_save }] };
      return says(RunningNow, { board: buildBoard(st) }, st, 'Stopping…', 'Pausing…'); }), [[true, false], [false, true]]],
    ['the menu of a waiting job in Now', menu(waitsNow, { parts: ['pause', 'cancel'] }), ['Details', 'Pause']],
    ['...of a running one, and of one that uses far more memory than it asked for', [job, usesMuch].map((j) => menu(j)), [['Details', 'Limit this job', 'Stop & free RAM'], ['Limit this job', 'Details', 'Stop & free RAM']]],
    ['...and on Windows, where its memory limit stays as it is', find(live(JobControls, { job: usesMuch, onDetails }, { state: { limits: { job_ram: false } } })(), (x) => x.props.items)[0].props.items[0].label, 'Details'],
    ['...and what its tooltip promises there', [{}, { job_ram: false }].map((limits) => find(live(JobControls, { job: usesMuch, onDetails }, { state: { limits } })(), (x) => x.props.items)[0].props.items.find((i) => i.key === 'limit').title),
      ['The CPU cores and memory that it may use from now on', 'The CPU cores that it may use from now on']],
    ['...of a paused one, one that waits in All jobs, and one outside the queue', [{ ...job, state: 'paused' }, waitsNow, direct].map((j) => menu(j).includes('Limit this job')), [false, false, false]],
    ['jobs that wait for disk space', says(AttentionList, { board: buildBoard(low) }, low, '3 jobs wait for disk space: 3 GB free on /, 5 GB kept free. Free some space', 'Nothing needs you'), [true, false]],
    ['Computers and Results in the menu: only builds, a training, Colab, and builds with the address of Computers opened', [[runs], [{ ...runs, jobs: [{ ...build, step: 5 }] }], [{ ...runs, cloud: { colab: {} } }], [runs, 'computers']]
      .map(([st, view]) => views(st, view)), [[], ['computers', 'results'], ['computers', 'results'], ['computers']]],
    ['a stopped job', [lone[1].startsWith('Stopped'), lone[1].includes('Its process has ended: to repeat it, run the command again'), lone[1].includes('Resume')], [true, true, false]],
    ['...when it is the only one', text(PausedList, { board: buildBoard(jobsOf(holds)) }, jobsOf(holds)).includes('Nothing else is paused.'), true],
    ['the buttons of the first', buttons(holds, { parts: ['main', 'end'] }), ['Resume: build', 'Stop: build', more]],
    ['the buttons of a stopped one', buttons({ ...over, label: 'build' }), ['Remove: build']],
    ['...where loadcap may start it again', buttons({ ...over, label: 'build' }, {}, allowed), ['Resume: build', 'Cancel: build']],
    ['what a live CPU target counts: none yet, one for the computer, one for the jobs', [{}, { cpu_cap_pct: 50 }, { jobs_cap_pct: 50 }]
      .map((s) => says(CpuCapField, { s }, {}, 'The jobs together get at most this much')[0]), [true, false, true]],
    ['colours checked in the light theme, and the too faint ones', [light.match(/--(dim|watch): #/g)?.length, faint], [4, []]],
    ['a running build', says(RunningNow, { board: buildBoard(runs) }, runs, 'Uses 11.3 GB of memory, asked for 4', 'the guard stops such jobs first', 'The CPU limit is NOT held now: it sits in a terminal', 'The memory limit is NOT held now: its watcher was ended',
      'running 5 min', 'step 0', 'checkpoint', 'Kaggle'), [true, true, true, true, true, false, false, false]],
    ['a build and a queued one in All jobs', [runs, { ...runs, leases: [], queue: [{ id: 'l_1', job_id: 'j_1', backend: 'mac', status: 'queued', position: 1, created_at: 700 }] }]
      .map((s) => says(JobsTable, { jobs: [{ ...build, running_since: 700 }] }, s, 'running 5 min')[0]), [true, false]],
    ['how long a command runs that waited first', says(RunningNow, { board: buildBoard(waited) }, waited, 'running 5 min'), [true]],
    ['a command that failed and one that worked in All jobs: when it ended, and no progress', ['failed', 'done'].map((end_reason) => says(JobsTable, { jobs: [{ ...build, state: 'finished', end_reason, progress: 1, ended_at: 400 }] }, runs, '100%', 'ended 10 min ago')), [[false, true], [false, true]]],
    ['...and in their details, with one that failed and counted steps', [{ end_reason: 'failed' }, { end_reason: 'done' }, { end_reason: 'failed', step: 3 }].map((e) => says(DetailPanel, { sel: { job: 'j_1',
      row: { ...build, state: 'finished', progress: 1, ...e } }, close: () => {}, opener: {} }, runs, '100%')[0]), [false, true, true]],
    ['local details show the job id', says(controls.JobLocalDetails, { job: { id: 'j_42' } }, {}, 'Job id', 'j_42'), [true, true]],
    ['a session whose job waits, and one whose job runs', [[{ job_id: 'j_1' }], []].map((q) => sessionStatus({ id: 's', status: 'active' }, 0, [{ ...build, session_id: 's' }], q).label), ['Waiting · 1 job in the queue', 'Active · 1 job running']],
    ['how long a build runs that waited before, and one that was paused since', [{ running_since: 100, started_at: 700 }, { running_since: 880, started_at: 700 }]
      .map((t) => says(JobsTable, { jobs: [{ ...build, ...t }] }, runs, 'running 5 min', 'running 2 min')), [[true, false], [false, true]]],
    ['settings that were not saved, and one that was', [await typed('GPU jobs at once', '4', false), await typed('url', 'https://a.example', false), await typed('GPU jobs at once', '4', true)], [1, '', '4']],
    ['the settings and the fan limit in Computers, and what of them Windows refuses', [{}, { unsupported: { fan: 'no readings', strict: 'page file' } }].map((server) => {
      const st = { server, settings: {}, heat: { status: 'ok', level: 0 } };
      return [...says(controls.SettingsPanel, {}, st, 'Fan limit', 'Strict', 'when swap grows', 'free memory drops below what is kept free (in Queue totals). Swap'), ...says(controls.MacHeat, {}, { ...st, mac: { thermal: 'nominal' } }, 'Fan limit')]; }),
      [[true, true, true, false, true], [false, false, false, true, false]]],
    ['swap in Computers, and on Windows, where no growth of it counts', [{}, { unsupported: { strict: 'page file' } }].map((server) => says(Overview, { view: 'computers' }, { server, settings: { swap_growth_mb: 64 },
      mac: { swap_used_mb: 220, swap_total_mb: 2048 }, guard: { mode: 'growth', status: 'ok', reason: '', swap_baseline_mb: 220 } }, '284 MB guard limit', 'only growth above that counts', 'growth mode', 'goes by free memory, not by swap')),
      [[true, true, true, false], [false, false, false, true]]],
    ['...and in what the header says about the guard', [{}, { unsupported: { strict: 'page file' } }].map((server) => {
      const state = { server, mac: { swap_used_mb: 220 }, guard: { mode: 'growth', status: 'ok', reason: '' } };
      const html = renderToStaticMarkup(h(Ctx.Provider, { value: { state, jobsById: {} } }, h(ControlsRoot, { mock: true }, h(Header, { state, conn: 'connected', now: 1000000 }))));
      return ['mode: growth', 'when it grows too far', 'goes by free memory, not by swap'].map((w) => html.includes(w)); }), [[true, true, false], [false, false, true]]],
    ['the command of a session is said once', sessionsView.split('go vet ./...').length - 1, 1],
    ['...and something else that it holds is still named', sessionsView.includes('the GPU box'), true],
    ['sessions of one name have one colour, and another name another', [new Set(hues.slice(0, 7)).size, hues[7] !== hues[0]], [1, true]],
    ['what a session does breaks there too', sessionsLong.split('<wbr/>').length - 1, 5],
    ['a long name breaks after its separators', markup(Words, { children: 'run api::webhooks::retries/after_a_mismatch (ViT-B)' }, {}).split('<wbr/>').length - 1, 5],
    ['a tab in the background keeps no connection', await streams(), [1, 0, 0, 1]],
    ['the question of Pause all', pauseAll([job]), 'Pause all 1 running job? Training jobs save a checkpoint first. Commands stop where they are and keep their memory.'],
    ['its marks in a table', says(JobFlags, { job: build }, runs, 'Uses 11.3 GB of memory', 'CPU limit not held', 'Memory limit not held'), [true, true, true]],
    ['the history when older jobs are left out', says(History, { board: buildBoard(ended) }, ended, '1312 jobs', 'Showing 10 of 1312', 'Show 10 more'), [true, true, true]],
    ['what the first one waits for', ['CPU cores (5 of your cap of 6 asked for)', 'CPU cores (5 of 8 asked for)', 'RAM (3.0 of your cap of 4 GB asked for)'].map((r) => {
      const row = { ...slotLine[1], behind: null, lease: { ...slotLine[1].lease, cpu_cores: 2, ram_gb: 2, reason: `waiting for ${r}` } }; return queueWhy(row, 0, [row], ctx); }),
    ['Waiting for 2 CPU cores: 5 of your cap of 6 are asked for', "Waiting for 2 CPU cores: 5 of the computer's 8 are asked for", 'Waiting for 2.0 GB RAM: 3.0 GB of your 4 GB cap is asked for']],
    ['the queue behind a job that waits for a slot', slotLine.map((r, i) => queueWhy(r, i, slotLine, ctx) || plainQueueReason(r, i, slotLine, ctx)),
      ["Waiting for the slot db, held by 'a'. The jobs behind it may start before it", 'Waiting its turn', 'In line behind #2 “job 2”']],
    ['the queue behind a paused job', line.map((r, i) => (r.held ? 'held' : plainQueueReason(r, i, line, { state }))), ['held', 'Waiting its turn', 'In line behind #2 “job 2”']],
    ['in the queue', buttons(job), ['Pause: build', more, 'Cancel: build']],
    ['paused while it waits', buttons({ ...job, state: 'paused', reason: 'user', pid: null, exited: false }), ['Resume: build', 'Cancel: build']],
    ["whose numbers they are: a job without a label is not the training client's default run 'job'", ['j_1', 'j_2', 'j_3'].map((id) => jobMetrics({ metrics: {
      a: { run: 'job', name: 'loss', job_ids: ['j_1'], points: [[1, 1]] }, b: { run: 'nightly', name: 'loss', job_ids: [], points: [[1, 2]] } } },
    { id, label: id === 'j_3' ? 'the nightly run' : 'a job without a label' }).map((m) => m.run)), [['job'], [], ['nightly']]],
    ['a session', buttons(null, { session: { id: 's_1', name: 'shop' } }, {}, SessionControls).slice(-2), ['Pause its jobs: shop', 'More for shop']],
    ['outside the queue', buttons(direct), []],
    ['outside the queue, in the drawer', buttons(direct, { drawer: true }), []],
    ['outside the queue, with Details', buttons(direct, { onDetails }), [more]],
  ]) {
    if (JSON.stringify(got) !== JSON.stringify(want)) { console.error(`${what}: ${JSON.stringify(got)}, expected ${JSON.stringify(want)}`); bad++; }
  }
} finally {
  await vite.close();
}
console.log(bad ? `FAILED (${bad})` : 'OK: a job shows only the buttons that work for it, and what it waits for');
process.exit(bad ? 1 : 0);
