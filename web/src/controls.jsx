// Every control and every mutating endpoint lives in this module. It is imported
// only behind `import.meta.env.VITE_PUBLIC`, so the public build tree-shakes it away.
import { createContext, useCallback, useContext, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { ago, arr, gb, isNum, isStopping, num, obj, plural, priorityText, unsupported, upper } from './format.js';
import { Boundary, Card, HelpPopover, keepTabIn, Meter, Pill, ThemeControl, useApp, useDismiss, usePhone } from './ui.jsx';
import { autoResumeWhen, describe, isStopped, jobFocusTarget, macLease, plainQueueReason, short, shortNum, txt, WarnIcon } from './Board.jsx';
import { openHowTo } from './nav.js';
import { jobMarks, JobNotes, JobUse, LimitsLine, LimitsSettings, LimitsTable, LimitJob, LiveKind, liveTarget, useRows } from './limits.jsx';
import { canLimitRam, canStartAgain, capsNow, FIRST_KIND, holdersOf, isCommand, keepsWords, limitRows, LIVE, liveWords, pausedWords, slowedWords, stoppedWords, useWords, waitNotes } from './limits.js';
import { PAGE_MAX, readOlder, sentUntil } from './older.js';
import { FirstJob, Today } from './today.jsx';
import { ofDoctor } from './today.js';

export { FirstJob, jobMarks, JobNotes, ofDoctor, Today, JobUse, LimitsLine, keepsWords, waitNotes, pausedWords, stoppedWords, useRows, useWords };

// Why a job rests: what it keeps and who waits for it, or that its process has ended. null: any other job
export function restWords(j, state, now) {
  return j.state === 'paused' && j.paused ? pausedWords(j.paused, now) : isStopped(j, state) ? `${stoppedWords(j, state)}.` : null;
}

// For the drawers and sheets: the focus moves to Close, Tab stays inside, Escape closes, the page behind doesn't scroll, and the focus goes back to the opener.
// over: it lies over the job details, which close on Escape too: then only this one closes.
function useModal(ref, close, returnTo, over = false) {
  useEffect(() => {
    ref.current?.querySelector('.drawer-close')?.focus();
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); if (over) e.stopPropagation(); close(); }
      if (e.key === 'Tab') keepTabIn(e, ref.current);
    };
    document.addEventListener('keydown', onKey, over);
    const prevOverflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.removeEventListener('keydown', onKey, over);
      document.body.style.overflow = prevOverflow;
      const el = returnTo && returnTo.current;
      if (el && el.focus && el.isConnected) el.focus();
    };
  }, [close, returnTo]);  // eslint-disable-line react-hooks/exhaustive-deps
}
// Backdrop: mousedown on the dimmed area closes; preventDefault keeps focus where it is (so focus return works).
const backdrop = (close) => (e) => { if (e.target === e.currentTarget) { e.preventDefault(); close(); } };

const ApiCtx = createContext(null);
const useApi = () => useContext(ApiCtx);

export function ControlsRoot({ mock, children }) {
  const [toasts, setToasts] = useState([]);
  const [limit, setLimit] = useState(null);          // the job that gets limits of its own: {id, opener}
  const closeLimit = useCallback(() => setLimit(null), []);
  const toast = useCallback((msg, tone = 'neutral') => {
    const id = Math.random();
    setToasts((t) => [...t.slice(-3), { id, msg, tone }]);
    // Errors stay until closed, so a long message can still be read; the rest go away by themselves.
    if (tone !== 'bad') setTimeout(() => setToasts((t) => t.filter((x) => x.id !== id)), 4500);
  }, []);

  // opts.quiet: HTTP statuses returned as { quietStatus } without a toast (e.g. a route an older coordinator lacks);
  // opts.answer: a refusal is returned as { refused: its words }, for a dialog that shows them itself
  const call = useCallback(async (method, path, body, opts) => {
    if (mock) {
      toast(`Mock mode: would ${method} ${path}${body !== undefined ? ` ${JSON.stringify(body)}` : ''}`);
      return { ok: true, mock: true };
    }
    try {
      const r = await fetch(path, {
        method,
        headers: body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
        body: body !== undefined ? JSON.stringify(body) : undefined,
      });
      const text = await r.text();
      let data = null;
      try { data = text ? JSON.parse(text) : null; } catch { data = text; }
      if (!r.ok) {
        if (opts && Array.isArray(opts.quiet) && opts.quiet.includes(r.status)) return { quietStatus: r.status };
        const detail = data && typeof data === 'object' ? data.detail || data.error : data;
        const words = typeof detail === 'string' ? detail : detail ? JSON.stringify(detail) : '';
        if (opts && opts.answer) return { refused: words || `It didn't work (${r.status}).` };
        toast(`Didn't work (${r.status})${words ? `: ${words}` : ''}`, 'bad');
        return null;
      }
      return data ?? { ok: true, empty: true };
    } catch (e) {
      toast('loadcap doesn’t answer, so nothing was changed. If it is off, start it: loadcap start', 'bad');
      return null;
    }
  }, [mock, toast]);

  return (
    <ApiCtx.Provider value={{ call, toast, mock, limit, closeLimit, limitJob: (id, opener) => setLimit({ id, opener: { current: opener } }) }}>
      {children}
      <div className="toasts" role="status" aria-live="polite">
        {toasts.map((t) => (
          <div key={t.id} className={t.tone === 'said' ? 'sr-only' : `toast toast-${t.tone}`}>
            <span>{t.msg}</span>
            {t.tone === 'bad' && (
              <button type="button" className="toast-close" onClick={() => setToasts((x) => x.filter((y) => y.id !== t.id))}>Close</button>
            )}
          </div>
        ))}
      </div>
    </ApiCtx.Provider>
  );
}

// "Limit this job": what `loadcap limits --job` sets. It hangs at the page (App.jsx) and not at the job's row, which goes away when the job is
// paused or ends.
export function JobLimits() {
  const { limit, closeLimit } = useApi();
  return limit && createPortal(<Boundary label="Limit this job"><LimitDialog id={limit.id} opener={limit.opener} onClose={closeLimit} /></Boundary>, document.body);
}
function LimitDialog({ id, opener, onClose }) {
  const { call, toast } = useApi();
  const { jobsById } = useApp();
  const ref = useRef(null);
  useModal(ref, onClose, opener, true);
  useEffect(() => { ref.current?.querySelector('[data-first]')?.focus({ preventScroll: true }); }, []);
  const job = jobsById[id];
  return (
    <div className="drawer-wrap sheet-wrap lim-job-wrap" onMouseDown={backdrop(onClose)}>
      <div className="sheet lim-job" role="dialog" aria-modal="true" aria-labelledby="lim-job-t" ref={ref}>
        <header className="drawer-head">
          <div className="drawer-titles">
            <h2 id="lim-job-t">Limit this job</h2>
            <p className="card-sub">{short((job && job.label) || id)}</p>
          </div>
          <button type="button" className="btn drawer-close" onClick={onClose}>Close</button>
        </header>
        {job && job.state !== 'finished' ? <LimitJob job={job} call={call} toast={toast} onDone={onClose} /> : <p role="status">This job has ended.</p>}
      </div>
    </div>
  );
}

// Brief "…" state after a click; cleared when the watched server value changes
// (the SSE state is the source of truth) or after a timeout. `words`: what a screen reader hears once the coordinator has
// accepted it (on the screen the job itself shows it).
function useBusy(watch) {
  const { toast } = useApi();
  const [busy, setBusy] = useState(null);
  const timer = useRef(null);
  useEffect(() => { setBusy(null); }, [watch]);
  useEffect(() => () => clearTimeout(timer.current), []);
  const run = async (name, fn, words) => {
    setBusy(name);
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setBusy(null), 8000);
    const res = await fn();
    if (!res) { clearTimeout(timer.current); setBusy(null); } else if (words) toast(words, 'said');
  };
  return [busy, run];
}

// busy: true shows "…", a text shows itself. Not `disabled` meanwhile: the browser takes the focus away from a disabled button.
// of: whose button it is (a job, a session), for a screen reader's list of buttons
function Btn({ busy, of, children, className = '', onClick, ...rest }) {
  return (
    <button type="button" className={`btn ${className}`} aria-label={of ? `${children || busy}: ${of}` : undefined} aria-disabled={busy ? true : undefined} onClick={busy ? undefined : onClick} {...rest}>
      {busy === true ? '…' : busy || children}
    </button>
  );
}

// Keeps the keyboard's place when an action takes the button that was pressed off the page. The first button that is left in the
// row gets the focus; when the whole row is gone (a paused job moves to Paused), the job's title where it is now, or Close in the details.
function useKeptFocus(jobId) {
  const row = useRef(null);
  const last = useRef(null);
  const to = (el) => { if (el && document.activeElement === document.body) el.focus(); };
  useLayoutEffect(() => {
    if (!last.current || last.current.isConnected) return;
    last.current = null;
    to(row.current?.querySelector('button'));
  });
  useLayoutEffect(() => () => {
    if (last.current) queueMicrotask(() => {
      // Only move to Show more if it would reveal this job. The job may have left the board entirely.
      to(document.querySelector('.drawer .drawer-close') || jobFocusTarget(jobId)
        || [...document.querySelectorAll('.q-more')].find((b) => b.dataset.hiddenJobs?.split(' ').includes(String(jobId))));
    });
  }, [jobId]);
  // only the keyboard's focus: after a click nothing should move or scroll
  return { ref: row, onFocus: (e) => { last.current = e.target.matches(':focus-visible') ? e.target : null; }, onBlur: () => { last.current = null; } };
}

