// Overview tab: a fixed layout. Sessions can only fill the three panel zones.
import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { PanelGrid, zoneOf } from './panels.jsx';
import {
  ago, ageSec, arr, duration, gb, jobStateText, jobTone, mb, num, obj, pct, priorityText,
  checkpointTone, eventSrc, QUOTA_LOW, unsupported, whyPaused,
} from './format.js';
import { Boundary, Card, CollapsibleCard, Empty, FitText, Keep, MoreText, cutWords, Meter, PHONE_MQ, Pill, Progress, Seps, snapEnd, chipKeys, SourceTag, TableWrap, TOUCH, useApp, useFades, usePhone, Words } from './ui.jsx';

// "Process exited with code 137 (out of memory) · ended 5.3 h ago": the reason's last word, the "·" and "ended …" never
// break apart, so a wrapped line neither ends nor starts with the separator
function failEnded(why, when) {
  const k = why.lastIndexOf(' ');
  return <>{k > 0 ? why.slice(0, k + 1) : ''}<span className="nw">{k > 0 ? why.slice(k + 1) : why} · ended {when}</span></>;
}
import { SOURCE_KEY } from './charts.jsx';
import { AttentionList, barTone, buildBoard, DetailProvider, endingText, etaText, endedAt, hasSteps, hasTraining, History, jobBucket, JobFlags, jobMetrics, LANES, LeaseMeters, metricLine, ownerWords, PausedPill, sessionHue, PausedList, resumeHow, ResumeLine, plainQueueReason, QueueBoard, relaunchedSet, RunningNow, runningSince, SessionTag, useDetail, wasRelaunched } from './Board.jsx';
import { goTo, viewHref, takePendingAnchor, takePendingHow, scrollToAnchor, VIEWS } from './nav.js';

const BACKEND = { mac: 'Computer', colab: 'Colab', kaggle: 'Kaggle' };
export const backendName = (b) => BACKEND[b] || b || '–';

const SESSION_STATUS = {
  active: { tone: 'ok', label: 'Active' },
  stale: { tone: 'watch', label: 'Quiet (no recent check-in)' },
  ended: { tone: 'neutral', label: 'Ended' },
};

// "Quiet" when the coordinator marks the session stale (no heartbeat for 2 min) or its last check-in is older than that; otherwise its jobs decide:
// Active (running), Waiting (in the queue) or Idle.
const QUIET_AFTER_S = 120;
const RUN_STATES = ['running', 'pausing', 'resuming'];
export function sessionStatus(s, now, jobs, queue = []) {
  if (s.status === 'ended') return SESSION_STATUS.ended;
  const age = ageSec(s.last_heartbeat, now);
  if (s.status === 'stale' || (age != null && age > QUIET_AFTER_S)) return SESSION_STATUS.stale;
  const mine = jobs.filter((j) => j && j.session_id === s.id);
  const queued = new Set(arr(queue).map((l) => l && l.job_id)), live = mine.filter((j) => RUN_STATES.includes(j.state));
  const run = live.filter((j) => !queued.has(j.id)).length, wait = live.length - run;
  if (!run && wait) return { tone: 'neutral', label: `Waiting · ${wait} job${wait === 1 ? '' : 's'} in the queue` };
  if (run) return { tone: 'ok', label: `Active · ${run} job${run === 1 ? '' : 's'} running` };
  if (s.status === 'active' || s.status === 'stale' || s.status == null) return { tone: 'neutral', label: mine.some((j) => j.state !== 'finished') ? 'Idle · no jobs running' : 'Idle · no jobs' };
  return SESSION_STATUS[s.status] || { tone: 'neutral', label: s.status };
}

// "active", for the header's count and the Sessions view: not ended and not Quiet
export function sessionActive(s, now, jobs) {
  if (!s || typeof s !== 'object') return false;
  const st = sessionStatus(s, now, arr(jobs));
  return st !== SESSION_STATUS.ended && st !== SESSION_STATUS.stale;
}

export function TabLink({ tabId, children }) {
  const { tabsById } = useApp();
  const t = tabsById[tabId];
  if (!t) return children ?? null;
  return <a className="tab-link" href={`#tab=${encodeURIComponent(tabId)}`}>{children ?? t.title}</a>;
}

// A flag's own severity decides its colour; without one its check does: a spike, an overdue checkpoint, a stall, a job over its memory or an unconfirmed stop is a
// warning, anything else (NaN loss, a full disk, an unknown check) red.
const WATCH_RULES = /^(grad_norm_spike|checkpoint_age|loss_spike|stall|stalled|unconfirmed|slow|throughput_drop|over_ram)$/;
const FLAG_TONE = (f) => {
  const sev = String(f.severity ?? f.level ?? '').toLowerCase();
  if (/^(warn|warning|watch|info|notice)$/.test(sev)) return 'watch';
  if (sev) return 'bad';
  return WATCH_RULES.test(typeof f.rule === 'string' ? f.rule : '') ? 'watch' : 'bad';
};
// a neutral card, collapsed to one row "● 2 things look off ›" (red dot = a red flag). Opened, each flag is a row: a small dot, the message, and the job / age / session / tab / check in muted text.
const FLAGS_WHY = 'Automatic checks. The agent session that owns the job is told and should look into it.';
// the collapsed row names what is off: "<job> <check>" per flag ("distill-v3 student gradient spike"), joined by " · "
const RULE_WORDS = { grad_norm_spike: 'gradient spike', checkpoint_age: 'checkpoint overdue', loss_spike: 'loss spike', nan_loss: 'NaN loss', nan: 'NaN loss',
  stall: 'stalled', stalled: 'stalled', over_ram: 'more memory than asked for', unconfirmed: 'stop not confirmed', disk: 'disk almost full', disk_full: 'disk almost full' };
