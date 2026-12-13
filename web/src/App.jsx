import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import * as C from './controls.jsx';
import { useLocalData, usePublicData } from './data.js';
import { ago, arr, mb, obj } from './format.js';
import { Boundary, Ctx, Pill, ThemeControl, usePhone } from './ui.jsx';
import Overview, { sessionActive } from './Overview.jsx';
import { bucketCounts, buildBoard } from './Board.jsx';
import SessionTab from './SessionTab.jsx';
import { goTo, readTab, readView, viewHref } from './nav.js';

// Compile-time gates: in the public build both fold to constants, so the controls
// module and the SSE/local data code are dropped from the bundle entirely.
const CONTROLS = import.meta.env.VITE_PUBLIC ? null : C;
const useData = import.meta.env.VITE_PUBLIC ? usePublicData : useLocalData;
const PUBLIC_BUILD = !!import.meta.env.VITE_PUBLIC;

function useNow(ms = 15000) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => { const t = setInterval(() => setNow(Date.now()), ms); return () => clearInterval(t); }, [ms]);
  return now;
}

// #tab=<id>[&view=<overview view>]. A tab change scrolls to the top; a view change is handled by the overview.
function useHashRoute() {
  const [route, setRoute] = useState(() => ({ tab: readTab(), view: readView() }));
  useEffect(() => {
    const on = () => {
      const next = { tab: readTab(), view: readView() };
      setRoute((prev) => { if (prev.tab !== next.tab) window.scrollTo(0, 0); return next; });
    };
    window.addEventListener('hashchange', on);
    return () => window.removeEventListener('hashchange', on);
  }, []);
  return route;
}

// r18 (A6): one plain sentence for a kept queue place
const keepText = (n) => `${n} paused job${n === 1 ? ' keeps its' : 's keep their'} place`;

const GUARD = {
  ok: ['ok', 'Memory guard: OK'],
  // r17 (A2): a watching guard is passive status (it acts by itself): a neutral pill with a small amber dot, not an amber pill
  watch: ['passive', 'Memory guard: watching'],
  tripped: ['bad', 'Memory guard: tripped'],
};

// Heights of the sticky bars (preview banner, header) as CSS variables, so the overview's section nav can
// stick right under them and anchored sections are not hidden behind them.
function useStickyVars(deps) {
  useLayoutEffect(() => {
    const root = document.documentElement;
    const set = () => {
      const banner = document.querySelector('.preview-banner');
      const head = document.querySelector('header.top');
      const bh = banner && getComputedStyle(banner).position === 'sticky' ? banner.offsetHeight : 0;
      // r18 (A1): on a phone the header box is display: contents and its first row (.top-bar) is the sticky part
      const bar = document.querySelector('header.top .top-bar');
      const hh = head && getComputedStyle(head).position === 'sticky' ? head.offsetHeight
        : bar && getComputedStyle(bar).position === 'sticky' ? bar.offsetHeight : 0;
      root.style.setProperty('--banner-h', `${bh}px`);
      root.style.setProperty('--top-h', `${bh + hh}px`);
    };
    set();
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(set) : null;
    document.querySelectorAll('.preview-banner, header.top, header.top .top-bar').forEach((el) => ro && ro.observe(el));
    window.addEventListener('resize', set);
    return () => { if (ro) ro.disconnect(); window.removeEventListener('resize', set); };
  }, deps);  // eslint-disable-line react-hooks/exhaustive-deps
}

// r4 (A3): on a phone the current tab is a dropdown button in the header's first row (it opens the tab sheet)
function TabSwitcher({ tabs, current, open, onOpen, btnRef }) {
  const cur = current === 'overview' ? 'Overview' : (tabs.find((t) => t.id === current)?.title || current);
  return (
    <button type="button" ref={btnRef} className="tab-switcher" aria-expanded={open} aria-controls="tab-sheet"
      aria-label={`Switch tab. Now showing ${cur}, ${tabs.length + 1} tabs`} onClick={onOpen}>
      <span className="tab-switcher-k">{current === 'overview' ? 'Showing' : 'Experiment'}</span>
      <span className={`tab-switcher-v ${cur.length > 18 ? 'is-long' : ''}`}>{cur}</span>
      <span className="tab-switcher-n">{tabs.length + 1} tabs</span>
      <span className="chev" aria-hidden="true" />
    </button>
  );
}