// parts: which buttons to show ('main' = Pause/Resume, 'pause' = Pause in the ⋯ menu, 'stop' = Stop after next save, 'end' = Stop now, 'cancel'). `primary`: the
// main action is solid. `quiet`: a second place for the same job on one screen. `grid`: in a table, with Cancel at the same x in every row.
export function JobControls({ job, parts = ['main', 'stop', 'cancel'], primary = false, quiet = false, onDetails = null, grid = false, drawer = false }) {
  const { call, limitJob } = useApi();
  const { state } = useApp();
  const phone = usePhone();
  const stopArmed = !!(job.stop_after_save || job.stop_after_epoch);   // (older coordinators send stop_after_epoch only)
  const [busy, run] = useBusy(`${job.state}|${job.reason}|${stopArmed}|${job.cancel_requested}|${job.frozen}|${job.exited}`);
  const kept = useKeptFocus(job.id);
  const id = encodeURIComponent(job.id);
  const label = job.label || job.id;
  if (job.state === 'finished') return null;          // no "No actions" filler
  const direct = job.runs_directly === true;          // outside the queue: the coordinator refuses every request, so only Details is left

  const stopped = isStopped(job, state), again = canStartAgain(job, state);
  let main = null;
  if (stopped && !again) {
    // nobody could start it again, so there is only its entry to take away
    main = <Btn of={label} className="ctl-main ctl-resume" busy={busy === 'cancel'} title="Takes this entry off the list; History keeps it" onClick={() => run('cancel', () => call('POST', `/jobs/${id}/cancel`), `Removing ${label}`)}>Remove</Btn>;
  } else if (job.state === 'running') {
    main = <Btn of={label} className={`ctl-main ${primary ? 'btn-primary' : ''}`} busy={busy === 'pause'} onClick={() => run('pause', () => call('POST', `/jobs/${id}/pause`, { reason: 'user' }), `Pausing ${label}`)}>Pause</Btn>;
  } else if (job.state === 'pausing') {
    main = <Btn of={label} className="ctl-main" busy={isStopping(job) ? 'Stopping…' : 'Pausing…'} />;
  } else if (job.state === 'paused') {
    // "Resume now" overrides a pause that would end by itself. (After a guard pause it waits until memory is free.)
    const when = autoResumeWhen(job, state);
    const guard = job.reason === 'guard';
    const title = when ? `It will resume by itself when ${when}; resuming now overrides that`
      : guard ? 'The memory guard stopped it because memory ran short. Resume it once memory is free; until then a Resume waits.' : undefined;
    main = <Btn of={label} className={`ctl-main ctl-resume ${primary ? 'btn-primary' : ''}`} busy={busy === 'resume'} title={title}
      onClick={() => run('resume', () => call('POST', `/jobs/${id}/resume`), `Resuming ${label}`)}>{when ? 'Resume now' : 'Resume'}</Btn>;
  } else if (job.state === 'resuming') {
    main = <Btn of={label} className="ctl-main" busy="Resuming…" />;
  } else if (job.state === 'needs_relaunch') {
    // the action is called what it does. Same endpoint as Resume (POST /jobs/{id}/resume).
    // Relaunch is the job's main action, so it is the filled primary wherever this job's actions appear
    main = (
      <Btn of={label} className={`ctl-main ${quiet ? '' : 'btn-primary'}`} busy={busy === 'resume'} title={job.backend === 'mac' ? 'Asks the agent session that owns it to start it again (or, if you turned relaunch on, starts it here)' : 'Asks an agent session to reopen the notebook and continue'}
        onClick={() => run('resume', () => call('POST', `/jobs/${id}/resume`), `Relaunch asked for: ${label}`)}>Relaunch</Btn>
    );
  }
  // Stop after next save: after its next checkpoint the job stops, frees its cores and RAM and waits paused. For every unfinished job but a plain `loadcap run`
  // command, which has none (can_stop_after_save false; older coordinators don't say). A button while it runs, else in the ⋯ menu.
  const running = job.state === 'running' || job.state === 'pausing';
  const stopTitle = running ? 'Right after its next save it stops and frees its CPU and RAM; it waits paused, and Resume relaunches it from that save.'
    : 'Takes effect when it runs again: right after its next save it stops and frees its RAM.';
  const showMain = parts.includes('main') && main && !direct;
  const showStop = parts.includes('stop') && !stopArmed && !direct && job.can_stop_after_save !== false;
  const showCancel = !direct && !(stopped && !again) && (parts.includes('cancel') || parts.includes('end'));
  // (a coordinator still running the code from before stop-after-save has only /stop-after-epoch: that one is used then)
  const stop = () => run('stop', async () => {
    const r = await call('POST', `/jobs/${id}/stop-after-save`, undefined, { quiet: [404, 405] });
    return r && r.quietStatus ? call('POST', `/jobs/${id}/stop-after-epoch`) : r;
  }, `${label} stops after its next save`);
  // Stop & free RAM (Mac): exits the job now (SIGTERM, then SIGCONT if frozen) and releases its RAM.
  // Shown for Mac jobs with a tracked process that is still running, pausing, or paused in memory (frozen or holding RAM).
  const canFree = !direct && job.backend === 'mac' && !!job.pid && (running || (job.state === 'paused' && !job.exited && !job.released));
  const freeRam = () => {
    if (window.confirm(again ? `Stop “${label}” now and free its RAM? Work since its last save is lost; Resume relaunches it from that save.`
      : `Stop “${label}” now? Its process ends, and its cores and memory are free. It can't go on from there: to repeat it, run the command again.`)) run('free', () => call('POST', `/jobs/${id}/stop`), `Stopping ${label}`);
  };
  const cancel = () => {
    if (window.confirm(`Cancel “${label}”? It stops now and won't resume.`)) run('cancel', () => call('POST', `/jobs/${id}/cancel`), `Cancelling ${label}`);
  };
  const moreLabel = `More actions for ${label}`;
  const stopInline = showStop && running && !phone;
  // phone: Cancel lives in ⋯, except in the drawer (a full-width ghost button at the bottom)
  // the phone drawer too: its footer is one row [primary][⋯] and "Cancel job…" is the ⋯ menu's last item (one ⋯ away)
  const stopNow = canFree && parts.includes('end');          // (a second button beside Resume; Cancel is in the menu then)
  const cancelInMenu = showCancel && (phone || stopNow) && !job.cancel_requested;
  // its own limits, while it runs. First where it uses far more memory than it asked for: there they help most
  const canLimit = !direct && job.backend === 'mac' && job.state === 'running' && !!job.pid;
  const limitItem = canLimit ? { key: 'limit', label: 'Limit this job', title: `The CPU cores ${canLimitRam(state, job) ? 'and memory ' : ''}that it may use from now on`, onClick: (el) => { limitJob(job.id, el); return true; } } : null;
  const limitFirst = obj(job.use).over_ram_gb > 0 && canLimitRam(state, job);
  const items = [
    limitFirst ? limitItem : null,
    onDetails ? { key: 'details', label: 'Details', onClick: (el) => { onDetails(el); return true; } } : null,
    parts.includes('pause') && !direct && job.state === 'running' ? { key: 'pause', label: 'Pause', title: 'It keeps its place in line and starts once you resume it', onClick: () => { run('pause', () => call('POST', `/jobs/${id}/pause`, { reason: 'user' }), `Pausing ${label}`); }, disabled: busy === 'pause' } : null,
    limitFirst ? null : limitItem,
    // a narrow card (container query) moves the inline "Stop after next save" into ⋯ so Cancel stays on the line
    showStop && running ? { key: 'stop', label: 'Stop after next save', title: stopTitle, onClick: () => { stop(); }, disabled: !!busy, cls: phone ? '' : 'mi-narrow' } : null,
    showStop && !running ? { key: 'stop', label: 'Stop after its next save (when it runs again)', title: stopTitle, onClick: () => { stop(); } } : null,
    canFree && !stopNow ? { key: 'free', label: 'Stop & free RAM', title: `Stops it now and frees its RAM (Pause keeps it in memory).${again ? ' Resume relaunches it from its last save.' : ''}`, onClick: () => { freeRam(); }, disabled: busy === 'free' } : null,
    cancelInMenu ? { key: 'cancel', label: 'Cancel job…', title: `Cancel “${label}” (asks first)`, onClick: () => { cancel(); }, cls: 'menu-danger', disabled: busy === 'cancel' } : null,
  ].filter(Boolean);
  const cancelEl = !showCancel || (stopNow && !job.cancel_requested) || (phone && !(drawer && job.cancel_requested)) ? null : job.cancel_requested
    ? <span className="muted small ctl-cancel">Cancel requested</span>
    : <Btn of={label} className="btn-danger ctl-cancel" busy={busy === 'cancel'} onClick={cancel}>Cancel</Btn>;
  const row = (
    <div className={`ctl-row job-ctl-row ${grid && !phone ? 'ctl-grid' : ''} ${drawer ? 'ctl-drawer' : ''} ${phone ? 'ctl-phone' : ''}`} {...kept}>
      {/* packed left, no placeholders: [primary][secondary][⋯] with 8 px gaps, then a flexible spacer, the divider and
          Cancel pinned at the right edge (the same x on every row of a table) */}
      {showMain ? main : null}
      {stopInline ? <Btn of={label} className="ctl-stop-inline" busy={busy === 'stop'} title={stopTitle} onClick={stop}>Stop after next save</Btn> : null}
      {stopNow ? <Btn of={label} className="ctl-stop-inline" busy={busy === 'free'} title="Ends its process and frees what it keeps" onClick={freeRam}>Stop</Btn> : null}
      {items.length ? <span className={`ctl-more ${items.every((it) => it.cls === 'mi-narrow') ? 'ctl-more-narrow' : ''}`}><OverflowMenu label={moreLabel} items={items} /></span> : null}
      {/* Cancel is always last, pushed to the far right; after a 1 px divider */}
      {cancelEl && (showMain || stopInline || items.length) ? <span className="ctl-gap" aria-hidden="true" /> : null}
      {cancelEl}
    </div>
  );
  return stopInline && !grid ? <div className="ctl-cq">{row}</div> : row;
}

const DotsIcon = () => (
  <svg width="18" height="18" viewBox="0 0 24 24" aria-hidden="true" className="btn-icon" fill="currentColor"><circle cx="5" cy="12" r="1.9" /><circle cx="12" cy="12" r="1.9" /><circle cx="19" cy="12" r="1.9" /></svg>
);

