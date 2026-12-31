// "connect EADDRNOTAVAIL" / "Can't assign requested address": how many connections use up the local ports, and how long that lasts.
// It takes the ports of the whole computer for up to a minute, so run it on a machine where nobody works, such as a GitHub runner:
//   I_MAY_USE_ALL_PORTS_HERE=1 node bench/messages/local-ports.mjs
import http from 'node:http'
import { exec } from 'node:child_process'
import os from 'node:os'

if (process.env.I_MAY_USE_ALL_PORTS_HERE !== '1') { console.log('Read the first lines.'); process.exit(2) }
const sh = c => new Promise(r => exec(c, { encoding: 'utf8', maxBuffer: 1e9, timeout: 20000 }, (e, o, x) => r((o + x).trim() || (e ? 'failed: ' + e.message : ''))))
const waiting = async () => Number(await sh('netstat -an | grep -c TIME_WAIT || true'))
const sleep = s => new Promise(r => setTimeout(r, s * 1000))
const mac = os.platform() === 'darwin'
const out = (name, value) => console.log(name + ': ' + (typeof value === 'string' ? value : JSON.stringify(value)))
const listen = (host = '127.0.0.1') => new Promise((ok, no) => { const s = http.createServer((q, r) => r.end('ok')); s.once('error', no); s.listen(0, host, () => ok(s)) })
const get = (port, agent) => new Promise((ok, no) => http.get({ host: '127.0.0.1', port, agent }, r => { r.resume(); r.on('end', ok); r.on('error', no) }).on('error', no))
async function drained() { const t = Date.now(); while (await waiting() > 200 && Date.now() - t < 150e3) await sleep(1); return Math.round((Date.now() - t) / 1000) }

out('system', `${os.platform()} ${os.release()}, Node ${process.version}, ${await sh(mac ? 'sw_vers -productVersion' : '. /etc/os-release; echo $PRETTY_NAME')}`)
out('settings', await sh(mac ? 'sysctl net.inet.ip.portrange.first net.inet.ip.portrange.last net.inet.tcp.msl' : 'sysctl net.ipv4.ip_local_port_range net.ipv4.tcp_tw_reuse net.ipv4.tcp_fin_timeout'))

async function until(limit, one) {        // 50 at a time, for at most 40 seconds
  let done = 0, failed = 0, first = null, t = Date.now()
  const errors = {}
  while (done + failed < limit && Date.now() - t < 40e3) await Promise.all(Array.from({ length: 50 }, () => one().then(() => done++, e => { first ??= done; failed++; const m = e.message.replace(/:\d+/g, ':PORT'); errors[m] = (errors[m] || 0) + 1 })))
  return { done, failed, first_failure_after: first, errors, seconds: (Date.now() - t) / 1000, time_wait: await waiting() }
}
const once = new http.Agent({ keepAlive: false })
const s = await listen()
const port = s.address().port
const fresh = host => async () => { const x = await listen(host); try { await get(x.address().port, once) } finally { await new Promise(r => x.close(r)) } }

const cases = {
  'one server, a new connection for each request': [80000, () => get(port, once)],
  'a new server and connection for each request': [80000, fresh()],
  'the same a second time': [80000, fresh()],
  'the same, a failed request tried again after 0.1 s, up to 5 times': [80000, async () => { for (let i = 0; ; i++) try { return await fresh()() } catch (e) { if (i === 5) throw e; await sleep(0.1) } }],
  'the same, server on all addresses, as app.listen(0) does': [80000, fresh('::')],
  'one server, connections kept': [80000, (a => () => get(port, a))(new http.Agent({ keepAlive: true, maxSockets: 50 }))],
  'one server, fetch': [80000, () => fetch(`http://127.0.0.1:${port}/`).then(r => r.text())],
}
for (const [name, [limit, one]] of Object.entries(cases)) {
  const r = await until(limit, one)
  out(name, r)
  if (r.failed) {
    out('  a new server on port 0 now', await listen().then(x => { x.close(); return 'works' }, e => e.message))
    out('  the same request again now', await one().then(() => 'works', e => e.message))
    out('  python connects now', await sh(`python3 -c "import socket; socket.create_connection(('127.0.0.1', ${port})); print('works')" 2>&1 | tail -1`))
    out('  curl now', await sh(`curl -sS http://127.0.0.1:${port}/ 2>&1`))
    out('  sockets by state', await sh(mac ? "netstat -an -p tcp | awk 'NR>2 {print $6}' | sort | uniq -c" : 'ss -s'))
    const t = Date.now(); let ok = false
    while (!ok && Date.now() - t < 120e3) { ok = await one().then(() => true, () => false); if (!ok) await sleep(1) }
    out('  seconds until it works again', Math.round((Date.now() - t) / 1000))
  }
  out('  seconds until fewer than 200 are left', await drained())
}

// the other reason for the same message: an address that this computer doesn't have
out('listen on an address of another computer', await listen('192.0.2.1').then(() => 'works', e => e.message))
s.close()

const { default: supertest } = await import('supertest').catch(() => ({ default: null }))
if (supertest) {
  const app = (q, r) => r.end('ok'), server = await listen()
  for (const [name, target] of [['supertest(app)', app], ['supertest(server that listens)', server], ['supertest.agent(server that listens)', null], ['supertest(server that listens) with .agent(keepAlive agent)', 'keep']]) {
    await drained()
    const before = await waiting(), agent = supertest.agent(server), kept = new http.Agent({ keepAlive: true })
    const get = () => target === 'keep' ? supertest(server).get('/').agent(kept) : target ? supertest(target).get('/') : agent.get('/')
    for (let i = 0; i < 500; i++) await get().expect(200)
    kept.destroy()
    out(`${name}, 500 requests, new TIME_WAIT`, await waiting() - before)
  }
  server.close()
}
process.exit(0)
