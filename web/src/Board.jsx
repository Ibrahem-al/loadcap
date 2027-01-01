// The board on the Overview: Running now (a lane per computer), the Queue, Paused, Needs you, History, and a job's details.
// Both builds use it: nothing in here may name a local-only setting or a control. Local extras come in through `controls` (controls.jsx).
import { Fragment, createContext, useContext, useEffect, useMemo, useRef, useState } from 'react';
import {
  ago, ageSec, arr, checkpointTone, dropPrefix, duration, END_REASON, END_WORDS, endReason, gb, holdText, isNum, jobStateText, jobTone, metricSummary, metricText, num, obj, PAUSE_REASON,
  plural, priorityText, progressPct, QUOTA_LOW, ramAsked, ramOf, ramRoom, SLEEP_CLOUD, upper, whyPaused,
} from './format.js';
import { Boundary, Card, Empty, Keep, keepTabIn, Meter, MoreText, Pill, Progress, Seps, TOUCH, useApp, usePhone, Words } from './ui.jsx';
import { goTo, viewHref } from './nav.js';
import { SmallMultiples } from './charts.jsx';

export const LANES = ['mac', 'colab', 'kaggle'];
const LANE_NAME = { mac: 'Computer', colab: 'Colab', kaggle: 'Kaggle' };
const laneName = (b) => LANE_NAME[b] || (typeof b === 'string' && b) || 'Unknown';
const inWords = (b) => (b === 'mac' ? 'the computer' : laneName(b));         // in a sentence
const queueName = (b) => `${b === 'mac' ? 'local' : laneName(b)} queue`;
// another job's name inside a sentence, as short as `loadcap status` has it (run_wait.plain)
export const short = (s) => (s.length > 40 ? `${s.slice(0, 37).trimEnd()}...` : s);
export const txt = (x) => (typeof x === 'string' ? x : isNum(x) ? String(x) : '');
export const shortNum = (v) => (isNum(v) ? String(+(+v).toFixed(v < 10 ? 1 : 0)) : '–');

// ---------------------------------------------------------------- who / what / where
export function sessionOf(ctx, id) { return id != null ? ctx.sessionsById[id] : null; }
export function sessionName(ctx, id) {
  const s = sessionOf(ctx, id);
  return txt(s && s.name) || txt(id) || '';
}
// A colour per session (6 hues, defined for dark and light in styles.css) from a hash of its id, so it is
// the same in the local and the public build and doesn't shift when other sessions come and go.
function hashHue(s) {
  let h = 0x811c9dc5;                                // FNV-1a, then a final mix so similar ids spread out
  for (let i = 0; i < s.length; i++) { h ^= s.charCodeAt(i); h = Math.imul(h, 0x01000193) >>> 0; }
  h ^= h >>> 16; h = Math.imul(h, 0x45d9f3b) >>> 0; h ^= h >>> 16;
  return (h >>> 0) % 6;
}
// Two names never share a hue while there are free ones: oldest first, each gets its hashed hue or the next free one, so the colours are the same in both builds.
// Sessions of one name share theirs: every `loadcap run` is a session of its own, and "codex in shop" is one agent to the reader.
const HUES = new WeakMap();
function hueMap(sessions) {
  const list = arr(sessions);
  if (HUES.has(list)) return HUES.get(list);
  const m = new Map();
  const used = new Set(), named = new Map();
  [...list].filter((x) => x && x.id != null).sort((a, b) => (a.created_at ?? 0) - (b.created_at ?? 0) || String(a.id).localeCompare(String(b.id))).forEach((x) => {
    const name = txt(x.name) || txt(x.id);
    let h = named.get(name);
    if (h === undefined) {
      h = hashHue(name);
      if (used.size < 6) while (used.has(h)) h = (h + 1) % 6;
      used.add(h); named.set(name, h);
    }
    m.set(txt(x.id), h);
  });
  if (Array.isArray(sessions)) HUES.set(sessions, m);
  return m;
}
export function sessionHue(id, sessions = null) {
  const s = txt(id);
  if (!s) return -1;
  const m = sessions ? hueMap(sessions) : null;
  return m && m.has(s) ? m.get(s) : hashHue(s);
}
export function SessionTag({ id }) {
  const ctx = useApp();
  const name = sessionName(ctx, id);
  if (!name) return null;
  return <span className={`sess sess-c${sessionHue(id, ctx.state && ctx.state.sessions)}`}><span className="sess-dot" aria-hidden="true" />{name}</span>;
}

// "Computer", "Colab · Tesla T4", "Kaggle · Tesla P100": where it runs (or will), GPU type when reported.
export function whereText(state, backend) {
  const name = laneName(backend);
  const c = obj(obj(state.cloud)[backend]);
  const gpu = backend !== 'mac' && txt(c.gpu);
  return gpu ? `${name} · ${gpu}` : name;
}
export function WhereChip({ backend, queued, plain = false }) {
  const { state } = useApp();
  // plain: muted text next to the state pill (job cards, queue/paused/history rows); boxed chip in the drawer
  // each part of the machine name stays whole; a line may only break at the "·"
  const parts = whereText(state, backend).split(' · ');
  return <span className={`${plain ? 'where-plain' : 'where'} where-${LANE_NAME[backend] ? backend : 'other'}`}><span className="where-k">{queued ? 'Will run on: ' : 'On: '}</span><b>{parts.map((p, i) => <Fragment key={i}>{i > 0 && ' '}<span className="nw">{p}{i < parts.length - 1 && ' ·'}</span></Fragment>)}</b></span>;
}

// One plain line saying what a job is: its label, which session it is from and that session's task, and its tab.
export function describe(ctx, job, lease) {
  const sid = (job && job.session_id) ?? (lease && lease.session_id);
  const s = sessionOf(ctx, sid);
  const label = txt(job && job.label) || (lease ? `Resource request from ${sessionName(ctx, sid) || 'a session'}` : txt(job && job.id));
  const tab = job && job.tab_id != null ? ctx.tabsById[job.tab_id] : null;
  const task = txt(s && s.task);
  return {
    label,
    sid,
    session: sessionName(ctx, sid) || txt(lease && lease.session_name),
    task: task.trim() === label.trim() ? '' : task,        // (a session of `loadcap run` has the command as its task)
    tab: txt(tab && tab.title),
    tabId: tab ? job.tab_id : null,
  };
}
// one line of provenance ("● session · tab link"), then the description clamped to 2 lines with an
// inline text toggle "more" / "less" (never an ellipsis without a way to read the rest). clamp 0 = in full.
export function WhatLine({ d, clamp = 2, where = null }) {
  const ctx = useApp();
  if (!d.session && !d.task && !d.tab && !where) return null;
  const tabHref = d.tabId != null ? `#tab=${encodeURIComponent(d.tabId)}` : null;
  return (
    <div className="what">
      {(d.session || d.tab || where) && (
        <p className="what-prov">
          {/* desktop running card: "On: Computer · ● session · tab" on one line (the phone card keeps the machine by its pill) */}
          {where && <span className="what-where"><WhereChip backend={where} plain />{(d.session || d.tab) && <span className="what-sep" aria-hidden="true">·</span>}</span>}
          {d.session && (sessionName(ctx, d.sid) ? <SessionTag id={d.sid} /> : <b>{d.session}</b>)}
          {d.session && d.tab && <span className="what-sep" aria-hidden="true">·</span>}
          {d.tab && (tabHref
            ? <a className="tab-link what-tab" href={tabHref} title={`Open the tab “${d.tab}”`}>{d.tab}</a>
            : <span className="what-tab">{d.tab}</span>)}
        </p>
      )}
      {d.task && (clamp
        ? <MoreText className="what-desc" lines={clamp} what="description"><Keep>{d.task}</Keep></MoreText>
        : <p className="what-desc"><Keep>{d.task}</Keep></p>)}
    </div>
  );
}

export function leaseWants(l) { return leaseParts(l).join(' · '); }
const sizeParts = (l) => [l.cpu_cores, l.ram_gb].filter((x) => isNum(x) && x > 0).length;      // how many of them are cores and RAM
export function leaseParts(l) {
  if (!l) return [];
  const p = [];
  if (isNum(l.cpu_cores) && l.cpu_cores > 0) p.push(plural(+num(l.cpu_cores) || l.cpu_cores, 'core'));
  if (isNum(l.ram_gb) && l.ram_gb > 0) p.push(`${gb(l.ram_gb)} RAM`);
  if (l.gpu === true || l.gpu === 1) p.push(isNum(l.vram_gb) && l.vram_gb > 0 ? `GPU (${gb(l.vram_gb)})` : 'GPU');
  // (never in a snapshot: slots, {name: value} or names, and the disk space it asked for)
  if (!import.meta.env.VITE_PUBLIC && l.slots) p.push(...(Array.isArray(l.slots) ? l.slots : Object.keys(l.slots)).map((n) => `slot ${n}`));
  if (!import.meta.env.VITE_PUBLIC && isNum(l.disk_gb) && l.disk_gb > 0) p.push(`${gb(l.disk_gb)} disk`);
  // est_minutes is the estimate of the whole run that somebody gave with the request: say so
  if (isNum(l.est_minutes) && l.est_minutes > 0) p.push(`est. ${duration(l.est_minutes * 60)} run`);
  return p;
}
// "Stop after next save" requested (stop_after_save; older coordinators send stop_after_epoch only).
export const stopArmed = (job) => !!job && (job.stop_after_save === true || job.stop_after_epoch === true);
const STOP_PILL_TITLE = 'Right after its next save it stops, frees its CPU and RAM, and waits paused; Resume relaunches it from that save';
export const WarnIcon = () => (
  <svg className="mods-icon" width="12" height="12" viewBox="0 0 12 12" aria-hidden="true"><path d="M6 1v4M6 7.5v.01M1.5 10.5h9L6 1.5z" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" /></svg>
);

// What changes how a job runs, as small pills under its title, the same on every card, row and drawer: amber for a warning, neutral for "Stops after next save".
export function jobFlags(job, now, controls, state) {
  if (!job || job.state === 'finished') return [];
  const out = [];
  // "Stops after next save" shows in read-only views too (when the snapshot carries it); the fan slow-down stays local:
  // fan, heat and throttle data are never shown publicly (the public-snapshot privacy rule)
  const heat = controls && controls.heatText ? controls.heatText(job, state) : null;
  // passive status (the coordinator is already handling it): a neutral pill with a small amber mark, not an amber pill
  if (heat) out.push({ kind: 'warn', tone: 'passive', text: heat, title: controls.heatTitle(job, state) });
  if (controls && controls.jobMarks) for (const m of controls.jobMarks(job, state)) out.push({ kind: 'warn', tone: 'warning', ...m });
  const ck = checkpointTone(job, now);
  if (ck) out.push({ kind: 'warn', tone: ck.tone, text: ck.label, title: isNum(job.last_checkpoint_at) ? `Last checkpoint saved ${ago(job.last_checkpoint_at, now)}` : 'No checkpoint yet' });
  if (stopArmed(job)) out.push({ kind: 'info', tone: 'neutral', text: 'Stops after next save', title: STOP_PILL_TITLE });
  return out;
}
const StopIcon = () => <svg className="jf-icon" width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><rect x="2" y="2" width="6" height="6" rx="1" fill="currentColor" /></svg>;
export function JobFlags({ job, className = '' }) {
  const { now, controls, state } = useApp();
  const f = jobFlags(job, now, controls, state);
  if (!f.length) return null;
  return (
    <div className={`job-flags ${className}`}>
      {f.map((x) => (
        <span key={x.text} className={`pill pill-${x.tone} flag-pill flag-${x.kind}`} title={x.title}>
          {x.kind === 'warn' ? <WarnIcon /> : <StopIcon />}{x.text}
        </span>
      ))}
    </div>
  );
}

