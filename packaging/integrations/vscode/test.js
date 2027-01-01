// node --test test.js      No VS Code and no loadcap needed: both are made up here.
const assert = require('node:assert')
const fs = require('node:fs')
const http = require('node:http')
const Module = require('node:module')
const os = require('node:os')
const path = require('node:path')
const test = require('node:test')

const seen = { commands: {}, said: [], opened: [], typed: [], pick: null, port: 0, answer: undefined }
const item = { show() {} }
const nothing = { dispose() {} }
const vscode = {
  StatusBarAlignment: { Left: 1 }, QuickPickItemKind: { Separator: -1 }, ThemeIcon: class { constructor(id) { this.id = id } },
  Uri: { parse: (s) => s },
  env: { shell: '/bin/zsh', openExternal: async (uri) => { seen.opened.push(uri) } },
  commands: { registerCommand: (name, does) => { seen.commands[name] = does; return nothing },
    executeCommand: async () => {} },
  workspace: { workspaceFolders: undefined, getConfiguration: () => ({ get: () => seen.port }), onDidChangeConfiguration: () => nothing },
  window: {
    state: { focused: true }, onDidChangeWindowState: (does) => { seen.turned = does; return nothing }, createStatusBarItem: () => item,
    showInformationMessage: async (m) => { seen.said.push(m); return seen.answer }, showWarningMessage: (m) => { seen.said.push(m) },
    createTerminal: ({ cwd }) => ({ shellIntegration: {}, show() {}, sendText: (line, enter) => { seen.typed.push({ line, enter, cwd }) } }),
    createQuickPick() {
      const on = {}, set = (name) => (does) => { on[name] = does }
      seen.pick = { selectedItems: [], on, onDidTriggerItemButton: set('button'), onDidAccept: set('accept'), onDidHide: set('hide'),
        show() { seen.shown() }, hide() { on.hide() }, dispose() {} }
      return seen.pick
    },
  },
}
const load = Module._load
Module._load = (name, ...rest) => name === 'vscode' ? vscode : load(name, ...rest)
const { activate, words, jobs, firstLine, build, LATE } = require('./extension.js')

const IDLE = { running: 0, paused: 0, waiting: [], cores: [0, 18], ram_gb: [0, 56] }
const STATE = {
  queue: [{ job_id: 'j_1', position: 2, reason: 'waiting' }, { job_id: 'j_2', position: 1, reason: 'waiting for CPU cores' },
    { job_id: null, backend: 'mac', session_name: 'a script', position: 3, reason: 'waiting for its turn' }],
  jobs: [{ id: 'j_1', label: 'late', backend: 'mac', state: 'running', desired: 'running' },
    { id: 'j_2', label: 'next', backend: 'mac', state: 'running', desired: 'running' },
    { id: 'j_3', label: 'build', backend: 'mac', state: 'running', desired: 'running' },
    { id: 'j_4', label: 'held', backend: 'mac', state: 'paused', desired: 'paused' },
    { id: 'j_5', label: 'over', backend: 'mac', state: 'finished', desired: 'running' },
    { id: 'j_7', label: 'ended', backend: 'mac', state: 'paused', desired: 'paused', exited: 1 },
    { id: 'j_8', label: 'lost', backend: 'mac', state: 'needs_relaunch', desired: 'running' },
    { id: 'j_6', label: 'cloud', backend: 'colab', state: 'running', desired: 'running' }],
}

test('a package.json without end stops nothing', () => {
  const top = fs.mkdtempSync(path.join(os.tmpdir(), 'loadcap-vscode-')), file = path.join(top, 'package.json')
  const text = JSON.stringify({ scripts: { build: 'x' } })
  fs.writeFileSync(file, text)
  assert.equal(build(top), 'npm run build')
  fs.writeFileSync(file, text + ' '.repeat(1 << 20))        // (stands for a link to /dev/zero, which would take all memory)
  assert.equal(build(top), undefined)
})