// Extra actions under a "⋯" button. After an action the focus goes back to the button, unless the item takes it itself (it returns true).
let menuSeq = 0;
function OverflowMenu({ label, items }) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState(null);
  const wrap = useRef(null);
  const btn = useRef(null);
  const menu = useRef(null);
  const [menuId] = useState(() => `menu-${++menuSeq}`);
  // fixed position next to the button (so a scrolling or clipped parent never cuts it off); opens upward near the bottom
  // focus the first item once the menu is placed (it is invisible until then, and invisible elements can't take focus)
  useEffect(() => { if (open && pos) [...(menu.current ? menu.current.querySelectorAll('.menu-item:not(:disabled)') : [])].find((x) => x.getClientRects().length)?.focus({ preventScroll: true }); }, [open, pos]);
  useLayoutEffect(() => {
    if (!open) { setPos(null); return; }
    if (!btn.current) return;
    const r = btn.current.getBoundingClientRect();
    const h = menu.current ? menu.current.offsetHeight : 100;
    const below = r.bottom + 4 + h <= window.innerHeight - 8;
    setPos({ top: below ? r.bottom + 4 : Math.max(8, r.top - 4 - h), right: Math.max(8, window.innerWidth - r.right) });
  }, [open]);
  useEffect(() => {
    if (!open) return undefined;
    const onDown = (e) => { if (wrap.current && !wrap.current.contains(e.target)) setOpen(false); };
    const onKey = (e) => {
      if (e.key === 'Escape') { e.stopPropagation(); setOpen(false); btn.current && btn.current.focus(); return; }
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp' || e.key === 'Home' || e.key === 'End') {
        const its = [...(menu.current ? menu.current.querySelectorAll('.menu-item:not(:disabled)') : [])].filter((x) => x.getClientRects().length);
        if (!its.length) return;
        e.preventDefault();
        const i = its.indexOf(document.activeElement);
        const n = e.key === 'Home' ? 0 : e.key === 'End' ? its.length - 1 : (i + (e.key === 'ArrowDown' ? 1 : -1) + its.length) % its.length;
        its[n].focus();
      }
    };
    const onMove = () => setOpen(false);
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey, true);     // before the job details, which close on Escape too
    window.addEventListener('scroll', onMove, { passive: true });
    window.addEventListener('resize', onMove);
    return () => { document.removeEventListener('mousedown', onDown); document.removeEventListener('keydown', onKey, true); window.removeEventListener('scroll', onMove); window.removeEventListener('resize', onMove); };
  }, [open]);
  return (
    <div className="menu-wrap" ref={wrap}>
      <button type="button" ref={btn} className="btn btn-icon-only btn-menu" aria-haspopup="menu" aria-expanded={open} aria-controls={open ? menuId : undefined}
        aria-label={label} title={label} onClick={() => setOpen((v) => !v)}><DotsIcon /></button>
      {open && (
        <div className="menu" role="menu" id={menuId} aria-label={label} ref={menu} style={pos ? { top: pos.top, right: pos.right } : { visibility: 'hidden' }}>
          {items.filter(Boolean).map((it) => (
            <button key={it.key} type="button" role="menuitem" className={`menu-item ${it.cls || ''}`} disabled={it.disabled} title={it.title}
              aria-expanded={it.expanded} aria-controls={it.controls}
              onClick={() => { setOpen(false); const took = it.onClick(btn.current); if (!took && btn.current) btn.current.focus(); }}>{it.label}</button>
          ))}
        </div>
      )}
    </div>
  );
}

const PRIO_SHORT = { 1: 'User waiting', 2: 'Normal', 3: 'Background' };
// The Priority control: "1 · User waiting | 2 · Normal | 3 · Background". A click sets it at once; the arrow keys send it 500 ms after the last press (or on Enter,
// or when the focus leaves). One request at a time: the latest choice is sent when it returns, and an error puts the confirmed one back.
export function PriorityControl({ session, compact = false }) {
  const { call } = useApi();
  const value = session.priority ?? 2;
  const [sel, setSel] = useState(value);
  const confirmed = useRef(value);
  useEffect(() => { confirmed.current = value; if (!inflight.current && queued.current == null) setSel(value); }, [value]);   // eslint-disable-line react-hooks/exhaustive-deps
  const timer = useRef(null);
  const pending = useRef(null);
  const inflight = useRef(false);
  const queued = useRef(null);
  const groupRef = useRef(null);
  const id = encodeURIComponent(session.id);
  const phone = usePhone('(max-width: 720px)');
  const [sheet, setSheet] = useState(false);
  const btnRef = useRef(null);
  const closeSheet = useCallback(() => setSheet(false), []);
  const send = async (p) => {
    if (inflight.current) { queued.current = p; return; }
    inflight.current = true;
    const r = await call('POST', `/sessions/${id}/priority`, { priority: p });
    inflight.current = false;
    if (r) confirmed.current = p;
    if (!r) { queued.current = null; setSel(confirmed.current); return; }       // failed: show the confirmed choice again
    const next = queued.current;
    queued.current = null;
    if (next != null && next !== p) send(next);
  };
  const commit = () => {
    clearTimeout(timer.current);
    const p = pending.current;
    pending.current = null;
    if (p != null && p !== confirmed.current) send(p);
  };
  useEffect(() => () => { clearTimeout(timer.current); if (pending.current != null && pending.current !== confirmed.current) send(pending.current); }, []);   // eslint-disable-line react-hooks/exhaustive-deps
  const pick = (p) => {
    clearTimeout(timer.current);         // a click replaces a pending arrow-key choice (latest wins)
    pending.current = null;
    setSel(p);
    if (p !== confirmed.current || inflight.current) send(p);
  };
  const onKey = (e) => {
    if (e.key === 'Enter') { e.preventDefault(); commit(); return; }
    const d = e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'ArrowUp' ? -1 : 0;
    if (!d) return;
    e.preventDefault();
    const n = ((((sel - 1) + d) % 3) + 3) % 3 + 1;
    setSel(n);
    pending.current = n;
    clearTimeout(timer.current);
    timer.current = setTimeout(commit, 500);
    const g = groupRef.current;
    requestAnimationFrame(() => { const b = g && g.querySelector(`[data-v="${n}"]`); if (b) b.focus(); });
  };
  const onBlur = (e) => { if (!(groupRef.current && groupRef.current.contains(e.relatedTarget))) commit(); };
  const capId = `prio-cap-${session.id}`;
  // a phone gets one row "Priority [1 · User waiting ▾]" (44 px); the button opens a sheet with the three choices, a line on
  // what each one means and ✓ on the current one. Picking one goes through pick() (the same serialised, reverting request as the segments)
  if (phone) {
    return (
      <div className={`prio-ctl prio-ctl-pick ${compact ? 'is-compact' : ''}`}>
        <span className="prio-ctl-k" aria-hidden="true">Priority</span>
        <button type="button" ref={btnRef} className="btn prio-picker" aria-expanded={sheet} aria-controls={sheet ? `prio-sheet-${id}` : undefined}
          aria-label={`Priority: ${sel} · ${PRIO_SHORT[sel]}. Change priority of ${session.name || 'this session'}`} title={priorityText(sel)} onClick={() => setSheet(true)}>
          <span className="prio-picker-v"><b className="prio-n">{sel}</b><span className="prio-w"> · {PRIO_SHORT[sel]}</span></span><span className="chev" aria-hidden="true" />
        </button>
        {sheet && <PrioritySheet id={`prio-sheet-${id}`} sel={sel} name={session.name} onPick={(p) => { setSheet(false); pick(p); }} onClose={closeSheet} returnTo={btnRef} />}
      </div>
    );
  }
  return (
    <div className={`prio-ctl ${compact ? 'is-compact' : ''}`}>
      <span className="prio-ctl-k" aria-hidden="true">Priority</span>
      <div className="prio-ctl-c">
        <div className="theme-seg prio-seg" role="radiogroup" aria-label={`Priority: ${session.name || 'this session'}`} aria-describedby={capId} ref={groupRef} onKeyDown={onKey} onBlur={onBlur}>
          {[1, 2, 3].map((p) => (
            <button key={p} type="button" role="radio" data-v={p} aria-checked={sel === p} tabIndex={sel === p ? 0 : -1}
              className={`theme-opt ${sel === p ? 'is-on' : ''}`} title={priorityText(p)} aria-label={priorityText(p)} onClick={() => pick(p)}>
              <b className="prio-n">{p}</b><span className="prio-w"> · {PRIO_SHORT[p]}</span>
            </button>
          ))}
        </div>
        <span className="prio-cap" id={capId}>{PRIO_SHORT[sel]}</span>
      </div>
    </div>
  );
}

// the phone Priority sheet: three choices as radios, each with a one-line meaning, ✓ on the current one
const PRIO_WHY = {
  1: 'Someone is waiting for the result: its jobs go first in line.',
  2: 'The usual place in line.',
  3: 'Waits behind priority 1 and 2 jobs.',
};
function PrioritySheet({ id, sel, name, onPick, onClose, returnTo }) {
  const ref = useRef(null);
  useModal(ref, onClose, returnTo);
  useEffect(() => { ref.current?.querySelector('[aria-checked="true"]')?.focus({ preventScroll: true }); }, []);
  return createPortal(
    <div className="drawer-wrap sheet-wrap" onMouseDown={backdrop(onClose)}>
      <div className="sheet view-sheet prio-sheet" id={id} role="dialog" aria-modal="true" aria-labelledby={`${id}-t`} ref={ref}>
        <header className="drawer-head">
          <div className="drawer-titles">
            <h2 id={`${id}-t`}>Priority</h2>
            {name && <p className="card-sub">For every job of {name}</p>}
          </div>
          <button type="button" className="btn drawer-close" onClick={onClose}>Close</button>
        </header>
        <div className="view-sheet-list" role="radiogroup" aria-label="Priority">
          {[1, 2, 3].map((p) => (
            <button key={p} type="button" role="radio" aria-checked={sel === p} className={`vs-item prio-opt ${sel === p ? 'is-active' : ''}`} onClick={() => onPick(p)}>
              <span className="vs-label"><b>{p} · {PRIO_SHORT[p]}</b><span className="prio-opt-why">{PRIO_WHY[p]}</span></span>
              {sel === p && <span className="vs-cur sheet-check"><span className="sr-only">Current</span></span>}
            </button>
          ))}
        </div>
      </div>
    </div>,
    document.body,
  );
}