// what paused a job, as a small leading icon on a NEUTRAL pill: person = you, moon = Mac sleep, memory chip = the memory
// guard, fan = heat, hourglass = quota. Amber is kept for "you must act" (Needs relaunch, the Needs you count).
const CAUSE_PATH = {
  user: <><circle cx="6" cy="3.8" r="2.1" /><path d="M1.8 10.6c.3-2.2 2-3.6 4.2-3.6s3.9 1.4 4.2 3.6" /></>,
  sleep: <path d="M9.8 7.6A4.3 4.3 0 0 1 4.4 2.2a4.3 4.3 0 1 0 5.4 5.4z" />,
  guard: <><rect x="3" y="3" width="6" height="6" rx="1" /><path d="M5 1v2M7 1v2M5 9v2M7 9v2M1 5h2M1 7h2M9 5h2M9 7h2" /></>,
  heat: <><circle cx="6" cy="6" r="1.1" /><path d="M6 4.9C5 3 5.4 1.3 6.8 1.2c1.5-.1 1.6 2-0.3 3.9M7.1 6.4c2.1.1 3.5 1.1 3 2.4-.5 1.4-2.5.8-3.4-1.6M5 6.7c-1.1 1.8-2.7 2.6-3.6 1.6-.9-1.1.6-2.6 3.2-2.4" /></>,
  quota: <path d="M3 1.4h6M3 10.6h6M3.6 1.4c0 2.6 4.8 2.6 4.8 4.6S3.6 8 3.6 10.6M8.4 1.4c0 2.6-4.8 2.6-4.8 4.6s4.8 2 4.8 4.6" />,
  other: <path d="M4.3 2.5v7M7.7 2.5v7" />,
};
export const causeOf = (j) => { const r = txt(j && j.reason); return CAUSE_PATH[r] ? r : 'other'; };
export function CauseIcon({ cause }) {
  return <svg className={`cause-icon cause-${cause}`} width="12" height="12" viewBox="0 0 12 12" aria-hidden="true" fill="none" stroke="currentColor" strokeWidth="1.25" strokeLinecap="round" strokeLinejoin="round">{CAUSE_PATH[cause] || CAUSE_PATH.other}</svg>;
}
// the cause in short words ("Paused · heat"); its title and the drawer's Why have the full ones, the line under it how the job resumes
const PILL_WORD = { sleep: 'sleep', guard: 'memory guard', quota: 'quota' };
// A paused job whose process has ended: only its entry is left. `loadcap status` calls it stopped too (job_words.kind). The same goes
// for a command whose Resume found nobody to start it again. (Never in a snapshot; a cloud job is paused by ending it.)
export function isStopped(j, state = null) {
  if (import.meta.env.VITE_PUBLIC || !j || j.backend !== 'mac') return false;
  return (j.state === 'paused' && !!(j.exited || j.released))
    || (j.state === 'needs_relaunch' && j.waiter_pid != null && !(state && obj(obj(state.server).relaunch).allowed));
}
// A paused job without whose end another one can't start: that needs the user, unless it goes on by itself.
// A job that waits for more disk space than there is in all (run_wait.NEVER): no other job's end helps it.
const NEVER_RE = /: waiting can't help$/;
const holdsUp = (j) => !import.meta.env.VITE_PUBLIC && j.state === 'paused' && !!j.paused && j.paused.waiting > 0 && j.paused.by !== 'heat' && j.paused.by !== 'sleep';
export function pausedWord(j, controls) {
  const r = txt(j && j.reason);
  if (r === 'user') return controls ? 'you' : 'owner';
  if (r === 'heat') return controls ? 'heat' : 'cool-down';
  return PILL_WORD[r] || null;
}
export function PausedPill({ job }) {
  const { controls, state } = useApp();
  if (isStopped(job, state)) return <Pill tone="neutral" title={txt(job.reason) === 'guard' ? 'Stopped by the memory guard' : 'Stopped'}>{txt(job.reason) === 'guard' ? 'Stopped · memory guard' : 'Stopped'}</Pill>;
  const by = pausedBy(job, controls);
  const w = pausedWord(job, controls);
  const cause = causeOf(job);
  // read-only heat: the neutral sentence (no fans or heat on the public page)
  const title = !controls && txt(job.reason) === 'heat' ? PAUSE_REASON.heat : by ? `Paused by ${by}` : 'Paused';
  return <span className={`pill pill-neutral pill-cause pill-paused`} title={title}><CauseIcon cause={cause} />{w ? `Paused · ${w}` : 'Paused'}</span>;
}
// "#2 in local queue" (the Paused line's rank, All jobs, tab Jobs)
export function rankText(pl) { return pl ? `#${pl.pos} in ${queueName(pl.backend)}` : null; }
export function ResumeLine({ how, rank }) {
  // Seps: a wrapped line never starts or ends with the "·"
  return <span className="seps"><Seps><b className="c-how">{how}</b>{rank ? <span className="c-rank">{rank}</span> : null}</Seps></span>;
}
// a pause that ends by itself (heat; Mac sleep while the Mac sleeps) gets a quiet "Resume now" that says what it overrides;
// a guard pause a quiet "Resume" (the guard protects the Mac's memory); a pause by you keeps the normal Resume
export function autoResumeWhen(j, state) {
  const r = txt(j && j.reason);
  if (!j || j.state !== 'paused') return null;
  if (r === 'heat') return 'the computer has cooled down';
  if (r === 'sleep' && !macAwake(state)) return 'the computer wakes';
  return null;
}

// ---------------------------------------------------------------- classification
const WAITING_RE = /^waiting for resources/i;
const CONFIRM_RE = /^confirm the old run has stopped/i;
const DETACHED_RE = /^detached:/i;
const COULD_NOT_RE = /^could not relaunch/i;
export const waitingResume = (j) => j.state === 'resuming' && WAITING_RE.test(txt(j.reason));
// a job's progress bar is coloured by its state: running = accent, needs you = amber, paused / held / queued = slate,
// finished = muted (capacity meters are not job bars)
export function barTone(j) {
  if (!j) return 'run';
  if (j.state === 'finished') return 'done';
  if (j.state === 'needs_relaunch') return 'needs';
  if (j.state === 'paused' || j.state === 'queued' || waitingResume(j)) return 'held';
  return 'run';
}

// Every live job lands in exactly one of running / queue / paused / attention; finished ones in history. A queued lease is a queue row whatever its job's
// state (a paused job can hold a place). A resuming job without a queued lease gets a row after them: relaunch_tick admits it only after the lease queue.
export function buildBoard(state) {
  const jobs = arr(state.jobs).filter((j) => j && typeof j === 'object' && j.id != null);
  const byId = Object.fromEntries(jobs.map((j) => [j.id, j]));
  const leases = arr(state.leases).filter((l) => l && typeof l === 'object');
  const granted = leases.filter((l) => l.status === 'granted');
  const flags = arr(state.flags).filter((f) => f && typeof f === 'object');
  const sessions = Object.fromEntries(arr(state.sessions).filter((s) => s && s.id != null).map((s) => [s.id, s]));
  const prio = (sid) => { const p = sessions[sid] && sessions[sid].priority; return isNum(p) ? p : 2; };

  const qrows = arr(state.queue).filter((l) => l && typeof l === 'object' && l.status !== 'granted')
    .map((l, i) => ({ l, i })).sort((a, b) => (isNum(a.l.position) && isNum(b.l.position) ? a.l.position - b.l.position : a.i - b.i))
    .map(({ l }) => l);
  const queuedJob = new Set(qrows.map((l) => l.job_id).filter((x) => x != null));
  const never = new Map(import.meta.env.VITE_PUBLIC ? [] : qrows.filter((l) => l.job_id != null && NEVER_RE.test(txt(l.reason))).map((l) => [l.job_id, l]));
  const queue = Object.fromEntries(LANES.map((b) => [b, []]));
  const other = [];
  const lane = (b) => queue[b] || other;
  for (const l of qrows) {
    lane(l.backend).push({ key: `l:${l.id}`, lease: l, job: l.job_id != null ? byId[l.job_id] || null : null, backend: l.backend,
      priority: isNum(l.priority) ? l.priority : prio(l.session_id), since: isNum(l.created_at) ? l.created_at : null });
  }
  const resumers = jobs.filter((j) => waitingResume(j) && !queuedJob.has(j.id))
    .sort((a, b) => prio(a.session_id) - prio(b.session_id) || (a.created_at ?? 0) - (b.created_at ?? 0));
  for (const j of resumers) {
    lane(j.backend).push({ key: `j:${j.id}`, lease: null, job: j, backend: j.backend, priority: prio(j.session_id),
      since: isNum(j.updated_at) ? j.updated_at : null, resume: true });
  }

  const running = Object.fromEntries(LANES.map((b) => [b, []]));
  const paused = [];
  const stopped = [];
  const attention = [];
  const history = [];
  const unconfirmed = new Map();
  for (const f of flags) if (f.rule === 'unconfirmed' && f.job_id != null) unconfirmed.set(f.job_id, f);
  for (const j of jobs) {
    const r = txt(j.reason);
    if (j.state === 'finished') { history.push(j); continue; }
    const why = holdText(r) ? 'hold' : CONFIRM_RE.test(r) ? 'confirm' : DETACHED_RE.test(r) ? 'detached'
      : j.state === 'needs_relaunch' ? 'relaunch' : unconfirmed.has(j.id) ? 'unconfirmed' : holdsUp(j) ? 'blocks' : never.has(j.id) ? 'never' : null;
    if (isStopped(j, state) && (!why || why === 'relaunch') && !queuedJob.has(j.id)) { stopped.push(j); continue; }
    if (why) { attention.push({ job: j, why, flag: unconfirmed.get(j.id) || null, lease: never.get(j.id) || null }); continue; }
    // a paused job lives in Paused even when it keeps a place in a queue (the queue shows a placeholder)
    if (j.state === 'paused') { paused.push(j); continue; }
    if (queuedJob.has(j.id) || waitingResume(j)) continue;
    if (j.state === 'running' || j.state === 'pausing' || j.state === 'resuming') (running[j.backend] || (running[j.backend] = [])).push(j);
  }
  // only rows that will start by themselves are full queue rows. A row whose job is paused, or waits for
  // the user in Needs you, is "held": it keeps its position (#n counts every row) but is shown as a muted placeholder.
  const attnIds = new Set(attention.map((a) => a.job.id));
  const place = new Map();
  for (const g of [...LANES.map((b) => queue[b]), other]) {
    let first = null;           // the first row that holds up those after it. The coordinator says which ones hold up nobody
    // (held_back, only on the owner's page): paused, or waiting for a slot, for disk space or for the end of a rule
    g.forEach((row, i) => {
      row.pos = i + 1;
      row.aside = !!(row.lease && row.lease.held_back);
      row.behind = row.aside ? null : first;
      if (!first && !row.aside && !(row.job && row.job.state === 'paused')) first = row;
      row.needs = !!row.job && attnIds.has(row.job.id);
      row.held = !!row.job && (row.job.state === 'paused' || row.needs);
      if (row.job) place.set(row.job.id, { pos: i + 1, backend: row.backend, row, idx: i, group: g });
    });
  }
  // granted leases whose job is not on a running card: a slot held by a paused job, or by a session
  const runningIds = new Set(Object.values(running).flat().map((j) => j.id));
  const held = Object.fromEntries(LANES.map((b) => [b, []]));
  for (const l of granted) if (!(l.job_id != null && runningIds.has(l.job_id)) && held[l.backend]) held[l.backend].push(l);
  history.sort((a, b) => (endedAt(b) ?? 0) - (endedAt(a) ?? 0));
  // Paused in one order everywhere (Now, All jobs, tab Jobs): most recently paused first
  paused.sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
  // a paused job that keeps a queue place comes first, by its rank (#1 before #2; lanes in Mac, Colab, Kaggle order),
  // then the rest in the order above (most recently paused first). Now, All jobs and tab Jobs all read this order.
  const rankKey = (j) => { const pl = place.get(j.id); return pl ? [0, Math.max(0, LANES.indexOf(pl.backend)), pl.pos] : [1, 0, 0]; };
  paused.sort((a, b) => { const x = rankKey(a), y = rankKey(b); return x[0] - y[0] || x[1] - y[1] || x[2] - y[2]; });
  stopped.sort((a, b) => (b.updated_at ?? 0) - (a.updated_at ?? 0));
  const rowsOf = [...Object.values(queue), other];
  const waiting = rowsOf.reduce((n, q) => n + q.filter((r) => !r.held).length, 0);     // will start by themselves
  const heldN = rowsOf.reduce((n, q) => n + q.filter((r) => r.held).length, 0);
  return { running, held, queue, other, paused, stopped, attention, history, granted, byId, waiting, heldN, place };
}