test('the words, and whether this project waits', () => {
  const top = fs.mkdtempSync(path.join(os.tmpdir(), 'loadcap-vscode-'))
  for (const d of ['shop/web', 'shop-2', '..shop']) fs.mkdirSync(path.join(top, d), { recursive: true })
  const at = (position, d) => ({ position, cwd: d && path.join(top, d) })
  const say = (waiting, ...open) => words({ ...IDLE, waiting }, open.map((d) => path.join(top, d)))
  assert.equal(words(IDLE, []), 'loadcap idle')
  assert.equal(words({ ...IDLE, running: 2, paused: 1 }, []), 'loadcap 2 running, 1 paused')
  assert.equal(say([at(3, 'shop'), at(2, 'shop/web'), at(1, 'shop-2')], 'shop'), 'loadcap 3 waiting (this project: no. 2)')
  assert.equal(say([at(1, 'shop-2'), at(null, null)], 'shop'), 'loadcap 2 waiting')
  assert.equal(say([at(1, '..shop')], '.'), 'loadcap 1 waiting (this project: no. 1)')
  assert.equal(say([at(1, 'gone')], 'shop', 'gone'), 'loadcap 1 waiting (this project: no. 1)')
  fs.rmSync(top, { recursive: true })
})

test('the menu has this computer\'s jobs: those that run first, then the queue in its order', () => {
  assert.deepEqual(jobs(STATE).map((j) => [j.label, j.description, j.detail, j.route]), [
    ['$(play) build', 'running', undefined, '/jobs/j_3/pause'],
    ['$(debug-pause) held', 'paused', undefined, '/jobs/j_4/resume'],
    ['$(debug-stop) ended', 'stopped', undefined, '/jobs/j_7/resume'],
    ['$(debug-stop) lost', 'stopped', undefined, '/jobs/j_8/resume'],
    ['$(clock) next', 'no. 1 in the queue', 'waiting for CPU cores', '/jobs/j_2/pause'],
    ['$(clock) late', 'no. 2 in the queue', undefined, '/jobs/j_1/pause'],
    ['$(clock) a script', 'no. 3 in the queue', 'waiting for its turn', undefined]])
})

/** A computer with these programs in PATH, and these where installers put them later. */
function computer(t, inPath, late = []) {
  const top = fs.mkdtempSync(path.join(os.tmpdir(), 'loadcap-vscode-'))
  const before = [process.env.PATH, [...LATE], vscode.env.shell]
  for (const [dir, names] of [['bin', inPath], ['late', late]]) {
    fs.mkdirSync(path.join(top, dir))
    for (const name of names) fs.writeFileSync(path.join(top, dir, process.platform === 'win32' ? `${name}.exe` : name), '')
  }
  process.env.PATH = path.join(top, 'bin')
  LATE.splice(0, LATE.length, path.join(top, 'late'))
  t.after(() => {
    process.env.PATH = before[0]
    LATE.splice(0, LATE.length, ...before[1])
    vscode.env.shell = before[2]
    fs.rmSync(top, { recursive: true })
  })
  return top
}
const GIT = 'git+https://github.com/Ibrahem-al/loadcap'

test('the line that installs loadcap with what is here, and then shows one job waiting', (t) => {
  const top = computer(t, ['brew', 'uv', 'pipx', 'git'])
  for (const name of ['UV_TOOL_BIN_DIR', 'PIPX_BIN_DIR']) delete process.env[name]
  assert.equal(firstLine('darwin'), 'brew install ibrahem-al/tap/loadcap && loadcap start && loadcap doctor')
  const file = path.join(top, 'late', process.platform === 'win32' ? 'loadcap.exe' : 'loadcap')         // where uv puts it isn't in PATH
  assert.equal(firstLine('linux'), `uv tool install ${GIT} && '${file}' start && '${file}' doctor`)
  process.env.PATH += path.delimiter + LATE[0]
  assert.equal(firstLine('linux'), `uv tool install ${GIT} && loadcap start && loadcap doctor`)
  vscode.env.shell = 'C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'
  assert.equal(firstLine('win32'), `uv tool install ${GIT}; loadcap start; loadcap doctor`)
})

test('no installer, or no Git for it', (t) => {
  computer(t, ['uv', 'pipx'])
  for (const system of ['darwin', 'linux', 'win32']) assert.equal(firstLine(system), undefined)
})

test('a loadcap that the terminal would not find is called by its path, in the quotes of its shell', (t) => {
  const file = path.join(computer(t, ['brew'], ['loadcap']), 'late', process.platform === 'win32' ? 'loadcap.exe' : 'loadcap')
  assert.equal(firstLine(), `'${file}' start && '${file}' doctor`)
  vscode.env.shell = 'C:\\Program Files\\PowerShell\\7\\pwsh.exe'
  assert.equal(firstLine(), `& '${file}' start && & '${file}' doctor`)
  vscode.env.shell = 'C:\\Windows\\System32\\cmd.exe'
  assert.equal(firstLine(), `"${file}" start && "${file}" doctor`)
})