function Header({ state, liveState, conn, mock, now, preview, setPreview, readOnly, settingsOpen, onSettings, settingsRef, tabNav }) {
  const [guardOpen, setGuardOpen] = useState(false);
  const [moreOpen, setMoreOpen] = useState(false);       // phone: the rest of the stats and the status pills
  // r12 (A5): phone: the status line scrolls sideways (with an edge fade) when it can't fit; it never wraps
  const statsRef = useRef(null);
  const [fade, setFade] = useState({ l: false, r: false });
  const fadeRef = useRef({ l: false, r: false });
  // r16 (R5): "active" is the Sessions view's own rule (not ended, not Quiet), one helper for both
  const sessions = arr(state?.sessions).filter((s) => sessionActive(s, now, state && state.jobs)).length;
  const allSessions = arr(state?.sessions).filter((s) => s && s.status !== 'ended').length;
  const board = state ? buildBoard(state) : null;
  // r4 (A1): counted by bucket, the same function Now, All jobs and the drawer use (no job counted twice)
  const counts = board ? bucketCounts(board) : { running: 0, needs: 0, queued: 0, paused: 0, held: 0 };
  const { queued, running, needs, paused, held } = counts;
  const mac = obj(state?.mac);
  const guard = obj(state?.guard);
  const g = GUARD[guard.status] || ['neutral', `Memory guard: ${guard.status || 'unknown'}`];
  const pub = obj(obj(state?.server).publish);
  const publishedAt = pub.last_at ?? state?.generated_at;
  const age = publishedAt ? ago(publishedAt, now) : 'recently';
  const oldText = publishedAt ? age.replace(/ ago$/, ' old') : 'recent';
  const onTab = !!(tabNav && tabNav.current !== 'overview');
  // r18 (A1): on a phone the header's page switcher is on every page again (r17 A5 made the tab page's H1 the picker); a tab page adds [←]
  const phoneNav = usePhone('(max-width: 720px)');
  useLayoutEffect(() => {
    const el = statsRef.current;
    if (!el) return undefined;
    const check = () => {
      // r13 (A3): the phone line wraps now (overflow visible), so it never scrolls and needs no fade; state is only set on a change
      const scrolls = getComputedStyle(el).overflowX !== 'visible';
      const l = scrolls && el.scrollLeft > 2, r = scrolls && el.scrollLeft + el.clientWidth < el.scrollWidth - 2;
      if (fadeRef.current.l === l && fadeRef.current.r === r) return;
      fadeRef.current = { l, r };
      setFade({ l, r });
    };
    check();
    el.addEventListener('scroll', check, { passive: true });
    window.addEventListener('resize', check);
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(check) : null;
    if (ro) ro.observe(el);
    return () => { el.removeEventListener('scroll', check); window.removeEventListener('resize', check); if (ro) ro.disconnect(); };
  });

  // r10 (A1): the "Mock data" pill is a small "Demo" tag after the brand name (same title); read-only views carry the snapshot
  // age in their "Read-only" pill, so only a problem (stale copy, disconnected, connecting) still gets a pill of its own
  let connPill = null, connAlert = false, demo = false;
  if (PUBLIC_BUILD || preview) {
    connAlert = conn === 'stale';
    if (conn === 'stale') connPill = <Pill tone="watch">Couldn't refresh, showing last copy</Pill>;
  } else if (conn === 'connected') {
    if (mock) demo = true;
    else connPill = <Pill tone="ok">Live: connected</Pill>;
  } else if (conn === 'disconnected') {
    connAlert = true;
    connPill = <Pill tone="bad">Disconnected, reconnecting…</Pill>;
  } else {
    connPill = <Pill tone="neutral">Connecting…</Pill>;
  }

  const guardDetail = [guard.mode && `mode: ${guard.mode}`, guard.reason].filter(Boolean).join(' · ');
  const showActions = CONTROLS && !PUBLIC_BUILD && state && !preview;
  // r2 (A1/A5): the counts are links: Running/Queued/Paused/Needs you jump to that block in the Now view.
  // r10 (A1): a KPI group (label 12 px muted + number 14 px semibold, 16 px gaps, no separators); each says what it does
  const stats = [
    { id: 'running', k: 'Running', v: running, view: 'now', anchor: 'sec-now' },
    { id: 'needs', k: readOnly ? 'Needs owner' : 'Needs you', title: readOnly ? 'Needs the owner: jobs that will not continue until the owner acts' : undefined, v: needs, view: 'now', anchor: 'sec-attention', cls: needs ? 'stat-needs' : '' },
    // r6 (A3): "Queued 0 (2 held)": places kept in line by paused / needs-you jobs, so it agrees with the Queue card
    // r16 (A5): "0 Queued (2 reserved)": places paused jobs keep in line (was "held"); the title says what that means
    // r17 (A12c): "0 Queued · 2 places kept" (was "(2 reserved)"); the title says what a kept place is
    // r18 (A6): "0 Queued · 2 kept" in the strip; the title says it in full ("2 paused jobs keep their place in line")
    { id: 'queued', k: 'Queued', v: queued, held, title: held ? `${queued} will start by itself. ${keepText(held)} in line but won't start until resumed` : undefined, view: 'now', anchor: 'sec-queue' },
    { id: 'paused', k: 'Paused', v: paused, view: 'now', anchor: 'sec-paused' },
    // r13 (A3): on a phone it is the line's last count, "2 sessions" (number first, like the others)
    // r15 (A1): "2 active sessions" everywhere (the Sessions view says "3 sessions · 2 active", so the two numbers reconcile)
    { id: 'sessions', k: 'Active sessions', short: 'active sessions', v: sessions, title: `${sessions} active agent session${sessions === 1 ? '' : 's'}${allSessions !== sessions ? ` (${allSessions} listed in Sessions)` : ''}`, view: 'sessions', extra: true },
    // r7 (A9): Swap left the counts strip; its value is in the Guard pill ("Guard: watching · swap 48 MB")
  ];
  const guardAlert = guard.status === 'tripped';
  const guardWord = { watch: 'watching', tripped: 'tripped', ok: 'OK' }[guard.status] || (typeof guard.status === 'string' && guard.status) || 'unknown';
  const swap = mac.swap_used_mb != null && isFinite(mac.swap_used_mb) ? mb(mac.swap_used_mb) : null;
  // r16 (A5): read-only headers stay lean: the swap amount is in the pill's title and in Computers, not its label
  const swapPart = swap && !readOnly ? <span className="g-swap"> · swap {swap}</span> : null;
  const swapWhy = swap ? `swap ${swap}: memory the Mac has spilled to disk. Jobs pause before it grows past the guard's limit` : null;
  // polish (r18): "Guard: <state>" is its own run (.g-head) that never shrinks; only the swap detail (.g-swap) may ellipsize
  const guardLabel = /^Memory guard: /.test(g[1]) ? <span className="g-lbl"><span className="g-head"><span className="g-long">Memory guard</span><span className="g-short">Guard</span>: {g[1].slice(14)}</span>{swapPart}</span> : <span className="g-lbl"><span className="g-head">{g[1]}</span>{swapPart}</span>;
  // r12 (A5): on a phone every page (Overview, experiment tabs, the public preview) has the same one-line status strip; the
  // experiment tabs' separate summary line (r10/r11) is gone. A connection or refresh problem (F038/F041) is its own line above it.
  const connAlertText = connAlert ? (conn === 'stale' ? "Couldn't refresh, showing last copy" : 'Disconnected, reconnecting…') : null;
  const guardPill = guardDetail && !readOnly ? (
    <button type="button" className={`pill pill-${g[0]} pill-btn`} aria-expanded={guardOpen} aria-controls="guard-detail"
      aria-label={`Memory guard details (${guardWord})`} title={[g[1], swapWhy].filter(Boolean).join(' · ')} onClick={() => setGuardOpen((v) => !v)}>
      <span className="pill-dot" aria-hidden="true" />{guardLabel}<span className="chev" aria-hidden="true" />
    </button>
  ) : <Pill tone={g[0]} title={[g[1], guardDetail, swapWhy].filter(Boolean).join(' · ')}>{guardLabel}</Pill>;
  return (
    <header className={`top ${showActions ? 'has-actions' : ''} ${preview ? 'is-preview' : ''} ${moreOpen ? 'more-open' : ''} ${onTab ? 'on-tab' : ''} ${guardAlert ? 'guard-tripped' : ''}`}>
      <div className="top-row">
        {/* r18 (A1): row 1 of the phone header, the same on every page (Overview, experiment tabs, preview), sticky with row 2 (the
            section picker): [mark] [← on a tab] [page switcher "Overview ▾" / "<tab> ▾"] [gear] [⋯]. On a wide screen this wrapper is
            display: contents, so the desktop header row is unchanged */}
        <div className="top-bar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          <span className="brand-name">loadcap</span>
          {demo && <span className="demo-tag" title="Mock data (?mock=1): nothing here is real">Demo</span>}
          {/* r5 (R1): the public site and the public preview always say so, on every tab and on a phone too.
              r10 (A1): on a wide screen the pill also says how old the snapshot is ("Read-only · snapshot 37 min ago") */}
          {readOnly && <span className="ro-pill" title={`${preview ? 'Previewing the public snapshot: ' : ''}Read-only view: a published snapshot, nothing here can be changed. Snapshot published ${age}`}>{/* r13 (A3): on a phone the pill also carries the snapshot age (no snapshot bar under the status line); the public preview's
              phone pill reads "Read-only" (public site) or "Public preview" (the preview) over "37 min old"; the full wording is its title */}
            {preview && <span className="ro-fp">Public preview</span>}
            <span className="ro-l2"><span className="ro-k">Read-only</span>{conn !== 'stale' && <span className="ro-age"><span className="ro-dot"> · </span><span className="ro-snap">snapshot </span><span className="ro-ago">{age}</span><span className="ro-old">{oldText}</span></span>}</span></span>}
        </div>
        {state && onTab && phoneNav && <a className="top-back" href="#tab=overview" aria-label="Back to Overview" title="Back to Overview"><span aria-hidden="true">←</span></a>}
        {state && tabNav && <TabSwitcher {...tabNav} />}
        {showActions && (
          <div className="top-actions">
            <CONTROLS.HeaderActions settingsOpen={settingsOpen} onSettings={onSettings} settingsRef={settingsRef}
              previewing={!!preview} onPreview={setPreview} state={liveState} />
          </div>
        )}
        </div>
        {state && (
          <div className="top-kpi" id="top-kpi">
            <nav className={`stats ${fade.l ? 'fade-l' : ''} ${fade.r ? 'fade-r' : ''}`} aria-label="Summary" ref={statsRef}>
              {stats.map((x) => (
                <a key={x.k} className={`stat stat-${x.id} ${x.extra ? 'stat-extra' : ''} ${x.cls || ''} ${x.v ? '' : 'is-zero'}`} href={viewHref(x.view)} title={x.title}
                  aria-label={`${x.k}: ${x.v}${x.held ? `, ${keepText(x.held)}` : ''}, show`}
                  onClick={(e) => { e.preventDefault(); goTo(x.view, x.anchor); }}>
                  {/* r14 (A7): desktop chips lead with a state dot (Needs you amber, Running green, Queued / Paused slate) */}
                  {/* r15 (A1): every segment has its dot; a zero count's dot and text are muted */}
                  <span className="stat-dot" aria-hidden="true" />
                  <span className="chip-k">{x.short ? <><span className="k-long">{x.k}</span><span className="k-short">{x.short}</span></> : x.k}</span> <span className="stat-vv"><b className="stat-v">{x.v}</b>{x.held ? <span className="stat-held" title={`${keepText(x.held)} in line`}><span className="stat-held-sep"> · </span>{x.held} kept</span> : null}</span>
                </a>
              ))}
              {/* r13 (A3): inside the status line, after the counts, so it follows "2 sessions" on line 2 (or wraps below). r10 (A2): phone: the Guard chip sits at the right end of the KPI row: a dot plus "Guard" and its state; the tap
                  shows mode and reason (and the rest: sessions, connection) as before */}
              <button type="button" className={`kpi-more ${readOnly ? 'is-ro' : ''}`} aria-expanded={moreOpen} aria-controls="top-status"
                aria-label={`Memory guard details (${guardWord})`} title="Memory guard and swap, sessions and connection"
                onClick={() => setMoreOpen((v) => !v)}>
                <span className="kpi-more-k">Guard</span>
                <span className="kpi-more-v">
                  {(guard.status === 'watch' || guard.status === 'tripped') && <span className={`kpi-dot tone-${guard.status === 'watch' ? 'watch' : 'bad'}`} aria-hidden="true" />}
                  {/* r13 (A3): the state word is visible ("Guard · watching"); a tripped guard also keeps its alert pill under the line */}
                  <span className="kpi-more-w"><span className="kpi-more-sep" aria-hidden="true"> · </span>{guardWord}</span>
                  {!readOnly && <span className="chev" aria-hidden="true" />}
                </span>
              </button>
            </nav>
            <span className="status-pills" id="top-status">
              {connPill && <span className={`sp-item sp-conn ${connAlert ? 'is-alert' : ''}`}>{connPill}</span>}
              {/* r10 (A1): on a phone the Demo tag is not in the crowded first row; it sits with the guard details, as before */}
              {demo && <span className="sp-item sp-demo"><Pill tone="ok" title="Mock data (?mock=1): nothing here is real">Mock data</Pill></span>}
              <span className={`sp-item chip chip-guard ${guardAlert ? 'is-alert' : ''}`} title={guardDetail || undefined}>
                {/* r4: "Guard: watching" in the one-row desktop header (full name in the title and on a phone).
                    r5 (A5): the chevron sits inside the pill: the whole pill is the button that shows mode and reason.
                    r6 (A7): read-only views: a plain pill (not interactive, no chevron) */}
                {guardPill}
              </span>
            </span>
            {/* r7 (R1): the public site on a phone says how old its snapshot is, as visible text under the chips.
                r10 (A2): the public preview too (its notice is in the header now, not a banner card) */}
            {(PUBLIC_BUILD || preview) && (
              <p className="snap-line">{preview && <><b className="snap-prev">Previewing the public snapshot</b><span className="snap-sep"> · </span></>}
                {conn === 'stale' ? "Couldn't refresh, showing last copy" : `${preview ? 'snapshot' : 'Snapshot'} published ${age}`}</p>
            )}
          </div>
        )}
        {state && connAlertText && (
          <p className={`kpi-alert tone-${conn === 'stale' ? 'watch' : 'bad'}`} role="status"><span className="kpi-alert-dot" aria-hidden="true" />{connAlertText}</p>
        )}
        {/* r10 (A1/A2): the public preview's notice and its one exit live in the header row (no separate banner row) */}
        {preview && (
          <div className="top-actions top-preview" role="status">
            {/* r15 (A8): desktop: the badge "Public preview" on one line (the Read-only pill carries the age); phone: this is the full-width
                32 px strip under the header, "Public preview · snapshot 37 min old · Exit preview" (the 2-line header pill is gone) */}
            <span className="preview-note" title={`Previewing the public snapshot: the exact public snapshot, published ${age}`}><b>Public preview</b><span className="pn-age"> · snapshot {oldText}</span><span className="preview-note-sub sr-only"> · previewing what the public snapshot shows, the exact public snapshot</span></span>
            <button type="button" className="btn btn-exit-preview" onClick={() => setPreview(null)}>Exit preview</button>
          </div>
        )}
      </div>
      {state && (guardOpen || moreOpen) && guardDetail && (
        <p className="guard-detail" id="guard-detail">
          {guard.mode && <span className="muted">mode: {guard.mode}</span>}
          {guard.reason && <span className="guard-reason">{guard.reason}</span>}
        </p>
      )}
    </header>
  );
}