// ---------------------------------------------------------------- one bucket per job
// In this order: Needs you > Running > Queued (a queued lease or a place in a queue) > Paused > Finished. The same in Now, the header, All jobs and the drawer.
export function heldLine(j, where, controls, state = null) {
  if (!j || j.state !== 'paused') return null;
  const r = txt(j.reason);
  if (r === 'user') return { tone: 'neutral', text: controls ? `Held: you paused it · starts when you resume and ${where} is free` : `Held: paused by the owner · starts once resumed and ${where} is free` };
  if (r === 'guard') return { tone: 'neutral', text: 'Held: paused (swap/RAM guard) · the memory guard is watching swap' };
  if (r === 'quota') return { tone: 'neutral', text: 'Held: paused (out of quota) · starts when quota is back' };
  if (r === 'sleep') return { tone: 'neutral', text: macAwake(state) ? `Held: paused (sleep) · the computer is awake, starts once ${controls ? 'you resume' : 'resumed'} and ${where} is free` : 'Held: paused (sleep) · starts when the computer wakes' };
  if (r === 'heat') return { tone: 'neutral', text: (!import.meta.env.VITE_PUBLIC && controls) ? 'Held: paused (fans over your limit) · starts when the computer has cooled down' : 'Held: paused (cool-down) · starts when the computer has cooled down' };
  return { tone: 'neutral', text: 'Held: paused' };
}
// is the Mac awake now (the coordinator's server.mac_awake, else the newest sleep/wake event)?
export function macAwake(state) {
  const sv = obj(state && state.server);
  if (typeof sv.mac_awake === 'boolean') return sv.mac_awake;
  const e = arr(state && state.events).filter((x) => x && /\b(went to sleep|woke up)\b/i.test(txt(x.msg))).sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0))[0];
  return !!e && /woke up/i.test(txt(e.msg));
}
export function jobBucket(board, j, controls, state = null, now = Date.now()) {
  if (!j) return null;
  if (j.state === 'finished') return { key: 'finished', label: jobStateText(j), tone: jobTone(j) };
  const a = board.attention.find((x) => x.job.id === j.id);
  if (a) {
    const at = attentionText(a, controls, now);
    // `state` is the job's own state label ("Needs relaunch"), which the drawer shows like every other place
    return { key: 'needs', label: controls ? 'Needs you' : 'Needs owner', state: ATTN[a.why], tone: 'watch', blocker: { tone: 'watch', text: dropPrefix(at, ATTN[a.why]) } };
  }
  if (Object.values(board.running).some((l) => l.some((x) => x.id === j.id))) return { key: 'running', label: jobStateText(j), tone: jobTone(j) };
  if (board.stopped.some((x) => x.id === j.id)) return { key: 'stopped', label: 'Stopped', tone: 'neutral', place: null, rank: null };
  const pl = board.place && board.place.get(j.id);
  // a paused job is in Paused; its queue place is a note ("Keeps its place: #1 in the local queue")
  if (board.paused.some((x) => x.id === j.id)) return { key: 'paused', label: 'Paused', tone: jobTone(j), place: pl ? placeText(pl) : null, rank: rankText(pl) };
  if (pl && !pl.row.held) {
    const where = inWords(pl.backend);
    return { key: 'queued', label: `Queued #${pl.pos}`, tone: 'neutral', pos: pl.pos, row: pl.row, idx: pl.idx, group: pl.group, blocker: heldLine(j, where, controls, state) };
  }
  return { key: 'other', label: jobStateText(j), tone: jobTone(j) };
}
// "Keeps its place: #1 in the local queue" (the Paused row's sub-line, All jobs, the drawer)
export function placeText(pl) { return `Keeps its place: #${pl.pos} in the ${queueName(pl.backend)}`; }
// the header counts, by bucket (no job is counted twice)
export function bucketCounts(board) {
  return {
    running: Object.values(board.running).reduce((n, l) => n + l.length, 0),
    needs: board.attention.length,
    queued: board.waiting,
    held: board.heldN || 0,           // places kept by paused / needs-you jobs ("Queued 0 · 2 held")
    paused: board.paused.length,
  };
}

// ---------------------------------------------------------------- speed and ETA
// The coordinator sends no rate: it comes from the steps of the last 10 min, or else from the job's own step / compute_s.
const samples = new Map();
function noteProgress(j) {
  if (!isNum(j.step) || !isNum(j.last_progress_at)) return;
  let a = samples.get(j.id);
  if (!a) { a = []; samples.set(j.id, a); }
  const last = a[a.length - 1];
  if (last && j.step < last.step) a.length = 0;               // restarted from a checkpoint
  if (!last || j.last_progress_at > last.t || j.step < last.step) a.push({ t: j.last_progress_at, step: j.step });
  while (a.length > 2 && a[0].t < j.last_progress_at - 600) a.shift();
  if (a.length > 60) a.splice(0, a.length - 60);
}
export function speedOf(j) {
  const a = samples.get(j.id);
  if (a && a.length >= 2) {
    const f = a[0], l = a[a.length - 1];
    if (l.t - f.t >= 10 && l.step > f.step) return { rate: (l.step - f.step) / (l.t - f.t), basis: `its speed over the last ${duration(l.t - f.t)}` };
  }
  if (isNum(j.compute_s) && j.compute_s >= 60 && isNum(j.step) && j.step > 0) return { rate: j.step / j.compute_s, basis: 'its average speed so far' };
  return null;
}
export function etaText(j) {
  if (j.state !== 'running' || !isNum(j.total_steps) || !isNum(j.step) || j.total_steps <= j.step) return null;
  const s = speedOf(j);
  if (!s || !(s.rate > 0)) return null;
  return { text: `about ${duration((j.total_steps - j.step) / s.rate)} left`, title: `Estimated from ${s.basis} (${num(+(s.rate.toFixed(s.rate < 10 ? 2 : 0)))} steps/s)` };
}
const progressOf = (j) => (isNum(j.progress) ? j.progress : isNum(j.step) && isNum(j.total_steps) && j.total_steps > 0 ? j.step / j.total_steps : null);
// Does it count steps or save checkpoints? A build or a test does neither, and "step 0" would say nothing about it.
export const hasSteps = (j) => j.step > 0 || j.total_steps > 0 || isNum(j.epoch) || isNum(j.last_checkpoint_at);
function stepText(j) {
  if (!isNum(j.step) || !hasSteps(j)) return null;
  return isNum(j.total_steps) && j.total_steps > 0 ? `step ${num(j.step)} of ${num(j.total_steps)}` : `step ${num(j.step)}`;
}
// When this run started: running_since (local), else when its lease was granted, else nothing. For a `loadcap run` that waited
// in the queue, running_since is when it got in line; started_at is its command's start (a Resume since then is later).
export function runningSince(j, lease) {
  if (isNum(j.started_at)) return Math.max(j.started_at, j.running_since || 0);
  if (isNum(j.running_since) && j.waiter_pid == null) return j.running_since;
  if (lease && isNum(lease.granted_at)) return lease.granted_at;
  return null;
}

