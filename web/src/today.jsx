// The cards of Now that tell what loadcap did today, and before the first job what it will do. For the owner's own page only
// (controls.jsx exports them, and the public build leaves that out).
import { ago, duration, isNum, num, plural } from './format.js';
import { Card, Pill, useApp, Words } from './ui.jsx';
import { endedAt, endingOf, openProps, OpenBtn, ranText, SessionTag, useDetail } from './Board.jsx';
import { goTo, viewHref } from './nav.js';
import { waitNotes } from './limits.js';
import { AT_ONCE_S, BUILD, buildsThatFit, lastOf, midnight, todayOf, waited } from './today.js';

const LAST = 5;

function TodayRow({ j }) {
  const { now, sessionsById } = useApp();
  const { open } = useDetail();
  const [tone, label] = endingOf(j, false), sel = { job: j.id, row: j }, w = waited(j);
  return (
    <li className="t-row" {...openProps(open, sel)}>
      <Pill tone={tone}>{label}</Pill>
      <OpenBtn sel={sel}><span className="t-cmd" title={j.label || j.id}><Words>{j.label || j.id}</Words></span></OpenBtn>
      <span className="t-who">{sessionsById[j.session_id] && <SessionTag id={j.session_id} />}</span>
      <span className="t-took"><span className="nw">{isNum(j.run_s) ? `ran ${ranText(j.run_s)}` : 'did not run'}{w >= AT_ONCE_S && ','}</span>{w >= AT_ONCE_S && <>{' '}<span className="nw">waited {duration(w)}</span></>}</span>
      <span className="t-when">{ago(endedAt(j), now)}</span>
    </li>
  );
}

function words(t) {
  const over = t.jobs - t.still, of = t.whole ? plural(over, 'job') : `the newest ${over} jobs`;       // (the others wait in the queue above)
  if (t.waited) return `${t.waited} of ${of} waited ${t.waited === 1 ? 'its' : 'their'} turn, ${duration(t.wait_s)}${t.waited === 1 ? '' : ` in all, the longest ${duration(t.longest_s)}`}.`;
  if (!t.ran) return null;
  return `${t.ran === 1 ? '1 job has started, and did not have to wait' : `${t.ran} jobs have started, and none had to wait`}${t.still ? `. ${t.still} wait${t.still === 1 ? 's' : ''} now` : ''}.`;
}

// What the queue did today, and the jobs that ended last. Nothing here says that it saved time, because nobody measured that.
export function Today() {
  const { state, now } = useApp();
  const t = todayOf(state, midnight(now)), last = lastOf(state, LAST), said = words(t);
  if (!t.jobs && !last.length) return null;
  return (
    <Card id="sec-today" title="Today" className="board-card today flat-phone">
      <p className="t-said"><b>{said || (t.jobs ? 'No job has started yet.' : 'No jobs yet today.')}</b>{t.failed > 0 && ` ${t.failed} ended with an error.`}</p>
      {t.waited > 0 && <p className="t-more">Without the queue they would have started at once, beside what was already running. Was that wait needed? <code>loadcap report</code> says what it knows.</p>}
      {last.length > 0 && <>
        <h3 className="t-last">Ended last</h3>
        <ul className="t-list">{last.map((j) => <TodayRow key={j.id} j={j} />)}</ul>
        <a className="res-link" href={viewHref('history')} onClick={(e) => { e.preventDefault(); goTo('history'); }}>The last 7 days<span aria-hidden="true"> →</span></a>
      </>}
    </Card>
  );
}

// before the first job: how a job gets here, and what somebody will notice of loadcap (as at the end of `loadcap init`)
export function FirstJob() {
  const { state } = useApp();
  const fit = waitNotes(state).length ? null : buildsThatFit(state);
  return (
    <Card id="sec-first" title="No jobs yet" sub="A command shows up here when it is started through loadcap.">
      <p>Put <code>loadcap run --</code> before a build or test, for example <code>loadcap run -- npm test</code>. To see one
        job wait for another, run <code>loadcap doctor</code> in a terminal.</p>
      <p>Coding agents can do it by themselves: <code>loadcap agents install --codex</code> or <code>--claude</code>,
        then start a new session.</p>
      {fit && <p className="muted"><b>What you will notice:</b> a build such as <code>{BUILD.command}</code> asks for up to {plural(num(fit.cores), 'core')} and {fit.ram} GB
        the first time. {fit.n > 1 ? `${fit.n} of them start at once here now, as without loadcap. One more would wait.`
        : 'Here they take turns now: while one runs, the next one waits and says for what.'}</p>}
    </Card>
  );
}