// r3 (A2): the tab level (Overview + one tab per experiment). Desktop: underline tabs (Overview pinned, the
// experiment tabs scroll with edge fades). Phone: one full-width switcher button with the current tab's name
// that opens a sheet listing every tab (the same nav.tabbar links).
function TabBar({ tabs, current, open, setOpen, btnRef }) {
  const ref = useRef(null);
  const sheetRef = useRef(null);
  const [edge, setEdge] = useState({ l: false, r: false });
  const check = useCallback(() => {
    const el = ref.current;
    if (el) setEdge({ l: el.scrollLeft > 2, r: el.scrollLeft + el.clientWidth < el.scrollWidth - 2 });
  }, []);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return undefined;
    const a = el.querySelector('a.active');
    if (a) {                                    // horizontal only: never scroll the page
      const l = a.offsetLeft - el.offsetLeft, r = l + a.offsetWidth;
      if (l < el.scrollLeft) el.scrollLeft = Math.max(0, l - 16);
      else if (r > el.scrollLeft + el.clientWidth) el.scrollLeft = r - el.clientWidth + 24;
    }
    check();
    window.addEventListener('resize', check);
    return () => window.removeEventListener('resize', check);
  }, [current, tabs.length, check]);
  const close = useCallback((refocus = true) => {
    setOpen(false);
    // r5 (A7): the sheet can be opened from the sticky bar far down the page; refocusing the header button must not scroll
    if (refocus) requestAnimationFrame(() => btnRef.current && btnRef.current.focus({ preventScroll: true }));
  }, [setOpen, btnRef]);
  useEffect(() => { setOpen(false); }, [current, setOpen]);
  // the sheet: focus on the current tab, Tab stays inside, Escape or the backdrop closes, the page doesn't scroll
  useEffect(() => {
    if (!open) return undefined;
    const el = sheetRef.current;
    (el && (el.querySelector('a.active') || el.querySelector('a')))?.focus();
    const onKey = (e) => {
      if (e.key === 'Escape') { e.preventDefault(); close(); }
      if (e.key === 'Tab' && el) {
        const f = [...el.querySelectorAll('button, a[href]')];
        if (!f.length) return;
        if (e.shiftKey && document.activeElement === f[0]) { e.preventDefault(); f[f.length - 1].focus(); }
        else if (!e.shiftKey && document.activeElement === f[f.length - 1]) { e.preventDefault(); f[0].focus(); }
      }
    };
    document.addEventListener('keydown', onKey);
    const prev = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => { document.removeEventListener('keydown', onKey); document.body.style.overflow = prev; };
  }, [open, close]);
  const onPick = () => close(false);
  return (
    <div className={`tabbar-wrap ${open ? 'is-open' : ''}`}>
      {open && <div className="tab-backdrop" aria-hidden="true" onMouseDown={(e) => { e.preventDefault(); close(); }} />}
      <div id="tab-sheet" ref={sheetRef} className="tab-sheet" role={open ? 'dialog' : undefined} aria-modal={open ? 'true' : undefined} aria-labelledby={open ? 'tab-sheet-title' : undefined}>
        {open && (
          <header className="drawer-head tab-sheet-head">
            <h2 id="tab-sheet-title">Switch tab</h2>
            <button type="button" className="btn drawer-close" onClick={() => close()}>Close</button>
          </header>
        )}
        <nav className="tabbar" aria-label="Tabs">
          <a href="#tab=overview" onClick={onPick} className={`tab-pin ${current === 'overview' ? 'active' : ''}`} aria-current={current === 'overview' ? 'page' : undefined}>Overview</a>
          <div className={`tab-strip ${edge.l ? 'fade-l' : ''} ${edge.r ? 'fade-r' : ''}`}>
            <div className="tab-scroll" ref={ref} onScroll={check}>
              {tabs.map((t) => (
                <a key={t.id} href={`#tab=${encodeURIComponent(t.id)}`} onClick={onPick} className={current === t.id ? 'active' : ''}
                  aria-current={current === t.id ? 'page' : undefined} title={t.title}>{t.title || t.id}</a>
              ))}
            </div>
          </div>
        </nav>
      </div>
    </div>
  );
}