// ---------------------------------------------------------------- queue reasons (public-safe)
// Only the generic words of the public snapshot are recognised here, anything else becomes "waiting its turn": a local reason never shows in the read-only
// build. The local build asks controls.queueWhy first.
export function plainQueueReason(row, idx, group, ctx) {
  const r = txt(row.lease && row.lease.reason).trim();
  const l = row.lease || {};
  const head = row.behind;
  // a relaunch waiting for resources is not in the lease line: it starts once the requests above it are served
  if (row.resume) return `Waiting for resources before it is started again${head && !group[idx - 1].resume ? ', after the requests above' : ''}`;
  if (head) return `In line behind #${head.pos} “${short(describe(ctx, head.job, head.lease).label)}”`;
  let m;
  if (/^waiting for (kaggle|colab) quota$/i.test(r)) return `Waiting for ${r.slice(12)}`;
  if ((m = /^swap\/RAM guard is active(?::\s*(.*))?$/i.exec(r))) return `Swap/RAM guard active${m[1] ? `: ${m[1]}` : ''}: local jobs wait until memory is free`;
  if ((m = /^waiting for CPU cores \(([\d.]+) of (\d+) (in use|asked for)\)$/.exec(r))) return `Waiting for ${isNum(l.cpu_cores) ? plural(l.cpu_cores, 'CPU core') : 'CPU cores'}: ${m[1]} of the computer's ${m[2]} are ${m[3]}`;
  if ((m = /^would leave (-?[\d.]+) GB free, under the ([\d.]+) GB headroom$/.exec(r))) return `Waiting for ${isNum(l.ram_gb) ? `${gb(l.ram_gb)} RAM` : 'RAM'}: only ${m[1]} GB would be left free (${m[2]} GB is kept spare)`;
  if (/^(?:Mac|the) GPU is in use by another session$/.test(r)) return 'Waiting for the GPU: another job is using it';
  if ((m = /^Kaggle weekly GPU quota too low \(([\d.]+) h left/.exec(r))) return `Waiting for Kaggle GPU quota: ${m[1]} h left this week${isNum(l.est_minutes) ? `, it needs about ${duration(l.est_minutes * 60)}` : ''}`;
  if ((m = /^no (Colab|Kaggle) GPU is reported/.exec(r))) return `Waiting for a ${m[1]} GPU: none is available right now`;
  if ((m = /^all reported (Colab|Kaggle) GPUs are leased$/.exec(r))) return `Waiting for a ${m[1]} GPU: all of them are in use`;
  if ((m = /^(mac|colab|kaggle) is switched off$/.exec(r))) return m[1] === 'mac' ? 'Local jobs are switched off' : `${laneName(m[1])} is switched off`;
  if (r === 'waiting behind an earlier request') return 'In line behind an earlier request';
  return 'Waiting its turn';
}

// ---------------------------------------------------------------- detail panel
const DetailCtx = createContext(null);
export const useDetail = () => useContext(DetailCtx) || { open: () => {} };
export function DetailProvider({ children }) {
  const [sel, setSel] = useState(null);
  const opener = useRef(null);           // focus goes back here on close (WebKit doesn't focus clicked buttons)
  const value = useMemo(() => ({ sel, open: (x, el) => { opener.current = el || null; setSel(x); }, close: () => setSel(null) }), [sel]);
  return <DetailCtx.Provider value={value}>{children}{sel && <Boundary label="Job details"><DetailPanel sel={sel} close={value.close} opener={opener} /></Boundary>}</DetailCtx.Provider>;
}
// Click anywhere on a card/row (not on its own buttons or links) opens the details.
export function openProps(open, sel) {
  return {
    onClick: (e) => { if (!e.target.closest('button, a, select, input, textarea, label')) open(sel, e.currentTarget.querySelector('.job-open')); },
  };
}
export function OpenBtn({ sel, children }) {
  const { open } = useDetail();
  return <button type="button" className="job-open" data-job={sel.job} onClick={(e) => open(sel, e.currentTarget)} aria-haspopup="dialog"><Words>{children}</Words></button>;
}

// A paused job can also appear at its slot or queue position. Only the row in Paused has Resume.
export function jobFocusTarget(id) {
  const title = `[data-job="${CSS.escape(id)}"]`;
  return document.querySelector(`#sec-paused ${title}`) || document.querySelector(title);
}

// metric series that belong to a job: those with numbers from it. Where nobody said which job they are from: same tab (or none)
// and a run name that appears in the job's label
export function jobMetrics(state, j) {
  const label = txt(j.label).toLowerCase();
  return Object.values(obj(state.metrics)).filter((m) => m && typeof m === 'object' && arr(m.points).length && (arr(m.job_ids).length
    ? m.job_ids.includes(j.id)
    : txt(m.run).length >= 3 && label.includes(txt(m.run).toLowerCase()) && (m.tab_id == null || j.tab_id == null || m.tab_id === j.tab_id)));
}
// Events about a job: by job_id, else by its quoted label (a public page of an older version has no job_id), and those of its session that name its label, or
// its computer when it is that session's only unfinished job there.
export function jobEvents(state, j, n = 6) {
  const label = txt(j.label);
  const low = label.toLowerCase();
  const onlyThere = !!LANE_NAME[j.backend] && arr(state.jobs).filter((x) => x && x.session_id === j.session_id && x.backend === j.backend && x.state !== 'finished').length === 1
    && j.state !== 'finished';
  const names = (e) => {
    if (j.session_id == null || e.session_id !== j.session_id) return false;
    if (isNum(j.created_at) && isNum(e.created_at) && e.created_at < j.created_at) return false;
    const m = txt(e.msg).toLowerCase();
    return (low && m.includes(low)) || (onlyThere && new RegExp(`\\b${j.backend}\\b`).test(m));
  };
  return arr(state.events).filter((e) => e && typeof e === 'object' && (e.job_id != null ? e.job_id === j.id
    : (label && txt(e.msg).includes(`'${label}'`)) || names(e))).slice(0, n);
}

// Where a job or lease sits in the queue and why it waits (the drawer's long form of a queue row)
function queuePlace(ctx, j, lease) {
  const board = buildBoard(ctx.state);
  for (const group of [...LANES.map((b) => board.queue[b]), board.other]) {
    const idx = group.findIndex((r) => (j && r.job && r.job.id === j.id) || (lease && r.lease && r.lease.id === lease.id));
    if (idx < 0) continue;
    const row = group[idx];
    const why = (ctx.controls && ctx.controls.queueWhy && ctx.controls.queueWhy(row, idx, group, ctx)) || plainQueueReason(row, idx, group, ctx);
    const held = !!(row.job && row.job.state === 'paused' && txt(row.job.reason) === 'user');
    return { row, idx, why, held, where: inWords(row.backend) };
  }
  return null;
}

export function DetailPanel({ sel, close, opener }) {
  const ctx = useApp();
  const { state, now, controls } = ctx;
  const ref = useRef(null);
  useEffect(() => {
    const prev = opener.current;
    ref.current?.querySelector('.drawer-close')?.focus();
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      if (e.key === 'Tab') keepTabIn(e, ref.current);
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      if (prev?.isConnected) prev.focus();
      else if (sel.job != null && document.activeElement === document.body) jobFocusTarget(sel.job)?.focus();
    };
  }, [close, opener, sel.job]);
  const j = sel.job != null ? ctx.jobsById[sel.job] || sel.row || null : null;       // (row: an older job that isn't in the state)
  // opened from a placeholder, a Paused / Needs-you row or a card, the drawer still finds the job's queued lease,
  // so "Asked for" and "Waiting since" show for a job that keeps a queue place
  const lease = sel.lease != null ? arr(state.queue).concat(arr(state.leases)).find((l) => l && l.id === sel.lease)
    : j ? arr(state.queue).find((l) => l && l.job_id === j.id && l.status !== 'granted') || null : null;
  const jl = j && arr(state.leases).find((l) => l && l.job_id === j.id && l.status === 'granted');
  const d = describe(ctx, j, lease);
  const backend = (j && j.backend) || (lease && lease.backend);
  const s = j && sessionOf(ctx, j.session_id);
  // (what a paused job keeps and who waits for it, or that a stopped one has ended, says more than who paused it)
  const why = j && ((controls && (controls.heatPauseText(j) || controls.restWords(j, state, now))) || ownerWords(whyPaused(j), controls));
  const since = j && runningSince(j, jl);
  const metrics = j ? jobMetrics(state, j).slice(0, 4) : [];
  // the job's whole event list, newest first: 20, then "Show older"
  const events = j ? jobEvents(state, j, 500).sort((a, b) => (b.created_at ?? 0) - (a.created_at ?? 0)) : [];
  const [evN, setEvN] = useState(20);
  const ck = j && checkpointTone(j, now);
  const eta = j && etaText(j);
  const rows = [];
  const kv = (k, v) => { if (v != null && v !== '' && v !== false) rows.push([k, v]); };
  if (j) {
    // the same bucket label as Now, the header and All jobs; the job's own state is in Why / While paused
    const bk = jobBucket(buildBoard(state), j, controls, state, now);
    // a paused job's pill names its cause (icon + word); the modifiers are the JobFlags pills right under it
    kv('State', <div className="drawer-state">{bk.key === 'paused' || bk.key === 'stopped' ? <PausedPill job={j} /> : <Pill tone={bk.tone}>{bk.state || bk.label}</Pill>}<JobFlags job={j} /></div>);
    kv('Waiting for', bk.blocker && bk.key === 'queued' ? <span className={`held-why tone-${bk.blocker.tone}`}>{bk.blocker.text.replace(/^Held: /, '')}</span> : null);   // not "Held" (a third meaning)
    kv('Why', why || null);
    kv('Started by', s ? <span className="seps"><Seps><SessionTag id={j.session_id} />{isNum(s.priority) ? priorityText(s.priority) : null}</Seps></span> : null);
    kv('Created', isNum(j.created_at) ? ago(j.created_at, now) : null);
    const at = j.state === 'finished' ? endedAt(j) : j.updated_at;
    kv(j.state !== 'finished' ? 'Last update' : j.end_reason === 'unknown' ? 'Found ended' : 'Ended', isNum(at) ? ago(at, now) : null);
    kv('Waited', isNum(j.wait_s) && j.wait_s >= 1 ? `${duration(j.wait_s)}${controls && txt(j.waited_for) ? `, for ${j.waited_for}` : ''}` : null);
    kv('Ran for', j.state === 'finished' && isNum(j.run_s) && !(j.compute_s > 0) ? ranText(j.run_s) : null);
    kv('Running for', since && j.state === 'running' && bk.key === 'running' ? duration(ageSec(since, now)) : null);
    kv('Compute time', isNum(j.compute_s) && j.compute_s > 0 ? duration(j.compute_s) : null);
    kv('Progress', stepText(j) ? <span className="seps"><Seps>{stepText(j)}{isNum(j.epoch) ? `epoch ${num(j.epoch)}` : null}{eta ? <span title={eta.title}>{eta.text}</span> : null}</Seps></span> : null);
    kv('Last checkpoint', isNum(j.last_checkpoint_at) ? <span className={ck ? `tone-${ck.tone}` : undefined}>{`saved ${ago(j.last_checkpoint_at, now)}`}</span> : hasSteps(j) ? 'not yet' : null);
    // the owner sees asked, used and limit next to each other; what else the lease holds stays in Resources
    const use = !import.meta.env.VITE_PUBLIC && controls ? controls.useRows(j, state) : null;
    if (use) for (const [k, v] of use) kv(k, v);
    if (use) kv('Also holds', jl && leaseParts(jl).length > sizeParts(jl) ? <span className="seps"><Seps>{leaseParts(jl).slice(sizeParts(jl))}</Seps></span> : null);
    else kv('Resources', jl && leaseWants(jl) ? <span className="seps"><Seps>{leaseParts(jl)}</Seps></span> : null);
    kv('Held since', jl && isNum(jl.granted_at) && j.state !== 'finished' ? ago(jl.granted_at, now) : null);
  }
  if (lease && lease.status === 'granted' && !j) {                    // a slot held by a session, no job
    kv('Holds', leaseWants(lease) ? <span className="seps"><Seps>{leaseParts(lease)}</Seps></span> : null);
    kv('Held since', isNum(lease.granted_at) ? ago(lease.granted_at, now) : null);
  }
  if (lease && lease.status !== 'granted') {
    kv('Asked for', leaseWants(lease) ? <span className="seps"><Seps>{leaseParts(lease)}</Seps></span> : null);
    kv('Waiting since', isNum(lease.created_at) ? ago(lease.created_at, now) : null);
  }
  // the queue rows are one line, so the long explanations live here
  const q = queuePlace(ctx, j, lease);
  if (q) {
    kv('Place in line', `#${q.idx + 1} in the ${queueName(q.row.backend)}${q.row.held ? (q.row.needs ? ', kept while it waits for you' : ', kept while paused') : ''}`);
    kv('Why it waits', q.held ? null : q.why);
    if (q.held) kv('While paused', (!import.meta.env.VITE_PUBLIC && controls) ? `It keeps its place but won't start while paused. Resume it and it starts when ${q.where} is free.` : `Paused by the owner. It starts when ${q.where} is free after it is resumed.`);
  }
  return (
    <div className="drawer-wrap" onMouseDown={(e) => { if (e.target === e.currentTarget) close(); }}>
      <aside className="drawer" role="dialog" aria-modal="true" aria-labelledby="drawer-title" ref={ref}>
        <header className="drawer-head">
          <div className="drawer-titles">
            <h2 id="drawer-title">{d.label}</h2>
            <WhatLine d={d} clamp={0} />
            {backend && <div className="drawer-chips"><WhereChip backend={backend} queued={!j || j.state !== 'finished' && !!lease && lease.status !== 'granted'} /></div>}
          </div>
          <button type="button" className="btn drawer-close" onClick={close} aria-label="Close details">Close</button>
        </header>
        {!j && !lease ? <Empty>This job is no longer in the current state.</Empty> : (
          <>
            {j && isNum(progressOf(j)) && (j.state !== 'finished' || j.end_reason === 'done' || hasSteps(j)) && <Progress value={progressOf(j)} tone={barTone(j)} />}
            <dl className="drawer-kv">
              {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd>{v}</dd></div>)}
            </dl>
            {controls && j && <Boundary label="Local details" inline><controls.JobLocalDetails job={j} /></Boundary>}
            {metrics.length > 0 && (
              <section className="drawer-sec">
                <h3>Training curves</h3>
                <Boundary label="Chart" inline>
                  <SmallMultiples height={150} series={metrics.map((m) => ({ name: txt(m.name) || 'metric', source: m.source, points: arr(m.points) }))} xLabel="step" />
                </Boundary>
              </section>
            )}
            <section className="drawer-sec">
              <h3>Recent events</h3>
              {events.length ? (
                <>
                  {/* a fixed muted time column (desktop 88 px), a muted top line on a phone */}
                  <ul className="drawer-events ev-list">
                    {events.slice(0, evN).map((e, i) => <li key={e.id ?? i} className="ev-row"><time className="ev-time muted" dateTime={typeof e.created_at === 'number' ? new Date(e.created_at * 1000).toISOString() : undefined}>{ago(e.created_at, now)}</time> <span className="ev-msg">{txt(e.msg)}</span></li>)}
                  </ul>
                  {events.length > evN && <button type="button" className="btn btn-quiet btn-more ev-older" onClick={() => setEvN((n) => n + 20)}>Show older ({events.length - evN})<span className="chev" aria-hidden="true" /></button>}
                </>
              ) : <Empty>No events for this job yet.</Empty>}
            </section>
            {/* the job's actions stay pinned to the bottom of the drawer while its details scroll */}
            {controls && j && j.state !== 'finished' && !j.runs_directly && <div className="drawer-ctl"><controls.JobControls job={j} drawer /></div>}
          </>
        )}
      </aside>
    </div>
  );
}

// ---------------------------------------------------------------- Running now
function JobCard({ j, lease }) {
  const ctx = useApp();
  const { now, controls, state } = ctx;
  const { open } = useDetail();
  const cloud = hasCloud(state);
  noteProgress(j);
  const d = describe(ctx, j);
  const p = progressOf(j);
  const eta = etaText(j);
  const since = runningSince(j, lease);
  const ck = checkpointTone(j, now);
  const sel = { job: j.id };
  // one meta line: step · epoch · saved, then the leased resources (desktop). How long it has run sits on the % line
  // (desktop only; the phone keeps "N% · about … left"); the run estimate is the resources' title and the drawer's Resources row.
  const ran = since != null && j.state === 'running' ? `running ${duration(ageSec(since, now))}` : null;
  const facts = !hasSteps(j) ? [ran].filter(Boolean) : [
    stepText(j),
    isNum(j.epoch) ? `epoch ${num(j.epoch)}` : null,
    // the saved time is said once, here; a late checkpoint is a JobFlags pill under the state line
    isNum(j.last_checkpoint_at) ? `saved ${ago(j.last_checkpoint_at, now)}` : 'no checkpoint yet',
  ].filter(Boolean);
  const res = lease ? leaseParts(lease) : [];
  const resShort = res.filter((x) => !/^est\. .* run$/.test(x));
  const est = res.find((x) => /^est\. .* run$/.test(x));
  return (
    <li className={`job-card is-${txt(j.state) || 'unknown'} ${isNum(p) ? '' : 'is-plain'}`} {...openProps(open, sel)}>
      <div className="job-title"><OpenBtn sel={sel}>{d.label}</OpenBtn></div>
      {/* title + pills: the state and its modifiers on one row; the machine is on the "On:" line (desktop) or beside the pill (phone) */}
      <div className="job-state"><Pill tone={jobTone(j)}>{jobStateText(j)}</Pill>{cloud && <span className="job-where-p"><WhereChip backend={j.backend} plain /></span>}<JobFlags job={j} className="jf-inline" /></div>
      <WhatLine d={d} clamp={1} where={cloud ? j.backend : null} />
      {isNum(p) && (
        <div className="job-progress">
          {/* on a phone the % sits at the right end of the bar line, as on every other phone job card */}
          <div className="job-bar-line">
            <div className={`progress-bar bar-${barTone(j)}`} title={`${progressPct(p)}%`}><div className="progress-fill" style={{ width: `${Math.max(0, Math.min(1, p)) * 100}%` }} /></div>
            <span className="job-pct-end" aria-hidden="true">{progressPct(p)}%</span>
          </div>
          <div className="job-pct"><b className="job-pct-n">{progressPct(p)}%</b>{eta && <span className="job-eta" title={eta.title}><span className="job-eta-sep"> · </span>{eta.text}</span>}{ran && <span className="jf-run"><span className="job-eta-sep"> · </span>{ran}</span>}</div>
        </div>
      )}
      <div className="job-meta-line">
        {facts.length > 0 && <p className="job-facts"><span className="seps"><Seps>{facts}</Seps></span></p>}
        {/* the phone card leaves the resources and estimate to the drawer (one tap on the card: "Resources") */}
        {!import.meta.env.VITE_PUBLIC && controls && controls.useWords(j) ? <controls.JobUse job={j} more={lease ? resShort.slice(sizeParts(lease)) : null} />
          : resShort.length > 0 && <p className="job-res" title={`Asked for by this job${est ? ` (${est})` : ''}`}><span className="seps"><Seps>{resShort}</Seps></span>{est && <span className="sr-only"> · {est}</span>}</p>}
      </div>
      {!import.meta.env.VITE_PUBLIC && controls && <controls.JobNotes job={j} />}
      {controls && <div className="job-ctl"><controls.JobControls job={j} onDetails={(el) => open(sel, el)} /></div>}
    </li>
  );
}

// A slot held by a job that isn't running: one muted row without buttons, as the job is acted on in Needs you or Paused.
function HeldRow({ l, board }) {
  const ctx = useApp();
  const { now, controls } = ctx;
  const { open } = useDetail();
  const j = l.job_id != null ? ctx.jobsById[l.job_id] : null;
  const d = describe(ctx, j, l);
  const sel = j ? { job: j.id } : { lease: l.id };
  const state = j ? jobStateText(j).toLowerCase().replace(/…$/, '') : 'slot held, no job running yet';
  const inAttn = !!j && board.attention.some((a) => a.job.id === j.id);
  const inPaused = !!j && board.paused.some((x) => x.id === j.id);
  const who = controls ? 'you' : 'the owner';
  const target = inAttn ? 'sec-attention' : inPaused ? 'sec-paused' : null;
  const holds = [...leaseParts(l).filter((x) => !/^est\. .* run$/.test(x)), isNum(l.granted_at) ? `held since ${ago(l.granted_at, now)}` : null].filter(Boolean);
  return (
    <li className="held-row" {...openProps(open, sel)}>
      <span className="held-text">Held by <OpenBtn sel={sel}>{d.label}</OpenBtn><span className="held-sep" aria-hidden="true"> · </span><span className="held-state nw">{state}</span>
        {target && <><span className="held-dash" aria-hidden="true"> — </span><a className="held-link" href={viewHref('now')} onClick={(e) => { e.preventDefault(); goTo('now', target); }}>see {inAttn ? `Needs ${who}` : 'Paused'}<span aria-hidden="true"> {inAttn ? '↑' : '↓'}</span></a></>}
      </span>
      {holds.length > 0 && <span className="held-res seps"><Seps>{holds}</Seps></span>}
    </li>
  );
}

