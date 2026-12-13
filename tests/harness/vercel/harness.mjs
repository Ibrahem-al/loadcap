// Offline harness for relay/api/*: fetch is stubbed with an in-memory Upstash REST fake. No network.
import crypto from "node:crypto";
const ROOT = process.argv[2] || (process.env.HOME + "/.loadcap/relay");
process.env.KV_REST_API_URL = "http://kv.stub"; process.env.KV_REST_API_TOKEN = "stub"; process.env.PUBLISH_TOKEN = "pub-secret";
const store = new Map(); let calls = []; let failNext = null;   // failNext: (cmds) => error string | null
// Redis list semantics (LRANGE/LTRIM with negative indices, LPOP, LLEN) and counters, as Upstash has them.
const lst = (k) => store.get(k) || [];
function idx(l, a, b) {
  let s = Number(a), e = Number(b); const n = l.length;
  if (s < 0) s = Math.max(0, n + s); if (e < 0) e = n + e; if (e >= n) e = n - 1;
  return [s, e];
}
function exec(c) {
  const [op, k, ...a] = c;
  switch (op) {
    case "GET": return store.has(k) ? store.get(k) : null;
    case "SET": store.set(k, String(a[0])); return "OK";
    case "DEL": { const had = store.delete(k); return had ? 1 : 0; }
    case "EXISTS": return store.has(k) ? 1 : 0;
    case "INCRBY": { const v = Number(store.get(k) || 0) + Number(a[0]); store.set(k, String(v)); return v; }
    case "DECRBY": { const v = Number(store.get(k) || 0) - Number(a[0]); store.set(k, String(v)); return v; }
    case "RPUSH": { const l = lst(k); l.push(...a.map(String)); store.set(k, l); return l.length; }
    case "LPOP": { const l = lst(k); const v = l.length ? l.shift() : null; if (!l.length) store.delete(k); return v; }
    case "LLEN": return lst(k).length;
    case "LINDEX": { const l = lst(k); let i = Number(a[0]); if (i < 0) i += l.length; return i >= 0 && i < l.length ? l[i] : null; }
    case "LTRIM": { const l = lst(k); const [s, e] = idx(l, a[0], a[1]); const r = s > e ? [] : l.slice(s, e + 1);
      if (r.length) store.set(k, r); else store.delete(k); return "OK"; }
    case "EXPIRE": return store.has(k) ? 1 : 0;
    case "LRANGE": { const l = lst(k); const [s, e] = idx(l, a[0], a[1]); return s > e ? [] : l.slice(s, e + 1); }
    case "EVAL": return evalScript(k, a);
    default: throw new Error("op " + op);
  }
}
// EVAL: no Lua interpreter here. Only the relay's own scripts are accepted (exact text match, so an edit to
// a script without updating its port here fails the harness); each runs as a hand-written JS port of the Lua.
let SNAPSHOT_CAS = null, PUSH_LUA = null, DRAIN_LUA = null, ACK_LUA = null;
const seqof = (s) => { const m = /^\{"seq":(\d+),/.exec(s); return m ? Number(m[1]) : 0; };
const rc = (c) => exec(c);         // redis.call
// LOADCAP_LUA_VM=<module exporting makeEval(exec)>: run the real Lua text instead of the JS ports (a Lua VM is not
// part of this repo; any Redis-compatible Lua runner works), so the ports and the scripts can be compared.
const LUA_VM = process.env.LOADCAP_LUA_VM ? (await import(process.env.LOADCAP_LUA_VM)).makeEval((c) => exec(c)) : null;
function evalScript(script, a) {
  const nk = Number(a[0]), keys = a.slice(1, 1 + nk), argv = a.slice(1 + nk);
  if (LUA_VM && [SNAPSHOT_CAS, PUSH_LUA, DRAIN_LUA, ACK_LUA].includes(script)) return LUA_VM(script, keys, argv);
  if (script === SNAPSHOT_CAS && nk === 2) return evalCas(keys, argv);
  if (script === PUSH_LUA && nk === 5) return evalPush(keys, argv);
  if (script === DRAIN_LUA && nk === 4) return evalDrain(keys, argv);
  if (script === ACK_LUA && nk === 5) return evalAck(keys, argv);
  throw new Error("unknown script");
}
function evalCas(keys, argv) {
  const num = (x) => { const n = Number(x); return x !== null && x !== undefined && x !== "" && Number.isFinite(n) ? n : null; };
  const cur = num(store.has(keys[1]) ? store.get(keys[1]) : "0") ?? 0;
  const rev = num(argv[1]) ?? 0;
  if (rev > cur || (rev === 0 && cur === 0)) {
    store.set(keys[0], argv[0]);
    if (rev > cur) store.set(keys[1], argv[1]);
    return [1, Math.trunc(rev)];
  }
  return [0, Math.trunc(cur)];
}
const plainItem = (s) => !['"kind":"event"', '"state":', '"resumed_from_step":', '"released":', '"exited":', '"end_reason":'].some((x) => s.includes(x));
function evalPush(K, A) {    // port of PUSH_LUA (item 117: three lists; metrics and events refused at their caps, never evicted)
  let seq = Number(rc(["GET", K[2]]) || "0") || 0;
  const floor = (Number(A[0]) || 0) * 1000 - 1;
  if (floor > seq) seq = floor;
  if (rc(["EXISTS", K[1]]) === 0) rc(["DEL", K[3]]);
  const cap = Number(A[2]) || 0, ecap = Number(A[5]) || 0;
  const total = Number(rc(["GET", K[3]]) || "0") || 0;
  const elen = rc(["LLEN", K[4]]);
  let np = 0, nm = 0, ne = 0, bytes = 0, refused = 0, erefused = 0; const which = [];
  for (let i = 7; i + 1 < A.length; i += 2) {
    const s = '{"seq":' + (seq + 1).toFixed(0) + "," + A[i + 1].slice(1);
    if (A[i] === "m") {
      if (refused > 0 || total + bytes + Buffer.byteLength(s) > cap) { refused++; which.push((i - 5) / 2); }
      else { seq += 1; rc(["RPUSH", K[1], s]); nm++; bytes += Buffer.byteLength(s); }
    } else if (A[i] === "e") {
      if (erefused > 0 || elen + ne >= ecap) { erefused++; which.push((i - 5) / 2); }
      else { seq += 1; rc(["RPUSH", K[4], s]); ne++; }
    } else { seq += 1; rc(["RPUSH", K[0], s]); np++; }
  }
  rc(["SET", K[2], seq.toFixed(0), "EX", A[4]]);
  let dp = 0;
  if (np > 0) {
    let len = rc(["LLEN", K[0]]); const pcap = Number(A[1]) || 0, hard = Number(A[6]) || 0;
    while (len > pcap) {
      if (len <= hard && !plainItem(rc(["LINDEX", K[0], "0"]))) break;
      rc(["LPOP", K[0]]); dp++; len--;
    }
    rc(["EXPIRE", K[0], A[3]]);
  }
  if (ne > 0) rc(["EXPIRE", K[4], A[3]]);
  if (nm > 0) { rc(["INCRBY", K[3], String(bytes)]); rc(["EXPIRE", K[1], A[3]]); rc(["EXPIRE", K[3], A[3]]); }
  return [np, nm, dp, refused, seq.toFixed(0), ne, erefused, which];
}
function evalDrain(K, A) {   // port of DRAIN_LUA (three lists: prog, met, evt; KEYS[3] = mark)
  const budget = Number(A[0]) || 0, W = 100;
  const bufs = [[], [], []], ix = [0, 0, 0], off = [0, 0, 0], done = [false, false, false], cnt = [0, 0, 0], last = [0, 0, 0];
  const out = []; let used = 0;
  const head = (i) => {
    if (ix[i] >= bufs[i].length && !done[i]) {
      bufs[i] = rc(["LRANGE", K[i], String(off[i]), String(off[i] + W - 1)]);
      off[i] += bufs[i].length; ix[i] = 0;
      if (bufs[i].length < W) done[i] = true;
    }
    return bufs[i][ix[i]];
  };
  for (;;) {
    let i = -1, s;
    for (let k = 0; k < 3; k++) { const h = head(k); if (h !== undefined && (s === undefined || seqof(h) < seqof(s))) { i = k; s = h; } }
    if (s === undefined) break;
    const n = Buffer.byteLength(s) + 1;
    if (used + n > budget && !(A[1] === "1" && out.length === 0)) break;
    out.push(s); used += n; cnt[i]++; ix[i]++;
    const q = seqof(s); if (q > last[i]) last[i] = q;
  }
  if (out.length > 0) rc(["SET", K[3], last.map((x) => x.toFixed(0)).join(" "), "EX", A[2]]);
  const more = [0, 1, 2].some((k) => head(k) !== undefined) ? 1 : 0;
  return [cnt[0], cnt[1], more, last[0].toFixed(0), last[1].toFixed(0), out, cnt[2], last[2].toFixed(0)];
}
function evalAck(K, A) {     // port of ACK_LUA (KEYS: prog, met, metb, mark, evt; ARGV: p, m, ps, ms, e, es)
  const mark = rc(["GET", K[3]]);
  let mp = null, mm = null, me = null;
  if (mark) { const m = /^(\d+) (\d+) ?(\d*)$/.exec(mark); if (m) { mp = Number(m[1]); mm = Number(m[2]); me = m[3] !== "" ? Number(m[3]) : null; } }
  const num = (x, dflt) => (x !== undefined && x !== "" && Number.isFinite(Number(x)) ? Number(x) : dflt);
  const lim = [num(A[2], mp), num(A[3], mm), num(A[5], me)];
  const want = [A[0], A[1], A[4]].map((x) => Math.max(0, Math.floor(Number(x) || 0)));
  const list = [K[0], K[1], K[4]];
  const got = [0, 0, 0];
  for (let i = 0; i < 3; i++) {
    if (want[i] > 0) {
      const h = rc(["LRANGE", list[i], "0", String(want[i] - 1)]);
      let c = 0, bytes = 0;
      for (const s of h) { if (lim[i] !== null && seqof(s) > lim[i]) break; c++; bytes += Buffer.byteLength(s); }
      if (c > 0) {
        rc(["LTRIM", list[i], String(c), "-1"]);
        if (i === 1) { if (rc(["LLEN", K[1]]) === 0) rc(["DEL", K[2]]); else rc(["DECRBY", K[2], String(bytes)]); }
      }
      got[i] = c;
    }
  }
  return got;
}
globalThis.fetch = async (url, init) => {
  const body = JSON.parse(init.body); const path = url.replace("http://kv.stub", "");
  const cmds = path === "" ? [body] : body; calls.push({ path, cmds });
  const err = failNext && failNext(cmds); const json = (o, s = 200) => ({ ok: s < 400, status: s, json: async () => o });
  if (path === "") return err ? json({ error: err }, 400) : json({ result: exec(body) });
  if (path === "/multi-exec" && err) return json({ error: err }, 400);
  return json(cmds.map((c) => { const e = failNext && failNext([c]); return e ? { error: e } : { result: exec(c) }; }));
};
const mod = async (p) => (await import(ROOT + p)).default;
const KV = await import(ROOT + "/lib/kv.js");
SNAPSHOT_CAS = KV.SNAPSHOT_CAS ?? null; PUSH_LUA = KV.PUSH_LUA ?? null; DRAIN_LUA = KV.DRAIN_LUA ?? null; ACK_LUA = KV.ACK_LUA ?? null;
const snapshot = await mod("/api/snapshot.js"), control = await mod("/api/control/[token].js"),
  progress = await mod("/api/progress/[token].js"), drain = await mod("/api/progress-drain.js");
const tryMod = async (p) => { try { return await mod(p); } catch { return null; } };
const hControl = await tryMod("/api/job/control.js"), hProgress = await tryMod("/api/job/progress.js");
function mk(method, url, { query = {}, body, auth, headers } = {}) {
  const req = { method, url, query, body, headers: headers || (auth ? { authorization: "Bearer " + auth } : {}) };
  const res = { statusCode: 200, headers: {}, payload: undefined,
    setHeader(k, v) { this.headers[k] = v; }, status(s) { this.statusCode = s; return this; },
    json(o) { this.payload = o; return this; }, send(o) { this.payload = o; return this; } };
  return [req, res];
}
async function run(h, ...a) { const [req, res] = mk(...a); calls = []; if (!h) { res.statusCode = 0; res.threw = "route missing"; return res; }
  try { await h(req, res); } catch (e) { res.threw = e.message; } return res; }
let bad = 0; const check = (n, c, d = "") => { if (!c) bad++; console.log(`${c ? "PASS" : "FAIL"}  ${n} ${d}`); };
const sha = (s) => crypto.createHash("sha256").update(s).digest("hex");
const TOK = "a".repeat(32), DONE = "b".repeat(32), CANC = "c".repeat(32), UNK = "d".repeat(32);
store.set(`ctl:${sha(TOK)}`, JSON.stringify({ desired: "running", state: "running", finished: false, cancel: false }));
store.set(`ctl:${sha(DONE)}`, JSON.stringify({ desired: "running", state: "finished", finished: true, cancel: true }));
store.set(`ctl:${sha(CANC)}`, JSON.stringify({ desired: "running", state: "running", finished: false, cancel: true }));
store.set("mac", JSON.stringify({ last_seen: 1, asleep: false })); store.set("snapshot", '{"a":1}');

// --serve-only: skip the checks (e.g. to serve an older relay whose code they would fail on)
if (!process.argv.includes("--serve-only")) {
// 22a: pipeline/multi errors must not be reported as success
failNext = (cmds) => (cmds.some((c) => c[0] === "SET" || c[0] === "EVAL") ? "ERR simulated" : null);
let r = await run(snapshot, "POST", "/api/snapshot", { body: { snapshot: { x: 1 }, rev: 1 }, auth: "pub-secret" });
check("snapshot POST with a failing snapshot write (SET/EVAL) -> 5xx, not ok:true", r.statusCode >= 500 && !r.threw, `status ${r.statusCode} ${JSON.stringify(r.payload)} ${r.threw || ""}`);
failNext = (cmds) => (cmds.some((c) => c[0] === "RPUSH" || c[0] === "EVAL") ? "ERR simulated" : null);   // the relay appends with EVAL
r = await run(hProgress, "POST", "/api/job/progress", { headers: { authorization: "Bearer " + TOK }, body: { items: [{ kind: "progress", step: 1 }] } });
check("progress POST with a failing RPUSH -> 5xx, not ok:true", r.statusCode >= 500 && !r.threw, `status ${r.statusCode} ${JSON.stringify(r.payload)} ${r.threw || ""}`);
failNext = null; store.set(`prog:${sha(TOK)}`, ['{"kind":"progress","step":5}']);
failNext = (cmds) => (cmds.some((c) => c.includes(`prog:${sha(CANC)}`)) ? "ERR simulated" : null);
store.set(`prog:${sha(CANC)}`, ['{"kind":"progress","step":9}']);
r = await run(drain, "POST", "/api/progress-drain", { body: { jobs: [sha(TOK), sha(CANC)] }, auth: "pub-secret" });
check("drain: one hash failing still returns the other's items; the failed list stays in Redis",
  r.statusCode === 200 && r.payload?.items?.[sha(TOK)]?.length === 1 && !r.payload.items[sha(CANC)] && store.has(`prog:${sha(CANC)}`),
  `status ${r.statusCode} ${JSON.stringify(r.payload)} ${r.threw || ""}`);
failNext = () => "ERR simulated"; store.set(`prog:${sha(TOK)}`, ['{"kind":"progress","step":6}']);
r = await run(drain, "POST", "/api/progress-drain", { body: { jobs: [sha(TOK)] }, auth: "pub-secret" });
check("drain: every hash failing -> 5xx", r.statusCode >= 500 && !r.threw, `status ${r.statusCode} ${r.threw || ""}`);
failNext = null; store.delete(`prog:${sha(TOK)}`); store.delete(`prog:${sha(CANC)}`);

// 22b: GET snapshot with a query string -> 400, zero Redis calls
r = await run(snapshot, "GET", "/api/snapshot?bust=123", { query: { bust: "123" } });
check("snapshot GET ?query -> 400 with no Redis call", r.statusCode === 400 && calls.length === 0, `status ${r.statusCode}, redis calls ${calls.length}`);
r = await run(snapshot, "GET", "/api/snapshot?", {});
check("snapshot GET with a bare '?' -> 400 with no Redis call", r.statusCode === 400 && calls.length === 0, `status ${r.statusCode}, redis calls ${calls.length}`);
r = await run(snapshot, "GET", "/api/snapshot");
check("snapshot GET plain -> 200 with the stored snapshot", r.statusCode === 200 && r.payload === '{"a":1}', `status ${r.statusCode}`);

// 22c: unknown token -> exactly one Redis read; Mac presence only after the doc is found
const reads = () => calls.reduce((n, c) => n + c.cmds.length, 0);
r = await run(hControl, "GET", "/api/job/control", { headers: { authorization: "Bearer " + UNK } });
check("control unknown token -> 404 after exactly one Redis read", r.statusCode === 404 && reads() === 1 && !calls.some((c) => c.cmds.some((x) => x[1] === "mac")), `status ${r.statusCode}, reads ${reads()}`);
r = await run(hProgress, "POST", "/api/job/progress", { headers: { authorization: "Bearer " + UNK }, body: { step: 1 } });
check("progress unknown token -> 404 after exactly one Redis read", r.statusCode === 404 && reads() === 1, `status ${r.statusCode}, reads ${reads()}`);
r = await run(hControl, "GET", "/api/job/control", { headers: { authorization: "Bearer " + TOK } });
check("control known token -> 200 with mac_last_seen", r.statusCode === 200 && r.payload.mac_last_seen === 1 && r.payload.desired === "running", `status ${r.statusCode}`);

// 22d: progress for a finished job -> 410, no write; a cancel-requested (not finished) job still gets 200 + cancel
const before = JSON.stringify([...store.entries()]);
r = await run(hProgress, "POST", "/api/job/progress", { headers: { authorization: "Bearer " + DONE }, body: { items: [{ kind: "progress", step: 1 }] } });
const wrote = calls.some((c) => c.cmds.some((x) => ["SET", "RPUSH", "LTRIM", "EXPIRE", "DEL", "EVAL"].includes(x[0])));
check("progress for a finished job -> 410 and nothing written", r.statusCode === 410 && !wrote && JSON.stringify([...store.entries()]) === before, `status ${r.statusCode}, wrote ${wrote}`);
r = await run(hProgress, "POST", "/api/job/progress", { headers: { authorization: "Bearer " + CANC }, body: { items: [{ kind: "progress", step: 1, state: "finished", end_reason: "cancelled" }] } });
check("progress for a cancel-requested running job -> 200, buffered, control.cancel true", r.statusCode === 200 && r.payload.buffered === 1 && r.payload.control.cancel === true, `status ${r.statusCode}`);
r = await run(hProgress, "POST", "/api/job/progress", { headers: { authorization: "Bearer " + TOK }, body: { items: [{ kind: "progress", step: 2 }] } });
check("progress for a running job -> 200, buffered 1, control with mac", r.statusCode === 200 && r.payload.buffered === 1 && r.payload.control.mac_last_seen === 1, `status ${r.statusCode}`);
// 41: snapshot writes are versioned: stored only if rev > stored rev (Upstash EVAL compare-and-set), 409 otherwise
{
  const pub = (body) => run(snapshot, "POST", "/api/snapshot", { body, auth: "pub-secret" });
  const snapNow = () => store.get("snapshot");
  const evals = () => calls.filter((c) => c.cmds.some((x) => x[0] === "EVAL")).length;
  store.delete("snapshot_rev"); store.set("snapshot", '{"old":1}');
  check("41: the relay exports its compare-and-set Lua script", typeof SNAPSHOT_CAS === "string" && /KEYS\[2\]/.test(SNAPSHOT_CAS || ""));
  r = await pub({ snapshot: { n: "legacy" } });
  check("41: no rev stored yet: a POST without rev (old coordinator) is still stored", r.statusCode === 200 && JSON.parse(snapNow() || "{}").n === "legacy" && !store.has("snapshot_rev"),
    `status ${r.statusCode} ${JSON.stringify(r.payload)} ${r.threw || ""}`);
  r = await pub({ snapshot: { n: 5 }, rev: 5 });
  check("41: rev 5 over no stored rev -> 200, stored, rev key = 5, one EVAL", r.statusCode === 200 && JSON.parse(snapNow()).n === 5 && store.get("snapshot_rev") === "5" && evals() === 1,
    `status ${r.statusCode} rev ${store.get("snapshot_rev")} evals ${evals()} ${r.threw || ""}`);
  r = await pub({ snapshot: { n: 3 }, rev: 3 });
  check("41: an older rev (3 < 5) -> 409, snapshot unchanged, stored rev returned", r.statusCode === 409 && JSON.parse(snapNow()).n === 5 && r.payload?.rev === 5,
    `status ${r.statusCode} ${JSON.stringify(r.payload)}`);
  r = await pub({ snapshot: { n: "5b" }, rev: 5 });
  check("41: the same rev again -> 409, unchanged", r.statusCode === 409 && JSON.parse(snapNow()).n === 5, `status ${r.statusCode}`);
  r = await pub({ snapshot: { n: "norev" } });
  check("41: a POST without rev once a rev is stored -> 409 (missing rev = 0)", r.statusCode === 409 && JSON.parse(snapNow()).n === 5, `status ${r.statusCode}`);
  r = await pub({ snapshot: { n: 6, rev: 6 } });
  check("41: rev inside the snapshot object is honoured too (6 > 5 -> stored)", r.statusCode === 200 && JSON.parse(snapNow()).n === 6 && store.get("snapshot_rev") === "6",
    `status ${r.statusCode} rev ${store.get("snapshot_rev")}`);
  r = await pub({ snapshot: { n: 7 }, rev: 7 });
  check("41: stored snapshot still gets server.public = true", r.statusCode === 200 && JSON.parse(snapNow()).server?.public === true, `status ${r.statusCode}`);
  for (const badRev of ["abc", -1, 1.5, 2 ** 60, { a: 1 }, true]) {
    const before41 = snapNow();
    r = await pub({ snapshot: { n: "bad" }, rev: badRev });
    check(`41: invalid rev ${JSON.stringify(badRev)} -> 400 with no Redis call`, r.statusCode === 400 && snapNow() === before41 && calls.length === 0,
      `status ${r.statusCode} calls ${calls.length}`);
  }
  r = await pub({ snapshot: { n: 8 }, rev: "8" });
  check("41: a numeric-string rev is accepted", r.statusCode === 200 && store.get("snapshot_rev") === "8", `status ${r.statusCode}`);
  const H = "e".repeat(64);
  r = await pub({ control: { jobs: { [H]: { desired: "paused" } } } });
  check("41: a control-only POST (no snapshot, no rev) is not rev-checked: 200, control doc written, no EVAL",
    r.statusCode === 200 && store.get(`ctl:${H}`) === '{"desired":"paused"}' && evals() === 0 && JSON.parse(snapNow()).n === 8, `status ${r.statusCode} evals ${evals()}`);
  const H2 = "f".repeat(64);
  r = await pub({ snapshot: { n: "stale" }, rev: 2, control: { jobs: { [H2]: { desired: "paused" } }, mac: { last_seen: 99 } } });
  check("41: a stale snapshot with control docs in the same POST -> 409 and nothing written",
    r.statusCode === 409 && !store.has(`ctl:${H2}`) && JSON.parse(store.get("mac")).last_seen === 1 && JSON.parse(snapNow()).n === 8, `status ${r.statusCode}`);
  r = await pub({ snapshot: { n: 9 }, rev: 9, control: { jobs: { [H2]: { desired: "running" } } } });
  check("41: a newer snapshot with control docs -> 200, both written", r.statusCode === 200 && JSON.parse(snapNow()).n === 9 && store.has(`ctl:${H2}`), `status ${r.statusCode}`);
  r = await run(snapshot, "POST", "/api/snapshot", { body: { snapshot: { n: 10 }, rev: 10 }, auth: "wrong" });
  check("41: wrong publish token -> 401 before any Redis call", r.statusCode === 401 && calls.length === 0 && JSON.parse(snapNow()).n === 9, `status ${r.statusCode}`);
  // two publishes racing: the newer one lands first, the older one must not overwrite it
  const [a41, b41] = await Promise.all([pub({ snapshot: { n: 12 }, rev: 12 }), pub({ snapshot: { n: 11 }, rev: 11 })]);
  check("41: racing publishes (12 then 11) -> the newer one stays", a41.statusCode === 200 && b41.statusCode === 409 && JSON.parse(snapNow()).n === 12,
    `statuses ${a41.statusCode}/${b41.statusCode} stored ${snapNow()}`);
  r = await run(snapshot, "GET", "/api/snapshot");
  check("41: GET serves the latest stored snapshot", r.statusCode === 200 && JSON.parse(r.payload).n === 12, `status ${r.statusCode}`);
}
// ---------------------------------------------------------------------------------------------- item 56
// I3: header routes behave exactly like the path routes (and the path routes keep working)
{
  const hdr = (t) => ({ authorization: "Bearer " + t });
  check("56: header routes exist (GET /api/job/control, POST /api/job/progress)", Boolean(hControl && hProgress));
  r = await run(hControl, "GET", "/api/job/control", { headers: hdr(UNK) });
  check("56: header control, unknown token -> 404 after exactly one Redis read, no Mac read",
    r.statusCode === 404 && reads() === 1 && !calls.some((c) => c.cmds.some((x) => x[1] === "mac")), `status ${r.statusCode}, reads ${reads()} ${r.threw || ""}`);
  r = await run(hProgress, "POST", "/api/job/progress", { headers: hdr(UNK), body: { step: 1 } });
  check("56: header progress, unknown token -> 404 after exactly one Redis read", r.statusCode === 404 && reads() === 1, `status ${r.statusCode}, reads ${reads()}`);
  for (const h of [{}, { authorization: "Bearer " }, { authorization: "Basic " + TOK }, { authorization: "Bearer short" }, { authorization: "Bearer " + TOK + "/../x" }]) {
    r = await run(hControl, "GET", "/api/job/control", { headers: h });
    const r2 = await run(hProgress, "POST", "/api/job/progress", { headers: h, body: { step: 1 } });
    check(`56: header routes with a missing/malformed Authorization ${JSON.stringify(h)} -> 404, no Redis call`,
      r.statusCode === 404 && r2.statusCode === 404 && calls.length === 0, `status ${r.statusCode}/${r2.statusCode}`);
  }
  r = await run(hControl, "GET", "/api/job/control", { headers: hdr(TOK) });
  check("56: header control, known token -> 200 with the doc and mac_last_seen", r.statusCode === 200 && r.payload.mac_last_seen === 1 && r.payload.desired === "running" && r.headers["Cache-Control"] === "no-store", `status ${r.statusCode}`);
  r = await run(hControl, "POST", "/api/job/control", { headers: hdr(TOK) });
  check("56: header control, POST -> 405", r.statusCode === 405, `status ${r.statusCode}`);
  r = await run(hControl, "GET", `/api/job/control?token=${TOK}`, { query: { token: TOK } });
  check("56: header control ignores a token in the query string (404)", r.statusCode === 404, `status ${r.statusCode}`);
  const before = JSON.stringify([...store.entries()]);
  r = await run(hProgress, "POST", "/api/job/progress", { headers: hdr(DONE), body: { items: [{ kind: "progress", step: 1 }] } });
  const wrote = calls.some((c) => c.cmds.some((x) => ["SET", "RPUSH", "LTRIM", "EXPIRE", "DEL", "EVAL"].includes(x[0])));
  check("56: header progress for a finished job -> 410 with its control, nothing written",
    r.statusCode === 410 && !wrote && JSON.stringify([...store.entries()]) === before && r.payload.control?.finished === true, `status ${r.statusCode}, wrote ${wrote}`);
  r = await run(hProgress, "POST", "/api/job/progress", { headers: hdr(CANC), body: { items: [{ kind: "progress", step: 1, state: "finished", end_reason: "cancelled" }] } });
  check("56: header progress for a cancel-requested running job -> 200, buffered, control.cancel", r.statusCode === 200 && r.payload.buffered === 1 && r.payload.control.cancel === true, `status ${r.statusCode}`);
  failNext = (cmds) => (cmds.some((c) => c[0] === "EVAL" || c[0] === "RPUSH") ? "ERR simulated" : null);
  r = await run(hProgress, "POST", "/api/job/progress", { headers: hdr(TOK), body: { items: [{ kind: "progress", step: 1 }] } });
  check("56: header progress with a failing write -> 5xx, not ok", r.statusCode >= 500 && !r.threw, `status ${r.statusCode} ${r.threw || ""}`);
  failNext = null;
}

// I1: storage. Two lists per job, relay-assigned increasing seq, metrics by bytes, the rest by count.
const H = sha(TOK), P = `prog:${H}`, M = `met:${H}`, E = `evt:${H}`;
const parsed = (k) => (store.get(k) || []).map((x) => JSON.parse(x));
const clearJob = (h) => { for (const p of ["prog", "met", "seq", "metb", "mark", "evt"]) store.delete(`${p}:${h}`); };
const post = (tok, items) => run(hProgress, "POST", "/api/job/progress", { headers: { authorization: "Bearer " + tok }, body: { items } });
{
  for (const h of [sha(TOK), sha(CANC)]) clearJob(h);
  r = await post(TOK, [{ kind: "progress", step: 1 }, { kind: "metrics", metrics: [{ name: "loss", step: 1, value: 1 }] },
                       { kind: "event", msg: "hi" }, { kind: "metrics", metrics: [{ name: "loss", step: 2, value: 0.5 }] }, { kind: "progress", step: 2, seq: 999999999999999 }]);
  const pr = [...parsed(P), ...parsed(E)].sort((a, b) => a.seq - b.seq), me = parsed(M), seqs = [...pr, ...me].map((x) => x.seq).sort((a, b) => a - b);
  check("56/117: one POST: metrics items go to met:, plain progress to prog:, the event to evt:, buffered counts all 5",
    r.statusCode === 200 && r.payload.buffered === 5 && parsed(P).length === 2 && parsed(E).length === 1 && parsed(E)[0].kind === "event" &&
    me.length === 2 && me.every((x) => x.kind === "metrics"),
    `status ${r.statusCode} buffered ${r.payload?.buffered} prog ${parsed(P).length} evt ${parsed(E).length} met ${me.length} ${r.threw || ""}`);
  check("56: every item has a relay-assigned seq, increasing in arrival order, unique; a client 'seq' is ignored",
    seqs.length === 5 && new Set(seqs).size === 5 && pr.map((x) => x.seq).every((v, i, a) => !i || v > a[i - 1]) &&
    pr[0].seq < me[0].seq && me[0].seq < pr[1].seq && pr[2].seq === Math.max(...seqs) && Number.isSafeInteger(pr[2].seq) && pr[2].seq !== 999999999999999,
    JSON.stringify(seqs));
  check("56: items keep their fields and received_at", pr[0].step === 1 && typeof pr[0].received_at === "number" && me[0].metrics[0].name === "loss", JSON.stringify(pr[0]));
  const last = Math.max(...seqs);
  r = await post(TOK, [{ kind: "progress", step: 3 }]);
  check("56: a second POST: next seq > all earlier", r.statusCode === 200 && r.payload.buffered === 1 && parsed(P).at(-1).seq > last, JSON.stringify(parsed(P).at(-1)));
  // a seq counter that expired (job idle for a month) must not restart below seqs already handed out
  const hi = parsed(P).at(-1).seq; store.delete(`seq:${H}`); await new Promise((ok) => setTimeout(ok, 3));
  await post(TOK, [{ kind: "progress", step: 4 }]);
  check("56: seq never restarts: after the counter key is gone the next seq is still larger", parsed(P).at(-1).seq > hi, `${parsed(P).at(-1).seq} vs ${hi}`);
  // prog cap: plain progress is coalesced, the newest 50 kept (117)
  clearJob(H);
  for (let i = 0; i < 16; i++) await post(TOK, Array.from({ length: 20 }, (_, j) => ({ kind: "progress", step: i * 20 + j })));
  const pl = parsed(P);
  check("117: prog: plain progress coalesced, only the newest 50 kept", pl.length === 50 && pl[0].step === 270 && pl.at(-1).step === 319, `len ${pl.length} first ${pl[0]?.step}`);
  // J6 (item 87): metrics cap 20 MB by bytes with backpressure: nothing stored is evicted; items that don't fit
  // are refused with 429 {error: "metrics buffer full", buffered, control}; progress items are still stored
  clearJob(H);
  const big = (i) => ({ kind: "metrics", i, metrics: [{ name: "x".repeat(60000), step: i, value: 1 }] });
  let n = 0, lastR = null, statuses = [];
  for (let i = 0; i < 20; i++) { lastR = await post(TOK, Array.from({ length: 20 }, () => big(n++))); statuses.push(lastR.statusCode); }
  const ml = store.get(M) || [], bytes = ml.reduce((a, x) => a + Buffer.byteLength(x), 0);
  const kept = ml.map((x) => JSON.parse(x).i);
  check("87/J6: met: at 20 MB nothing is evicted: the oldest items stay, the list is exactly the first items sent, byte counter exact",
    bytes <= 20 * 1024 * 1024 && bytes > 19 * 1024 * 1024 && kept[0] === 0 && kept.every((v, j) => v === j) && Number(store.get(`metb:${H}`)) === bytes,
    `items ${ml.length} bytes ${bytes} counter ${store.get(`metb:${H}`)} first ${kept[0]} last ${kept.at(-1)}`);
  check("87/J6: a POST whose metrics don't fit -> 429 {error: 'metrics buffer full', buffered, control}",
    lastR.statusCode === 429 && lastR.payload?.error === "metrics buffer full" && lastR.payload?.buffered === 0 && lastR.payload?.control?.desired === "running",
    `statuses ${[...new Set(statuses)]} last ${lastR.statusCode} ${JSON.stringify(lastR.payload).slice(0, 120)}`);
  const before87 = ml.length, progBefore = (store.get(P) || []).length, evtBefore = (store.get(E) || []).length;
  r = await post(TOK, [{ kind: "progress", step: 77 }, { kind: "event", msg: "x" }, big(n++), big(n++)]);
  check("87/J6: at the cap, progress/event items are still stored (buffered counts them), metrics refused",
    r.statusCode === 429 && r.payload.buffered === 2 && (store.get(P) || []).length === progBefore + 1 && (store.get(E) || []).length === evtBefore + 1 &&
    (store.get(M) || []).length === before87, `status ${r.statusCode} buffered ${r.payload?.buffered}`);
  check("117: a 429 names the refused items by their index in the request (here the two metrics items)",
    JSON.stringify(r.payload?.refused) === "[2,3]", JSON.stringify(r.payload?.refused));
  // room for exactly one more: what is stored is a prefix of the request's metrics items
  const room = 20 * 1024 * 1024 - bytes;
  const fit = (i, sz) => ({ kind: "metrics", i, metrics: [{ name: "z".repeat(sz), step: i, value: 1 }] });
  r = await post(TOK, [{ kind: "progress", step: 78 }, fit(9001, Math.floor(room / 2)), fit(9002, room), fit(9003, 10)]);
  const tail = (store.get(M) || []).slice(before87).map((x) => JSON.parse(x).i);
  check("87/J6: partly full: the metrics items that fit are stored as a prefix (after one refused, a later small one is refused too), 429 with buffered = 2",
    r.statusCode === 429 && r.payload.buffered === 2 && JSON.stringify(tail) === "[9001]", `status ${r.statusCode} buffered ${r.payload?.buffered} tail ${JSON.stringify(tail)}`);
  // after the Mac drains and acks, metrics are accepted again (200)
  for (let k = 0; k < 50 && (store.get(M) || store.get(P)); k++) {
    const rdAll = await run(drain, "POST", "/api/progress-drain", { body: { jobs: [H], max_bytes: 4 * 1024 * 1024 }, auth: "pub-secret" });
    await run(drain, "POST", "/api/progress-drain", { body: { ack: rdAll.payload.read }, auth: "pub-secret" });
  }
  r = await post(TOK, [{ kind: "progress", step: 79 }, big(n++)]);
  check("87/J6: after the drain + ack, metrics are accepted again (200, buffered 2)", r.statusCode === 200 && r.payload.buffered === 2 && (store.get(M) || []).length === 1,
    `status ${r.statusCode} met ${(store.get(M) || []).length}`);
  clearJob(H);
}

// I2: drain with acknowledgement
const D = (body) => run(drain, "POST", "/api/progress-drain", { body, auth: "pub-secret" });
{
  clearJob(H);
  await post(TOK, [{ kind: "progress", step: 1 }, { kind: "metrics", metrics: [{ name: "a", step: 1, value: 1 }] }, { kind: "event", msg: "e" }]);
  await post(TOK, [{ kind: "metrics", metrics: [{ name: "a", step: 2, value: 2 }] }, { kind: "progress", step: 2, state: "finished" }]);
  r = await D({ jobs: [H], max_bytes: 2000000, start: 0 });
  const it = r.payload?.items?.[H] || [];
  check("56: drain returns both lists merged oldest first (by seq), with read counts, next null",
    r.statusCode === 200 && it.length === 5 && it.every((x, i) => !i || x.seq > it[i - 1].seq) && it.at(-1).state === "finished" &&
    r.payload.read?.[H]?.p === 1 && r.payload.read[H].m === 2 && r.payload.read[H].e === 2 && r.payload.next === null,
    `status ${r.statusCode} ${JSON.stringify(r.payload)?.slice(0, 300)} ${r.threw || ""}`);
  check("56: drain reads without deleting", (store.get(P) || []).length === 1 && (store.get(E) || []).length === 2 && (store.get(M) || []).length === 2);
  const again = await D({ jobs: [H], max_bytes: 2000000, start: 0 });
  check("56: a second drain before the ack returns the same items with the same seqs (idempotent apply)",
    JSON.stringify(again.payload.items[H].map((x) => x.seq)) === JSON.stringify(it.map((x) => x.seq)));
  // concurrent appends during the drain: they stay after the ack
  await post(TOK, [{ kind: "progress", step: 3 }, { kind: "metrics", metrics: [{ name: "a", step: 3, value: 3 }] }]);
  await post(TOK, [{ kind: "event", msg: "later" }]);
  r = await D({ ack: { [H]: { p: r.payload.read[H].p, m: r.payload.read[H].m, e: r.payload.read[H].e } } });
  const lp = parsed(P), lm = parsed(M), le = parsed(E);
  check("56/117: ack removes exactly the first p, m and e items; items appended meanwhile stay",
    r.statusCode === 200 && lp.length === 1 && lp[0].step === 3 && lm.length === 1 && lm[0].metrics[0].step === 3 && le.length === 1 && le[0].msg === "later" &&
    r.payload.acked?.[H]?.p === 1 && r.payload.acked[H].m === 2 && r.payload.acked[H].e === 2,
    `status ${r.statusCode} ${JSON.stringify(r.payload)} prog ${lp.length} met ${lm.length}`);
  check("56: the metrics byte counter follows the ack", Number(store.get(`metb:${H}`)) === (store.get(M) || []).reduce((a, x) => a + Buffer.byteLength(x), 0), store.get(`metb:${H}`));
  r = await D({ ack: { [H]: { p: 1, m: 1, e: 1 } } });
  check("56: an ack for items no drain has read removes nothing (they are above the last seq read)", parsed(P).length === 1 && parsed(M).length === 1 && parsed(E).length === 1);
  r = await D({ jobs: [H], max_bytes: 2000000 }); r = await D({ ack: r.payload.read });
  check("56: draining and acking everything empties all lists", !store.has(P) && !store.has(M) && !store.has(E) && !Number(store.get(`metb:${H}`) || 0), `${store.has(P)} ${store.has(M)} ${store.has(E)}`);
  // a cap trim between the read and the ack must not make the ack remove items that were never delivered
  clearJob(H);
  for (let i = 0; i < 5; i++) await post(TOK, Array.from({ length: 10 }, (_, j) => ({ kind: "progress", step: i * 10 + j })));
  r = await D({ jobs: [H], max_bytes: 2000000 });
  const readP = r.payload.read[H].p;
  await post(TOK, [{ kind: "progress", step: 300 }, { kind: "progress", step: 301 }]);   // at the cap (50): drops steps 0 and 1
  await D({ ack: { [H]: { p: readP, m: 0 } } });
  check("56: at the cap, items appended after the read survive the ack-by-count (steps 300, 301)",
    readP === 50 && JSON.stringify(parsed(P).map((x) => x.step)) === "[300,301]", `read ${readP} left ${JSON.stringify(parsed(P).map((x) => x.step))}`);
  // the same with the seqs echoed back from `read`
  clearJob(H);
  for (let i = 0; i < 5; i++) await post(TOK, Array.from({ length: 10 }, (_, j) => ({ kind: "progress", step: i * 10 + j })));
  r = await D({ jobs: [H], max_bytes: 2000000 });
  const rd = r.payload.read[H];
  await post(TOK, [{ kind: "progress", step: 300 }]);
  await D({ jobs: [H], max_bytes: 10 });              // another read in between (moves the relay's own mark)
  await D({ ack: { [H]: rd } });
  check("56: ack with the `read` object echoed back (p, m, ps, ms) is exact even after another read",
    typeof rd.ps === "number" && JSON.stringify(parsed(P).map((x) => x.step)) === "[300]", `${JSON.stringify(rd)} left ${JSON.stringify(parsed(P).map((x) => x.step))}`);
  clearJob(H);
}
// paging: the byte budget, `next`, `start`, more than 50 jobs
{
  const toks = Array.from({ length: 60 }, (_, i) => ("t" + String(i).padStart(3, "0")).padEnd(32, "x"));
  for (const t of toks) store.set(`ctl:${sha(t)}`, JSON.stringify({ desired: "running", state: "running" }));
  for (const t of toks) clearJob(sha(t));
  await post(toks[55], [{ kind: "progress", step: 55 }]);
  const hs = toks.map(sha);
  r = await D({ jobs: hs, max_bytes: 2000000, start: 0 });
  check("56: no 50-job cap: a job at index 55 of 60 is drained", r.payload.items?.[hs[55]]?.[0]?.step === 55 && r.payload.next === null, JSON.stringify(r.payload).slice(0, 200));
  await D({ ack: { [hs[55]]: r.payload.read[hs[55]] } });
  // three jobs with ~100 KB of metrics each, budget 150 KB: pages rotate through all of them
  const m50 = (i) => ({ kind: "metrics", metrics: [{ name: "y".repeat(50000), step: i, value: 1 }] });
  for (const j of [3, 10, 40]) await post(toks[j], [m50(1), m50(2)]);
  let start = 0, pages = 0, got = {}, sizes = [];
  for (; pages < 10; pages++) {
    r = await D({ jobs: hs, max_bytes: 150000, start });
    sizes.push(JSON.stringify(r.payload.items).length);
    for (const [h, items] of Object.entries(r.payload.items || {})) got[h] = (got[h] || 0) + items.length;
    if (Object.keys(r.payload.read || {}).length) await D({ ack: r.payload.read });
    if (r.payload.next === null || r.payload.next === undefined) break;
    start = r.payload.next;
  }
  check("56: byte budget: each page stays under max_bytes; paging with `next`/`start` drains every job",
    [3, 10, 40].every((j) => got[hs[j]] === 2) && sizes.every((s) => s < 150000 + 2000) && pages >= 2 && r.payload.next === null,
    `pages ${pages + 1} sizes ${sizes} got ${JSON.stringify(Object.values(got))}`);
  // `start` rotates: a later start drains the later jobs first, then wraps around
  for (const j of [3, 40]) await post(toks[j], [m50(3), m50(4)]);
  r = await D({ jobs: hs, max_bytes: 150000, start: 30 });
  check("56: start=30 begins at job 30 (job 40 first), next points into the list", (r.payload.items[hs[40]] || []).length === 2 && !r.payload.items[hs[3]] && Number.isInteger(r.payload.next),
    JSON.stringify({ keys: Object.keys(r.payload.items).map((h) => hs.indexOf(h)), next: r.payload.next }));
  await D({ ack: r.payload.read });
  r = await D({ jobs: hs, max_bytes: 150000, start: r.payload.next });
  check("56: ...and the next page wraps around to job 3", (r.payload.items[hs[3]] || []).length === 2, JSON.stringify(Object.keys(r.payload.items).map((h) => hs.indexOf(h))));
  await D({ ack: r.payload.read });
  // a single item bigger than the budget is still returned (progress is guaranteed)
  await post(toks[7], [m50(9)]);
  r = await D({ jobs: hs, max_bytes: 1000, start: 0 });
  check("56: an item larger than max_bytes is still returned alone (no stall)", (r.payload.items[hs[7]] || []).length === 1, JSON.stringify(r.payload.read));
  await D({ ack: r.payload.read });
  // one job's storage failing: the others still drain; it is reported, its items stay
  await post(toks[1], [{ kind: "progress", step: 1 }]); await post(toks[2], [{ kind: "progress", step: 2 }]);
  failNext = (cmds) => (cmds.some((c) => c.includes(`prog:${hs[1]}`) && c[0] === "EVAL") ? "ERR simulated" : null);
  r = await D({ jobs: hs, max_bytes: 2000000, start: 0 });
  failNext = null;
  check("56: one job failing still returns the others; the failed one keeps its items", r.statusCode === 200 && r.payload.items[hs[2]]?.length === 1 && !r.payload.items[hs[1]] && store.has(`prog:${hs[1]}`) && r.payload.failed === 1,
    `status ${r.statusCode} ${JSON.stringify(r.payload).slice(0, 200)}`);
  // invalid input
  r = await D({ jobs: hs, max_bytes: 2000000, start: 999 });
  check("56: an out-of-range start is treated as 0", r.statusCode === 200 && r.payload.items[hs[1]]?.length === 1, `status ${r.statusCode}`);
  r = await D({ ack: { [hs[1]]: { p: -5, m: "x" }, nothex: { p: 1 } } });
  check("56: a malformed ack removes nothing", r.statusCode === 200 && store.has(`prog:${hs[1]}`), `status ${r.statusCode}`);
  r = await run(drain, "POST", "/api/progress-drain", { body: { jobs: hs, max_bytes: 100 }, auth: "wrong" });
  check("56: drain/ack without the publish token -> 401", r.statusCode === 401 && calls.length === 0, `status ${r.statusCode}`);
  for (const t of toks) { clearJob(sha(t)); store.delete(`ctl:${sha(t)}`); }
}
// an old coordinator (no max_bytes / start / ack): read and delete as before, no `read` field; items stored by
// the old relay (no seq) pass through and are removed with the rest
{
  clearJob(H);
  store.set(P, ['{"kind":"progress","step":7,"received_at":1}']);   // left by the old relay, no seq
  await post(TOK, [{ kind: "progress", step: 8 }, { kind: "metrics", metrics: [{ name: "a", step: 8, value: 1 }] }]);
  r = await D({ jobs: [H] });
  const it = r.payload.items?.[H] || [];
  check("56: legacy drain (old coordinator): returns everything oldest first (seq-less first) and deletes it, no `read`",
    r.statusCode === 200 && it.length === 3 && it[0].step === 7 && it[0].seq === undefined && it[1].step === 8 && !store.has(P) && !store.has(M) && r.payload.read === undefined,
    `status ${r.statusCode} ${JSON.stringify(r.payload).slice(0, 300)}`);
  store.set(P, ['{"kind":"progress","step":7,"received_at":1}']);
  await post(TOK, [{ kind: "progress", step: 8 }]);
  r = await D({ jobs: [H], max_bytes: 2000000 });
  const rd = r.payload.read[H];
  await post(TOK, [{ kind: "progress", step: 9 }]);
  await D({ ack: { [H]: { p: rd.p, m: rd.m } } });
  check("56: new drain over a list holding seq-less items: they come first and the ack removes them too",
    r.payload.items[H][0].step === 7 && rd.p === 2 && JSON.stringify(parsed(P).map((x) => x.step)) === "[9]", JSON.stringify(parsed(P).map((x) => x.step)));
  clearJob(H);
}
// ---------------------------------------------------------------------------------------------- item 116
// the token-in-path routes are retired: 410 with a clear message, no Redis call at all, nothing stored
{
  const MSG = "this notebook's client.py is outdated; copy the current one";
  const before = JSON.stringify([...store.entries()]);
  for (const t of [TOK, UNK, "x"]) {
    r = await run(control, "GET", `/api/control/${t}`, { query: { token: t } });
    check(`116: GET /api/control/{token} (${t === TOK ? "known" : t === UNK ? "unknown" : "malformed"} token) -> 410 '${MSG}', no Redis call`,
      r.statusCode === 410 && r.payload?.error === MSG && calls.length === 0, `status ${r.statusCode} calls ${calls.length} ${JSON.stringify(r.payload)}`);
    r = await run(progress, "POST", `/api/progress/${t}`, { query: { token: t }, body: { items: [{ kind: "progress", step: 1 }, { kind: "event", msg: "e" }] } });
    check(`116: POST /api/progress/{token} (${t === TOK ? "known" : t === UNK ? "unknown" : "malformed"} token) -> 410, no Redis call`,
      r.statusCode === 410 && r.payload?.error === MSG && calls.length === 0, `status ${r.statusCode} calls ${calls.length}`);
  }
  r = await run(control, "POST", `/api/control/${TOK}`, { query: { token: TOK } });
  check("116: any method on a retired route -> 410", r.statusCode === 410 && calls.length === 0, `status ${r.statusCode}`);
  check("116: nothing was written by the retired routes", JSON.stringify([...store.entries()]) === before);
  check("116: retired routes answer Cache-Control: no-store", r.headers["Cache-Control"] === "no-store");
}
// ---------------------------------------------------------------------------------------------- item 117
// three lists per job: prog (plain progress, coalesced to the newest 50), evt (events and state items, never
// evicted; 429 past a generous cap), met (metrics, as before). Drain and ack cover all three.
{
  check("117: the relay exports EVT_CAP (a generous count) and an evt: key per job", Number.isInteger(KV.EVT_CAP) && KV.EVT_CAP >= 1000 &&
    KV.jobKeys && KV.jobKeys("h").evt === "evt:h", `${KV.EVT_CAP} ${JSON.stringify(KV.jobKeys && KV.jobKeys("h"))}`);
  clearJob(H);
  r = await post(TOK, [{ kind: "progress", step: 1 }, { kind: "progress", step: 2, state: "paused", reason: "user" },
                       { kind: "progress", step: 2, resumed_from_step: 0 }, { kind: "progress", step: 3, released: true },
                       { kind: "progress", step: 3, exited: true }, { kind: "progress", step: 4, end_reason: "done", state: "finished" },
                       { kind: "event", msg: "warn" }, { kind: "metrics", metrics: [{ name: "a", step: 1, value: 1 }] }, { kind: "progress", step: 5, paused: true }]);
  check("117: classification: plain progress (also a paused heartbeat) -> prog:, any state / resumed_from_step / released / exited / end_reason item and events -> evt:",
    r.statusCode === 200 && r.payload.buffered === 9 && JSON.stringify(parsed(P).map((x) => x.step)) === "[1,5]" && parsed(E).length === 6 && parsed(M).length === 1,
    `prog ${JSON.stringify(parsed(P).map((x) => x.step))} evt ${parsed(E).length} met ${parsed(M).length}`);
  // coalescing never evicts events or state items, however much progress comes after them
  clearJob(H);
  for (let i = 0; i < 40; i++) {
    const items = Array.from({ length: 19 }, (_, j) => ({ kind: "progress", step: i * 19 + j }));
    items.push(i % 4 === 0 ? { kind: "event", msg: "ev" + i } : { kind: "progress", step: -i, state: "running" });
    await post(TOK, items);
  }
  check("117: 760 progress reports -> prog: holds only the newest 50; all 40 events/state items kept in evt:",
    parsed(P).length === 50 && parsed(P).at(-1).step === 759 && parsed(E).length === 40, `prog ${parsed(P).length} evt ${parsed(E).length}`);
  r = await D({ jobs: [H], max_bytes: 4000000, start: 0 });
  const it = r.payload.items[H] || [];
  check("117: drain merges the three lists oldest first by seq; read[h] = {p, m, e, ps, ms, es}",
    it.length === 90 && it.every((x, i) => !i || x.seq > it[i - 1].seq) && r.payload.read[H].p === 50 && r.payload.read[H].e === 40 &&
    r.payload.read[H].m === 0 && ["ps", "ms", "es"].every((k) => typeof r.payload.read[H][k] === "number"),
    `items ${it.length} read ${JSON.stringify(r.payload.read[H])}`);
  await post(TOK, [{ kind: "event", msg: "after-read" }, { kind: "progress", step: 9999 }]);
  r = await D({ ack: r.payload.read });
  check("117: ack echoing read[h] removes exactly what was read from each list; items appended meanwhile stay",
    JSON.stringify(parsed(P).map((x) => x.step)) === "[9999]" && JSON.stringify(parsed(E).map((x) => x.msg)) === '["after-read"]' && r.payload.acked?.[H]?.e === 40,
    `prog ${JSON.stringify(parsed(P).map((x) => x.step))} evt ${JSON.stringify(parsed(E).map((x) => x.msg))} ${JSON.stringify(r.payload.acked)}`);
  // a job holding only events: found by the idle pre-check, drained, and an ack of only `e` works
  clearJob(H);
  await post(TOK, [{ kind: "event", msg: "only" }]);
  r = await D({ jobs: [H], max_bytes: 2000000, start: 0 });
  check("117: a job with only events is drained (the idle pre-check looks at evt: too)", (r.payload.items[H] || []).length === 1, JSON.stringify(r.payload).slice(0, 200));
  r = await D({ ack: { [H]: { e: r.payload.read?.[H]?.e, es: r.payload.read?.[H]?.es } } });
  check("117: an ack holding only e removes the events", !store.has(E) && r.payload.acked?.[H]?.e === 1, JSON.stringify(r.payload));
  // an ack that names e but no limit (es) uses the mark the last read left, including an older two-field mark
  clearJob(H);
  await post(TOK, [{ kind: "event", msg: "m1" }, { kind: "progress", step: 1 }]);
  r = await D({ jobs: [H], max_bytes: 2000000 });
  await post(TOK, [{ kind: "event", msg: "m2" }]);
  await D({ ack: { [H]: { p: 1, e: 5 } } });
  check("117: an ack without seqs is bounded by the read mark (the event appended after the read stays)",
    JSON.stringify(parsed(E).map((x) => x.msg)) === '["m2"]' && !store.has(P), JSON.stringify(parsed(E)));
  clearJob(H);
  await post(TOK, [{ kind: "progress", step: 1 }]);
  const hi = parsed(P)[0].seq;
  store.set(`mark:${H}`, `${hi} 0`);                  // a mark left by the relay before this change
  await post(TOK, [{ kind: "progress", step: 2 }]);
  await D({ ack: { [H]: { p: 5 } } });
  check("117: an older two-field mark still bounds an ack", JSON.stringify(parsed(P).map((x) => x.step)) === "[2]", JSON.stringify(parsed(P)));
  // the events cap: never evicted; refused with 429 + the refused indices; progress and metrics still stored
  clearJob(H);
  const cap = KV.EVT_CAP;
  for (let i = 0; i < cap; i += 20) await post(TOK, Array.from({ length: Math.min(20, cap - i) }, (_, j) => ({ kind: "event", msg: "e" + (i + j) })));
  check("117: evt: holds exactly EVT_CAP events, the first one still there", parsed(E).length === cap && parsed(E)[0].msg === "e0", `${parsed(E).length}`);
  r = await post(TOK, [{ kind: "progress", step: 1 }, { kind: "progress", step: 2, state: "finished" }, { kind: "event", msg: "over" },
                       { kind: "metrics", metrics: [{ name: "a", step: 1, value: 1 }] }]);
  check("117: over the cap -> 429 {error: 'events buffer full', buffered, refused: [indices], control}; plain progress and metrics still stored",
    r.statusCode === 429 && r.payload.error === "events buffer full" && r.payload.buffered === 2 && JSON.stringify(r.payload.refused) === "[1,2]" &&
    r.payload.control?.desired === "running" && parsed(E).length === cap && parsed(E)[0].msg === "e0" && parsed(P).length === 1 && parsed(M).length === 1,
    `status ${r.statusCode} ${JSON.stringify(r.payload).slice(0, 200)} evt ${parsed(E).length}`);
  r = await D({ jobs: [H], max_bytes: 4000000 }); await D({ ack: r.payload.read });
  r = await post(TOK, [{ kind: "event", msg: "room again" }]);
  check("117: after a drain + ack, events are accepted again", r.statusCode === 200 && r.payload.buffered === 1 && parsed(E).at(-1).msg === "room again", `status ${r.statusCode}`);
  // items left in prog: by the relay before this change (events and state items mixed in) are never coalesced away
  clearJob(H);
  store.set(P, ['{"seq":5,"kind":"event","msg":"legacy ev","received_at":1}', '{"seq":6,"kind":"progress","step":1,"state":"paused","received_at":1}']);
  store.set(`seq:${H}`, "6");
  for (let i = 0; i < 5; i++) await post(TOK, Array.from({ length: 20 }, (_, j) => ({ kind: "progress", step: 100 + i * 20 + j })));
  const pl2 = parsed(P);
  check("117: a legacy event/state item at the head of prog: is not dropped by coalescing (the list may exceed 50 until the old 300 cap)",
    pl2[0].msg === "legacy ev" && pl2[1].state === "paused" && pl2.length === 102, `len ${pl2.length} head ${JSON.stringify(pl2[0])}`);
  r = await D({ jobs: [H] });
  check("117: legacy drain (old coordinator) returns and deletes all three lists", r.payload.items[H].length === 102 && !store.has(P) && !store.has(E) && !store.has(M),
    `${r.payload.items[H]?.length}`);
  clearJob(H);
}
// N1 (FIX_PLAN_6): the control doc's min_restore_step (an int, or null) reaches the job unchanged through both
// routes that answer with the control (GET control, POST progress)
{
  const N1 = "N1TOKEN_" + "n".repeat(24);
  const hdr = { authorization: "Bearer " + N1 };
  for (const v of [1234, null]) {
    store.set(`ctl:${sha(N1)}`, JSON.stringify({ desired: "running", state: "running", min_restore_step: v, accept_older: v === null }));
    r = await run(hControl, "GET", "/api/job/control", { headers: hdr });
    const r2 = await run(hProgress, "POST", "/api/job/progress", { headers: hdr, body: { items: [{ kind: "progress", step: 1 }] } });
    check(`N1: min_restore_step ${v} passes through GET control and POST progress`,
      r.statusCode === 200 && r.payload.min_restore_step === v && "min_restore_step" in r.payload &&
      r2.statusCode === 200 && r2.payload.control.min_restore_step === v, `status ${r.statusCode}/${r2.statusCode}`);
  }
  // item 146: the relay takes at most 20 items per request (client.py pages its events to stay within it)
  const items = [{ kind: "progress", step: 2 }].concat(Array.from({ length: 26 }, (_, i) => ({ kind: "event", msg: "e" + i })));
  r = await run(hProgress, "POST", "/api/job/progress", { headers: hdr, body: { items } });
  check("146: a request with 27 items stores 20 and says so (buffered 20)", r.statusCode === 200 && r.payload.buffered === 20, `buffered ${r.payload && r.payload.buffered}`);
  clearJob(sha(N1)); store.delete(`ctl:${sha(N1)}`);
}
}
console.log(bad ? `FAILED (${bad})` : "ALL PASS");
// --serve: after the checks, serve the relay routes over HTTP on 127.0.0.1 (same in-memory Upstash fake), so
// real client.py processes (an older one and the current one) can be run against this relay. Prints
// "SERVING <port>". Test-only extra route: POST /__seed {token, doc} stores a control doc for that token.
if (process.argv.includes("--serve") || process.argv.includes("--serve-only")) {
  const http = await import("node:http");
  const routes = [["GET", /^\/api\/control\/([^/?]+)$/, control], ["POST", /^\/api\/progress\/([^/?]+)$/, progress],
                  ["GET", /^\/api\/job\/control$/, hControl], ["POST", /^\/api\/job\/progress$/, hProgress],
                  ["POST", /^\/api\/progress-drain$/, drain]];
  const srv = http.createServer(async (rq, rs) => {
    let raw = ""; for await (const c of rq) raw += c;
    const path = rq.url.split("?")[0];
    const send = (code, body) => { rs.writeHead(code, { "Content-Type": typeof body === "string" ? "text/plain" : "application/json" });
                                   rs.end(typeof body === "string" ? body : JSON.stringify(body)); };
    if (rq.method === "POST" && path === "/__seed") {
      const b = JSON.parse(raw || "{}"); store.set(`ctl:${sha(b.token)}`, JSON.stringify(b.doc)); return send(200, { ok: true });
    }
    for (const [m, re, h] of routes) {
      const hit = re.exec(path);
      if (!hit || !h) continue;
      let body; try { body = raw ? JSON.parse(raw) : undefined; } catch { return send(400, { error: "bad json" }); }
      const req = { method: rq.method, url: rq.url, query: hit[1] ? { token: decodeURIComponent(hit[1]) } : {}, body, headers: rq.headers };
      const res = { statusCode: 200, headers: {}, setHeader(k, v) { this.headers[k] = v; }, status(c) { this.statusCode = c; return this; },
                    json(o) { send(this.statusCode, o); return this; }, send(o) { send(this.statusCode, o); return this; } };
      try { await h(req, res); } catch (e) { send(500, { error: String(e) }); }
      return;
    }
    send(404, "The page could not be found\n\nNOT_FOUND\n");
  });
  srv.listen(0, "127.0.0.1", () => console.log("SERVING " + srv.address().port));
} else {
  process.exit(bad ? 1 : 0);
}