export function SessionControls({ session, seg = false }) {
  const { call, toast } = useApi();
  const { state } = useApp();
  const mine = arr(state.jobs).filter((j) => j && j.session_id === session.id);
  const jobStates = mine.map((j) => j.state).join(',');
  const [busy, run] = useBusy(`${session.priority}|${jobStates}`);
  const [noteOpen, setNoteOpen] = useState(false);
  const [note, setNote] = useState('');
  const [sending, setSending] = useState(false);
  const noteRef = useRef(null);
  const focusNote = useRef(false);
  const [noteId] = useState(() => `note-${++menuSeq}`);
  // opened from the "⋯" menu, the note box takes the focus
  useEffect(() => { if (noteOpen && focusNote.current && noteRef.current) { focusNote.current = false; noteRef.current.focus(); } }, [noteOpen]);
  const id = encodeURIComponent(session.id);
  if (session.status === 'ended') return null;
  const live = mine.some((j) => ['running', 'resuming', 'pausing'].includes(j.state));
  const held = mine.some((j) => j.state === 'paused' || j.state === 'needs_relaunch');
  const mainIsPause = live || !held;
  const whose = session.name || 'this session';
  const pause = () => run('pause', () => call('POST', `/sessions/${id}/pause`), `Pausing the jobs of ${whose}`);
  const resume = () => run('resume', () => call('POST', `/sessions/${id}/resume`), `Resuming the jobs of ${whose}`);

  async function sendNote() {
    if (!note.trim()) return;
    setSending(true);
    const res = await call('POST', `/sessions/${id}/notes`, { text: note.trim() });
    setSending(false);
    if (res) { setNote(''); setNoteOpen(false); toast('Note sent. The session gets it on its next check-in.', 'ok'); }
  }

  return (
    <div className="session-ctl">
      <div className={`ctl-row session-ctl-row has-seg ${seg ? 'is-tab' : 'is-list'}`}>
        {/* `seg` (tab pages) is the wide form */}
        <PriorityControl session={session} compact={!seg} />
        {mainIsPause
          ? <Btn of={whose} busy={busy === 'pause'} onClick={pause}>Pause its jobs</Btn>
          : <Btn of={whose} busy={busy === 'resume'} onClick={resume}>Resume its jobs</Btn>}
        <OverflowMenu label={`More for ${session.name || 'this session'}`} items={[
          mainIsPause ? { key: 'resume', label: 'Resume its jobs', onClick: resume, disabled: !!busy } : { key: 'pause', label: 'Pause its jobs', onClick: pause, disabled: !!busy },
          { key: 'note', label: noteOpen ? 'Close note' : 'Note to this session', expanded: noteOpen, controls: noteOpen ? noteId : undefined,
            onClick: () => { if (noteOpen) { setNoteOpen(false); return false; } focusNote.current = true; setNoteOpen(true); return true; } },
        ]} />
      </div>
      {noteOpen && (
        <div className="note-box" id={noteId}>
          <textarea ref={noteRef} value={note} onChange={(e) => setNote(e.target.value)} rows={3} aria-label={`Note to ${session.name || 'this session'}`}
            placeholder="Tell this agent session something. It reads it on its next check-in (stays on this computer)." />
          <div className="ctl-row">
            <button type="button" className="btn" disabled={sending || !note.trim()} onClick={sendNote}>{sending ? 'Sending…' : 'Send note'}</button>
            <button type="button" className="btn btn-quiet" onClick={() => setNoteOpen(false)}>Close note</button>
          </div>
        </div>
      )}
    </div>
  );
}

export const GLOBAL_HELP = 'Pause all pauses every job (it asks first): training jobs save a checkpoint, commands stop where they are and keep their memory. Resume all continues every paused job, whatever paused it.';

// the (i) next to Resume all: what the two buttons do
function GlobalHelp() {
  const [open, setOpen] = useState(false);
  const btn = useRef(null);
  const close = useCallback((refocus) => { setOpen(false); if (refocus && btn.current) btn.current.focus(); }, []);
  return (
    <>
      <button type="button" ref={btn} className="btn btn-quiet btn-global-help" aria-expanded={open} aria-controls={open ? 'allbtn-help' : undefined}
        aria-label="What the all-jobs buttons do" title="What Pause all and Resume all do" onClick={() => setOpen((v) => !v)}>
        <span className="info-i" aria-hidden="true">i</span>
      </button>
      {open && (
        <HelpPopover btn={btn} onClose={close} id="allbtn-help" label="What Pause all and Resume all do">
          <p><b>Pause all</b> pauses every job (it asks first): training jobs save a checkpoint, commands stop where they are and keep their memory.</p>
          <p><b>Resume all</b> continues every paused job, whatever paused it (you, sleep, heat or quota). A stopped command stays stopped.</p>
        </HelpPopover>
      )}
    </>
  );
}

// Pause all / Resume all; Pause all asks first. two separate buttons 8 px apart, Pause all caution-styled.
export function GlobalButtons({ inSheet = false }) {
  const { call } = useApi();
  const { state } = useApp();
  const [busy, run] = useBusy(arr(state.jobs).map((j) => j && j.state).join(','));
  const n = arr(state.jobs).filter((j) => j && j.state === 'running').length;
  const pauseAll = () => {
    const q = n ? `Pause all ${n} running job${n === 1 ? '' : 's'}? Training jobs save a checkpoint first. Commands stop where they are and keep their memory.` : 'Pause all jobs? Nothing is running right now.';
    if (window.confirm(q)) run('pa', () => call('POST', '/pause-all'), 'Pausing all jobs');
  };
  return (
    <div className={`global-btns ${inSheet ? 'seg-sheet' : ''}`} role="group" aria-label="All jobs">
      <Btn busy={busy === 'pa'} title="Pause all pauses every job (it asks first)." onClick={pauseAll}>Pause all</Btn>
      <Btn busy={busy === 'ra'} title="Resume all continues every paused job, whatever paused it." onClick={() => run('ra', () => call('POST', '/resume-all'), 'Resuming all jobs')}>Resume all</Btn>
      {!inSheet && <GlobalHelp />}
    </div>
  );
}

export function PreviewToggle({ previewing, onPreview, state }) {
  const { mock, toast } = useApi();
  const [loading, setLoading] = useState(false);
  async function toggle() {
    if (previewing) { onPreview(null); return; }
    if (mock) {
      // Mock: a snapshot with the fields that the coordinator's public one has (core.py _public_snapshot): no settings, heat, throttle or local paths, and queue
      // reasons reworded.
      const rest = state;
      const pick = (d, keys) => Object.fromEntries(keys.filter((k) => d && k in d).map((k) => [k, d[k]]));
      const list = (xs, keys) => arr(xs).filter((x) => x && typeof x === 'object').map((x) => pick(x, keys));
      const JOB = ['id', 'session_id', 'tab_id', 'backend', 'label', 'state', 'reason', 'end_reason', 'needs_mac', 'step', 'total_steps', 'epoch', 'progress',
        'last_checkpoint_at', 'last_progress_at', 'compute_s', 'run_s', 'wait_s', 'vram_pct', 'created_at', 'updated_at'];
      const LEASE = ['id', 'session_id', 'job_id', 'backend', 'cpu_cores', 'ram_gb', 'gpu', 'vram_gb', 'est_minutes', 'status', 'created_at', 'granted_at'];
      const QUEUE = ['id', 'session_id', 'session_name', 'job_id', 'backend', 'cpu_cores', 'ram_gb', 'gpu', 'vram_gb', 'est_minutes', 'status', 'reason', 'position', 'priority', 'created_at'];
      const MAC = ['cpu_pct', 'cores', 'ram_total_gb', 'ram_available_gb', 'ram_used_pct', 'pressure', 'swap_used_mb', 'swap_total_mb', 'gpu_pct', 'ts'];
      const CLOUD = ['gpu', 'gpu_count', 'vram_total_gb', 'vram_used_gb', 'runtime_left_min', 'weekly_quota_left_h', 'weekly_quota_total_h', 'reported_at'];
      const SESSION = ['id', 'name', 'task', 'priority', 'status', 'last_heartbeat', 'created_at', 'holding', 'leases', 'jobs', 'tab_ids'];
      const BASE = ['id', 'tab_id', 'metric', 'value', 'source', 'source_url', 'title', 'authors', 'year', 'comparable', 'setup', 'note', 'run', 'created_at'];
      const seen = new Set();
      const queue = arr(rest.queue).map((l, i) => { const behind = seen.has(l.backend); seen.add(l.backend);
        return { ...pick(l, QUEUE), position: i + 1, reason: behind ? 'waiting behind an earlier request' : l.backend === 'kaggle' || l.backend === 'colab' ? `waiting for ${l.backend === 'kaggle' ? 'Kaggle' : 'Colab'} quota` : 'waiting' }; });
      const pubReason = (r) => (r === 'heat' ? null : typeof r === 'string' && /^waiting for resources/i.test(r) ? 'waiting for resources' : r);
      const jobs = arr(rest.jobs).map((j) => { const x = pick(obj(j), JOB); return 'reason' in x ? { ...x, reason: pubReason(x.reason) } : x; });
      const leases = list(rest.leases, LEASE);
      const mac = pick(obj(rest.mac), MAC);
      const guard = pick(obj(rest.guard), ['mode', 'status', 'reason', 'headroom_gb', 'free_gb']);
      const cloud = Object.fromEntries(Object.entries(obj(rest.cloud)).map(([b, c]) => [b, c && typeof c === 'object' ? pick(c, CLOUD) : null]));
      const sv = obj(rest.server);
      const server = { version: sv.version, public: true, mac_awake: sv.mac_awake, started_at: sv.started_at, publish: { last_at: obj(sv.publish).last_at ?? Date.now() / 1000 } };
      const tabs = arr(rest.tabs).filter((t) => t && typeof t === 'object').map((t) => ({
        id: t.id, session_id: t.session_id, title: t.title, source: t.source, created_at: t.created_at, updated_at: t.updated_at,
        idea: t.idea && typeof t.idea === 'object' ? pick(t.idea, ['idea', 'why', 'success', 'source']) : null,
        plan: list(t.plan, ['step', 'state', 'note', 'source']), health: list(t.health, ['metric', 'now', 'expected', 'verdict', 'why', 'checked_at', 'source']),
        health_checked_at: t.health_checked_at ?? null, recap: list(t.recap, ['msg', 'source', 'created_at']), decisions: list(t.decisions, ['id', 'what', 'why', 'source', 'created_at']),
        facts: list(t.facts, ['label', 'value', 'source']), baselines: list(t.baselines, BASE),
      }));
      const metrics = Object.fromEntries(Object.entries(obj(rest.metrics)).map(([k, m]) => [k, pick(obj(m), ['run', 'name', 'tab_id', 'source', 'job_ids', 'points', 'last', 'best'])]));
      onPreview({
        generated_at: Date.now() / 1000, server, mac, guard, cloud, sessions: list(rest.sessions, SESSION), tabs, jobs, leases, queue,
        events: list(rest.events, ['id', 'session_id', 'job_id', 'tab_id', 'msg', 'level', 'source', 'created_at']),
        flags: list(rest.flags, ['id', 'session_id', 'job_id', 'tab_id', 'rule', 'msg', 'created_at']),
        versions: list(rest.versions, ['id', 'artifact', 'version', 'kind', 'session_id', 'tab_id', 'metric', 'change', 'source', 'created_at']),
        baselines: list(rest.baselines, BASE), panels: list(rest.panels, ['panel_id', 'tab_id', 'title', 'kind', 'spec', 'source', 'zone', 'updated_at']), metrics,
      });
      return;
    }
    setLoading(true);
    try {
      const r = await fetch('/publish/preview', { cache: 'no-store' });
      if (!r.ok) throw new Error(`HTTP ${r.status}`);
      onPreview(await r.json());
    } catch (e) {
      toast(`Couldn't load the preview: ${e.message}`, 'bad');
    } finally { setLoading(false); }
  }
  return (
    <button type="button" className={`btn btn-toggle btn-preview ${previewing ? 'on' : ''}`} aria-pressed={!!previewing} onClick={toggle} disabled={loading}>
      {loading ? 'Loading…' : previewing ? 'Exit public preview' : 'Preview public snapshot'}
    </button>
  );
}

const UploadIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" className="btn-icon" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round">
    <path d="M12 15V4M7.5 8.5 12 4l4.5 4.5M5 15v3.5A1.5 1.5 0 0 0 6.5 20h11a1.5 1.5 0 0 0 1.5-1.5V15" />
  </svg>
);

export function PublishBox({ note = true }) {
  const { call, toast } = useApi();
  const { state, now } = useApp();
  const pub = obj(obj(state.server).publish);
  const [busy, setBusy] = useState(false);
  const siteUrl = pub.site_url || obj(state.settings).public_site_url;
  async function publish() {
    setBusy(true);
    const res = await call('POST', '/publish');
    setBusy(false);
    if (!res || res.mock) return;            // HTTP and network errors were already reported by call()
    // success only for an explicit {ok: true}: a 200 carrying {ok: false, error} is a failed publish
    if (res && typeof res === 'object' && res.ok === true && !res.empty) {
      toast(res.changed === false || res.skipped ? 'Nothing changed since the last publish.' : 'Published.', 'ok');
    } else {
      const why = res && typeof res === 'object' ? res.error || res.detail : null;
      toast(`Publishing failed${why ? `: ${typeof why === 'string' ? why : JSON.stringify(why)}` : ' (unexpected reply from the coordinator)'}`, 'bad');
    }
  }
  return (
    <div className="publish">
      <div className="ctl-row">
        <button type="button" className="btn btn-primary btn-publish" onClick={publish} disabled={busy}><UploadIcon />{busy ? 'Publishing…' : 'Publish to public site'}</button>
        <span className="small publish-status">
          {pub.last_at ? <span>Last published {ago(pub.last_at, now)}</span> : 'Never published'}
          {pub.last_at != null && (pub.last_ok === false
            ? <span className="pill pill-bad"><span className="pill-dot" />Error</span>
            : <span className="pill pill-ok"><span className="pill-dot" />OK</span>)}
        </span>
      </div>
      {pub.last_ok === false && pub.last_error && <p className="small text-bad">Last error: {pub.last_error}</p>}
      {pub.configured === false && <p className="small muted">Publishing isn't set up yet (no site configured on the coordinator).</p>}
      {siteUrl && /^https?:\/\//.test(siteUrl) && <p className="small">Public site: <a href={siteUrl} target="_blank" rel="noreferrer noopener">{siteUrl}</a></p>}
      {note && <p className="small muted">The public page only changes when you press this, which keeps Vercel costs near zero. It shows the names of your project folders and the labels of your jobs. A job without a label is shown as its program, such as “cargo build”, never with the whole command. Private records and settings are never included.</p>}
    </div>
  );
}

function Switch({ checked, onChange, label, disabled }) {
  return (
    <label className="switch">
      <input type="checkbox" checked={!!checked} disabled={disabled} onChange={(e) => onChange(e.target.checked)} />
      <span className="switch-track" aria-hidden="true"><span className="switch-thumb" /></span>
      <span>{label}</span>
    </label>
  );
}

// `int` (whole numbers only) and `max` are checked on commit; a bad value is reported and not sent.
// `stepper`: a compact [−] value [+] control (44 pt buttons); each press saves the next value at once.
let fieldSeq = 0;
function NumberField({ label, value, onSave, min = 0, max, int = false, step = 1, help, stepper = false }) {
  const { toast } = useApi();
  const [v, setV] = useState(value ?? '');
  useEffect(() => { setV(value ?? ''); }, [value]);
  const commit = () => {
    const n = Number(v);
    if (v === '' || !isFinite(n) || n === value) { setV(value ?? ''); return; }
    if ((int && !Number.isInteger(n)) || n < min || (max != null && n > max)) {
      toast(`${label}: use ${int ? 'a whole number' : 'a number'} from ${min}${max != null ? ` to ${max}` : ' up'}.`, 'bad');
      setV(value ?? '');
      return;
    }
    onSave(n).then((r) => { if (!r) setV(value ?? ''); });      // not saved: show what is
  };
  const [fid] = useState(() => `num-${++fieldSeq}`);
  if (stepper) {
    // the buttons' names leave out the unit in brackets, so a label lookup ("RAM headroom (GB)") finds only the input
    const short = label.replace(/\s*\([^)]*\)\s*$/, '');
    const cur = isFinite(Number(value)) ? Number(value) : min;
    const nudge = (d) => {
      const n = +(cur + d * step).toFixed(4);
      if (n < min || (max != null && n > max)) return;
      setV(n);
      onSave(n);
    };
    return (
      <div className="field field-stepper">
        <label className="field-label" htmlFor={fid}>{label}</label>
        <div className="stepper">
          <button type="button" className="btn step-btn" aria-label={`Decrease ${short} by ${step}`} disabled={cur - step < min} onClick={() => nudge(-1)}>−</button>
          <input id={fid} type="number" inputMode={int ? 'numeric' : 'decimal'} min={min} max={max} step={step} value={v}
            onChange={(e) => setV(e.target.value)} onBlur={commit} onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); }} />
          <button type="button" className="btn step-btn" aria-label={`Increase ${short} by ${step}`} disabled={max != null && cur + step > max} onClick={() => nudge(1)}>+</button>
        </div>
        {help && <span className="field-help">{help}</span>}
      </div>
    );
  }
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      <input type="number" inputMode={int ? 'numeric' : 'decimal'} min={min} max={max} step={step} value={v}
        onChange={(e) => setV(e.target.value)} onBlur={commit} onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); }} />
      {help && <span className="field-help">{help}</span>}
    </label>
  );
}

// ---- Fans and heat (local only: this module is not in the public build, and controls are off in public preview)
const rpmText = (x) => `${Math.round(x).toLocaleString('en-US')} RPM`;
const THERMAL = { nominal: ['ok', 'Normal'], fair: ['watch', 'Fair'], serious: ['bad', 'Serious'], critical: ['bad', 'Critical'] };
// one Heat line leads ("Heat: over the fan limit · slowing level 2 of 5"); the machine's thermal state is its muted detail
const HEAT = { ok: ['ok', 'under the fan limit'], over: ['bad', 'over the fan limit'], cooling: ['watch', 'cooling down'], no_readings: ['watch', 'fan readings unavailable'] };

// Fan speeds, thermal state and the coordinator's heat status. Renders nothing when the
// coordinator sends none of it (older coordinator, or the fan monitor isn't running).
function MacHeatInner() {
  const { state, now } = useApp();
  const m = obj(state.mac);
  const fans = arr(m.fans).filter((f) => f && isNum(f.rpm));
  const thermal = typeof m.thermal === 'string' && m.thermal ? m.thermal : null;
  const heat = !unsupported(state, 'fan') && state.heat && typeof state.heat === 'object' && !Array.isArray(state.heat) ? state.heat : null;
  const cap = state.cpu_cap && typeof state.cpu_cap === 'object' && !Array.isArray(state.cpu_cap) ? state.cpu_cap : null;
  const targets = limitRows(state).filter((r) => LIVE.includes(r.key));
  const capPct = targets.length || (cap && cap.active);
  if (!fans.length && !thermal && !heat && !capPct) return null;
  const limit = heat && isNum(heat.limit_rpm) && heat.limit_rpm > 0 ? heat.limit_rpm : null;
  const hs = heat && (HEAT[heat.status] || ['neutral', typeof heat.status === 'string' ? heat.status : 'unknown']);
  const level = heat && isNum(heat.level) ? Math.round(heat.level) : 0;
  const th = thermal && (THERMAL[thermal] || ['neutral', thermal]);
  return (
    <div className="mac-heat">
      {heat && (
        <div className="heat-head">
          {/* while it slows jobs, the heat state is the one warning chip (amber border and icon, normal text), as on the job cards;
              the fan meters keep their red over-limit segment */}
          {level > 0
            ? <p className="heat-line"><span className="heat-k">Heat:</span> <span className="pill pill-warning flag-warn heat-chip"><WarnIcon /><span className="heat-v">{hs[1]}<span className="heat-lvl"> · slowing level {level} of 5</span></span></span></p>
            : !limit && heat.status === 'ok' ? null      // ("Fan limit: None" below says it)
            : <p className={`heat-line tone-${hs[0]}`}><span className="heat-k">Heat:</span> <b className="heat-v">{hs[1]}</b></p>}
          {th && <p className="heat-detail small muted">Thermal state: {th[1]}</p>}
        </div>
      )}
      {!heat && th && <p className="heat-detail small muted">Thermal state: {th[1]}</p>}
      {fans.map((f, i) => {
        const max = isNum(f.max) && f.max > 0 ? f.max : null;
        return (
          // slate bar, the fan limit drawn as a tick, red only for the part above the limit
          <Meter key={i} label={fans.length > 1 ? `Fan ${i + 1}` : 'Fan'} value={max ? `${rpmText(f.rpm)} of ${rpmText(max)}` : rpmText(f.rpm)}
            frac={max ? f.rpm / max : null} tone={!max && limit && f.rpm > limit ? 'bad' : 'neutral'} limit={max && limit ? limit / max : null} limitLabel={max && limit ? `limit ${rpmText(limit)}` : null}
            /* "limit 3,500 RPM · 220 RPM over" on one line under the tick (the over part in the danger red) */
            limitNote={max && limit && f.rpm > limit ? `${rpmText(f.rpm - limit)} over` : null}
            note={!max && limit && f.rpm > limit ? <span className="text-bad">{rpmText(f.rpm - limit)} over your limit</span> : null} />
        );
      })}
      {capPct ? (
        <div className="cpu-cap-live">
          {targets.map((r) => <div key={r.key} className="kv"><span>{r.what}</span><b>{r.limit}%{r.used != null ? ` · now ${r.used}%` : ''}</b></div>)}
          {liveWords(state).map((w) => <p key={w} className={`small ${cap && cap.unreachable ? 'text-bad' : 'muted'}`}>{w}</p>)}
        </div>
      ) : null}
      {heat && <>
        <div className="kv"><span>Fan limit</span><b>{limit ? rpmText(limit) : 'None (full speed)'}</b></div>
        {heat.status === 'no_readings' && <p className="small muted">No fan readings: the current level is kept; after 30 min the fan limit is suspended.</p>}
        {(typeof heat.action === 'string' && heat.action) || isNum(heat.since) ? (
          <p className="small muted">
            {typeof heat.action === 'string' ? heat.action : ''}
            {isNum(heat.since) && heat.status !== 'ok' ? `${typeof heat.action === 'string' && heat.action ? ' · ' : ''}since ${ago(heat.since, now)}` : ''}
          </p>
        ) : null}
      </>}
    </div>
  );
}