// The lane's summary and meters. Granted leases can outnumber running jobs: then the line says so, and never reads "Nothing running" next to a full meter.
function laneSummary(state, b, jobsN, granted, held = [], local = false) {
  const g = granted.filter((l) => l.backend === b);
  const cores = g.reduce((n, l) => n + (isNum(l.cpu_cores) ? l.cpu_cores : 0), 0);
  const ram = g.reduce((n, l) => n + (isNum(l.ram_gb) ? l.ram_gb : 0), 0);
  const gpus = g.filter((l) => l.gpu === true || l.gpu === 1).length;
  // one word per thing: a slot a job keeps while it is not running is "kept"; a slot a session holds with no job is "held"
  const jobIds = new Set(arr(state.jobs).filter((j) => j && j.id != null).map((j) => j.id));
  const keptN = held.filter((l) => l.job_id != null && jobIds.has(l.job_id)).length;
  const heldN = held.length - keptN;
  const line = held.length > 0 ? [`${jobsN} running`, keptN ? `${plural(keptN, 'slot')} kept` : null, heldN ? `${plural(heldN, 'slot')} held` : null].filter(Boolean).join(' · ')
    : jobsN ? `${plural(jobsN, 'job')} running` : 'Nothing running';
  const lineTitle = held.length > 0 ? [keptN ? `${plural(keptN, 'slot')} kept for ${keptN === 1 ? 'a job that is' : 'jobs that are'} not running now` : null,
    heldN ? `${plural(heldN, 'slot')} held by a session, no job running yet` : null].filter(Boolean).join('; ') : null;
  if (b === 'mac') {
    // A snapshot can come without the caps: then no denominator is guessed ("6 cores leased"), and the machine is named apart ("Computer has 12 cores · 36 GB").
    const mr = macLease(state, g, local);
    return { line, lineTitle, meters: mr.meters, note: null, machine: mr.machine };
  }
  const c = obj(obj(state.cloud)[b]);
  const meters = [];
  const slots = isNum(c.gpu_count) ? c.gpu_count : null;
  meters.push({ key: 'gpu', label: (!import.meta.env.VITE_PUBLIC && local) ? 'GPU slots held' : 'GPUs held', value: slots != null ? `${gpus} of ${slots}` : `${gpus}`, frac: slots ? gpus / slots : null,
    short: slots != null ? `GPU ${gpus} of ${slots}` : `${plural(gpus, 'GPU')} held` });
  if (b === 'kaggle' && isNum(c.weekly_quota_total_h) && c.weekly_quota_total_h > 0 && isNum(c.weekly_quota_left_h)) {
    meters.push({ label: 'Quota left', value: `${num(c.weekly_quota_left_h)} h of ${num(c.weekly_quota_total_h)} h`, frac: c.weekly_quota_left_h / c.weekly_quota_total_h, remaining: true,
      tone: c.weekly_quota_left_h / c.weekly_quota_total_h < QUOTA_LOW ? 'watch' : 'neutral', short: `${num(c.weekly_quota_left_h)} h of ${num(c.weekly_quota_total_h)} h left` });
  }
  if (b === 'colab' && isNum(c.runtime_left_min)) meters.push({ label: 'Runtime left', value: c.runtime_left_min <= 0 ? 'none (used up)' : duration(c.runtime_left_min * 60), frac: null,
    short: c.runtime_left_min <= 0 ? 'runtime used up' : `${duration(c.runtime_left_min * 60)} runtime left`, tone: c.runtime_left_min <= 0 ? 'watch' : undefined, remaining: true });
  return { line, lineTitle, meters, note: b === 'kaggle' && meters.length > 1 ? 'Quota is Kaggle\'s weekly GPU allowance.' : null };
}

// the caps that count now, a rule by situation included; one above what the machine has limits nothing
function capsIn(state, st) {
  if (import.meta.env.VITE_PUBLIC || !st) return { capC: null, capR: null };
  const c = { ...st, ...obj(obj(state.limits).now) }, m = obj(state.mac);
  const cap = (v, most) => (isNum(v) && v > 0 && !(v > most) ? v : null);
  // (most of the memory that jobs may ask for: what is kept free is never leased)
  const most = ramRoom(m.ram_total_gb, st.ram_headroom_gb, c.max_ram_gb);
  return { capC: cap(c.max_cpu_cores, m.cores), capR: cap(c.max_ram_gb, most ?? m.ram_total_gb), most };
}
// the Mac's leased cores / RAM / GPU in one format, read from the same fields by the owner view, the preview and the public
// site: the caps (settings.max_cpu_cores / max_ram_gb; 0 = no cap, so every core is leasable) when the state has them, else no "of".
export function macLease(state, granted, local = true) {
  const m = obj(state.mac);
  const st = state.settings && typeof state.settings === 'object' ? state.settings : null;
  const g = arr(granted).filter((l) => l && l.backend === 'mac');
  const cores = g.reduce((n, l) => n + (isNum(l.cpu_cores) ? l.cpu_cores : 0), 0);
  const ram = g.reduce((n, l) => n + (isNum(l.ram_gb) ? l.ram_gb : 0), 0);
  const gpus = g.filter((l) => l.gpu === true || l.gpu === 1).length;
  // The public snapshot never carries the caps; the public bundle must not even name them (check:public).
  const { known, capC, capR, most } = import.meta.env.VITE_PUBLIC ? { known: false, capC: null, capR: null, most: null } : {
    known: !!st && ('max_cpu_cores' in st || 'max_ram_gb' in st), ...capsIn(state, st) };
  const allC = known ? capC ?? (isNum(m.cores) ? m.cores : null) : null;
  const allR = known ? capR ?? most ?? (isNum(m.ram_total_gb) ? m.ram_total_gb : null) : null;
  const machine = isNum(m.cores) || isNum(m.ram_total_gb) ? `Computer has ${[isNum(m.cores) ? `${m.cores} cores` : null, isNum(m.ram_total_gb) ? gb(m.ram_total_gb) : null].filter(Boolean).join(' · ')}` : null;
  const coresT = allC ? `${num(cores)} of ${allC} cores asked for` : `${num(cores)} cores asked for`;
  const ramT = allR ? ramOf(ramAsked(ram, allR, +shortNum(ram)), allR) : gb(ram);
  return {
    cores, ram, gpus, allC, allR, capC, capR, known, machine,
    meters: [
      { label: 'CPU cores asked for', value: allC ? `${num(cores)} of ${allC}` : num(cores), frac: allC ? cores / allC : isNum(m.cores) && m.cores ? cores / m.cores : null,
        note: allC ? (capC ? ((!import.meta.env.VITE_PUBLIC && local) ? 'your cap' : 'the owner\'s cap') : 'no cap set: every core') : machine ? `${machine}; the caps are not published` : null, short: coresT },
      { label: 'RAM asked for', value: ramT, frac: allR ? ram / allR : isNum(m.ram_total_gb) && m.ram_total_gb ? ram / m.ram_total_gb : null,
        note: allR ? (capR ? ((!import.meta.env.VITE_PUBLIC && local) ? 'your cap' : 'the owner\'s cap') : most ? 'all but the memory kept free' : 'no cap set: all of it') : null, short: `${ramT} RAM asked for` },
      ...(known ? [] : [{ label: 'GPU', value: gpus ? 'in use' : 'free', frac: gpus ? 1 : 0, short: gpus ? 'GPU in use' : 'GPU free', binary: true }]),
    ],
  };
}

// What a lane has leased, against its caps or totals. A meter at its cap says "full"; the first full one also how many jobs wait for this lane.
export function laneCap(ctx, b, board) {
  const { state, controls } = ctx;
  const jobs = board.running[b] || [];
  const held = board.held[b] || [];
  const base = laneSummary(state, b, jobs.length, board.granted, held, !!controls);
  const cap = (controls && controls.laneCapacity && controls.laneCapacity(state, b, jobs.length, board.granted)) || base;
  const waiting = ((board.queue && board.queue[b]) || []).filter((r) => !r.held).length;   // held places don't wait for it
  let given = false;
  const meters = cap.meters.map((m) => {
    const full = !m.binary && !m.remaining && isNum(m.frac) && m.frac >= 1;
    const w = full && !given && waiting ? waiting : 0;
    if (w) given = true;
    return { ...m, full, waiting: w };
  });
  return { ...cap, meters };
}
// slate unless the meter itself asks for caution (quota low, guard): full is not a warning
export const meterTone = (m) => m.tone || 'neutral';

// The full lease meters of one computer, with their notes: shown in the Computers view
export function LeaseMeters({ b, board, cloudGpuOnly = false }) {
  const ctx = useApp();
  const cap = laneCap(ctx, b, board);
  const meters = cloudGpuOnly && b !== 'mac' ? cap.meters.filter((m) => m.key === 'gpu') : cap.meters;
  if (!meters.length) return null;
  return (
    <div className={`lease-block lease-${b}`}>
      <h3 className="lease-title">Asked for by jobs <span className="lease-line">· {cap.line}</span>{cap.machine && <span className="lease-machine"> ({cap.machine})</span>}</h3>
      <div className="lane-meters">
        {meters.map((m) => <Meter key={m.label} label={m.label} value={m.value} frac={m.frac} tone={meterTone(m)} note={m.note} full={m.full} waiting={m.waiting} />)}
      </div>
    </div>
  );
}

// the lane's capacity sits in its header, under the computer name: real mini-bars (48 x 4 px) with the label
// and value next to each (phone: a 2-column grid). slate fill, "full" and "N waiting" in text.
function LaneResources({ cap }) {
  const items = cap.meters.filter((m) => m.short);
  if (!items.length) return null;
  return (
    <div className="lane-res">
      {/* long labels ("6 of 12 cores on this Mac", read-only views) get one per row on a phone, never a 2-line squeeze */}
      <span className={`res-items ${items.some((m) => String(m.short).length > 18) ? 'res-long' : ''}`}>
        {items.map((m) => (
          <span key={m.label} className={`res ${m.full ? 'is-full' : ''}`} title={m.label}>
            {isNum(m.frac) && <span className={`res-bar tone-${meterTone(m)}`} aria-hidden="true"><i style={{ width: `${Math.max(0, Math.min(1, m.frac)) * 100}%` }} /></span>}
            <span className="res-t">{m.short}{m.full && <span className="res-full"> · full</span>}{m.waiting > 0 && <span className="res-wait"> · {m.waiting} waiting</span>}</span>
          </span>
        ))}
        {/* no cap in the data (public snapshot): the machine is named apart, never used as the denominator.
            it is muted text in the lane's subheader, after the name (LaneHead); the meter grid holds only meters */}
      </span>
    </div>
  );
}

// one header template for every computer: name · one-line summary · Details →, then its meters
function LaneHead({ b, line, cap, off }) {
  const ctx = useApp();
  const machine = cap.machine && cap.meters.some((m) => m.short && / asked for$/.test(m.short) && !/ of /.test(m.short)) ? cap.machine : null;
  return (
    <header className="lane-hd">
      <div className="lane-hd-top">
        <h3 className="lane-title">{laneName(b)}{machine && <span className="lane-machine" title={`${machine} (the caps are not published)`}>{machine.replace(/^Computer has /, '')}</span>}{off && <Pill tone="neutral">Switched off in settings</Pill>}</h3>
        <span className="lane-line" title={cap.lineTitle || undefined}>{line}</span>
        <a className="res-link" href="#tab=overview&view=computers" aria-label={`${laneName(b)} details`} title={`${laneName(b)}: every meter, in Computers`}>Details<span aria-hidden="true"> →</span></a>
      </div>
      {!import.meta.env.VITE_PUBLIC && b === 'mac' && ctx.controls && ctx.state.limits ? <ctx.controls.LimitsLine /> : <LaneResources cap={cap} />}
    </header>
  );
}

