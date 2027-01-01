// Fails if the keyboard or a screen reader gets lost on the built page (loadcap/dashboard, or the folder given). Opens it in a Chrome
// without a window, against a small stand-in for the coordinator. The browser: $CHROME, else Chrome or Chromium where they usually are.
import { spawn } from 'node:child_process';
import { existsSync, mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { createServer } from 'node:http';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const BIN = [process.env.CHROME, '/usr/bin/google-chrome', '/usr/bin/chromium', '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe'].find((x) => x && existsSync(x));
if (!BIN) { console.log('SKIPPED: no Chrome found (set CHROME to its path)'); process.exit(0); }
const DIST = resolve(process.argv[2] || fileURLToPath(new URL('../../loadcap/dashboard', import.meta.url)));

// ---- the coordinator: two jobs; Pause and Resume go through pausing / resuming, as with a real job
const jobs = [1, 2].map((n) => ({ id: `j_${n}`, session_id: 's_1', backend: 'mac', label: n === 1 ? 'job 1' : 'test --only a_name_without_a_space_that_is_wider_than_the_window_of_a_phone_and_than_its_card', state: 'running', reason: null, pid: 100 + n, created_at: Date.now() / 1000, use: { asked_cpu_cores: 1, asked_ram_gb: 1, used_cpu_cores: 1, used_ram_gb: 1 } }));
const session = { id: 's_1', name: 'shop', status: 'active', priority: 2, last_heartbeat: Date.now() / 1000 };
const settings = { backends: { mac: true, colab: true, kaggle: true }, ram_headroom_gb: 8, guard_mode: 'growth', swap_growth_mb: 64, pause_cloud_on_sleep: false, keep_warm_minutes: 20,
  stall_steps: 500, wake_grace_s: 180, mac_gpu_slots: 1, fan_limit: 'full', max_cpu_cores: 0, max_ram_gb: 0, max_mac_jobs: 0, keep_disk_gb: 0, limit_rules: {}, throttle_agent_children: true };
// A paused command keeps its slot, so its name appears both there and in Paused.
const grant = { id: 'l_run', job_id: 'j_1', session_id: 's_1', backend: 'mac', status: 'granted', cpu_cores: 1, ram_gb: 1 };
// ...and, for the queue, ones that wait
let queue = [];
const queued = (count) => { queue = Array.from({ length: count }, (_, i) => ({ id: `l_${i}`, job_id: `j_w${i + 1}`, session_id: 's_1', backend: 'mac', status: 'queued', position: i + 1, cpu_cores: 1, ram_gb: 1, reason: 'waiting' }));
  jobs.splice(2, jobs.length, ...queue.map((l, i) => ({ ...jobs[0], id: l.job_id, label: `waits ${i + 1}`, state: 'running', reason: null, pid: null }))); };
let refuses = false;                 // the limits of a job
const mac = {}, limits = { now: {}, by: {}, rules: [] };
const state = () => JSON.stringify({ limits, jobs, sessions: [session], leases: jobs[0].state === 'finished' ? queue : [grant, ...queue], queue, tabs: [], events: [], settings, mac, guard: {}, server: {} });
const streams = new Set();
let gone = false;
const tell = () => { for (const r of streams) r.write(`event: state\ndata: ${state()}\n\n`); };
const TYPES = { html: 'text/html', js: 'text/javascript', css: 'text/css' };
const server = createServer((req, res) => {
  if (gone) { res.destroy(); return; }
  const [, id, verb] = /^\/jobs\/(\w+)\/(pause|resume|cancel)$/.exec(req.url) || [];
  const limited = /^\/jobs\/(\w+)\/limits$/.exec(req.url);
  if (limited) {
    let body = '';
    req.on('data', (d) => { body += d; });
    req.on('end', () => {
      if (refuses) { res.writeHead(409); res.end('{"detail": "it uses more than that now"}'); return; }
      const j = Object.assign(jobs.find((x) => x.id === limited[1]), JSON.parse(body));
      res.end(JSON.stringify({ job_id: j.id, max_cpu: j.max_cpu ?? null, max_ram: j.max_ram ?? null }));
      tell();
    });
  } else if (verb) {
    const j = jobs.find((x) => x.id === id);
    const [now, then] = { pause: ['pausing', 'paused'], resume: ['resuming', 'running'], cancel: ['running', 'finished'] }[verb];
    setTimeout(() => { j.state = now; tell(); }, 100);
    setTimeout(() => { j.state = then; j.reason = then === 'paused' ? 'user' : null; tell(); }, 300);
    res.end('{"ok": true}');
  } else if (req.url === '/state') res.end(state());
  else if (req.url === '/stream') { res.writeHead(200, { 'Content-Type': 'text/event-stream' }); streams.add(res); req.on('close', () => streams.delete(res)); tell(); }
  else {
    const f = join(DIST, req.url === '/' ? 'index.html' : new URL(req.url, 'http://x').pathname);
    if (!existsSync(f)) { res.writeHead(404); res.end(); return; }
    res.writeHead(200, { 'Content-Type': TYPES[f.split('.').pop()] || 'text/plain' });
    res.end(readFileSync(f));
  }
});
await new Promise((ok) => { server.listen(0, '127.0.0.1', ok); });
const { port } = server.address();

// ---- the browser, over a pipe
const dir = mkdtempSync(join(tmpdir(), 'loadcap-chrome-'));
const chrome = spawn(BIN, ['--headless=new', '--remote-debugging-pipe', `--user-data-dir=${dir}`, '--no-first-run', '--no-sandbox', 'about:blank'], { stdio: ['ignore', 'ignore', 'ignore', 'pipe', 'pipe'] });
const giveUp = (why) => { console.error(`FAILED: ${why}`); chrome.kill(); process.exit(1); };
const ended = new Promise((ok) => { chrome.on('exit', ok); });
chrome.on('error', (e) => giveUp(e.message));
chrome.stdio[3].on('error', () => giveUp('Chrome ended'));
setTimeout(() => giveUp('no answer from Chrome for 2 minutes'), 120000).unref();
const waiting = new Map();
let n = 0, page, rest = '';
chrome.stdio[4].on('data', (d) => {
  const parts = (rest + d).split('\0');
  rest = parts.pop();
  for (const m of parts.map((x) => JSON.parse(x))) if (m.id) { waiting.get(m.id)(m); waiting.delete(m.id); }
});
const send = (method, params = {}) => new Promise((ok, no) => {
  waiting.set(++n, (m) => (m.error ? no(new Error(`${method}: ${m.error.message}`)) : ok(m.result)));
  chrome.stdio[3].write(`${JSON.stringify({ id: n, method, params, sessionId: page })}\0`);
});
const js = async (code) => {
  const r = await send('Runtime.evaluate', { expression: code, awaitPromise: true, returnByValue: true });
  if (r.exceptionDetails) throw new Error(r.exceptionDetails.exception?.description || r.exceptionDetails.text);
  return r.result.value;
};
const KEYS = { Tab: 9, Enter: 13, Escape: 27 };
const key = async (k, shift = false) => {
  const o = { key: k, code: k, modifiers: shift ? 8 : 0, windowsVirtualKeyCode: KEYS[k], text: k === 'Enter' ? '\r' : undefined };
  await send('Input.dispatchKeyEvent', { type: o.text ? 'keyDown' : 'rawKeyDown', ...o });
  await send('Input.dispatchKeyEvent', { type: 'keyUp', ...o, text: undefined });
};
// true as soon as the JavaScript condition holds, false if it doesn't within 5 s
const until = async (cond) => {
  for (let i = 0; i < 100; i++) { if (await js(`!!(${cond})`)) return true; await new Promise((ok) => { setTimeout(ok, 50); }); }
  return false;
};
// (the focus can scroll the page, and an open menu closes on that: the scroll comes first, also on a slow computer)
const focus = (sel) => js(`document.querySelector(${JSON.stringify(sel)})?.focus(); new Promise((ok) => { requestAnimationFrame(() => requestAnimationFrame(() => ok())); })`);
const focused = () => js(`(() => { const a = document.activeElement; return a === document.body ? 'nothing' : a.getAttribute('aria-label') || a.innerText.trim(); })()`);
const on = (sel) => until(`document.activeElement.matches(${JSON.stringify(sel)})`);
const load = async (width = 1280, height = 800) => {
  await send('Emulation.setDeviceMetricsOverride', { width, height, deviceScaleFactor: 1, mobile: false });
  await send('Page.navigate', { url: `http://127.0.0.1:${port}/` });
  if (!(await until(`location.port === '${port}' && document.querySelector('.job-card .btn-menu')`))) throw new Error('the page shows no jobs');
  // everything that a screen reader is told from now on
  await js(`window.said = []; new MutationObserver((ms) => ms.forEach((m) => { const r = (m.target.closest ? m.target : m.target.parentElement)?.closest('[role=status], [aria-live]');
    if (r && getComputedStyle(r).display !== 'none') said.push(r.textContent); })).observe(document.body, { subtree: true, childList: true, characterData: true })`);
};
const says = (words) => until(`said.some((x) => x.includes(${JSON.stringify(words)}))`);

let bad = 0;
const check = (what, ok, more = '') => { if (!ok) { console.error(`${what}${more ? `: ${more}` : ''}`); bad++; } };
const CARD = '.job-card .ctl-main', PAUSED = '#sec-paused .job-open';
try {
  const { targetInfos } = await send('Target.getTargets');
  page = (await send('Target.attachToTarget', { targetId: targetInfos.find((t) => t.type === 'page').targetId, flatten: true })).sessionId;
  await load();
  // Pause: the job moves to another list, and the focus with it
  await focus(CARD);
  await key('Enter');
  check('Pause is not said', await says('Pausing job 1'));
  check('after Pause the job is not in Paused', await until(`document.querySelector('${PAUSED}')`));
  check('after Pause the focus is not on the job in Paused', await on(PAUSED), await focused());
  // Resume in the details: the button changes under the focus
  await key('Enter');
  await on('.drawer-close');
  await focus('.drawer .ctl-main');
  await key('Enter');
  check('Resume is not said', await says('Resuming job 1'));
  check('after Resume the job does not run', await until(`document.querySelector('.drawer .ctl-main')?.innerText === 'Pause'`));
  check('after Resume the focus left the button', await on('.drawer .ctl-main'), await focused());
  // Escape in the menu of the details closes the menu alone
  await focus('.drawer .btn-menu');
  await key('Enter');
  check('the menu does not take the focus', await on('.menu-item'), await focused());
  await key('Escape');
  check('Escape in the menu does not go back to its button', await on('.drawer .btn-menu'), await focused());
  await key('Escape');
  check('Escape does not close the details', await until(`!document.querySelector('.drawer')`));
  check('after Resume, closing the details loses the running job', await on('.job-card [data-job="j_1"]'), await focused());
  // Details from the ⋯ menu of a job, and back
  await focus('.job-card .btn-menu');
  await key('Enter');
  await until(`document.activeElement.innerText === 'Details'`);
  await key('Enter');
  check('the details do not take the focus', await on('.drawer-close'), await focused());
  await key('Escape');
  check('closed details do not go back to the ⋯ button', await on('.job-card .btn-menu'), await focused());
  // Limit this job, over the details: Escape closes only the dialog; a refusal is shown in it, and what was taken is there the next time
  const openLimit = async (menu) => {
    await focus(menu);
    await key('Enter');
    await on('.menu-item');
    await js(`[...document.querySelectorAll('.menu-item')].find((x) => x.innerText === 'Limit this job').focus()`);
    await key('Enter');
    return on('.lim-job input');
  };
  await key('Enter');
  await until(`document.activeElement.innerText === 'Details'`);
  await key('Enter');
  await on('.drawer-close');
  check('"Limit this job" does not take the focus into its first field', await openLimit('.drawer .btn-menu'), await focused());
  await key('Escape');
  check('Escape does not close "Limit this job" alone', await js(`!document.querySelector('.lim-job') && !!document.querySelector('.drawer')`));
  check('...or does not go back to the ⋯ button', await on('.drawer .btn-menu'), await focused());
  await key('Escape');
  await until(`!document.querySelector('.drawer')`);
  await openLimit('.job-card .btn-menu');
  refuses = true;
  await send('Input.insertText', { text: '2' });
  await key('Enter');
  check('a refused limit is not said in the dialog', await until(`document.querySelector('.lim-job [role=alert]')?.innerText === 'it uses more than that now'`));
  refuses = false;
  await key('Enter');
  check('a limit that was taken does not close the dialog', await until(`!document.querySelector('.lim-job')`));
  check('...or is not at the job', await until(`document.querySelector('.job-card').innerText.includes('Limit 2 cores')`));
  check('...or does not go back to the ⋯ button', await on('.job-card .btn-menu'), await focused());
  await openLimit('.job-card .btn-menu');
  check('the present limit is not filled in', await js(`document.activeElement.value === '2'`));
  await key('Escape');
  // a long queue: the others after a click, and they stay when new data comes
  queued(11);
  tell();
  check('the queue does not end after 8 jobs', await until(`document.querySelectorAll('.q-row').length === 8 && document.querySelector('.q-more').innerText.startsWith('Show 3 more')`));
  await focus('.q-more');
  await key('Enter');
  check('"Show 3 more" does not go on at the ninth job', await on('.q-row:nth-child(9) .job-open'), await focused());
  queued(12);
  tell();
  check('new data closes the queue', await until(`document.querySelectorAll('.q-row').length === 12 && document.querySelector('.q-more').getAttribute('aria-expanded') === 'true'`));
  // Pause of a waiting job
  await focus('.q-row:nth-child(3) .btn-menu');
  await key('Enter');
  await on('.menu-item');
  await js(`[...document.querySelectorAll('.menu-item')].find((x) => x.innerText === 'Pause').focus()`);
  await key('Enter');
  check('Pause of a waiting job is not said', await says('Pausing waits 3'));
  check('after Pause a waiting job is not in Paused', await until(`document.querySelector('#sec-paused')?.innerText.includes('waits 3')`));
  check('after Pause the focus is not on the waiting job in Paused', await on('#sec-paused [data-job="j_w3"]'), await focused());
  await key('Tab');
  check('Tab after Pause skips Resume', await on('#sec-paused .ctl-resume'), await focused());
  await focus('.q-more');
  await key('Enter');
  check('the queue does not close again', await until(`document.querySelectorAll('.q-row').length === 9 && document.activeElement.matches('.q-more')`));
  await load(390, 844);
  check('a queue with a paused job does not fit on a phone', await until(`document.querySelector('.q-hold') && document.documentElement.scrollWidth <= innerWidth`));
  queued(0);
  tell();
  // Settings: whatever has the focus can be seen (a small window, and the same at 200 % zoom)
  for (const [w, h] of [[1280, 800], [640, 400]]) for (const back of [false, true]) {
    await load(w, h);
    await js(`document.querySelector('.btn-settings').focus()`);
    await key('Enter');
    await on('.drawer-close');
    const hidden = [];
    let stops = 0;
    for (; stops < 60; stops++) {
      await key('Tab', back);
      if (await js(`document.activeElement.matches('.drawer-close')`)) break;
      const name = await js(`(() => { const a = document.activeElement, box = (a.closest('.switch')?.querySelector('.switch-track') || a).getBoundingClientRect(), y = (box.top + box.bottom) / 2;
        const top = document.querySelector('.settings-drawer .drawer-head').getBoundingClientRect().bottom, end = document.querySelector('.settings-gutter').getBoundingClientRect().top;
        return y < top || y > Math.min(end, innerHeight) ? a.getAttribute('aria-label') || a.closest('label')?.innerText || a.labels?.[0]?.innerText || a.innerText : ''; })()`);
      if (name) hidden.push(name.trim());
    }
    check(`Settings at ${w}x${h}, ${back ? 'Shift+Tab' : 'Tab'}: not in view`, stops > 15 && stops < 60 && !hidden.length, `${hidden.length} of ${stops} (${hidden.join(', ')})`);
  }
  // "Change limits" opens the settings further down: their title and Close are in view all the same
  await load();
  await focus('.lim-change');
  await key('Enter');
  check('"Change limits" does not open the settings', await until(`document.querySelector('.settings-drawer')?.scrollTop > 0`));
  check('Close is out of view after "Change limits"', await js(`document.querySelector('.settings-drawer .drawer-close').getBoundingClientRect().top >= 0`));
  // one long word in a command
  await load(390, 844);
  check('a long command widens the page of a phone', await js(`document.documentElement.scrollWidth <= innerWidth`));
  check('a phone cannot reach the limit field', await openLimit('.job-card .btn-menu') && await js(`document.activeElement.getBoundingClientRect().right <= innerWidth`));
  await key('Escape');
  await on('.job-card .btn-menu');
  // Pause in the details, then use Close: the button that opened the drawer is gone.
  await focus('.job-card [data-job="j_1"]');
  await key('Enter');
  await on('.drawer-close');
  await focus('.drawer .ctl-main');
  await key('Enter');
  check('Pause in the details does not take effect', await until(`document.querySelector('.drawer .ctl-main')?.innerText === 'Resume'`));
  await focus('.drawer-close');
  await key('Enter');
  check('on a phone, closing the details loses the paused job', await on('#sec-paused [data-job="j_1"]'), await focused());
  await focus('#sec-paused .ctl-main');
  await key('Enter');
  check('on a phone, Resume loses the running job', await on('.job-card [data-job="j_1"]'), await focused());
  // between a phone and a wide window
  await load(700, 900);
  check('a running job does not say what it asked for and uses', await js(`document.querySelector('.job-use')?.offsetHeight > 0`));
  // a running job without progress: a command, and a training run before its first step (it can stop after its next save)
  for (const save of [false, true]) {
    jobs[0].can_stop_after_save = save;
    await load();
    await until(`!!document.querySelector('.job-card .ctl-stop-inline') === ${save}`);
    check(`the buttons of a job ${save ? 'that can stop after a save' : 'of loadcap run'} are not in its card`, await js(`(() => { const c = document.querySelector('.job-card'), r = c.getBoundingClientRect().right;
      const b = [...c.querySelectorAll('.job-ctl button')]; return b.length > 2 && b.every((x) => x.getBoundingClientRect().right <= r); })()`));
  }
  delete jobs[0].can_stop_after_save;
  // high contrast (Windows): the browser takes the page's own backgrounds away
  await send('Emulation.setEmulatedMedia', { features: [{ name: 'forced-colors', value: 'active' }] });
  await load();
  const ground = (sel, what = 'backgroundColor') => js(`getComputedStyle(document.querySelector('${sel}')).${what}`);
  check('in high contrast the open view looks like the others', await ground('.viewbar [aria-selected="true"]') !== await ground('.viewbar [aria-selected="false"]'));
  await js(`document.querySelector('.btn-settings').click()`);
  await until(`document.querySelector('.switch-track')`);
  check('in high contrast a switch cannot be seen', await ground('.switch-thumb') !== await ground('.switch-track') && await ground('.switch-track') !== await ground('.settings-drawer'));
  check('in high contrast the chosen appearance looks like the others', await ground('.theme-opt[aria-checked="true"]', 'color') !== await ground('.theme-opt[aria-checked="false"]', 'color'));
  await send('Emulation.setEmulatedMedia', { features: [] });
  // Share: into the box, and back
  await load();
  await focus('.btn-share');
  await key('Enter');
  check('Share does not take the focus into its box', await on('.share-pop button'), await focused());
  await key('Escape');
  check('Escape does not go back to Share', await on('.btn-share'), await focused());
  // the coordinator goes away and comes back
  gone = true;
  for (const r of streams) r.destroy();
  check('a lost connection is not said', await says('Disconnected, reconnecting…'));
  check('the line about it is read again whenever its time changes', await until(`document.querySelector('.off-banner')`) && await js(`!document.querySelector('.off-banner').closest('[role=status], [aria-live]')`));
  gone = false;
  check('the connection is not said when it is back', await says('Connected again'));
  // Cancel in All jobs: the buttons of the row go away
  await js(`window.confirm = () => true; location.hash = '#tab=overview&view=jobs'`);
  await until(`document.querySelector('td .ctl-cancel')`);
  await focus('td .ctl-cancel');
  await key('Enter');
  check('after Cancel the job is not finished', await until(`document.querySelectorAll('td .ctl-cancel').length === 1`));
  check('after Cancel the focus is not on a job', await on('.job-name-btn, .job-open'), await focused());
  // Today: a job that has ended opens with Enter, and the focus comes back to it; the browser's tab says how it stands
  const over = jobs.find((j) => j.state === 'finished'), at = Date.now() / 1000;
  Object.assign(over, { waiter_pid: 1, created_at: at - 90, wait_s: 30, run_s: 50, ended_at: at - 10, end_reason: 'done' });
  await load();
  check('Today does not list the job that has ended', await until(`document.querySelector('#sec-today .job-open')`));
  await focus('#sec-today .job-open');
  await key('Enter');
  check('Enter on a job of Today does not open its details', await on('.drawer-close'), await focused());
  await key('Escape');
  check('closed details do not go back to the job in Today', await on('#sec-today .job-open'), await focused());
  check('the title of the page does not say what runs', await js(`document.title === '1 running · loadcap'`), await js('document.title'));
  await focus('.stat-paused');
  await key('Enter');
  check('the count of an empty list leads away from the page', await js(`!!document.querySelector('.stat-paused')`) && await until('window.scrollY === 0'));
  await load(390, 844);
  check('Today widens the page of a phone', await js(`document.documentElement.scrollWidth <= innerWidth`));
  // A fractional MB limit fills the queue. The row also names the permanent limit that the rule lowers.
  mac.ram_total_gb = 32;
  settings.max_ram_gb = 21504.5 / 1024;
  jobs[0].state = 'running';
  limits.now.max_ram_gb = grant.ram_gb = jobs[0].use.asked_ram_gb = 10240.5 / 1024;
  limits.by.max_ram_gb = 'active';
  limits.rules = [{ when: 'active', in_force: true, caps: limits.now, why: 'keyboard or mouse used in the last 5 minutes' }];
  queued(1);
  await load(320, 800);
  const fits = (sel) => js(`[...document.querySelectorAll('${sel}')].some(el => el.textContent.includes('${grant.ram_gb}')) &&
    [...document.querySelectorAll('${sel}')].every(el => el.scrollWidth <= el.clientWidth + 1)`);
  check('a precise memory limit widens its row', await fits('.lim-limit, .lim-table tbody tr'));
  check('a precise memory limit clips the summary', await fits('.lim-line'));
  await js(`location.hash = '#tab=overview&view=computers'`);
  await until(`document.querySelector('.lease-mac .meter-top')`);
  check('a precise memory limit widens the computer meter', await fits('.lease-mac .meter-top'));
} finally {
  chrome.kill();
  server.closeAllConnections();
  server.close();
  await ended;
  try { rmSync(dir, { recursive: true, force: true, maxRetries: 10, retryDelay: 200 }); } catch { /* a helper of Chrome still writes there: a folder in tmp stays */ }
}
console.log(bad ? `FAILED (${bad})` : 'OK: the keyboard and a screen reader find their way');
process.exit(bad ? 1 : 0);
