// "Browser is already in use for ..., use --isolated": two MCP servers with a browser at once, in one folder and in two.
//   npm install @playwright/mcp chrome-devtools-mcp && node bench/messages/browser-profile.mjs     (needs Chrome; HOME is a throwaway folder)
import { spawn, execSync } from 'node:child_process'
import fs from 'node:fs'
import http from 'node:http'
import os from 'node:os'
import path from 'node:path'

const top = fs.mkdtempSync(path.join(os.tmpdir(), 'profile-')), modules = path.resolve('node_modules')
const env = { ...process.env, HOME: path.join(top, 'home') }
fs.mkdirSync(env.HOME)
delete env.XDG_CACHE_HOME
const folder = n => { const d = path.join(top, n); fs.mkdirSync(d, { recursive: true }); return d }
const sleep = s => new Promise(r => setTimeout(r, s * 1000))
const sh = c => { try { return execSync(c, { encoding: 'utf8', env }).trim() } catch (e) { return 'failed: ' + String(e.stderr || e.message).trim() } }
const all = []

const site = http.createServer((q, r) => {
  if (q.url === '/login') r.setHeader('Set-Cookie', 'who=ada; Max-Age=3600; Path=/')
  r.setHeader('Content-Type', 'text/html'); r.end(`<title>t</title><h1>cookie: ${q.headers.cookie || 'none'}</h1>`)
})
await new Promise(r => site.listen(0, '127.0.0.1', r))
const url = `http://127.0.0.1:${site.address().port}/`

class Server {
  constructor(kind, cwd, ...args) {
    const file = kind === 'playwright' ? '@playwright/mcp/cli.js' : 'chrome-devtools-mcp/' + JSON.parse(fs.readFileSync(path.join(modules, 'chrome-devtools-mcp/package.json'))).bin['chrome-devtools-mcp']
    this.kind = kind; this.waiting = new Map(); this.id = 0
    this.p = spawn('node', [path.join(modules, file), '--headless', ...args], { cwd, env, stdio: ['pipe', 'pipe', 'ignore'] })
    all.push(this.p)
    let rest = ''
    this.p.stdout.on('data', d => { rest += d; let i; while ((i = rest.indexOf('\n')) >= 0) { const l = rest.slice(0, i); rest = rest.slice(i + 1); try { const m = JSON.parse(l); this.waiting.get(m.id)?.(m) } catch {} } })
  }
  ask(method, params) {
    const id = ++this.id
    this.p.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
    return Promise.race([new Promise(r => this.waiting.set(id, r)), sleep(60).then(() => ({ error: { message: 'no answer in 60 s' } }))])
  }
  async start() {
    await this.ask('initialize', { protocolVersion: '2025-06-18', capabilities: {}, clientInfo: { name: 'trial', version: '1' } })
    this.p.stdin.write('{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
    return this
  }
  async go(where = '') {
    const t = Date.now()
    let page = {}
    if (this.kind === 'devtools') {        // its tools want the number of a tab
      const l = await this.ask('tools/call', { name: 'list_pages', arguments: {} }), text = l.error?.message || l.result.content.map(c => c.text).join(' ')
      if (l.error || l.result.isError || !/^\s*\d+:/m.test(text)) return `${((Date.now() - t) / 1000).toFixed(1)} s: ${text.replaceAll(top, '').replace(/\s+/g, ' ').slice(0, 330)}`
      page = { pageId: Number(text.match(/^\s*(\d+):/m)[1]) }
    }
    let m = await this.ask('tools/call', { name: this.kind === 'playwright' ? 'browser_navigate' : 'navigate_page', arguments: this.kind === 'playwright' ? { url: url + where } : { url: url + where, type: 'url', ...page } })
    let text = m.error?.message || m.result.content.map(c => c.text).join(' ')
    if (!m.error && !m.result.isError) {
      m = await this.ask('tools/call', { name: this.kind === 'playwright' ? 'browser_snapshot' : 'take_snapshot', arguments: page })
      text = (m.result?.content || []).map(c => c.text).join(' ').match(/cookie: [\w=]+/)?.[0] || text
    }
    return `${((Date.now() - t) / 1000).toFixed(1)} s: ${text.replaceAll(top, '').replace(/\s+/g, ' ').slice(0, 330)}`
  }
  close() { return this.ask('tools/call', { name: 'browser_close', arguments: {} }) }
  end(signal) { return new Promise(r => { this.p.once('exit', r); signal ? this.p.kill(signal) : this.p.stdin.end(); setTimeout(r, 15000) }) }
}
const chromes = () => sh(`ps -Awwo pid,ppid,args | grep -- '--user-data-dir=${top}' | grep -v 'type=' | grep -v grep | awk '{print $1, "parent", $2}'`) || 'none'
const locks = () => sh(`cd ${env.HOME}; for f in $(find . -name SingletonLock); do echo "$f -> $(readlink $f)"; done`)
const say = (...a) => console.log(...a)

say(os.platform(), os.release(), process.version, sh('google-chrome --version'), ...['@playwright/mcp', 'chrome-devtools-mcp'].map(m => m + ' ' + JSON.parse(fs.readFileSync(path.join(modules, m, 'package.json'))).version))
for (const kind of ['playwright', 'devtools']) {
  say('\n# ' + kind)
  const one = folder(kind + '-one'), two = folder(kind + '-two')
  let a = await new Server(kind, one).start(), b = await new Server(kind, one).start()
  say('same folder, first opens and logs in:', await a.go('login'))
  say('same folder, second:', await b.go()); say('holder:', locks()); say('browsers:', chromes())
  const c = await new Server(kind, two).start()
  say('other folder:', await c.go()); say('holders:', locks()); await c.end()
  if (kind === 'playwright') { await a.close(); say('second, after browser_close in the first:', await b.go()); await b.close(); say('first again:', await a.go()) }
  await a.end(); say('second, after the first server ended:', await b.go()); await b.end()
  say('browsers left:', chromes())
  a = await new Server(kind, one).start(); say('first:', await a.go('login')); await a.end('SIGKILL'); await sleep(3)
  say('first server killed with -9; browsers left:', chromes(), 'holder:', locks())
  b = await new Server(kind, one).start(); say('second then:', await b.go()); await b.end()
  a = await new Server(kind, one, '--isolated').start(); b = await new Server(kind, one, '--isolated').start()
  say('--isolated, first logs in:', await a.go('login')); say('--isolated, second:', await b.go())
  say('processes and MB for two browsers:', sh(`ps -Awwo rss,args | grep -i '[c]hrome' | awk '{n++; s+=$1} END {print n, int(s/1024)}'`))
  await a.end(); await b.end()
  a = await new Server(kind, one, '--user-data-dir=' + folder('own-a')).start(); b = await new Server(kind, one, '--user-data-dir=' + folder('own-b')).start()
  say('own --user-data-dir:', await a.go('login'), '|', await b.go()); await a.end(); await b.end()
}
{
  say('\n# playwright --isolated with --storage-state')
  const state = path.join(top, 'state.json')
  fs.writeFileSync(state, JSON.stringify({ cookies: [{ name: 'who', value: 'ada', domain: '127.0.0.1', path: '/', expires: -1, httpOnly: false, secure: false, sameSite: 'Lax' }], origins: [] }))
  const s = await Promise.all([1, 2].map(() => new Server('playwright', folder('st'), '--isolated', '--storage-state=' + state).start()))
  for (const x of s) say(await x.go()); for (const x of s) await x.end()
}
for (const p of all) p.exitCode === null && p.signalCode === null && p.kill('SIGKILL')
site.close(); process.exit(0)