function Lane({ b, board, strip = false }) {
  const ctx = useApp();
  const { state } = ctx;
  const jobs = board.running[b] || [];
  const held = board.held[b] || [];
  const leaseOf = (j) => board.granted.find((l) => l.job_id === j.id && l.backend === b) || null;
  const cap = laneCap(ctx, b, board);
  const off = state.settings && obj(obj(state.settings).backends)[b] === false;
  // a computer with nothing running sits below the busy ones (its held slots and resources stay);
  // with the same header as the busy lanes
  const line = jobs.length || held.length ? cap.line : `Nothing running on ${inWords(b)}`;
  return (
    <section className={`lane lane-${b} ${strip ? 'lane-strip' : ''}`} aria-label={`${laneName(b)}: running now`}>
      <LaneHead b={b} line={line} cap={cap} off={off} />
      {jobs.length ? <ul className="job-cards">{jobs.map((j) => <JobCard key={j.id} j={j} lease={leaseOf(j)} />)}</ul>
        : !held.length && !strip ? <p className="lane-empty">Nothing running on {inWords(b)}.</p> : null}
      {held.length > 0 && <ul className="held">{held.map((l) => <HeldRow key={l.id} l={l} board={board} />)}</ul>}
    </section>
  );
}

// Colab and Kaggle have a place in Now only for somebody who uses them (Computers always lists them)
function inUse(state, b) { return b === 'mac' || !!obj(state.cloud)[b] || [state.jobs, state.leases, state.queue].some((list) => arr(list).some((x) => x && x.backend === b)); }
// Without a cloud every job is on this computer, so nobody has to be told where it runs
export const hasCloud = (state) => LANES.some((b) => b !== 'mac' && inUse(state, b));
// ...and Results and Computers a place in the menu only for somebody who trains models or uses a cloud
export const hasTraining = (state) => hasCloud(state) || arr(state.jobs).some((j) => j && hasSteps(j)) || arr(state.panels).length > 0 || arr(state.versions).length > 0;
export function RunningNow({ board }) {
  const { state } = useApp();
  const total = LANES.reduce((n, b) => n + (board.running[b] || []).length, 0);
  const busy = LANES.filter((b) => (board.running[b] || []).length);
  const idle = LANES.filter((b) => !(board.running[b] || []).length && inUse(state, b));
  return (
    <Card id="sec-now" title="Running now" className="board-card flat-phone" sub={total ? `${busy.length > 1 ? `${plural(total, 'job')} running. ` : ''}${TOUCH ? 'Tap' : 'Click'} a job for details.` : 'Nothing is running right now.'}>
      {busy.length > 0 && (
        <div className={`lanes lanes-n${busy.length}`}>
          {busy.map((b) => <Boundary key={b} label={`${laneName(b)} lane`}><Lane b={b} board={board} /></Boundary>)}
        </div>
      )}
      {idle.length > 0 && (
        <div className="lane-strips">
          {idle.map((b) => <Boundary key={b} label={`${laneName(b)} lane`}><Lane b={b} board={board} strip /></Boundary>)}
        </div>
      )}
    </Card>
  );
}

// ---------------------------------------------------------------- compact job rows (queue, paused, needs you)
function MiniProgress({ j, tone = null }) {
  const p = j ? progressOf(j) : null;
  if (!isNum(p)) return <span className="jrow-prog is-empty" aria-hidden="true" />;
  return (
    <span className="jrow-prog" title={stepText(j) || undefined}>
      <span className={`mini-bar bar-${tone || barTone(j)}`} aria-hidden="true"><i style={{ width: `${Math.max(0, Math.min(1, p)) * 100}%` }} /></span>
      <span className="mini-pct">{progressPct(p)}%</span>
    </span>
  );
}

// ---------------------------------------------------------------- Queue
// A queue in Now shows the first jobs, and the others after a click. It stays open then, whatever new data brings (QueueBoard).
const SHOWN = 8;
export function shownRows(rows) {
  let n = 0;
  const end = rows.findIndex((r) => !r.held && ++n > SHOWN);       // (a place that a paused job keeps doesn't count)
  return end < 0 ? rows.length : end;
}
function QueueList({ rows, open, setOpen }) {
  const list = useRef(null), first = useRef(null);
  const n = shownRows(rows), more = rows.length - n;
  // the keyboard goes on at the first job that has just appeared, above the button
  useEffect(() => {
    if (open && first.current != null) list.current?.children[first.current]?.querySelector('.job-open')?.focus();
    first.current = null;
  }, [open]);
  return (
    <>
      <ol className="q-list" ref={list}>
        {(open ? rows : rows.slice(0, n)).map((row, i) => (row.held ? <HeldPlace key={row.key} row={row} /> : <QueueRow key={row.key} row={row} idx={i} group={rows} />))}
      </ol>
      {more > 0 && (
        <button type="button" className="btn btn-quiet btn-more q-more" aria-expanded={open}
          data-hidden-jobs={open || import.meta.env.VITE_PUBLIC ? undefined : rows.slice(n).map((r) => r.job?.id).join(' ')}
          onClick={() => { first.current = open ? null : n; setOpen(!open); }}>
          {open ? `Show only the first ${SHOWN}` : `Show ${more} more`}<span className="sr-only"> in the queue</span><span className="chev" aria-hidden="true" />
        </button>
      )}
    </>
  );
}
function QueueRow({ row, idx, group }) {
  const ctx = useApp();
  const { now, controls } = ctx;
  const { open } = useDetail();
  const j = row.job;
  const d = describe(ctx, j, row.lease);
  const why = (controls && controls.queueWhy && controls.queueWhy(row, idx, group, ctx)) || plainQueueReason(row, idx, group, ctx);
  const wants = leaseWants(row.lease);
  const sel = j ? { job: j.id, lease: row.lease ? row.lease.id : undefined } : { lease: row.lease.id };
  // Only jobs that will start by themselves get a full row, so a row is never also "paused".
  const where = inWords(row.backend);
  const held = heldLine(j, where, controls, ctx.state);
  const next = !row.behind && !row.aside;
  const canResume = j && (j.state === 'paused' || j.state === 'needs_relaunch');
  return (
    <li className={`q-row jrow has-pos ${next ? 'is-next' : ''}`} {...openProps(open, sel)}>
      <span className="q-pos jrow-pos" aria-label={`Position ${idx + 1}`}>{idx + 1}</span>
      <div className="q-title jrow-title"><OpenBtn sel={sel}>{d.label}</OpenBtn></div>
      <div className="jrow-info">
        <div className="q-state jrow-state">
          <span className="pill pill-neutral q-badge"><span className="pill-dot" aria-hidden="true" />Queued #{idx + 1}{next && <> · <span className="q-next">next up</span></>}</span>
        </div>
        {j && <JobFlags job={j} />}
        <p className="q-why jrow-why">{held && <span className={`q-held tone-${held.tone}`}>{held.text}. </span>}{why}</p>
      </div>
      <MiniProgress j={j} />
      <div className="q-meta jrow-meta">
        {/* "● session · tab", then the session's task clamped to 2 lines with "more" / "less" */}
        <WhatLine d={d} />
        {row.priority !== 2 && <span className={`q-prio ${row.priority === 1 ? 'is-p1' : ''}`}>{priorityText(row.priority)}</span>}
        {wants && <span className="q-wants">asks for <Seps>{leaseParts(row.lease)}</Seps></span>}
        {row.since != null && <span className="q-wait">waiting {duration(ageSec(row.since, now))}</span>}
        {/* (each computer's queue stands under its name) */}
        {!LANE_NAME[row.backend] && <WhereChip backend={row.backend} queued plain />}
      </div>
      {controls && j && (
        <div className="q-ctl jrow-act">
          {canResume && !held && <p className="q-help">Resume, then it starts when {where} is free.</p>}
          <controls.JobControls job={j} parts={canResume ? ['main', 'cancel'] : ['pause', 'cancel']} onDetails={(el) => open(sel, el)} />
        </div>
      )}
    </li>
  );
}

// a paused job (or one that waits for the user) keeps its place in line but won't start by itself: one
// muted line with its position and a link to where it is acted on (Paused / Needs you). No controls of its own.
function HeldPlace({ row }) {
  const ctx = useApp();
  const { controls } = ctx;
  const { open } = useDetail();
  const j = row.job;
  const d = describe(ctx, j, row.lease);
  const sel = { job: j.id };
  const who = controls ? 'you' : 'the owner';
  const target = row.needs ? 'sec-attention' : 'sec-paused';
  return (
    <li className="q-row q-hold" {...openProps(open, sel)}>
      <span className="q-pos jrow-pos" aria-label={`Position ${row.pos}`}>{row.pos}</span>
      <span className="q-hold-text">
        {/* a paused job's queue place is a "place kept"; a session's slot without a job is a "slot held" */}
        <span className="q-hold-pos nw" title="Place kept: paused jobs keep their place in line but won't start until resumed">#{row.pos} · place kept</span>{' — '}
        <OpenBtn sel={sel}>{d.label}</OpenBtn>{' '}
        {row.needs ? `needs ${who}` : 'is paused'}, {(!import.meta.env.VITE_PUBLIC && controls) ? 'keeps its place' : 'stays in line'}
      </span>
      <a className="q-hold-link" href={viewHref('now')} onClick={(e) => { e.preventDefault(); e.stopPropagation(); goTo('now', target); }}>
        see {row.needs ? `Needs ${who}` : 'Paused'}<span aria-hidden="true"> {row.needs ? '↑' : '↓'}</span>
      </a>
    </li>
  );
}

export function QueueBoard({ board }) {
  const { controls, state } = useApp();
  const rows = (b) => board.queue[b];
  const groups = LANES.filter((b) => rows(b).length);
  const empty = LANES.filter((b) => !rows(b).length && inUse(state, b));
  const total = board.waiting;
  const heldN = board.heldN || 0;
  const allRows = [...LANES.map((b) => board.queue[b]), board.other].flat();
  const letsBy = allRows.some((r) => r.aside && !r.held);
  const turns = obj(state.settings).take_turns;      // (not published)
  const [showHeld, setShowHeld] = useState(false);
  const [open, setOpen] = useState({});              // the queues that are shown in full
  const list = (b, rows) => <QueueList rows={rows} open={!!open[b]} setOpen={(v) => setOpen((o) => ({ ...o, [b]: v }))} />;
  const counts = (list) => {
    const w = list.filter((r) => !r.held).length, h = list.length - w;
    return [w ? `${w} waiting` : null, h ? `${plural(h, 'place')} kept` : null].filter(Boolean).join(' · ');
  };
  const sub = total
    ? `${plural(total, 'job')} waiting. The number is the place in line: priority first${turns === undefined ? '' : turns ? ', then the agents take turns' : ', then who asked first'}.${letsBy ? ' One that waits for something of its own lets the others go ahead.' : ''}${allRows.some((r) => r.held && !r.needs) ? ' Paused jobs keep their place but don\'t start.' : ''}`
    : heldN ? `Nothing will start by itself. ${heldN === 1 ? 'The paused job below keeps its' : 'The paused jobs below keep their'} place in line and start${heldN === 1 ? 's' : ''} once ${controls ? 'you resume' : 'the owner resumes'} ${heldN === 1 ? 'it' : 'them'}.` : null;
  // nothing will start by itself: the card is one line; the held places (placeholders) open from it
  const needsN = allRows.filter((r) => r.held && r.needs).length;
  const who = controls ? 'you' : 'the owner';
  const heldBy = needsN === heldN ? `jobs that wait for ${who}` : needsN ? `paused jobs and jobs that wait for ${who}` : 'paused jobs';
  const collapsed = !total && heldN > 0;
  const target = needsN === heldN ? 'sec-attention' : 'sec-paused';
  return (
    <Card id="sec-queue" title="Queue" className={`board-card flat-phone ${collapsed ? 'q-collapsed-card' : ''}`} sub={collapsed ? null : sub}>
      {collapsed && (
        <div className="q-collapsed">
          <p className="q-collapsed-text">
            <b>Nothing waiting to start</b><span className="q-sep"> · </span>
            {/* plain words ("2 paused jobs keep their place"), not "places kept" */}
            <span className="nw" title="Paused jobs keep their place in line but don't start until resumed">{heldN} {heldBy === 'paused jobs' ? `paused job${heldN === 1 ? '' : 's'}` : heldBy === `jobs that wait for ${who}` ? `job${heldN === 1 ? '' : 's'} that wait${heldN === 1 ? 's' : ''} for ${who}` : `paused or waiting job${heldN === 1 ? '' : 's'}`} {heldN === 1 ? 'keeps its' : 'keep their'} place</span>{' '}
            <a className="q-hold-link q-collapsed-link" href={viewHref('now')} onClick={(e) => { e.preventDefault(); goTo('now', target); }}>
              see {target === 'sec-attention' ? `Needs ${who}` : 'Paused'}<span aria-hidden="true"> {target === 'sec-attention' ? '↑' : '↓'}</span>
            </a>
          </p>
          <button type="button" className="btn btn-quiet btn-more q-held-toggle" aria-expanded={showHeld} aria-controls="q-held-places"
            onClick={() => setShowHeld((v) => !v)}>
            {showHeld ? 'Hide kept places' : `Show ${heldN === 1 ? 'the kept place' : `the ${heldN} kept places`}`}<span className="chev" aria-hidden="true" />
          </button>
        </div>
      )}
      {!total && !heldN ? (
        <div className="q-empty"><b>Nothing waiting</b><span className="muted">Every job that asked for a computer has it.</span></div>
      ) : collapsed && !showHeld ? null : (
        <div className="q-groups" id={collapsed ? 'q-held-places' : undefined}>
          {groups.map((b) => (
            <Boundary key={b} label={`${laneName(b)} queue`}>
              <section className="q-group" aria-label={`${laneName(b)} queue`}>
                {(groups.length > 1 || board.other.length > 0 || heldN > 0 || hasCloud(state)) && <h3 className="q-group-title">{laneName(b)} <span className="muted">· {counts(board.queue[b])}</span></h3>}
                {list(b, board.queue[b])}
              </section>
            </Boundary>
          ))}
          {board.other.length > 0 && (
            <section className="q-group"><h3 className="q-group-title">Other</h3>
              {list('other', board.other)}
            </section>
          )}
          {empty.length > 0 && !collapsed && <p className="q-none muted small">Nothing waiting for {empty.map(inWords).join(' or ')}.</p>}
        </div>
      )}
    </Card>
  );
}