export function flagName(f, jobsById) {
  const job = f.job_id != null ? jobsById[f.job_id] : null;
  const who = job && typeof job.label === 'string' ? job.label.replace(/\s*\([^)]*\)\s*/g, ' ').trim() : '';
  const rule = typeof f.rule === 'string' ? f.rule : '';
  const what = RULE_WORDS[rule] || (rule ? rule.replace(/[_-]+/g, ' ') : cutWords(typeof f.msg === 'string' ? f.msg : '', 40).replace(/[.…]+$/, ''));
  return [who, what].filter(Boolean).join(' ') || 'a check';
}
function Flags() {
  const { state, now, sessionsById, jobsById } = useApp();
  const [open, setOpen] = useState(false);
  const flags = arr(state.flags);
  if (!flags.length) return null;
  const tone = flags.some((f) => FLAG_TONE(f) === 'bad') ? 'bad' : 'watch';
  const nameList = flags.map((f) => flagName(f, jobsById));
  const names = nameList.join(' · ');
  return (
    <section className={`flags flags-${tone} ${open ? 'is-open' : ''}`} aria-label="Open anomaly flags">
      {/* the explanation is the card's accessible description while collapsed (aria-describedby), and the
          first line of the opened card, in full, on every width. The desktop row keeps a one-line preview of it. */}
      <button type="button" className="flags-head flags-toggle" aria-expanded={open} aria-controls="flags-list" aria-describedby="flags-why" onClick={() => setOpen((v) => !v)}>
        <span className={`flags-dot tone-${tone}`} aria-hidden="true" />
        {/* the spoken severity is the row's real highest one */}
        <span className="sr-only">{tone === 'bad' ? 'Unusual: ' : 'Watch: '}</span>
        <span className="flags-txt">
        <span className="flags-line">
          <span className="flags-count">{flags.length === 1 ? 'Something looks off' : `${flags.length} things look off`}</span>
          {/* what is off, named in the row (ellipsis at the row width on a wide screen, up to 2 lines on a phone) */}
          {/* each name keeps its separator glued to its first word; a separator that would start a line sits in the clipped
              strip left of the row, so no line starts or ends with "·" */}
          {!open && <span className="flags-names" title={names}><span className="flags-colon">: </span>{nameList.map((n, i) => {
            const sp = n.indexOf(' ');
            const first = sp > 0 ? n.slice(0, sp) : n, rest = sp > 0 ? n.slice(sp) : '';
            return <span key={i} className="fn">{i ? <wbr /> : null}<span className="nw">{i ? <span className="fsep">{' · '}</span> : null}{first}</span>{rest}</span>;
          })}</span>}
        </span>
          {/* phone: a muted second line naming what is off, cut between words ("Distill-v3 student gradient spike · …") */}
          {!open && <FitText as="span" className="flags-sub" text={nameList.join(' · ')} />}
        </span>
        <span className="chev flags-chev" aria-hidden="true" />
      </button>
      <p id="flags-why" className="flags-why" hidden={!open}>{FLAGS_WHY}</p>
      {open && (
        <ul id="flags-list" className="flags-list">
          {flags.map((f) => {
            const job = f.job_id != null ? jobsById[f.job_id] : null;
            const sess = f.session_id != null ? sessionsById[f.session_id] : null;
            return (
              <li key={f.id} className={`flag flag-${FLAG_TONE(f)}`} title={f.rule ? `Check: ${f.rule}` : undefined}>
                <span className={`flag-dot tone-${FLAG_TONE(f)}`} aria-hidden="true" />
                <div className="flag-body">
                  {/* the severity in words, not colour only: "Watch" (amber) or "Unusual" (red) */}
                  <p className="flag-msg"><span className={`pill pill-${FLAG_TONE(f)} flag-sev`}>{FLAG_TONE(f) === 'bad' ? 'Unusual' : 'Watch'}</span><Keep>{typeof f.msg === 'string' ? f.msg : String(f.msg ?? '')}</Keep></p>
                  <p className="flag-meta">
                    {job && <span className="flag-job"><span className="flag-k">Job: </span>{job.label}</span>}
                    <span className="nowrap flag-age">{ago(f.created_at, now)}</span>
                    {sess && <span><span className="flag-k">Session: </span>{sess.name}</span>}
                    {f.tab_id && <span><span className="flag-k">Tab: </span><TabLink tabId={f.tab_id} /></span>}
                    {f.rule && <span><span className="flag-k">Check: </span><code className="flag-rule">{f.rule}</code></span>}
                  </p>
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

function OffBadge({ backend }) {
  const { state } = useApp();
  const b = obj(obj(state.settings).backends);
  if (!state.settings || b[backend] !== false) return null;
  return <Pill tone="neutral">Switched off in settings</Pill>;
}

// the guard's reason when it says nothing but the swap growth the swap bar already shows
// ("Swap grew 48 MB since the start (limit 64 MB)"); anything joined to it (";", " and ", another clause) keeps the reason visible
const SWAP_ONLY_RE = /^swap grew (by )?[\d.,]+ ?[kmg]i?b( since (the )?start)?( \(limit [\d.,]+ ?[kmg]i?b\))?\.?$/i;
function MacCard({ board }) {
  const { state, controls } = useApp();
  const m = obj(state.mac);
  const usedGb = m.ram_total_gb != null && m.ram_available_gb != null ? m.ram_total_gb - m.ram_available_gb : null;
  const pressure = { normal: ['ok', 'Normal'], warn: ['watch', 'Tight'], critical: ['bad', 'Critical'] }[m.pressure] || ['neutral', m.pressure || 'unknown'];
  const guard = obj(state.guard);
  const bySwap = !unsupported(state, 'strict');          // (Windows: free memory decides alone, whatever swap does)
  const swapTone = !bySwap ? 'neutral' : { ok: 'neutral', watch: 'watch', tripped: 'bad' }[guard.status] || 'neutral';
  const baseline = guard.swap_baseline_mb;
  // the swap bar is scaled to the guard's limit (baseline + allowed growth), with the limit drawn as a tick like the fan
  // bars: the limit sits at 80% of the bar. colours: slate normally, amber while the guard watches, red when tripped.
  const growth = isFinite(obj(state.settings).swap_growth_mb) && obj(state.settings).swap_growth_mb > 0 ? +obj(state.settings).swap_growth_mb
    : (() => { const mm = /limit (\d+(?:\.\d+)?) ?MB/i.exec(typeof guard.reason === 'string' ? guard.reason : ''); return mm ? +mm[1] : null; })();
  const swapLimit = bySwap && growth != null && (guard.mode === 'growth' || guard.mode == null) ? (baseline > 0 ? baseline : 0) + growth : null;
  // the swap bar is scaled to the guard limit itself (64 MB = 100%), its label "48 MB of 64 MB guard limit"
  const swapScale = swapLimit || null;
  return (
    <Card title="Computer" className="computer computer-mac" sub={m.cores ? `${m.cores} CPU cores · this computer` : 'This computer'} right={<OffBadge backend="mac" />}>
      <div className="mac-meters">
      <Meter label="CPU" value={pct(m.cpu_pct)} frac={m.cpu_pct / 100} />
      <Meter label="GPU" value={pct(m.gpu_pct)} frac={m.gpu_pct / 100} />
      <Meter label="Memory (RAM)" value={usedGb != null ? `${gb(usedGb)} of ${gb(m.ram_total_gb)}` : '–'}
        frac={usedGb != null ? usedGb / m.ram_total_gb : null} tone={pressure[0] === 'ok' ? 'neutral' : pressure[0]}
        note={<>Memory pressure: <Pill tone={pressure[0]}>{pressure[1]}</Pill></>} />
      <Meter label="Swap in use" value={swapLimit ? `${mb(m.swap_used_mb)} of ${mb(swapLimit)} guard limit` : mb(m.swap_used_mb)}
        frac={swapScale ? m.swap_used_mb / swapScale : m.swap_total_mb ? m.swap_used_mb / m.swap_total_mb : null} tone={swapTone}
        note={!bySwap ? 'Swap = memory spilled to disk. The memory guard goes by free memory, not by swap.' : <>Swap = memory spilled to disk. When it grows too far while memory is short, the memory guard stops a job.
          {baseline > 0 && ` ${mb(baseline)} was already there; only growth above that counts.`}</>} />
      </div>
      {/* the memory guard's state, mode and reason are here too (the read-only header pill is not a button) */}
      {guard.status && (
        <div className="guard-row">
          <div className="kv"><span>Memory guard</span><b><Pill tone={{ ok: 'ok', watch: 'watch', tripped: 'bad' }[guard.status] || 'neutral'}>{{ ok: 'OK', watch: 'Watching', tripped: 'Tripped' }[guard.status] || String(guard.status)}</Pill>{guard.mode && bySwap ? <span className="muted guard-mode"> · {String(guard.mode)} mode</span> : null}</b></div>
          {/* the guard's "Swap grew 48 MB since the start (limit 64 MB)" repeats the swap bar's label, so it is said once
              (the bar); any other reason is shown, and the header's Guard details still carry it */}
          {/* only the exact swap sentence is hidden; a joined reason ("swap grew by 80 MB; memory pressure critical") stays */}
          {typeof guard.reason === 'string' && guard.reason && !(swapLimit && SWAP_ONLY_RE.test(guard.reason.trim())) && <p className="small muted guard-why">{guard.reason}</p>}
        </div>
      )}
      <LeaseMeters b="mac" board={board} />
      {controls && <controls.MacHeat />}
    </Card>
  );
}

function CloudCard({ backend, board }) {
  const { state, now, sessionsById } = useApp();
  const c = obj(state.cloud)[backend];
  const name = backendName(backend);
  const sub = backend === 'colab' ? 'Google Colab (free cloud GPU)' : 'Kaggle notebooks (free cloud GPU)';
  if (!c) {
    return (
      <Card title={name} className={`computer computer-${backend}`} sub={sub} right={<OffBadge backend={backend} />}>
        <Empty>No session has reported {name} capacity yet.</Empty>
        <LeaseMeters b={backend} board={board} cloudGpuOnly />
      </Card>
    );
  }
  const vramFrac = c.vram_total_gb ? c.vram_used_gb / c.vram_total_gb : null;
  const heldLease = board.granted.find((l) => l.backend === backend && (l.gpu === true || l.gpu === 1));
  const heldIdle = heldLease && !(c.vram_used_gb > 0) ? (heldLease.vram_gb > 0 ? heldLease.vram_gb : c.vram_total_gb || null) : null;
  const reportedAt = c.ts ?? c.updated_at ?? c.created_at;
  const reporter = c.session_id && sessionsById[c.session_id];
  return (
    <Card title={name} className={`computer computer-${backend}`} sub={sub} right={<OffBadge backend={backend} />}>
      <div className="kv"><span>GPU</span><b>{c.gpu ? `${c.gpu_count > 1 ? `${c.gpu_count} × ` : ''}${c.gpu}` : 'None'}</b></div>
      {/* a slot held by a job that isn't running reads "15 GB held · idle" */}
      <Meter label="GPU memory (VRAM)" value={heldIdle ? `${gb(heldIdle)} held · idle` : c.vram_total_gb ? `${gb(c.vram_used_gb ?? 0)} of ${gb(c.vram_total_gb)}` : '–'} frac={vramFrac} held={!!heldIdle} />
      {backend === 'colab' && (
        <div className="kv"><span>Runtime left</span><b>{c.runtime_left_min == null ? '–' : c.runtime_left_min <= 0 ? 'None (used up)' : duration(c.runtime_left_min * 60)}</b></div>
      )}
      {backend === 'kaggle' && (
        <Meter label="Weekly GPU quota left"
          value={c.weekly_quota_total_h ? `${num(c.weekly_quota_left_h)} h of ${num(c.weekly_quota_total_h)} h` : '–'}
          frac={c.weekly_quota_total_h ? c.weekly_quota_left_h / c.weekly_quota_total_h : null}
          tone={c.weekly_quota_total_h && c.weekly_quota_left_h / c.weekly_quota_total_h < QUOTA_LOW ? 'watch' : 'neutral'} />
      )}
      {(reporter || reportedAt) && (
        <p className="small muted">Reported{reporter ? ` by ${reporter.name}` : ''}{reportedAt ? ` ${ago(reportedAt, now)}` : ''}</p>
      )}
      <LeaseMeters b={backend} board={board} cloudGpuOnly />
    </Card>
  );
}

// every resource a lease holds as its own visible pill, the GPU named where the computer reported it
// ("GPU · Tesla T4 (15 GB)"); nothing is hover-only
function leaseParts(l, cloud) {
  const parts = [];
  if (l.cpu_cores) parts.push(`${num(l.cpu_cores)} core${l.cpu_cores === 1 ? '' : 's'}`);
  if (l.ram_gb) parts.push(`${gb(l.ram_gb)} RAM`);
  if (l.gpu) {
    const c = obj(obj(cloud)[l.backend]);
    const name = typeof c.gpu === 'string' && c.gpu.trim() ? c.gpu.trim() : '';
    const vram = l.vram_gb ? gb(l.vram_gb) : '';
    parts.push(name ? `GPU · ${name}${vram ? ` (${vram})` : ''}` : vram ? `GPU (${vram})` : 'GPU');
  }
  return parts;
}
// the session's own words, when they say more than the pills (a word the pills don't show)
function holdingExtra(holding, shown) {
  const h = typeof holding === 'string' ? holding.trim() : '';
  if (!h) return '';
  const seen = shown.toLowerCase();
  const words = h.toLowerCase().split(/[^a-z0-9.]+/).filter((w) => w && w.length > 1);
  return words.some((w) => !seen.includes(w)) ? h : '';
}

function leaseText(l) {
  const parts = [backendName(l.backend)];
  if (l.cpu_cores) parts.push(`${num(l.cpu_cores)} core${l.cpu_cores === 1 ? '' : 's'}`);
  if (l.ram_gb) parts.push(`${gb(l.ram_gb)} RAM`);
  if (l.gpu) parts.push(l.vram_gb ? `GPU ${gb(l.vram_gb)}` : 'GPU');
  return parts.join(' · ');
}

function Sessions() {
  const { state, now, controls, leasesById } = useApp();
  const [showEnded, setShowEnded] = useState(false);
  const all = arr(state.sessions);
  const live = all.filter((s) => s.status !== 'ended');
  const ended = all.filter((s) => s.status === 'ended');
  // the same "active" as the header's "2 active sessions" (the coordinator's status), so "3 sessions · 2 active" reconciles
  const nActive = live.filter((s) => sessionActive(s, now, state.jobs)).length;   // the header's helper
  const list = showEnded ? [...live, ...ended] : live;
  return (
    <Card id="sec-sessions" className="flat-phone" title="Agent sessions"
      sub={<>{live.length ? <b className="sess-count">{`${live.length} session${live.length === 1 ? '' : 's'} · ${nActive} active`}</b> : null}{live.length ? ' · ' : ''}Each one is an AI coding agent (or a shell) working on a task. Priority decides who gets the computer first.</>}>
      {!list.length && <Empty>No active sessions right now.</Empty>}
      <ul className="sessions">
        {list.map((s) => {
          const st = sessionStatus(s, now, arr(state.jobs), state.queue), waits = arr(state.queue).some((l) => l && l.session_id === s.id);
          // (`loadcap run` gives its command as the task and as what the session holds: said once)
          const holding = s.task && s.holding === s.task ? '' : s.holding;
          const granted = arr(s.leases).map((id) => leasesById[id]).filter((l) => l && l.status === 'granted');
          return (
            <li key={s.id} className={`session ${controls && s.status !== 'ended' ? 'has-ctl' : ''}`}>
              <div className="session-top">
                <div className="session-name">
                  {/* the session's colour dot before its name, as everywhere else */}
                  <b className={`sess sess-c${sessionHue(s.id, state.sessions)} session-title`}><span className="sess-dot" aria-hidden="true" />{s.name || s.id}</b>
                  <Pill tone={st.tone}>{st.label}</Pill>
                </div>
              </div>
              {controls && <controls.SessionControls session={s} />}
              {s.task && <p className="session-task"><Keep>{s.task}</Keep></p>}
              <div className="session-meta">
                {/* the priority select shows it when the controls are there */}
                <span className={controls && s.status !== 'ended' ? 'sr-only' : ''}>{priorityText(s.priority)}</span>
                {/* the resource pills say what the session holds; the "Holding: …" text is omitted when there are
                    pills (the session's own summary is the group's label and tooltip). Without pills the text stays. */}
                {granted.length ? (
                  <span className="hold-group" role="group" aria-label={`Holding: ${s.holding || granted.map(leaseText).join('; ')}`}>
                    {granted.map((l) => (
                      <span key={l.id} className="lease-set">
                        <span className="lease-where">{backendName(l.backend)}</span>
                        {leaseParts(l, state.cloud).map((t) => <span key={t} className="lease-chip">{t}</span>)}
                      </span>
                    ))}
                  </span>
                ) : (holding || !waits) && <span><span className="muted">{waits ? 'Waiting:' : 'Holding:'}</span> {holding ? <Keep>{holding}</Keep> : 'nothing'}</span>}
                {granted.length > 0 && (() => {
                  const extra = holdingExtra(holding, granted.map((l) => [backendName(l.backend), ...leaseParts(l, state.cloud)].join(' ')).join(' '));
                  return extra ? <span className="hold-extra muted"><Keep>{extra}</Keep></span> : null;
                })()}
                {arr(s.tab_ids).map((t) => <TabLink key={t} tabId={t} />)}
                <span className="muted">Last check-in {ago(s.last_heartbeat, now)}</span>
              </div>
            </li>
          );
        })}
      </ul>
      {ended.length > 0 && (
        <button type="button" className="btn btn-quiet btn-more" aria-expanded={showEnded} onClick={() => setShowEnded((v) => !v)}>
          {showEnded ? 'Hide ended sessions' : `Show ${ended.length} ended session${ended.length > 1 ? 's' : ''}`}<span className="chev" aria-hidden="true" />
        </button>
      )}
    </Card>
  );
}

// Every job in one table; below 640 px each row is a card. `compact` (All jobs): on a phone a short row per job that opens on a tap. In bucket order: Needs you,
// Running, Queued (by position), Paused, Finished (newest first).
const BUCKET_RANK = { needs: 0, running: 1, queued: 2, paused: 3, other: 3, stopped: 4, finished: 5 };
export function sortByBucket(jobs, board, controls) {
  const key = (j) => {
    const b = jobBucket(board, j, controls);
    const lane = b.key === 'queued' ? Math.max(0, LANES.indexOf(b.row.backend)) : 0;
    // Paused in the board's order (a job that keeps a queue place first, #1 before #2; then the newest pause)
    if (b.key === 'paused') return [BUCKET_RANK.paused, 0, board.paused.findIndex((x) => x.id === j.id), 0];
    return [BUCKET_RANK[b.key] ?? 3, lane, b.key === 'queued' ? b.pos : 0, -(j.updated_at ?? 0)];
  };
  const keyed = jobs.map((j) => [key(j), j]);
  keyed.sort((x, y) => { for (let i = 0; i < 4; i++) if (x[0][i] !== y[0][i]) return x[0][i] - y[0][i]; return 0; });
  return keyed.map((x) => x[1]);
}

// leftOut: finished jobs that the state leaves out and that would belong in this table
export function JobsTable({ jobs, showSession = true, showTab = true, compact = false, leftOut = 0 }) {
  const ctx = useApp();
  const { now, controls, sessionsById, state } = ctx;
  const board = useMemo(() => buildBoard(state), [state]);
  const relaunched = useMemo(() => relaunchedSet(state.events), [state.events]);
  const { open: openDetail } = useDetail();
  const phone = usePhone();
  if (!jobs.length) return <Empty>No jobs yet.</Empty>;
  const finN = jobs.filter((j) => j.state === 'finished').length;
  const firstFin = jobs.find((j) => j.state === 'finished');
  return (
    <TableWrap>
      <table className={`jobs stack ${compact ? 'jobs-compact' : ''}`}>
        <thead>
          <tr>
            {/* no "Last saved" column: "saved 6 min ago" is in the progress line; Controls sized to content */}
            <th>Job</th><th>State and why</th>{controls && <th className="th-actions">Controls / result</th>}
            <th>Progress</th>
          </tr>
        </thead>
        <tbody>
          {jobs.map((j) => {
            const ck = checkpointTone(j, now);
            const b = jobBucket(board, j, controls, state, now);
            const rests = b.key === 'paused' || b.key === 'stopped';
            const why = b.key === 'queued'
              ? ((controls && controls.queueWhy && controls.queueWhy(b.row, b.idx, b.group, ctx)) || plainQueueReason(b.row, b.idx, b.group, ctx))
              : b.key === 'needs' ? null
                // a paused job's line is how it resumes and its queue rank; the pill carries the cause (never repeated)
                : rests ? <ResumeLine how={resumeHow(j, controls, state)} rank={b.rank} />
                  : (controls && controls.heatPauseText(j)) || ownerWords(whyPaused(j), controls);
            const s = sessionsById[j.session_id];
            const since = b.key === 'running' && j.state === 'running' ? runningSince(j, board.granted.find((l) => l.job_id === j.id)) : null;
            // a collapsed phone row keeps one muted line: where · session · the reason or the ETA
            const eta = j.state === 'running' ? etaText(j) : null;
            // a failed job's card names the failure
            const failWhy = b.key === 'finished' ? whyPaused(j) : '';
            const reason = b.key === 'needs' ? b.blocker && b.blocker.text : b.key === 'running' ? (eta ? eta.text : null)
              : b.key === 'finished' ? (failWhy ? failEnded(failWhy, ago(j.updated_at, now)) : `ended ${ago(j.updated_at, now)}`) : why || (b.blocker && b.blocker.text) || b.place;
            // the pill row names the machine only; the session is its own line under the bar (one phone card anatomy:
            // title + pills / bar + % / session / reason or meta / actions). A finished job is a one-line row (name · ending · when).
            const line = backendName(j.backend);
            const fin = b.key === 'finished';
            // a finished job is the same one-line row in All jobs and tab Jobs (name, then ending pill · when, muted)
            const rc = compact || fin;
            // the desktop Controls cell of a finished job shows its result (best metric, else how it ended), not a dash
            const fml = fin ? metricLine(jobMetrics(state, j)) : null;
            const finResult = fin ? (fml ? fml.join(' · ') : endingText(j, wasRelaunched(relaunched, j), !!controls)) : null;
            // on a phone the whole card opens the job's drawer (it has every detail); no separate chevron
            return (
              <tr key={j.id} className={[rc ? 'is-compact' : '', fin ? 'is-finished fin-row' : '', j === firstFin ? 'fin-first' : '', rests ? 'is-paused-row' : ''].filter(Boolean).join(' ') || undefined}
                onClick={rc ? (e) => { if (!e.target.closest('button, a, select, input, textarea, label, [role="menu"]') && window.matchMedia(PHONE_MQ).matches) openDetail({ job: j.id }, e.currentTarget.querySelector('.job-name-btn')); } : undefined}>
                <td className="job-label cell-title">
                  {/* phone: the finished group opens with its heading "Finished (n)" */}
                  {j === firstFin && <span className="fin-head" role="heading" aria-level={3}>Finished ({finN + leftOut})</span>}
                  <span className="job-name">{rc
                    ? <button type="button" className="job-name-btn" data-job={j.id} aria-haspopup="dialog" onClick={(e) => { e.stopPropagation(); openDetail({ job: j.id }, e.currentTarget); }}><Words>{j.label || j.id}</Words></button>
                    : <Words>{j.label || j.id}</Words>}</span>
                  {rc && (
                    <div className="job-line2">
                      {rests ? <PausedPill job={j} /> : <Pill tone={b.tone}>{b.state || b.label}{b.key === 'finished' && wasRelaunched(relaunched, j) ? ' · relaunched' : ''}</Pill>}
                      <span className="job-line">{line}</span>
                    </div>
                  )}
                  {/* the phone card's JobFlags pills, under the title / state line (Slowed (fans), Checkpoint overdue,
                      Stops after next save); the saved time is in the meta line only */}
                  {compact && <JobFlags job={j} className="job-warns" />}
                  {/* the reason wraps in full (no ellipsis); past 3 lines it folds with the description's "more" */}
                  {rc && fin && typeof j.updated_at === 'number' && <span className="job-when-p">{ago(j.updated_at, now)}</span>}
                  {compact && !fin && s && <div className="job-sess-p"><SessionTag id={j.session_id} /></div>}
                  {compact && reason && <MoreText className="job-reason" lines={3} what="reason">{reason}</MoreText>}
                  {/* phone paused card: one muted line "session · how it resumes · #n" (replaces the session line and the
                      resume line there; both stay on a wide screen and in the drawer) */}
                  {compact && rests && <p className="job-pline"><span className="seps"><Seps>
                    {s ? <SessionTag id={j.session_id} /> : null}<span className="pline-how">{resumeHow(j, controls, state)}</span>{b.rank ? <span>{b.rank}</span> : <span className="c-pline-where">on {backendName(j.backend)}</span>}
                  </Seps></span></p>}
                  {/* the collapsed phone card carries [primary] [⋯] for every unfinished job, so Details, Stop after
                      epoch and Cancel job… are one ⋯ away without opening the card */}
                  {compact && phone && controls && j.state !== 'finished' && <div className="job-line-act"><controls.JobControls job={j} onDetails={(el) => openDetail({ job: j.id }, el)} /></div>}
                  <div className="job-sub">
                    <span>{backendName(j.backend)}</span>
                    {showSession && <span>{s ? <SessionTag id={j.session_id} /> : '–'}</span>}
                    {showTab && j.tab_id && <span><TabLink tabId={j.tab_id} /></span>}
                  </div>
                </td>
                <td className="cell-state">
                  <div className="st-badges">
                    {/* the job's own state label ("Needs relaunch"), as on Now and in the drawer.
                        a relaunched finished job says so, as in History ("Failed · relaunched") */}
                    {rests ? <PausedPill job={j} /> : <Pill tone={b.tone}>{b.state || b.label}{b.key === 'finished' && wasRelaunched(relaunched, j) ? ' · relaunched' : ''}</Pill>}
                  </div>
                  {/* the modifiers as JobFlags pills right under the state pill (desktop rows, tab Jobs on a phone) */}
                  <JobFlags job={j} className="st-flags" />
                  <div className="st-why">
                    {b.blocker && <div className={`why-text held-why tone-${b.blocker.tone}`}>{b.blocker.text}</div>}
                    {why && <div className="why-text">{why}</div>}
                    {b.place && !rests && <div className="why-text place-text">{b.place}</div>}
                  </div>
                </td>
                {/* a finished job has no actions: a muted dash that says so (not a blank cell) */}
                {controls && <td className="cell-actions">{j.state === 'finished'
                  ? <span className="no-actions fin-result" title="No actions (finished)"><span className="sr-only">No actions. Result: </span>{finResult}</span>
                  : compact && phone ? null   /* on the phone card these controls sit on the card's action line */
                    : <controls.JobControls job={j} grid onDetails={(el) => openDetail({ job: j.id }, el)} />}</td>}
                <td className="cell-progress">
                  {/* (a command has no steps, so nothing is known of its progress: when it ended says more) */}
                  {fin && !hasSteps(j) ? <span className="muted small progress-none">ended {ago(endedAt(j), now)}</span> : <Progress value={j.progress ?? (j.total_steps ? j.step / j.total_steps : null)}
                    tone={b.key === 'attention' || b.key === 'needs' ? 'needs' : barTone(j)} />}
                  <div className="small muted step-line">
                    <span className="seps"><Seps>
                      {!hasSteps(j) ? (since ? `running ${duration(ageSec(since, now))}` : null) : `${j.step != null ? `step ${num(j.step)}` : 'no steps yet'}${j.total_steps ? ` of ${num(j.total_steps)}` : ''}`}
                      {j.epoch != null ? `epoch ${num(j.epoch)}` : null}
                      {hasSteps(j) && <span className="saved-at">{j.last_checkpoint_at ? `saved ${ago(j.last_checkpoint_at, now)}` : 'not saved yet'}</span>}
                    </Seps></span>
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </TableWrap>
  );
}

// under a table of jobs, when the state has only the newest finished ones
export function OlderNote({ children }) {
  return <p className="muted small jobs-older">{children} <a href={viewHref('history')} onClick={(e) => { e.preventDefault(); goTo('history'); }}>History</a>.</p>;
}

const LEVEL = { info: ['neutral', 'Info'], warn: ['watch', 'Warning'], error: ['bad', 'Error'] };

export function Activity({ events, limit = 25 }) {
  // the overview passes limit 10; "Show all N" opens the rest
  const { now, sessionsById } = useApp();
  const [more, setMore] = useState(false);
  if (!events.length) return <Empty>Nothing has happened yet.</Empty>;
  const shown = more ? events : events.slice(0, limit);
  return (
    <>
      <ul className="feed act-feed">
        {shown.map((e) => {
          const lv = LEVEL[e.level] || LEVEL.info;
          return (
            // one fixed grid so every message starts at the same x. Desktop: [time 72][source chip 140][severity dot 16]
            // [message][tab link]. Phone: line 1 = source chip, dot, time; line 2 = the message; line 3 = the tab link.
            <li key={e.id ?? `${e.created_at}${e.msg}`} className={`feed-item act-row feed-src-${eventSrc(e)}`}>
              <time className="act-time">{ago(e.created_at, now)}</time>
              <span className="act-who">
                <SourceTag source={e.source} system={eventSrc(e) === 'system'} plain={!(e.session_id && sessionsById[e.session_id])} />
                {e.session_id && sessionsById[e.session_id] && <span className="act-src" title={String(sessionsById[e.session_id].name)}>{sessionsById[e.session_id].name}</span>}
              </span>
              {/* warnings and errors say so in words ("● Warning").
                  info rows have no dot and no reserved column; a level badge sits before the message, in its cell
                  (desktop), or on line 1 (phone) */}
              <span className="act-body">
                {lv[0] !== 'neutral' && <span className={`act-dot act-lvl tone-${lv[0]}`} aria-label={lv[1]} title={lv[1]}>{lv[1]}</span>}
                <span className="feed-msg act-msg">{e.msg}</span>
              </span>
              {e.tab_id ? <span className="act-sub"><TabLink tabId={e.tab_id} /></span> : <span className="act-sub is-empty" aria-hidden="true" />}
            </li>
          );
        })}
      </ul>
      {events.length > limit && (
        <button type="button" className="btn btn-quiet btn-more" aria-expanded={more} onClick={() => setMore((v) => !v)}>
          {more ? 'Show fewer' : `Show all ${events.length}`}<span className="chev" aria-hidden="true" />
        </button>
      )}
    </>
  );
}

// a version's result is its best score, and says so ("best 71.8% top-1"), unless it already names which value it is
export function resultText(t) {
  const s = typeof t === 'string' ? t.trim() : t == null ? '' : String(t);
  if (!s) return '–';
  if (!/\d/.test(s) || /\b(best|latest|last|final)\b/i.test(s)) return s;
  return `best ${s}`;
}

// on a phone each version is one short row (name · version · result · when); its chevron shows the rest.
export function VersionsTable({ versions }) {
  const { now, sessionsById } = useApp();
  const [openRows, setOpenRows] = useState({});
  if (!versions.length) return <Empty>No versions recorded yet.</Empty>;
  return (
    <TableWrap>
      <table className="stack versions">
        <thead><tr><th>What</th><th>By</th><th>Version</th><th>Kind</th><th>Result</th><th>What changed</th><th>Session</th><th>Tab</th><th>When</th></tr></thead>
        <tbody>
          {versions.map((v) => {
            const k = v.id ?? `${v.artifact}${v.version}`;
            const open = !!openRows[k];
            return (
            <tr key={k} className={open ? 'is-expanded' : 'is-compact'}>
              <td className="cell-title"><Words>{v.artifact}</Words>
                <button type="button" className="row-toggle" aria-expanded={open} aria-label={`${open ? 'Hide' : 'Show'} details of ${v.artifact} ${v.version}`}
                  onClick={() => setOpenRows((o) => ({ ...o, [k]: !o[k] }))}><span className="chev" aria-hidden="true" /></button>
              </td>
              <td className="cell-state"><SourceTag source={v.source} plain /></td>
              <td className="v-key" data-label="Version"><code>{v.version}</code></td>
              <td className="v-more" data-label="Kind">{v.kind || '–'}</td>
              <td className={`v-key ${v.metric ? '' : 'v-empty'}`} data-label="Result">{resultText(v.metric)}</td>
              <td className="why v-more" data-label="What changed">{v.change || '–'}</td>
              <td className="v-more" data-label="Session">{sessionsById[v.session_id]?.name || '–'}</td>
              <td className="v-more" data-label="Tab">{v.tab_id ? <TabLink tabId={v.tab_id} /> : '–'}</td>
              <td className="nowrap v-key v-when" data-label="When">{ago(v.created_at, now)}</td>
            </tr>
            );
          })}
        </tbody>
      </table>
    </TableWrap>
  );
}

function HowToRead({ id, onClose }) {
  const { controls, state } = useApp();
  const training = hasTraining(state);
  return (
    <section className="howto" id={id} aria-label="How to read this page">
      {/* the full guide, opened from the help popover's "Read the full guide" (or a phone sheet); it closes here */}
      <div className="howto-head"><h2 className="howto-title">How to read this page</h2>{onClose && <button type="button" className="btn btn-quiet howto-close" onClick={onClose}>Close guide</button>}</div>
      <p>
        This page shows the builds, tests and training runs that your AI coding agents (and you) run through
        loadcap on this machine, and on free cloud GPUs (Google Colab, Kaggle) through the optional relay. Long
        training runs can be paused and resumed without losing work.
      </p>
      {/* the short reading notes of the help popover live here (the only reading guide) */}
      <p><b>Now</b> shows what needs {controls ? 'you' : 'the owner'} first, then what runs, waits and is paused. {TOUCH_WORD} a job for every detail.</p>
      <p><b>Asked for</b> is what a job wants to have, <b>uses</b> what it takes at the moment. When everything is asked for, the next job waits.</p>
      {training && <p>Solid lines and bars are <b>ours</b> (run here); dashed violet ones are <b>published research</b>; your own inputs are grey.</p>}
      {training && <ul className="legend legend-key">
        <li><span className="key key-agent" />{SOURCE_KEY.agent} · your agents' work</li>
        <li><span className="key key-research" />{SOURCE_KEY.research} (not re-run here)</li>
        <li><span className="key key-user" />{SOURCE_KEY.user}</li>
      </ul>}
      {/* rows carry a tag only when they don't come from the agent */}
      <p className="legend-tags">
        Rows without a tag come from your agents. Tags mark the rest: <span className="src src-user">You</span> your own input,{' '}
        <span className="src src-research">Research</span> numbers from papers, <span className="src src-system">System</span> the
        coordinator itself (memory guard, sleep and wake).
      </p>
    </section>
  );
}

const TOUCH_WORD = TOUCH ? 'Tap' : 'Click';
// The overview's views as a row of chips. They are links, so back / forward move between views, with the semantics of tabs: aria-selected, a roving tabindex,
// and keys (chipKeys). "How to read this" is at its end; on the owner's phone it is in the ⋯ sheet.
function ViewBar({ items, current, howOpen, onHow, sheet }) {
  const listRef = useRef(null);
  const [fades, check] = useFades(listRef);
  useLayoutEffect(() => {                   // keep the current view's chip visible in the scrolling row (horizontally only)
    const el = listRef.current;
    snapEnd(el);                            // the far end of the row is a snap point too
    const a = el && el.querySelector('[aria-current="page"]');
    if (a) {
      // a hidden current chip is brought to its snap point (16 px in): the row at rest never shows part of a label at its left edge
      const l = a.offsetLeft - el.offsetLeft, r = l + a.offsetWidth, pad = 16;
      if (l < el.scrollLeft + pad || r > el.scrollLeft + el.clientWidth - pad) el.scrollLeft = Math.max(0, Math.min(el.scrollWidth - el.clientWidth, l - pad));
    }
    check();
    const onResize = () => { snapEnd(listRef.current); check(); };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, [current]);
  return (
    <nav className={`secnav viewbar chipnav ${sheet ? 'how-in-sheet' : ''}`} aria-label="Views of the overview">
      <div className={`secnav-scroll ${fades}`}>
        <div className="secnav-list chip-row" ref={listRef} onScroll={check} role="tablist" aria-label="Overview sections" onKeyDown={chipKeys}>
          {items.map((it) => {
            const on = current === it.id;
            return (
              <a key={it.id} href={`#tab=overview&view=${it.id}`} id={`vtab-${it.id}`} role="tab" data-chip=""
                className={`chip ${on ? 'is-active' : ''} ${it.tone ? `tone-${it.tone}` : ''}`}
                aria-selected={on} aria-current={on ? 'page' : undefined} tabIndex={on ? 0 : -1}
                title={it.tone === 'watch' ? `${it.label}: holds a job that needs attention` : undefined}>
                {it.label}{it.count != null && <>{' '}<span className="secnav-count chip-n">{it.count}</span></>}
              </a>
            );
          })}
        </div>
      </div>
      {/* "How to read this" alone holds the reading guide: it opens the guide section under the bar */}
      <button type="button" className="btn btn-quiet secnav-how" aria-expanded={!!howOpen} aria-controls={howOpen ? 'howto' : undefined} onClick={() => onHow()} aria-label="How to read this page">
        <span className="info-i" aria-hidden="true">i</span><span className="secnav-how-text">How to read this</span>
      </button>
    </nav>
  );
}

export default function Overview({ view: viewProp }) {
  const { state, controls } = useApp();
  const [howOpen, setHowOpen] = useState(false);
  const view = VIEWS.includes(viewProp) ? viewProp : 'now';
  const rootRef = useRef(null);
  const zonePanels = arr(state.panels).filter((p) => p && p.tab_id == null);
  const zone = (z) => zonePanels.filter((p) => zoneOf(p) === z);
  const board = useMemo(() => buildBoard(state), [state.jobs, state.leases, state.queue, state.flags, state.sessions]);  // eslint-disable-line
  const jobs = sortByBucket(arr(state.jobs).filter((j) => j && typeof j === 'object' && j.id != null), board, controls);
  const running = Object.values(board.running).reduce((n, l) => n + l.length, 0);
  const leftOut = state.jobs_left_out || 0;
  const versions = arr(state.versions);
  const events = arr(state.events);
  const idle = !running && !Object.values(board.held).some((l) => l.length);
  const live = running + board.waiting + board.paused.length + board.stopped.length + board.attention.length;
  // a view that holds a Needs-you item (Now and All jobs while any job needs you) gets the amber-outlined chip
  const attn = board.attention.length > 0 ? 'watch' : null;
  const training = hasTraining(state);
  // nothing yet but the test jobs of `loadcap doctor`
  const first = !import.meta.env.VITE_PUBLIC && controls && !live && !leftOut && jobs.every(controls.ofDoctor);
  const items = [
    { id: 'now', label: 'Now', count: live, tone: attn },
    { id: 'history', label: 'History', count: board.history.length + leftOut },
    { id: 'jobs', label: 'All jobs', count: jobs.length + leftOut, tone: attn },
    (training || view === 'computers') && { id: 'computers', label: 'Computers' },      // (also when its address was opened)
    { id: 'sessions', label: 'Sessions', count: arr(state.sessions).filter((x) => x && x.status !== 'ended').length },
    (training || view === 'results') && { id: 'results', label: 'Results', count: zonePanels.length || null },
    { id: 'activity', label: 'Activity', count: events.length },
  ].filter(Boolean);

  // "How to read this" opened from the phone's More actions sheet (also the All sheet and the preview banner)
  const openHow = () => {
    setHowOpen(true);
    requestAnimationFrame(() => { const el = document.getElementById('howto'); if (el) el.scrollIntoView({ block: 'center' }); });
  };
  useEffect(() => {
    const on = openHow;
    if (takePendingHow()) on();
    window.addEventListener('loadcap:howto', on);
    return () => window.removeEventListener('loadcap:howto', on);
  }, []);

  // after a view switch: a pending anchor (from the header counts) is scrolled to; otherwise, if the page was
  // scrolled past the view bar, the new view starts right under it
  const opened = useRef(true);
  useEffect(() => {
    const anchor = takePendingAnchor();
    if (anchor) { scrollToAnchor(anchor); opened.current = false; return; }
    if (opened.current) { opened.current = false; return; }
    const el = rootRef.current;
    if (!el) return;
    const topH = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--top-h')) || 0;
    const y = el.getBoundingClientRect().top + window.scrollY - topH;
    if (window.scrollY > y) window.scrollTo(0, Math.max(0, y));
  }, [view]);

  return (
    <DetailProvider>
    <div className={`overview view-${view}`} ref={rootRef}>
      <Boundary label="Views"><ViewBar items={items} current={view} howOpen={howOpen} onHow={(force) => { if (force) openHow(); else setHowOpen((v) => !v); }} sheet={!!controls} /></Boundary>
      {howOpen && <Boundary label="How to read this page"><HowToRead id="howto" onClose={() => setHowOpen(false)} /></Boundary>}
      {/* attention first: Needs you, then the Unusual flags, Running now, Queue, Paused, Today, Limits. A list with nothing in it is
          left out: the line at the top says that nothing runs, waits or is paused. */}
      {view === 'now' && <>
        {first && <Boundary label="First job"><controls.FirstJob /></Boundary>}
        {(!first || controls.waitNotes(state).length > 0) && <Boundary label="Needs you"><AttentionList board={board} /></Boundary>}
        <Boundary label="Flags"><Flags /></Boundary>
        {(!idle || training) && <Boundary label="Running now"><RunningNow board={board} /></Boundary>}
        {(board.waiting > 0 || board.heldN > 0) && <Boundary label="Queue"><QueueBoard board={board} /></Boundary>}
        {board.paused.length + board.stopped.length > 0 && <Boundary label="Paused"><PausedList board={board} /></Boundary>}
        {!import.meta.env.VITE_PUBLIC && controls && !first && <Boundary label="Today"><controls.Today /></Boundary>}
        {/* after the jobs: how full it is stands in one line above the running ones, with a link to this card */}
        {!import.meta.env.VITE_PUBLIC && controls && <Boundary label="Limits"><controls.LimitsCard /></Boundary>}
      </>}
      {/* History is finished jobs only; All jobs is its own view (open by default, still collapsible) */}
      {view === 'history' && <Boundary label="History"><History board={board} /></Boundary>}
      {/* the view's only section, so it is always open (no Hide toggle); jobs in bucket order */}
      {view === 'jobs' && (
        <Card id="sec-alljobs" className="flat-phone" title={`All jobs (${jobs.length + leftOut})`}
          sub={<>Every job in one <span className="k-long">table</span><span className="k-short">list</span>, in this order: needs you, running, queued, paused, stopped, finished.{jobs.some(hasSteps) ? ' Training jobs save checkpoints, so they can pause and pick up where they left off.' : ''}</>}>
          <JobsTable jobs={jobs} compact leftOut={leftOut} />
          {leftOut > 0 && <OlderNote>{leftOut} older finished {leftOut === 1 ? 'job is' : 'jobs are'} not listed here. See</OlderNote>}
        </Card>
      )}
      {view === 'computers' && <>
        <section className="section-group" id="sec-computers" aria-label="Computers">
          <div className="grid-3 computers-grid">
            <Boundary label="Computer"><MacCard board={board} /></Boundary>
            <div className="cloud-col">
              <Boundary label="Colab"><CloudCard backend="colab" board={board} /></Boundary>
              <Boundary label="Kaggle"><CloudCard backend="kaggle" board={board} /></Boundary>
            </div>
          </div>
        </section>
      </>}
      {view === 'sessions' && <Boundary label="agent sessions"><Sessions /></Boundary>}
      {view === 'results' && <>
        <Card id="sec-results" className="flat-phone" title="Training curves" sub="How the models are learning over time, posted by the sessions.">
          <PanelGrid panels={zone('curves')} empty="No session has posted training curves yet." />
        </Card>
        <Card className="flat-phone" title="Compared with published research" sub="Our numbers next to numbers from papers. Research numbers were not re-run here.">
          <PanelGrid panels={zone('research')} empty="No comparisons with published research yet." />
        </Card>
        <Card className="flat-phone" title="Posted by sessions" sub="Short updates each session chose to show.">
          <PanelGrid panels={zone('tiles')} empty="No tiles yet." tiles />
        </Card>
        {/* open by default in Results; it can still be collapsed */}
        <CollapsibleCard id="sec-versions" className="flat-phone" title={`Versions (${versions.length})`} what="versions" defaultOpen sub="Every model, dataset, script and config version, and what it scored.">
          <VersionsTable versions={versions} />
        </CollapsibleCard>
      </>}
      {view === 'activity' && (
        <Card id="sec-activity" className="flat-phone" title="Activity" sub="What happened, newest first.">
          <Activity events={events} limit={10} />
        </Card>
      )}
    </div>
    </DetailProvider>
  );
}