export function MacHeat() {
  return <Boundary label="Fans and heat" inline><MacHeatInner /></Boundary>;
}

// A Mac job the coordinator is slowing down (throttle 1-5), for the fan limit or for the live CPU target: slowedWords in limits.js.
// A paused job frozen in place (SIGSTOP: 0% CPU, its RAM still held; Resume continues it instantly).
export const FROZEN_TEXT = 'Frozen · 0% CPU';
export const FROZEN_TITLE = 'Paused in place: 0% CPU, its RAM is still held; Resume continues it instantly. "Stop & free RAM" (⋯) releases the RAM.';
export function heatText(job, state) {
  if (job && job.frozen === true && job.state === 'paused') return isCommand(job) ? null : FROZEN_TEXT;     // (a command is always paused in place)
  const s = slowedWords(job, state);
  return s && s.short;                                          // a JobFlags warning pill
}
export const heatTitle = (job, state) => (heatText(job, state) === FROZEN_TEXT ? FROZEN_TITLE : obj(slowedWords(job, state)).long);

// Human text for the local-only `heat` pause reason (null for anything else).
export function heatPauseText(j) {
  if (!j || j.reason !== 'heat' || (j.state !== 'paused' && j.state !== 'pausing')) return null;
  return 'Fans over your limit (heat). Resumes by itself when the computer has cooled down.';   // no "Paused:" (the pill says it)
}

// Radio buttons for a few usual values and "Custom", whose number is sent only when it is valid. presets: [value, name, text]; saved: the value of
// the one that counts, or 'custom'; number: the saved custom number ('' when there is none). onSave(value) and onCustom(n) -> what `save` answers:
// when that failed, the saved choice is shown again. custom: its words and bounds.
function PresetField({ name, label, presets, saved, number, isSaved, onSave, onCustom, custom }) {
  const { toast } = useApi();
  const { min, max } = custom;
  const [mode, setMode] = useState(saved);
  useEffect(() => { setMode(saved); }, [saved]);
  const [text, setText] = useState(String(number));
  useEffect(() => { if (number !== '') setText(String(number)); }, [number]);
  const [err, setErr] = useState('');
  const n = text !== '' && Number.isInteger(Number(text)) && Number(text) >= min && Number(text) <= max ? Number(text) : null;
  const backIfFailed = (r) => { if (!r) setMode(saved); };
  const commit = (report) => {
    setErr(n == null ? custom.wrong : '');
    if (n == null) { if (report && text !== '') toast(custom.wrong, 'bad'); return; }
    if (!isSaved(n)) onCustom(n).then(backIfFailed);
  };
  const pick = (v) => {
    setMode(v);
    setErr('');
    if (v === 'custom') { if (n != null) commit(false); } else if (v !== saved) onSave(v).then(backIfFailed);
  };
  return (
    <>
      <div className="radio-group" role="radiogroup" aria-label={label}>
        {[...presets, ['custom', 'Custom', custom.text]].map(([v, title, words]) => (
          <label key={v} className="radio">
            <input type="radio" name={name} checked={mode === v} onChange={() => pick(v)} />
            <span><b>{title}</b> {words}</span>
          </label>
        ))}
      </div>
      {mode === 'custom' && (
        <label className="field">
          <span className="field-label">{custom.label}</span>
          <input type="number" inputMode="numeric" min={min} max={max} step={custom.step} value={text}
            aria-invalid={!!err} onChange={(e) => { setText(e.target.value); setErr(''); }} onBlur={() => commit(true)}
            onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); }} />
          {err ? <span className="field-help text-bad">{err}</span> : custom.unsaved(n) && <span className="field-help">{custom.hint}</span>}
        </label>
      )}
    </>
  );
}

const FAN_PRESETS = [
  ['quiet', 'Quiet', 'keeps the fans under 2,000 RPM.'],
  ['balanced', 'Balanced', 'keeps the fans under 3,500 RPM.'],
  ['full', 'Full', 'no fan limit (default).'],
];

function FanLimitField({ s, save }) {
  const saved = ['quiet', 'balanced', 'full', 'custom'].includes(s.fan_limit) ? s.fan_limit : 'full';
  return (
    <section className="set-sec" aria-label="Fan limit">
        <h3 className="set-head">Fan limit</h3>
      <p className="field-help">When the fans are above the limit for 6 s, loadcap's jobs run only half of the time and at low priority, and every 12 s a little less. Heavy programs that agents started without loadcap get low priority. If that isn't enough, the newest low-priority job is paused until the computer cools down. Jobs speed up again slowly once the fans are back under the limit.</p>
      <PresetField name="fan_limit" label="Fan limit" presets={FAN_PRESETS} saved={saved} number={s.fan_max_rpm ?? ''}
        isSaved={(n) => saved === 'custom' && n === s.fan_max_rpm} onSave={(v) => save({ fan_limit: v })}
        onCustom={(n) => save({ fan_limit: 'custom', fan_max_rpm: n })}
        custom={{ min: 1500, max: 7000, step: 100, text: 'your own limit in RPM (1500–7000).', label: 'Custom fan limit (RPM)',
          wrong: 'Custom fan limit: use a whole number from 1500 to 7000 RPM.', unsaved: () => saved !== 'custom', hint: 'Not saved yet: enter an RPM and press Enter.' }} />
    </section>
  );
}

const CPU_CAP_PRESETS = [['0', 'Full', 'no target (default).'], ['75', '75%', 'of the CPU.'], ['50', '50%', 'of the CPU.'], ['30', '30%', 'of the CPU.']];

// Live CPU target: the whole computer, or loadcap's jobs alone, is held near this % by slowing the jobs that run.
// PUT /settings {cpu_cap_pct, jobs_cap_pct: 0 (off) | 10-95}: one of the two. The toggles act on what agents started without loadcap.
export function CpuCapField({ s, save }) {
  const { state } = useApp();
  const saved = s.jobs_cap_pct || s.cpu_cap_pct || 0;
  const savedKind = LIVE.find((k) => s[k]) || FIRST_KIND;
  const [kind, setKind] = useState(savedKind);
  useEffect(() => { if (saved) setKind(savedKind); }, [saved, savedKind]);
  const pickKind = (k) => { setKind(k); if (saved) save(liveTarget(saved, k)).then((r) => { if (!r) setKind(savedKind); }); };
  const preset = CPU_CAP_PRESETS.some(([v]) => v === String(saved));
  const target = (v) => save(liveTarget(Number(v), kind));
  const ruled = limitRows(state).filter((r) => LIVE.includes(r.key) && r.rule);
  return (
    <section className="set-sec" aria-label="Live CPU target">
      <h3 className="set-head">Live CPU target</h3>
      <p className="field-help">Slows the jobs that run already, so that no more of the CPU is used than this. The queue totals above decide what starts, this decides how fast it runs.</p>
      <LiveKind value={kind} onChange={pickKind} />
      <p className="field-help">{kind === 'jobs_cap_pct' ? 'The jobs together get at most this much, whatever your other programs use.' : 'The jobs get what your other programs leave of it, and next to nothing while those alone use more.'}</p>
      <PresetField name="cpu_cap_pct" label="Live CPU target" presets={CPU_CAP_PRESETS} saved={preset ? String(saved) : 'custom'} number={preset ? '' : saved}
        isSaved={(n) => n === saved} onSave={target} onCustom={target}
        custom={{ min: 10, max: 95, step: 5, text: 'your own target (10–95%).', label: 'Custom CPU target (%)',
          wrong: 'Custom CPU target: use a whole number from 10 to 95 (%).', unsaved: (n) => n !== saved, hint: 'Not saved yet: enter a % and press Enter.' }} />
      {ruled.map((r) => <p key={r.key} className="field-help">{r.what}: {r.limit}% now in force ({r.source}).</p>)}
      {liveWords(state).map((w) => <p key={w} className="field-help">{w}</p>)}
      <div className="switch-row switch-col">
        <Switch label="Give programs that agents started without loadcap low priority" checked={s.throttle_agent_children !== false}
          onChange={(v) => save({ throttle_agent_children: v })} />
        <Switch label="Also slow those of them that use more than 2 cores for over 30 s" checked={s.throttle_agent_duty === true}
          onChange={(v) => save({ throttle_agent_duty: v })} />
      </div>
    </section>
  );
}