test('what builds a project', (t) => {
  const top = computer(t, [])
  const say = (files) => {
    const folder = fs.mkdtempSync(path.join(top, 'p-'))
    for (const [name, text] of Object.entries(files)) fs.writeFileSync(path.join(folder, name), text)
    return build(folder)
  }
  assert.equal(say({ 'package.json': '{"scripts": {"build": "x; rm -rf /", "test": "y"}}' }), 'npm run build')
  assert.equal(say({ 'package.json': '{"scripts": {"test": "y"}}', 'pnpm-lock.yaml': '' }), 'pnpm run test')
  assert.equal(say({ 'package.json': '{"scripts": {"start": "y"}}', 'Cargo.toml': '' }), 'cargo build')
  assert.equal(say({ 'package.json': 'null', gradlew: '' }), './gradlew build')
  assert.equal(say({ mvnw: '', 'pom.xml': '' }), './mvnw package')
  assert.equal(say({ mvnw: '', 'pom.xml': '', 'package.json': '{"scripts": {"start": "y"}}' }), './mvnw package')
  assert.equal(say({ mvnw: '', 'pom.xml': '', gradlew: '' }), './gradlew build')
  assert.equal(say({ 'pom.xml': '' }), 'mvn package')
  for (const shell of ['C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe',
    'C:\\Windows\\System32\\cmd.exe', 'C:\\Program Files\\PowerShell\\7\\pwsh.exe']) {
    vscode.env.shell = shell
    assert.equal(say({ mvnw: '', 'pom.xml': '' }), '.\\mvnw package')
    assert.equal(say({ 'pom.xml': '' }), 'mvn package')
    assert.equal(say({ mvnw: '', 'pom.xml': '', gradlew: '' }), '.\\gradlew build')
  }
  vscode.env.shell = '/bin/zsh'
  assert.equal(say({ 'README.md': '' }), undefined)
  assert.equal(build(path.join(top, 'gone')), undefined)
})

test('a package uses the nearest lock file inside its Git repository', (t) => {
  const top = computer(t, [])
  const put = (dir, name, contents = '') => fs.writeFileSync(path.join(dir, name), contents)
  put(top, 'yarn.lock') // Outside both repositories.
  for (const kind of ['repository', 'worktree']) {
    const root = path.join(top, kind), packages = path.join(root, 'packages'), web = path.join(packages, 'web')
    fs.mkdirSync(web, { recursive: true })
    if (kind === 'repository') fs.mkdirSync(path.join(root, '.git'))
    else put(root, '.git', 'gitdir: elsewhere')
    put(root, 'package.json', '{"scripts":{"build":"x"}}')
    put(web, 'package.json', '{"scripts":{"test":"y"}}')
    assert.equal(build(web), 'npm run test')
    put(root, 'pnpm-lock.yaml')
    assert.equal(build(web), 'pnpm run test')
    put(packages, 'yarn.lock')
    assert.equal(build(web), 'yarn run test')
    put(web, 'package-lock.json')
    assert.equal(build(web), 'npm run test')
    fs.unlinkSync(path.join(web, 'package-lock.json'))
    for (const lock of ['bun.lock', 'bun.lockb']) {
      put(web, lock)
      assert.equal(build(web), 'bun run test')
      fs.unlinkSync(path.join(web, lock))
    }
    put(web, 'package.json', '{}')
    assert.equal(build(web), undefined)
  }
})

test('a lock file left in the home folder says nothing about a project below it', (t) => {
  const top = computer(t, []), app = path.join(top, 'code', 'app')
  t.mock.method(os, 'homedir', () => top)
  fs.mkdirSync(app, { recursive: true })
  fs.writeFileSync(path.join(top, 'yarn.lock'), '')
  fs.writeFileSync(path.join(app, 'package.json'), '{"scripts":{"build":"x"}}')
  assert.equal(build(app), 'npm run build')
  fs.writeFileSync(path.join(top, 'code', 'pnpm-lock.yaml'), '')
  assert.equal(build(app), 'pnpm run build')
})

test('it looks every 5 s, in a window behind others every 30 s, and at once when that comes to the front', async (t) => {
  const waits = [], { state } = vscode.window
  t.after(() => { state.focused = true })
  t.mock.method(globalThis, 'setTimeout', (does, ms) => { waits.push(ms) })
  seen.port = 1
  state.focused = false
  const context = { subscriptions: [], extension: { id: 'ibrahem-al.loadcap' } }
  await activate(context)
  state.focused = true
  seen.turned({ focused: true })
  for (const end = Date.now() + 3000; waits.length < 2 && Date.now() < end;) await new Promise(setImmediate)
  for (const s of context.subscriptions) s.dispose && s.dispose()
  assert.deepEqual(waits, [30000, 5000])
})