// ---------------------------------------------------------------- Paused / Needs you
const PAUSED_BY = { user: 'you', sleep: 'sleep', guard: 'swap/RAM guard', quota: 'out of quota', heat: 'cool-down' };
// read-only views (public site, public preview) name the owner, not "you"
export function ownerWords(t, controls) { return !controls && t === 'Paused by you' ? 'Paused by the owner' : t; }
export function pausedBy(j, controls) {
  const local = controls && controls.pausedBy && controls.pausedBy(j);
  if (local) return local;
  const r = txt(j.reason);
  if (r === 'user' && !controls) return 'the owner';   // read-only views say who in owner words (Paused is where the job lives now)
  return PAUSED_BY[r] || null;
}
// One row of Needs you, Queue or Paused. `short`: the one line that a phone's Paused card has instead of the reason, place, session, step and age.
function CompactRow({ j, children, why, primary = false, place = null, pos = null, short = null, pmeta = null, kind = '', asks = null, bar = null, pline = null, stop = false, parts = null }) {
  const ctx = useApp();
  const { now, controls } = ctx;
  const { open } = useDetail();
  const d = describe(ctx, j);
  const sel = { job: j.id };
  return (
    <li className={`c-row jrow ${kind ? `c-${kind}` : ''}`} {...openProps(open, sel)}>
      <div className="c-title jrow-title"><OpenBtn sel={sel}>{d.label}</OpenBtn></div>
      <div className="jrow-info">
        <div className="jrow-pills">
          {pos && <span className="pill pill-neutral c-pos" title={`Keeps place #${pos.pos} in the ${queueName(pos.backend)} while paused`}>#{pos.pos} in {queueName(pos.backend)}</span>}
          <div className="c-state jrow-state">{children}</div>
          {/* phone: the machine sits beside the status pill (its meta copy is hidden there) */}
          <span className="jrow-where-p"><WhereChip backend={j.backend} plain /></span>
        </div>
        <JobFlags job={j} />
        {why && <p className="c-why jrow-why">{why}</p>}
        {short && <p className="c-short">{short}</p>}
        {pmeta && pmeta.length > 0 && <p className="c-pmeta"><span className="seps"><Seps>{pmeta}</Seps></span></p>}
        {place && <p className="c-place jrow-why">{place}</p>}
        {pline && <p className="c-pline"><span className="seps"><Seps>{d.session ? <SessionTag id={j.session_id} /> : null}{pline}</Seps></span></p>}
      </div>
      <MiniProgress j={j} tone={bar} />
      {/* the phone Paused card's session line (dot + name), under the bar */}
      {kind === 'paused' && d.session && <div className="c-sess"><SessionTag id={j.session_id} /></div>}
      {/* the meta items are "·" separated, as on every other job row */}
      <div className="c-meta jrow-meta"><span className="seps"><Seps>
        {d.session ? <SessionTag id={j.session_id} /> : null}
        {stepText(j) ? <span>{stepText(j)}</span> : null}
        {/* (a paused job: since when it is paused, not when something about it last changed) */}
        {isNum(j.updated_at) ? <span>{ago(isNum(obj(j.paused).since) ? j.paused.since : j.updated_at, now)}</span> : null}
        <span className="c-where"><WhereChip backend={j.backend} plain /></span>
        {asks ? <span className="c-asks">{asks}</span> : null}
      </Seps></span></div>
      {/* every row (Needs you, Paused; desktop and phone) has the same ⋯ with Details, as All jobs */}
      {controls && <div className="c-ctl jrow-act"><controls.JobControls job={j} parts={parts || (stop ? ['main', 'end'] : ['main', 'cancel'])} primary={primary} onDetails={(el) => open(sel, el)} /></div>}
    </li>
  );
}

// a Paused row's reason starts with how the job resumes: by itself, or by you / the owner
// from the current state: once the Mac is awake again, a sleep-paused job no longer "resumes when the Mac wakes"
export function resumeHow(j, controls, state = null) {
  if (controls && isStopped(j, state)) return controls.stoppedWords(j, state);
  const r = txt(j.reason);
  const you = controls ? 'You resume it' : 'The owner resumes it';
  if (r === 'heat') return 'Resumes by itself when the computer cools';
  if (r === 'sleep') {
    if (!macAwake(state)) return 'Resumes by itself when the computer wakes';
    const pl = state ? buildBoard(state).place.get(j.id) : null;
    return pl ? 'The computer is awake: waiting for its turn' : `The computer is awake: ${controls ? 'resume to continue' : 'the owner resumes it'}`;
  }
  if (r === 'guard') return `${you} once memory is free`;
  if (r === 'quota') return 'Can resume once quota is back';
  return you;
}
// "asks 4 cores, 10 GB" for a job that keeps a queue place
function asksText(l) {
  if (!l) return null;
  const p = [];
  if (isNum(l.cpu_cores) && l.cpu_cores > 0) p.push(plural(+num(l.cpu_cores) || l.cpu_cores, 'core'));
  if (isNum(l.ram_gb) && l.ram_gb > 0) p.push(gb(l.ram_gb));
  if (l.gpu === true || l.gpu === 1) p.push('GPU');
  return p.length ? `asks ${p.join(', ')}` : null;
}
export function PausedList({ board }) {
  const { controls, state } = useApp();
  const p = board.paused.length, s = board.stopped.length;
  const sub = [p ? 'Paused jobs wait to be resumed. Who paused each one, and how it resumes, is shown.' : null, s ? 'Of a stopped job only this entry is left.' : null].filter(Boolean).join(' ');
  return (
    <Card id="sec-paused" title={!s ? 'Paused' : p ? 'Paused and stopped' : 'Stopped'} className="board-card flat-phone" sub={sub || null}>
      {!p && !s ? <Empty>{board.attention.some((x) => x.why === 'blocks') ? 'Nothing else is paused.' : 'Nothing paused.'}</Empty> : (
        <ul className="c-list">
          {[...board.paused, ...board.stopped].map((j) => {
            const pl = board.place && board.place.get(j.id);
            // the pill names the cause; the line under it says only how the job resumes and its queue rank (the cause is
            // never repeated: its long form is the pill's title and the drawer's Why). What a kept place asks is in the row's meta.
            const line = <ResumeLine how={resumeHow(j, controls, state)} rank={rankText(pl)} />;
            const keeps = controls && j.paused ? controls.keepsWords(j.paused) : '';
            const asks = pl ? asksText(pl.row.lease) : keeps ? `keeps ${keeps}` : null;
            return (
              <CompactRow key={j.id} j={j} why={line} short={line} kind="paused" asks={asks}
                pline={[<span key="h" className="pline-how">{resumeHow(j, controls, state)}</span>, pl ? <span key="r">{rankText(pl)}</span> : asks ? <span key="k">{asks}</span> : <span key="w" className="c-pline-where">on {inWords(j.backend)}</span>]}>
                <PausedPill job={j} />
              </CompactRow>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

function attentionText(a, controls, now) {
  const j = a.job;
  const r = txt(j.reason);
  switch (a.why) {
    case 'blocks': return controls ? controls.pausedWords(j.paused, now) : 'Paused';
    case 'never': {
      const why = upper(txt(a.lease.reason).replace(/^waiting for disk space: /, '').replace(NEVER_RE, ''));
      // (keeping less free is named only where it helps: core/disk.py)
      const ways = [/^Asked for/.test(why) && 'cancel it and ask for less disk space', /kept free/.test(why) && 'keep less free (in Limits)'].filter(Boolean);
      return `${why}. ${upper(ways.join(', or '))}.`;
    }
    case 'hold': return holdText(r);
    case 'confirm': return 'Nothing confirms that its old run has stopped. Check that it is not still going, then press Resume again to relaunch it.';
    case 'detached': return controls ? `${upper(r)}. Resume relaunches it.` : 'Its process was taken over by another job. Resume relaunches it.';
    case 'unconfirmed': return txt(a.flag && a.flag.msg) || 'It was asked to stop, but nothing confirmed that it did.';
    default:
      if (COULD_NOT_RE.test(r)) return `${upper(r)}.`;
      return j.backend === 'colab' ? (controls ? 'Relaunch asks an agent session to reopen the Colab notebook.' : 'An agent session must reopen the Colab notebook to continue.')
        : j.backend === 'kaggle' ? 'The Kaggle notebook has to be started again to continue.'
          : 'It has to be started again to continue.';
  }
}
const ATTN = { hold: 'Held', confirm: 'Confirm it stopped', detached: 'Detached', unconfirmed: 'Stop not confirmed', relaunch: 'Needs relaunch', blocks: 'Paused · others wait', never: "Can't start" };

// the first block of Now. Each item with its actions inline. When nothing needs the user it is one line, which says in a sentence what goes on.
function nowWords({ running, queued }) {
  if (!running && !queued) return 'Nothing is running or waiting.';
  const run = running ? `${plural(running, 'job')} ${running === 1 ? 'is' : 'are'} running` : 'Nothing is running';
  if (!queued) return `${run}, nothing waits.`;
  return `${run}. ${running ? queued : plural(queued, 'job')} ${queued === 1 ? 'waits, and starts by itself when it is its' : 'wait, and start by themselves when it is their'} turn.`;
}
export function AttentionList({ board }) {
  const { controls, now, state } = useApp();
  // "Needs you" everywhere; the read-only views (public site, public preview) say "Needs the owner"
  const who = controls ? 'you' : 'the owner';
  const n = board.attention.length;
  const notes = (!import.meta.env.VITE_PUBLIC && controls ? controls.waitNotes(state) : []).map((w) => <p key={w} className="attn-note"><WarnIcon /> {w}</p>);
  if (!n && notes.length) return <section className="attn-quiet attn-notes" id="sec-attention" aria-label={`Needs ${who}`}>{notes}</section>;
  if (!n) {
    // (not "every job can carry on by itself" while one is paused until somebody resumes it)
    const rests = board.paused.filter((j) => txt(j.reason) !== 'heat' && !(txt(j.reason) === 'sleep' && !macAwake(state))).length;
    return (
      <section className="attn-quiet" id="sec-attention" aria-label={`Needs ${who}`}>
        <span className="attn-ok" aria-hidden="true">✓</span><p className="attn-now"><b>{nowWords(bucketCounts(board))}</b>{' '}{!rests ? `Nothing needs ${who}.`
          : `Nothing needs ${who} now. ${plural(rests, 'job')} ${rests === 1 ? 'stays' : 'stay'} paused until ${controls ? 'you resume' : 'the owner resumes'} ${rests === 1 ? 'it' : 'them'}.`}</p>
      </section>
    );
  }
  return (
    <Card id="sec-attention" title={`Needs ${who}`} className="board-card attn-band"
      sub={`${plural(n, 'job')} won't continue on ${n === 1 ? 'its' : 'their'} own${controls ? '. Act on it here.' : ' until the owner acts.'}`}>
      <ul className="c-list">
        {board.attention.map((a) => (
          // the band's main action (Relaunch / Resume) is the one filled primary on the page
          <CompactRow key={a.job.id} j={a.job} why={dropPrefix(attentionText(a, controls, now), ATTN[a.why])} primary bar="needs" stop={a.why === 'blocks'} parts={a.why === 'never' ? ['cancel'] : null}>
            <Pill tone="watch">{ATTN[a.why]}</Pill>
          </CompactRow>
        ))}
      </ul>
      {notes}
    </Card>
  );
}

// which finished jobs were relaunched (History and All jobs say "Failed · relaunched" alike)
export function relaunchedSet(events) {
  // by job_id, or by the label the line quotes (the events of an older version's public page carry no job_id)
  const s = new Set();
  for (const e of arr(events)) {
    if (!e || !/^Relaunching '/.test(txt(e.msg))) continue;
    if (e.job_id != null) s.add(e.job_id);
    else { const m = /^Relaunching '(.+?)'/.exec(txt(e.msg)); if (m) s.add(`label:${m[1]}`); }
  }
  return s;
}
export const wasRelaunched = (set, j) => set.has(j.id) || set.has(`label:${txt(j.label)}`);

// ---------------------------------------------------------------- History
const PAGE = 20;
const FIRST = 10;         // History opens with the newest 10; "Show more" goes to 20, then pages by 20
export function endingOf(j, relaunched) {
  const e = txt(j.end_reason);
  if (e === 'cancelled') return ['neutral', 'Cancelled'];
  if (e === 'stopped') return ['neutral', 'Stopped'];   // a stopped run is never "Done"/"Completed"
  // a single-line pill; the story ("Crashed, relaunched, then failed: …") is the row's text line
  if (END_WORDS[e]) return [jobTone(j), END_REASON[e]];
  if (e === 'failed') return ['bad', relaunched ? 'Failed · relaunched' : 'Failed'];
  if (e === 'done' || !e) return ['ok', relaunched ? 'Done · relaunched' : 'Done'];
  return ['neutral', e];
}
// metric names in words ("val_acc" -> "Accuracy", "eval_loss" -> "Eval loss"); accuracy-like values get a %
const METRIC_WORDS = [[/^(val_?|valid_?|validation_?|test_?|eval_?)?acc(uracy)?$/i, 'Accuracy'], [/^(val_?|validation_?)?top1(_acc)?$/i, 'Top-1 accuracy'],
  [/^f1$/i, 'F1'], [/^bleu$/i, 'BLEU'], [/^auc$/i, 'AUC']];
export function metricName(name) {
  const n = txt(name);
  for (const [re, w] of METRIC_WORDS) if (re.test(n)) return w;
  const t = n.replace(/[_-]+/g, ' ').trim();
  return upper(t) || 'Result';
}
// History's Result is the run's best, said so, with its step ("Best accuracy 68.1% (step 26,000)"); the latest value
// follows only when it differs. Both come from metricSummary (the same helper as the charts and the comparison).
export function metricLine(ms) {
  if (!ms.length) return null;
  const m = ms.find((x) => /acc|score|f1|bleu|auc/i.test(txt(x.name))) || ms[0];
  const pctLike = /acc/i.test(txt(m.name));
  const v = (x) => (isNum(x) ? `${metricText(x)}${pctLike && x > 1 && x <= 100 ? '%' : ''}` : null);
  const sm = metricSummary(m);
  const best = v(sm.best), latest = v(sm.latest);
  if (best == null && latest == null) return null;
  const nm = metricName(m.name);
  const lowName = nm.length > 1 && nm[1] === nm[1].toLowerCase() ? nm.charAt(0).toLowerCase() + nm.slice(1) : nm;
  if (best == null) return [`Latest ${lowName} ${latest}`];
  return [`Best ${lowName} ${best}${isNum(sm.bestStep) ? ` (step ${num(sm.bestStep)})` : ''}`, latest != null && latest !== best ? `latest ${latest}` : null].filter(Boolean);
}

// History's Result is the final metric when there is one, otherwise how the run ended, in short words
// ("Out of memory (exit 137)", "Cancelled by you", "Completed all steps"); the full story is the cell's title
export function endingText(j, relaunched, owner = true) {
  const r = endReason(j).trim();
  const e = txt(j.end_reason);
  if (e === 'cancelled') return r ? upper(r) : 'Cancelled';
  // "stopped" (e.g. after its epoch) says so, with the stored reason when there is one; "Completed" is only for a run that finished ok
  if (e === 'stopped') return r ? upper(r) : owner ? 'Stopped by you' : 'Stopped by the owner';
  if (e === 'failed') {
    const m = /exited with code (\d+)(?:\s*\(([^)]+)\))?/i.exec(r);
    const short = m ? (m[2] ? `${upper(m[2])} (exit ${m[1]})` : `Exited with code ${m[1]}`) : r ? upper(r) : 'Stopped with an error';
    return short;
  }
  if (END_WORDS[e]) return r ? upper(r) : END_WORDS[e];
  if (relaunched) return 'Finished after a relaunch';
  if (e && e !== 'done') return upper(e.replace(/[_-]+/g, ' '));
  return isNum(j.total_steps) && isNum(j.step) && j.step >= j.total_steps ? 'Completed all steps' : 'Completed';
}
function endingTitle(j, relaunched) {
  const r = endReason(j).trim();
  if (relaunched && j.end_reason === 'failed') return `Crashed, relaunched, then failed${r ? `: ${r}` : '.'}`;
  if (relaunched && j.end_reason !== 'cancelled' && !END_WORDS[j.end_reason]) return 'Finished after a relaunch.';
  return r ? upper(r) : undefined;
}

// when a finished job ended (a public snapshot has only its last change)
export function endedAt(j) { return isNum(j.ended_at) ? j.ended_at : j.updated_at; }
export const ranText = (s) => (s < 1 ? 'under 1 s' : duration(s));
// How long a finished job ran: [time, note under it, title]. Its compute time (training client), or how long the command of
// a `loadcap run` ran without its time in the queue; only a job of another kind falls back to start to end.
function ranFor(j) {
  if (isNum(j.compute_s) && j.compute_s > 0) return [duration(j.compute_s), null, 'Time the job actually ran (its compute time), not counting pauses. Started → ended is longer when it was paused in between.'];
  const waited = isNum(j.wait_s) && j.wait_s >= 1 ? `waited ${duration(j.wait_s)}` : null;
  if (isNum(j.run_s)) {
    const held = isNum(j.paused_at) && isNum(j.started_at) && j.paused_at >= j.started_at;
    return [ranText(j.run_s), [held ? 'incl. pauses' : null, waited].filter(Boolean).join(', ') || null,
      `From the start of the command to its end${held ? ', including pauses' : ''}. Its time in the queue is not counted.`];
  }
  if (j.end_reason === 'unknown') return ['not known', waited, 'It ended while nobody was there to see it.'];
  if (END_WORDS[j.end_reason] || (j.waiter_pid != null && !isNum(j.started_at))) return ['did not run', null, 'The command was never started.'];
  if (!isNum(j.created_at) || !isNum(endedAt(j))) return null;
  return [duration(endedAt(j) - j.created_at), 'start to end', 'No compute time was reported, so this is the time from start to end, including any pauses.'];
}

function EndingCell({ j, rl, tone, owner }) {
  const text = endingText(j, rl, owner);
  const full = endingTitle(j, rl);
  const more = full && full.replace(/\.$/, '') !== text ? full : null;
  return <span className={`h-metric h-ending tone-${tone}`} title={more || undefined} aria-label={more ? `${text}. ${more}` : undefined}>{text}</span>;
}
// a run that failed, was cancelled or was stopped and still has a metric: the metric on line 1, how it ended muted on line 2
// ("Out of memory (exit 137)"), so the failure reason is never hidden behind the number
function ResultCell({ j, rl, tone, ml, owner }) {
  const e = txt(j.end_reason);
  if (!ml) return <EndingCell j={j} rl={rl} tone={tone} owner={owner} />;
  const ended = e === 'failed' || e === 'cancelled' || e === 'stopped';
  if (!ended) return <span className="h-metric"><Seps>{ml}</Seps></span>;
  const text = endingText(j, rl, owner);
  const full = endingTitle(j, rl);
  const more = full && full.replace(/\.$/, '') !== text ? full : null;
  return (
    <span className="h-metric h-metric-2">
      <span className="h-metric-v"><Seps>{ml}</Seps></span>
      <span className={`h-end-why tone-${tone}`} title={more || undefined}>{text}{more ? <span className="sr-only">. {more}</span> : null}</span>
    </span>
  );
}

// on a wide screen the rows line up as a table (job · ending · machine · when · took · steps · result);
// on a phone each row stays a short stacked card. Same li.h-row elements either way.
export function History({ board }) {
  const ctx = useApp();
  const { state, now } = ctx;
  const { open } = useDetail();
  const [shown, setShown] = useState(FIRST);
  // the state has the newest ones and says how many more there are; the older ones are read when somebody wants to see them
  const [older, setOlder] = useState([]);
  const [noMore, setNoMore] = useState(false);
  const list = useMemo(() => {
    const ids = new Set(board.history.map((j) => j.id));
    return older.length ? [...board.history, ...older.filter((j) => !ids.has(j.id))].sort((a, b) => (endedAt(b) ?? 0) - (endedAt(a) ?? 0)) : board.history;
  }, [board.history, older]);
  const total = Math.max(list.length, board.history.length + (state.jobs_left_out || 0));
  // relaunch events and metric series, indexed once for the whole list
  const relaunched = useMemo(() => relaunchedSet(state.events), [state.events]);
  const page = list.slice(0, shown);
  const cloud = hasCloud(state), steps = cloud || list.some(stepText);        // (a column that would be empty is left out)
  const next = Math.min(noMore ? list.length : total, shown < PAGE ? PAGE : shown + (shown < 5 * PAGE ? PAGE : 5 * PAGE));
  return (
    <Card id="sec-history" title="History" className={`board-card history-card flat-phone ${steps ? '' : 'is-plain'}`} sub={list.length ? <>Finished, cancelled and failed jobs, newest first ({plural(total, 'job')}). The coordinator keeps the last 7 days here.</> : null}>
      {!list.length ? <Empty>No finished jobs in the last 7 days.</Empty> : (
        <>
          <div className="h-cols" aria-hidden="true">
            <span>Job</span><span>Ending</span>{steps && <span>Machine</span>}<span>When</span><span>Ran (excl. pauses)</span>{steps && <span>Steps</span>}<span>Result</span>
          </div>
          <ul className="h-list">
            {page.map((j) => {
              const rl = relaunched.has(j.id) || relaunched.has(`label:${txt(j.label)}`);
              const [tone, label] = endingOf(j, rl);
              const d = describe(ctx, j);
              const ml = metricLine(jobMetrics(state, j));
              const ran = ranFor(j);
              const never = ran && ran[0] === 'did not run';
              const start = isNum(j.started_at) ? j.started_at : j.created_at;   // (the command's start, not when it got in line)
              const end = endedAt(j);
              const sel = { job: j.id, row: j };
              return (
                <li key={j.id} className="h-row" {...openProps(open, sel)}>
                  <OpenBtn sel={sel}>{d.label}</OpenBtn>
                  <Pill tone={tone}>{label}</Pill>
                  {/* the phone card's first line is title, ending pill and when; the meta's "ended" is read there by screen readers */}
                  {isNum(end) && <span className="h-when-top" aria-hidden="true">{ago(end, now)}</span>}
                  {steps && <WhereChip backend={j.backend} plain />}
                  <WhatLine d={d} />
                  <div className="c-meta h-meta">
                    {/* started / ended stacked in one cell (2 px apart), whatever the Job cell's height */}
                    <span className="h-when">
                      {isNum(start) && <span className="h-start">{never ? 'asked' : 'started'} {ago(start, now)}</span>}
                      {isNum(end) && !never && <span className="h-end"><span className="h-end-k">{j.end_reason === 'unknown' ? 'found ended ' : 'ended '}</span>{ago(end, now)}</span>}
                    </span>
                    {/* on a wide screen the column header says "Ran" and "Result", so the cells don't repeat it.
                        "ran 3 h 17 min (excl. pauses)": compute time, so it can be shorter than started → ended */}
                    {ran && <span className="h-took" title={ran[2]}>{/^\d|^under/.test(ran[0]) ? <span className="h-k">ran </span> : null}{ran[0]}{ran[1] ? <span className="h-x"> ({ran[1]})</span> : null}</span>}
                    {stepText(j) && <span className="h-steps">{stepText(j)}</span>}
                    <ResultCell j={j} rl={rl} tone={tone} ml={ml} owner={!!ctx.controls} />
                  </div>
                  {/* the phone card's one muted meta line, "·" separated: machine · started · ran · steps */}
                  {/* read by screen readers too (the separate cells it stands for are hidden on a phone) */}
                  <p className="h-pmeta"><span className="seps"><Seps>
                    {cloud && <WhereChip backend={j.backend} plain />}
                    {isNum(start) && !never ? `started ${ago(start, now)}` : null}
                    {ran ? `${/^\d|^under/.test(ran[0]) ? `ran ${ran[0]}` : ran[0]}${ran[1] ? ` (${ran[1]})` : ''}` : null}
                    {stepText(j)}
                  </Seps></span></p>
                </li>
              );
            })}
          </ul>
          <div className="h-more">
            <span className="muted small">Showing {page.length} of {total}</span>
            {next > shown && (next <= list.length || !ctx.controls ? <button type="button" className="btn h-page" onClick={() => setShown(next)}>Show {next - shown} more</button>
              : <ctx.controls.OlderJobs known={new Set(list.map((j) => j.id))} onRows={(rows) => {
                setNoMore(!rows.length);
                setOlder([...list, ...rows]);         // (with those of the state: newer jobs push them out of it)
                setShown(next);
              }}>Show {next - shown} more</ctx.controls.OlderJobs>)}
            {shown > FIRST && <button type="button" className="btn btn-quiet h-page" onClick={() => setShown(FIRST)}>Show fewer</button>}
          </div>
        </>
      )}
    </Card>
  );
}