export function SettingsPanel() {
  const { call, toast } = useApi();
  const { state } = useApp();
  const s = obj(state.settings);
  const backends = obj(s.backends);
  const [url, setUrl] = useState(s.public_site_url || '');
  useEffect(() => { setUrl(s.public_site_url || ''); }, [s.public_site_url]);
  const save = async (partial) => { const r = await call('PUT', '/settings', partial); if (r && !r.mock) toast('Setting saved', 'ok'); return r; };

  return (
    <div className="settings">
      {/* Appearance first. A preference of this browser, not a coordinator setting (nothing is sent) */}
      <section className="set-sec set-appearance" aria-label="Appearance">
        <h3 className="set-head">Appearance</h3>
        <p className="field-help">Stored in this browser only. Match system follows your device's light or dark setting.</p>
        <ThemeControl label="Appearance" />
      </section>
      <section className="set-sec" aria-label="Where work may run">
        <h3 className="set-head">Where work may run</h3>
        <p className="field-help">Off = no new work is scheduled there. Jobs already running keep going until paused.</p>
        <div className="switch-row">
          {['mac', 'colab', 'kaggle'].map((b) => (
            <Switch key={b} label={b === 'mac' ? 'Computer' : b === 'colab' ? 'Colab' : 'Kaggle'} checked={backends[b] !== false}
              onChange={(v) => save({ backends: { ...backends, [b]: v } })} />
          ))}
        </div>
      </section>
      <LimitsSettings call={call} live={<CpuCapField s={s} save={save} />}>
        <NumberField label="GPU jobs at once" value={s.mac_gpu_slots ?? 1} int help="0 = no GPU jobs on this machine." onSave={(n) => save({ mac_gpu_slots: n })} />
      </LimitsSettings>
      <section className="set-sec" aria-label="Memory guard">
        <h3 className="set-head">Memory guard</h3>
        <p className="field-help">When memory runs short, nothing new starts and the guard stops one job at a time until there is enough again: it asks the job to save and stop, and ends it if it is still there after 45 seconds. A build or test is lost then and has to be started again.</p>
        {unsupported(state, 'strict') ? <p className="field-help">On this system it acts when free memory drops below what is kept free (in Queue totals). Swap in use doesn't count.</p> : (
        <div className="radio-group" role="radiogroup" aria-label="Guard mode">
          <label className="radio">
            <input type="radio" name="guard_mode" checked={s.guard_mode !== 'strict'} onChange={() => save({ guard_mode: 'growth' })} />
            <span><b>Growth</b> acts when swap grows more than {s.swap_growth_mb ?? 64} MB while memory is short (swap that grows with enough memory free is tolerated), or when free memory drops below what is kept free (in Queue totals).</span>
          </label>
          <label className="radio">
            <input type="radio" name="guard_mode" checked={s.guard_mode === 'strict'} onChange={() => save({ guard_mode: 'strict' })} />
            <span><b>Strict</b> acts as soon as any swap is in use, or when free memory drops below what is kept free.</span>
          </label>
        </div>
        )}
      </section>
      {!unsupported(state, 'fan') && <FanLimitField s={s} save={save} />}
      <section className="set-sec" aria-label="Sleep and cloud">
        <h3 className="set-head">Sleep and cloud</h3>
        <Switch label="Pause cloud jobs when the computer sleeps" checked={!!s.pause_cloud_on_sleep}
          onChange={(v) => save({ pause_cloud_on_sleep: v })} />
        <p className="field-help">Off = Colab/Kaggle keep training while the computer sleeps.</p>
        <NumberField label="Keep warm (minutes)" value={s.keep_warm_minutes}
          help="How long an idle cloud runtime is kept alive for the next job before it is let go." onSave={(n) => save({ keep_warm_minutes: n })} />
      </section>
      <section className="set-sec settings-public" aria-label="Public site">
        <h3 className="set-head">Public site</h3>
        <PublishBox />
        <label className="field field-wide">
          <span className="field-label">Public site URL</span>
          <input type="url" value={url} placeholder="https://…" onChange={(e) => setUrl(e.target.value)}
            onBlur={() => { if (url !== (s.public_site_url || '')) save({ public_site_url: url.trim() }).then((r) => { if (!r) setUrl(s.public_site_url || ''); }); }}
            onKeyDown={(e) => { if (e.key === 'Enter') e.currentTarget.blur(); }} />
        </label>
        {typeof s.publish_pre_2026_11_30 === 'boolean' && <>
          <Switch label="Include records from before Nov 30 on the public site" checked={s.publish_pre_2026_11_30}
            onChange={(v) => save({ publish_pre_2026_11_30: v })} />
          <p className="field-help">Records stored before the Nov 30 privacy upgrade are kept off the public site until you've reviewed them; turn this on to publish them.</p>
        </>}
      </section>
    </div>
  );
}

// the Computers view has no "Your controls" card: it would repeat the header (desktop) and the ⋯ sheet (phone).
// Pause all / Resume all explain themselves in their tooltips and in the sheet; Publish lives in the header popover.

// The "Share" button: preview the public snapshot, or publish the public site.
function SharePopover({ previewing, onPreview, state }) {
  const [open, setOpen] = useState(false);
  const [pos, setPos] = useState(null);
  const btn = useRef(null);
  const pop = useRef(null);
  // portalled and fixed under the button: the sticky header clips anything that hangs below it
  useLayoutEffect(() => {
    if (!open || !btn.current) { setPos(null); return; }
    const r = btn.current.getBoundingClientRect();
    setPos({ top: r.bottom + 6, right: Math.max(8, window.innerWidth - r.right) });
  }, [open]);
  // it hangs at the end of the page, so without this Tab would go through the whole page first
  useEffect(() => { if (pos && pop.current) pop.current.querySelector('button')?.focus({ preventScroll: true }); }, [pos]);
  useDismiss([btn, pop], open && ((byKey) => { setOpen(false); if (byKey) btn.current?.focus(); }));
  return (
    <div className="pub-pop-wrap share-wrap">
      <button type="button" ref={btn} className="btn btn-share" aria-expanded={open} aria-controls={open ? 'share-pop' : undefined}
        title="Preview what the public snapshot shows, or publish the public site" onClick={() => setOpen((v) => !v)}>
        <UploadIcon /><span>Share</span><span className="chev" aria-hidden="true" />
      </button>
      {open && createPortal(
        <div className="pub-pop share-pop" id="share-pop" role="group" aria-label="Share" ref={pop}
          style={pos ? { top: pos.top, right: pos.right } : { visibility: 'hidden' }}>
          <section className="share-sec">
            <h3>What the public snapshot shows</h3>
            <PreviewToggle previewing={previewing} onPreview={(x) => { setOpen(false); onPreview(x); }} state={state} />
            <p className="small muted">The read-only page, exactly as the last snapshot shows it. No controls.</p>
          </section>
          <section className="share-sec">
            <h3>Public site</h3>
            <PublishBox />
          </section>
        </div>,
        document.body,
      )}
    </div>
  );
}

const GearIcon = () => (
  <svg width="16" height="16" viewBox="0 0 24 24" aria-hidden="true" className="btn-icon" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">
    <circle cx="12" cy="12" r="3" />
    <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z" />
  </svg>
);

const MoreIcon = DotsIcon;

// Phone only: Pause all, Resume all, Preview public snapshot and Publish in a bottom sheet.
function MoreSheet({ onClose, returnTo, previewing, onPreview, state }) {
  const ref = useRef(null);
  useModal(ref, onClose, returnTo);
  return createPortal(
    <div className="drawer-wrap sheet-wrap" onMouseDown={backdrop(onClose)}>
      <div className="sheet" role="dialog" aria-modal="true" aria-labelledby="more-title" ref={ref}>
        <header className="drawer-head">
          <h2 id="more-title">More actions</h2>
          <button type="button" className="btn drawer-close" onClick={onClose}>Close</button>
        </header>
        <section className="sheet-sec">
          <h3>All jobs</h3>
          <GlobalButtons inSheet />
          <p className="small muted">{GLOBAL_HELP}</p>
        </section>
        <section className="sheet-sec sheet-appearance">
          <h3>Appearance</h3>
          <ThemeControl label="Appearance" />
        </section>
        <section className="sheet-sec">
          <h3>What the public snapshot shows</h3>
          <PreviewToggle previewing={previewing} onPreview={onPreview} state={state} />
        </section>
        <section className="sheet-sec">
          <h3>Public site</h3>
          <PublishBox />
        </section>
        {/* on a phone "How to read this" lives here, not in the view row */}
        <section className="sheet-sec">
          <h3>Help</h3>
          <button type="button" className="btn btn-quiet sheet-how" onClick={() => { onClose(); openHowTo(); }}>
            <span className="info-i" aria-hidden="true">i</span>How to read this page
          </button>
        </section>
      </div>
    </div>,
    document.body,
  );
}

// Top-bar action group (local, preview off). Desktop: [All jobs: Pause all | Resume all] | Settings, Preview as
// friend. Phone: Settings (icon) and "⋯" More actions, which opens the sheet above.
export function HeaderActions({ settingsOpen, onSettings, settingsRef, previewing, onPreview, state }) {
  const [more, setMore] = useState(false);
  const moreRef = useRef(null);
  const closeMore = useCallback(() => setMore(false), []);
  return (
    <>
      <GlobalButtons />
      <span className="top-divider" aria-hidden="true" />
      <button type="button" ref={settingsRef} className="btn btn-settings" aria-expanded={!!settingsOpen} aria-label="Settings" title="Settings" onClick={onSettings}>
        <GearIcon /><span className="btn-text">Settings</span>
      </button>
      {/* what the public snapshot shows, in one "Share ▾" popover: preview it, publish it */}
      <SharePopover previewing={previewing} onPreview={onPreview} state={state} />
      <button type="button" ref={moreRef} className="btn btn-icon-only btn-more-actions" aria-expanded={more} aria-label="More actions" onClick={() => setMore(true)}>
        <MoreIcon />
      </button>
      {more && <MoreSheet onClose={closeMore} returnTo={moreRef} previewing={previewing} onPreview={(x) => { setMore(false); onPreview(x); }} state={state} />}
    </>
  );
}