test('from a click to loadcap and back', async (t) => {
  const top = computer(t, ['brew', 'uv', 'git'])
  const asked = []
  const answers = { 'GET /line': [200, { ...IDLE, running: 1 }], 'GET /state': [200, STATE],
    'POST /pause-all': [200, { ok: true, jobs: 1, direct: 2 }], 'POST /jobs/j_4/resume': [409, { error: 'the job has finished' }] }
  const server = http.createServer((req, res) => {
    asked.push(`${req.method} ${req.url}`)
    assert.equal(req.headers.origin, undefined)
    const [status, doc] = answers[`${req.method} ${req.url}`]
    res.writeHead(status).end(typeof doc === 'string' ? doc : JSON.stringify(doc))
  })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  seen.port = server.address().port
  const context = { subscriptions: [], extension: { id: 'ibrahem-al.loadcap' } }
  const run = (name) => seen.commands[`loadcap.${name}`]()
  const open = async () => {
    const shown = new Promise((resolve) => { seen.shown = resolve })
    const over = run('menu')
    await shown
    await new Promise(setImmediate)
    return [seen.pick, over]
  }
  try {
    await activate(context)
    assert.equal(item.text, 'loadcap 1 running')
    assert.deepEqual(asked, ['GET /line'])
    await run('pauseAll')
    assert.equal(seen.said.pop(), 'loadcap: 1 job paused. 2 running without the queue go on.')
    await run('dashboard')
    assert.deepEqual(seen.opened, [`http://127.0.0.1:${seen.port}/`])

    let [pick, over] = await open()             // the button: the error of loadcap reaches the user
    pick.on.button({ item: pick.items.find((i) => i.label.endsWith('held')) })
    await over
    assert.equal(seen.said.pop(), 'loadcap: the job has finished')
    ;[pick, over] = await open()                // Enter on a job changes nothing and leaves the menu open
    asked.length = 0
    pick.selectedItems = [pick.items[0]]
    pick.on.accept()
    pick.hide()
    await over
    assert.deepEqual(asked.filter((a) => a.startsWith('POST')), [])

    const says = async (status, doc) => {
      answers['GET /line'] = [status, doc]
      for (const s of context.subscriptions) s.dispose && s.dispose()
      context.subscriptions = []
      await activate(context)
      return item.text
    }
    assert.equal(await says(404, { detail: 'Not Found' }), 'loadcap needs a restart')
    assert.equal(await says(200, '<html>'), "loadcap doesn't answer")
    assert.equal(await says(200, { hello: 1 }), "loadcap doesn't answer")
    server.close()
    server.closeAllConnections()
    assert.equal(await says(200, IDLE), 'loadcap: set up')
    const choose = async (n) => {
      ;[pick, over] = await open()
      pick.selectedItems = [pick.items.filter((i) => i.label)[n]]
      pick.on.accept()
      await over
    }
    await choose(0)
    assert.match(pick.selectedItems[0].label, /^Install loadcap/)
    assert.deepEqual(seen.typed, [{ line: pick.selectedItems[0].detail, enter: false, cwd: os.homedir() }])
    fs.rmSync(path.join(top, 'bin'), { recursive: true })         // now nothing here can install it
    seen.answer = 'Get uv'
    await run('start')
    assert.match(seen.said.pop(), /^loadcap: to install it you need /)
    assert.equal(seen.opened.pop(), 'https://docs.astral.sh/uv/getting-started/installation/')
    assert.equal(seen.typed.length, 1)

    fs.writeFileSync(path.join(top, 'late', process.platform === 'win32' ? 'loadcap.exe' : 'loadcap'), '')
    assert.equal(await says(200, IDLE), 'loadcap off')
    fs.writeFileSync(path.join(top, 'go.mod'), '')
    vscode.workspace.workspaceFolders = [{ uri: { fsPath: top } }]
    await choose(1)
    assert.match(seen.typed[1].line, /loadcap(\.exe)?' run -- go build \.\/\.\.\.$/)
    assert.deepEqual([seen.typed[1].enter, seen.typed[1].cwd], [false, top])
    await run('pauseAll')
    assert.equal(seen.said.pop(), 'loadcap is off.')
  } finally {
    for (const s of context.subscriptions) s.dispose && s.dispose()
    server.close()
  }
})