export default function App() {
  const { state, conn, mock } = useData();
  const [preview, setPreview] = useState(null);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const settingsRef = useRef(null);
  const closeSettings = useCallback(() => setSettingsOpen(false), []);
  const now = useNow();
  const { tab: hashTab, view: hashView } = useHashRoute();
  const [tabOpen, setTabOpen] = useState(false);
  const switcherRef = useRef(null);

  const view = preview || state;
  const readOnly = PUBLIC_BUILD || !!preview;
  const controls = readOnly ? null : CONTROLS;
  useStickyVars([!!preview, !!view, settingsOpen]);
  useEffect(() => { if (preview) setSettingsOpen(false); }, [preview]);
  // R2: entering the preview focuses "Exit preview" (r10: in the header row); leaving it focuses the button it was started from:
  // r12 (A4) "Share" on a wide screen (Preview public snapshot is in its popover), the More button on a phone (it is in that sheet)
  const wasPreview = useRef(false);
  useEffect(() => {
    if (!!preview === wasPreview.current) return;
    wasPreview.current = !!preview;
    requestAnimationFrame(() => {
      const visible = (el) => el && el.getClientRects().length > 0;
      const target = preview ? document.querySelector('header.top .btn-exit-preview')
        : [document.querySelector('header.top .btn-share'), document.querySelector('header.top .btn-more-actions')].find(visible);
      if (target && target.focus) target.focus();
    });
  }, [preview]);

  const ctx = useMemo(() => {
    if (!view) return null;
    const by = (list) => Object.fromEntries(arr(list).filter(Boolean).map((x) => [x.id, x]));
    return {
      state: view, now, controls, mock,
      sessionsById: by(view.sessions), tabsById: by(view.tabs), jobsById: by(view.jobs), leasesById: by(view.leases),
      openTabs: () => setTabOpen(true),          // r5 (A7): the experiment tab's sticky bar opens the same tab sheet on a phone
      tabBtnRef: switcherRef, tabCount: arr(view.tabs).length + 1, tabOpen,   // r17 (A5): the phone H1 is the tab picker
    };
  }, [view, now, controls, mock, tabOpen]);

  const tabs = arr(view?.tabs);
  const current = tabs.some((t) => t.id === hashTab) ? hashTab : 'overview';
  const tab = tabs.find((t) => t.id === current);

  let body;
  if (!ctx) {
    body = (
      <div className="loading">
        {PUBLIC_BUILD
          ? (conn === 'stale' ? "Couldn't load the snapshot. It may not have been published yet." : 'Loading snapshot…')
          : (conn === 'disconnected' ? "Can't reach the coordinator on this Mac (127.0.0.1:7777). Retrying…" : 'Connecting to the coordinator…')}
      </div>
    );
  } else {
    body = (
      <Ctx.Provider value={ctx}>
        <Boundary label="Tabs"><TabBar tabs={tabs} current={current} open={tabOpen} setOpen={setTabOpen} btnRef={switcherRef} /></Boundary>
        <main className="main">
          <Boundary key={current} label={tab ? 'This tab' : 'The overview'}>
            {tab ? <SessionTab key={tab.id} tab={tab} /> : <Overview view={hashView} />}
          </Boundary>
        </main>
      </Ctx.Provider>
    );
  }

  const page = (
    <div className={`app ${readOnly ? 'is-readonly' : ''}`}>
      {/* r10 (A1/A2): the public preview's read-only notice and Exit preview moved into the header row (was a banner row above it) */}
      <Ctx.Provider value={ctx}>
        <Boundary label="The header">
          <Header state={view} liveState={state} conn={conn} mock={mock} now={now} preview={preview} setPreview={setPreview} readOnly={readOnly}
            settingsOpen={settingsOpen} onSettings={() => setSettingsOpen(true)} settingsRef={settingsRef}
            tabNav={{ tabs, current, open: tabOpen, onOpen: () => setTabOpen(true), btnRef: switcherRef }} />
        </Boundary>
        {CONTROLS && !readOnly && state && settingsOpen && (
          <Boundary label="Settings"><CONTROLS.SettingsDrawer onClose={closeSettings} returnTo={settingsRef} /></Boundary>
        )}
      </Ctx.Provider>
      {body}
      <footer className={`foot ${readOnly ? 'foot-ro' : ''}`}>
        <p className="foot-text">{readOnly
          ? <>Read-only view. This is a snapshot the owner publishes by hand from their Mac, so it can be a little behind. Nothing here can be changed.</>
          : <>Local dashboard, live from the coordinator on this Mac. Only you can see the controls.</>}</p>
        {/* r9 (D1): the public site (and the public preview of it) has no Settings: its viewers pick light or dark here. A viewer
            preference stored in their browser, not a control of jobs */}
        {readOnly && <div className="foot-theme"><span className="foot-theme-k" id="foot-theme-k">Theme</span><ThemeControl label="Theme" compact /></div>}
      </footer>
    </div>
  );

  return CONTROLS ? <CONTROLS.ControlsRoot mock={mock}>{page}</CONTROLS.ControlsRoot> : page;
}