// Settings in a drawer (a sheet on a phone). It first blurs the focused field, so that a typed value is saved and not dropped with the drawer.
// at: the id of a heading to begin at, instead of the top
export function SettingsDrawer({ onClose, returnTo, at = null }) {
  const ref = useRef(null);
  const close = useCallback(() => {
    const a = document.activeElement;
    if (a && ref.current && ref.current.contains(a) && typeof a.blur === 'function') a.blur();
    onClose();
  }, [onClose]);
  useModal(ref, close, returnTo);
  useEffect(() => {
    const el = at && document.getElementById(at);
    if (el) { el.scrollIntoView({ block: 'start' }); el.focus({ preventScroll: true }); }
  }, [at]);
  // a bottom fade while more settings are below the fold (a cue that the list continues)
  const [more, setMore] = useState(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const check = () => setMore(el.scrollTop + el.clientHeight < el.scrollHeight - 4);
    check();
    el.addEventListener('scroll', check, { passive: true });
    window.addEventListener('resize', check);
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(check) : null;
    if (ro) { ro.observe(el); [...el.children].forEach((c) => ro.observe(c)); }
    return () => { el.removeEventListener('scroll', check); window.removeEventListener('resize', check); if (ro) ro.disconnect(); };
  }, []);
  return (
    <div className="drawer-wrap settings-wrap" onMouseDown={backdrop(close)}>
      <aside className={`drawer settings-drawer ${more ? 'has-more' : ''}`} role="dialog" aria-modal="true" aria-labelledby="settings-title" ref={ref}>
        <header className="drawer-head">
          <div className="drawer-titles">
            <h2 id="settings-title">Settings</h2>
            <p className="card-sub">Only on this computer. Every change is saved right away.</p>
          </div>
          <button type="button" className="btn drawer-close" onClick={close}>Close</button>
        </header>
        <Boundary label="Settings"><SettingsPanel /></Boundary>
        {/* no floating chip. The last 48 px of the sheet is a gutter of its own (in the flow, sticky at the bottom), so the
            last setting always ends above it; while settings remain below, a 32 px fade runs over the top of the gutter and a static
            muted "Scroll for more" line sits in it. It takes no clicks (pointer-events: none) */}
        <div className={`settings-gutter ${more ? 'has-more' : ''}`} aria-hidden="true">
          <div className={`settings-fade ${more ? 'is-on' : ''}`} />
          <p className="settings-more-hint">{more ? 'Scroll for more' : ''}</p>
        </div>
      </aside>
    </div>
  );
}

// History's "Show more" once all the finished jobs of GET /state are on the page: reads older ones. known: the ids that are there;
// onRows: gets the new ones ([]: there are none).
export function OlderJobs({ known, onRows, children }) {
  const { call } = useApi();
  const { state } = useApp();
  const [busy, setBusy] = useState(false);
  const at = useRef(null);
  const load = async () => {
    setBusy(true);
    const get = (before, id) => call('GET', `/jobs?state=finished&limit=${PAGE_MAX}&before=${before}`
      + (id == null ? '' : `&before_id=${encodeURIComponent(id)}`));
    const r = await readOlder(get, at.current ?? sentUntil(state), known, Date.now() / 1000);
    setBusy(false);
    if (r) { at.current = r.before; onRows(r.rows); }
  };
  return <Btn className="h-page" busy={busy} onClick={load}>{children}</Btn>;
}

// The limits in Now. "Change limits" opens the settings at their place: there is one place to set them.
export function LimitsCard() {
  const [open, setOpen] = useState(false);
  const btn = useRef(null);
  const close = useCallback(() => setOpen(false), []);
  return <>
    <LimitsTable onChange={() => setOpen(true)} btnRef={btn} />
    {open && createPortal(<Boundary label="Settings"><SettingsDrawer onClose={close} returnTo={btn} at="set-limits-h" /></Boundary>, document.body)}
  </>;
}

export function SessionControlsCard({ session }) {
  if (!session || session.status === 'ended') return null;
  return (
    <Card title="Session controls" sub="Applies to every job of this session.">
      <SessionControls session={session} />
    </Card>
  );
}

// ---- the running/queue board's local-only parts (caps, local queue reasons, blockers named, local job details)
const intOr = (x, d) => (typeof x === 'number' && Number.isInteger(x) && x >= 0 ? x : d);

// Lane header for the Mac with the user's caps: "1 of 1 job slot in use", cores/RAM/GPU against the caps.
export function laneCapacity(state, b, jobsN, granted) {
  if (b !== 'mac' || !state.settings) return null;
  const s = obj(state.settings);
  const g = arr(granted).filter((l) => l.backend === 'mac');
  const n = capsNow(state).max_mac_jobs;
  const jobsFrom = (limitRows(state).find((r) => r.key === 'max_mac_jobs') || {}).source;
  const gpus = g.filter((l) => l.gpu === true || l.gpu === 1).length;
  const slots = intOr(s.mac_gpu_slots, 1);
  // cores and RAM in the one shared format ("6 of 8 leasable cores", "12 of 24 GB leasable RAM"), the same helper the
  // read-only views use; the machine itself is the muted "(Computer has 12 cores · 36 GB)" detail in Computers
  const mr = macLease(state, g);
  return {
    line: n ? `${g.length} of ${plural(n, 'job slot')} in use` : `${plural(jobsN, 'job')} running · no job limit`,
    machine: mr.machine,
    meters: [
      { label: n ? 'Job slots' : 'Jobs', value: n ? `${g.length} of ${n}` : `${g.length}`, frac: n ? g.length / n : null, note: n ? jobsFrom : 'no limit set',
        short: n ? `${g.length} of ${n} slot${n === 1 ? '' : 's'}` : `${plural(g.length, 'job')}, no job limit` },
      ...mr.meters,
      { label: 'GPU jobs', value: slots ? `${gpus} of ${slots}` : 'off', frac: slots ? gpus / slots : null, note: `${plural(slots, 'GPU job')} at once`,
        short: slots ? `GPU ${gpus} of ${slots}` : 'GPU off' },
    ],
    note: null,
  };
}

const quote = (s) => `“${s}”`;
const STATE_WORD = { pausing: 'pausing', paused: 'paused', resuming: 'starting', needs_relaunch: 'waits for a relaunch' };
function holders(ctx, leases) {
  const out = leases.map(({ lease: l, amount }) => {
    const j = l.job_id != null ? ctx.jobsById[l.job_id] : null;
    const s = ctx.sessionsById[l.session_id];
    const who = txt(j && j.label) || `${txt(s && s.name) || 'a session'} (no job)`;
    const state = j && j.state !== 'running' ? (isStopping(j) ? 'stopping' : STATE_WORD[j.state]) : null;
    const more = [amount, state].filter(Boolean).join(', ');
    return `${quote(short(who))}${more ? ` (${more})` : ''}`;
  });
  return out.length > 2 ? `${out.slice(0, 2).join(', ')} and ${out.length - 2} more` : out.join(' and ');
}
// (on Linux the coordinator leaves out "Mac": "one job at a time", "at most 2 jobs at a time")
const ONE_RE = /^(one (?:Mac )?job at a time|at most \d+ (?:Mac )?jobs at a time) \(your setting\)/;

// Why the head of a queue waits, in plain words, naming what holds it up (local only).
export function queueWhy(row, idx, group, ctx) {
  const l = row.lease || {};
  const r = txt(l.reason).trim();
  // only the jobs whose end can help (limits.js), or for a cloud GPU all that have one
  const by = () => {
    const list = row.backend === 'mac' ? holdersOf(row.resume ? { reason: 'one job at a time' } : l, ctx.state)
      : arr(ctx.state.leases).filter((x) => x && x.status === 'granted' && x.backend === row.backend && x.gpu).map((lease) => ({ lease }));
    return list.length ? `. Held by ${holders(ctx, list)}` : '';
  };
  let m;
  if (row.resume) {
    const n = capsNow(ctx.state).max_mac_jobs;
    const busy = arr(ctx.state.leases).filter((x) => x && x.status === 'granted' && x.backend === 'mac').length;
    if (row.backend === 'mac' && n && busy >= n) return `Only ${n === 1 ? 'one local job at a time (your setting)' : `${n} local jobs at a time (your setting)`}${by()}`;
    if (row.backend === 'mac' && obj(ctx.state.guard).status === 'tripped') return `Swap/RAM guard active: ${txt(obj(ctx.state.guard).reason) || 'memory is short'}`;
    return 'Waiting for resources before it is started again (its old process has to exit, and what it asks for has to be free)';
  }
  if (row.behind) {
    const more = /^waiting for the jobs ahead of it; (.+)$/.exec(r);          // a later job is in front, as agents take turns
    return more && `In line behind #${row.behind.pos} ${quote(short(describe(ctx, row.behind.job, row.behind.lease).label))}; ${more[1]}`;     // (null: the shared wording)
  }
  if (row.aside) return `${upper(r)}${by()}${idx < group.length - 1 ? '. The jobs behind it may start before it' : ''}`;
  if ((m = ONE_RE.exec(r))) return `Only ${/^one /.test(m[1]) ? m[1] : m[1].replace(/^at most /, '')} (your setting)${by()}`;
  if (r === 'fans over your limit') return 'Fans over your limit: new local jobs wait until the computer has cooled down';
  if ((m = /^waiting for CPU cores \(([\d.]+) of your cap of (\d+) (in use|asked for)\)/.exec(r))) return `Waiting for ${isNum(l.cpu_cores) ? plural(l.cpu_cores, 'CPU core') : 'CPU cores'}: ${m[1]} of your cap of ${m[2]} are ${m[3]}${by()}`;
  if ((m = /^waiting for RAM \(([\d.]+) of your cap of ([\d.]+) GB (?:leased|asked for)\)/.exec(r))) return `Waiting for ${isNum(l.ram_gb) ? `${gb(l.ram_gb)} RAM` : 'RAM'}: ${m[1]} GB of your ${m[2]} GB cap is asked for${by()}`;
  if (/^(?:Mac|the) GPU is in use by another session$/.test(r)) return `Waiting for the GPU${by()}`;
  if ((m = /^all reported (Colab|Kaggle) GPUs are leased$/.exec(r))) return `Waiting for a ${m[1]} GPU${by()}`;
  const generic = plainQueueReason(row, 0, group, ctx);
  return `${generic === 'Waiting its turn' && r && r !== 'waiting' ? upper(r) : generic}${by()}`;
}

// Who paused it, for the fan limit (the public build says only that it is cooling down).
export function pausedBy(j) {
  return j && j.reason === 'heat' ? 'fans over your limit (heat)' : null;
}

// Local-only job facts for the detail panel: where it saves and how it is restarted.
export function JobLocalDetails({ job }) {
  const rows = [
    ['Job id', txt(job.id)],
    ['Checkpoint folder', txt(job.checkpoint_dir)],
    [isCommand(job) ? 'Command' : 'Resume command', txt(job.resume_cmd)],
    ['Working folder', txt(job.cwd)],
    ['Process id', isNum(job.pid) ? String(job.pid) : ''],
  ].filter(([, v]) => v);
  if (!rows.length) return null;
  return (
    <dl className="drawer-kv drawer-local" aria-label="Only on this computer">
      {rows.map(([k, v]) => <div key={k}><dt>{k}</dt><dd><code>{v}</code></dd></div>)}
    </dl>
  );
}
