// The loadcap queue in VS Code's status bar. It asks GET /line, which is made for status bars, and GET /state only when the
// menu opens. It runs in the extension host: loadcap refuses what comes from a webview, because that has a foreign Origin.
const fs = require('fs')
const http = require('http')
const os = require('os')
const path = require('path')
const vscode = require('vscode')

const LOOK_MS = 5000            // and six times as long while the window isn't the one in use
const NEW = 'loadcap: set up', OFF = 'loadcap off', SILENT = "loadcap doesn't answer", OLD = 'loadcap needs a restart'

function port() {
  return vscode.workspace.getConfiguration('loadcap').get('port') || Number(process.env.LOADCAP_PORT) || 7777
}

function ask(method, route) {
  return new Promise((resolve, reject) => {
    const req = http.request({ host: '127.0.0.1', port: port(), method, path: route, agent: false, timeout: 3000 }, (res) => {
      const parts = []
      res.on('data', (part) => parts.push(part))
      res.on('error', reject)
      res.on('end', () => {
        let doc
        try { doc = JSON.parse(Buffer.concat(parts).toString()) } catch { /* not loadcap, or its plain-text error */ }
        if (res.statusCode === 200 && doc) resolve(doc)
        else reject(new Error([404, 500].includes(res.statusCode) ? OLD : (doc && doc.error) || SILENT))
      })
    })
    req.on('timeout', () => req.destroy(new Error(SILENT)))
    req.on('error', (e) => reject(e.code === 'ECONNREFUSED' ? new Error(OFF) : e))
    req.end()
  })
}

function real(folder) {
  try { return fs.realpathSync(folder) } catch { return folder }
}

/** The first place in the queue of a job that was started in one of these folders, or below. */
function place(waiting, folders) {
  const tops = waiting.length ? folders.map(real) : []
  const ours = waiting.filter((w) => w.cwd && w.position && tops.some((top) => {
    const way = path.relative(top, real(w.cwd))
    return way !== '..' && !way.startsWith('..' + path.sep) && !path.isAbsolute(way)
  }))
  return ours.length ? Math.min(...ours.map((w) => w.position)) : null
}

/** What the status bar says about an answer to GET /line. */
function words(d, folders) {
  const waiting = d.waiting.length
  const counts = [[d.running, 'running'], [waiting, 'waiting'], [d.paused, 'paused']].filter(([n]) => n)
  if (!counts.length) return 'loadcap idle'
  const at = place(d.waiting, folders)
  return `loadcap ${counts.map(([n, what]) => `${n} ${what}`).join(', ')}${at ? ` (this project: no. ${at})` : ''}`
}

/** What it waits for. A bare "waiting" says no more than its place in the queue does. */
const why = (lease) => (lease && lease.reason !== 'waiting' && lease.reason) || undefined

/** The jobs on this computer for the menu, from GET /state: first those that hold cores and memory, then the queue in its order. */
function jobs(state) {
  const queue = new Map(state.queue.map((lease) => [lease.job_id, lease]))
  const rows = state.jobs.filter((j) => j.backend === 'mac' && j.state !== 'finished').map((j) => {
    const lease = queue.get(j.id)
    const stopped = j.state === 'needs_relaunch' || (j.state === 'paused' && (j.exited || j.released))    // only its entry is left
    const paused = stopped || j.desired === 'paused'
    return {
      label: `$(${stopped ? 'debug-stop' : paused ? 'debug-pause' : lease ? 'clock' : 'play'}) ${j.label}`,
      description: (stopped ? 'stopped' : lease ? `no. ${lease.position} in the queue` : j.state) +
        (j.desired === 'paused' && j.state !== 'paused' ? ', pause asked for' : ''),
      detail: why(lease),
      buttons: [{ iconPath: new vscode.ThemeIcon(paused ? 'debug-continue' : 'debug-pause'), tooltip: paused ? 'Resume' : 'Pause' }],
      route: `/jobs/${encodeURIComponent(j.id)}/${paused ? 'resume' : 'pause'}`,
      order: lease ? lease.position : 0,
    }
  })
  for (const lease of state.queue) {        // a program can wait without a job: the status bar counts it too, but it can't be paused
    if (lease.backend === 'mac' && !lease.job_id) {
      rows.push({ label: `$(clock) ${lease.session_name || 'a program'}`, description: `no. ${lease.position} in the queue`,
        detail: why(lease), order: lease.position })
    }
  }
  return rows.sort((a, b) => a.order - b.order)
}

// Where installers put programs: a window that was opened before the installation doesn't have it in its PATH.
const LATE = [path.join(os.homedir(), '.local', 'bin'),
  ...(process.platform === 'win32' ? [] : ['/opt/homebrew/bin', '/usr/local/bin', '/home/linuxbrew/.linuxbrew/bin'])]
const inPath = () => (process.env.PATH || '').split(path.delimiter).filter(Boolean)

/** The full path of a program, or undefined. It only looks for the file and starts nothing. */
function find(name) {
  const files = process.platform === 'win32' ? [`${name}.exe`, `${name}.cmd`] : [name]
  return [...inPath(), ...LATE].flatMap((dir) => files.map((file) => path.join(dir, file))).find((file) => {
    try { return fs.statSync(file).isFile() } catch { return false }
  })
}

const powershell = () => /(powershell|pwsh)(\.exe)?$/i.test(vscode.env.shell)
const cmd = () => /cmd(\.exe)?$/i.test(vscode.env.shell)
/** Each only if the one before went well. Windows PowerShell 5.1 has no `&&`. */
const chain = (...lines) => lines.join(/powershell(\.exe)?$/i.test(vscode.env.shell) ? '; ' : ' && ')

/** `loadcap`, or its full path in the quotes of the user's shell if the terminal wouldn't find it. */
function loadcap(file = find('loadcap')) {
  if (!file || inPath().includes(path.dirname(file))) return 'loadcap'
  if (powershell()) return `& '${file.replace(/'/g, "''")}'`
  return cmd() ? `"${file}"` : `'${file.replace(/'/g, "'\\''")}'`
}

/** The line that starts loadcap and shows one job waiting for another, and before that installs it. Undefined: no installer is here. */
function firstLine(platform = process.platform) {
  const show = (file) => [`${loadcap(file)} start`, `${loadcap(file)} doctor`]
  if (find('loadcap')) return chain(...show())
  const git = 'git+https://github.com/Ibrahem-al/loadcap'
  const lines = { brew: 'brew install ibrahem-al/tap/loadcap', uv: `uv tool install ${git}`, pipx: `pipx install ${git}` }
  const order = { darwin: ['brew', 'uv', 'pipx'], win32: ['uv', 'pipx'] }[platform] || ['uv', 'pipx', 'brew']
  const tool = order.find((name) => find(name) && (name === 'brew' || find('git')))
  if (!tool) return undefined
  const bin = { uv: process.env.UV_TOOL_BIN_DIR || LATE[0], pipx: process.env.PIPX_BIN_DIR || LATE[0] }[tool]      // may not be in PATH yet
  return chain(lines[tool], ...show(bin && path.join(bin, process.platform === 'win32' ? 'loadcap.exe' : 'loadcap')))
}

/** A file that comes with a project. Only a real one of at most 1 MB: a link to /dev/zero or a pipe would stop all extensions. */
function text(file) {
  const st = fs.statSync(file)
  if (!st.isFile() || st.size > 1 << 20) throw new Error('not read')
  return fs.readFileSync(file, 'utf8')
}

/** The nearest lock file wins, up to the root of the Git repository or worktree. One that lies in the home folder is for no project in it. */
function packageManager(folder) {
  const locks = { 'pnpm-lock.yaml': 'pnpm', 'yarn.lock': 'yarn', 'bun.lock': 'bun', 'bun.lockb': 'bun', 'package-lock.json': 'npm' }
  for (;;) {
    const lock = Object.keys(locks).find((file) => fs.existsSync(path.join(folder, file)))
    if (lock) return locks[lock]
    const parent = path.dirname(folder)
    if (parent === folder || parent === os.homedir() || fs.existsSync(path.join(folder, '.git'))) return 'npm'
    folder = parent
  }
}

/** What builds the project in this folder, as far as its files say. */
function build(folder) {
  const has = (file) => fs.existsSync(path.join(folder, file))
  let scripts = {}
  try { scripts = JSON.parse(text(path.join(folder, 'package.json'))).scripts || {} } catch { /* none, or not readable */ }
  const script = ['build', 'test'].find((name) => scripts[name])
  if (script) return `${packageManager(folder)} run ${script}`
  const wrapper = powershell() || cmd() ? '.\\' : './'
  const known = { 'Cargo.toml': 'cargo build', 'go.mod': 'go build ./...', 'gradlew': `${wrapper}gradlew build`,
    'mvnw': `${wrapper}mvnw package`, 'pom.xml': 'mvn package', 'Package.swift': 'swift build', 'Makefile': 'make' }
  return known[Object.keys(known).find(has)]
}

/** A line in a new terminal. It never runs by itself: the user reads it and presses Enter. */
async function type(line, cwd) {
  const terminal = vscode.window.createTerminal({ name: 'loadcap', cwd })
  terminal.show()
  if (!terminal.shellIntegration) {     // a shell that still starts could swallow it
    await new Promise((resolve) => {
      const wait = vscode.window.onDidChangeTerminalShellIntegration((e) => { if (e.terminal === terminal) over() })
      const timer = setTimeout(over, 3000)
      function over() { clearTimeout(timer); wait.dispose(); resolve() }
    })
  }
  terminal.sendText(line, false)
}

function activate(context) {
  const item = vscode.window.createStatusBarItem('loadcap.queue', vscode.StatusBarAlignment.Left, 0)
  item.name = 'loadcap'
  item.command = 'loadcap.menu'
  let timer = null, turn = 0, over = false
  const folders = () => (vscode.workspace.workspaceFolders || []).map((f) => f.uri.fsPath)

  async function look() {
    const mine = ++turn
    clearTimeout(timer)
    let text, tip
    try {
      const d = await ask('GET', '/line')
      text = words(d, folders())
      tip = `Asked for by jobs that have started: ${d.cores[0]} of ${d.cores[1]} cores, ${d.ram_gb[0]} of ${d.ram_gb[1]} GB`
    } catch (e) {
      text = [OFF, OLD].includes(e.message) ? e.message : SILENT
      if (text === OFF && !find('loadcap')) text = NEW
      tip = { [NEW]: 'Let the builds of your coding agents take turns', [OFF]: 'Click to start it', [OLD]: 'This extension needs loadcap 0.6.0 or newer' }[text] || `Port ${port()}`
    }
    if (over || mine !== turn) return           // a later look has the word
    item.text = text
    item.tooltip = tip
    item.show()
    timer = setTimeout(look, vscode.window.state.focused ? LOOK_MS : 6 * LOOK_MS)
  }

  /** Does what the user clicked, and shows an error instead of throwing it. */
  const command = (name, does) => vscode.commands.registerCommand(name, async () => {
    try { await does() } catch (e) {
      vscode.window.showWarningMessage(e.message === OFF ? 'loadcap is off.' : `loadcap: ${e.message}`)
    }
    look()
  })
  const dashboard = () => vscode.env.openExternal(vscode.Uri.parse(`http://127.0.0.1:${port()}/`))
  const all = async (what, done) => {
    const { jobs: n, direct } = await ask('POST', `/${what}-all`)
    vscode.window.showInformationMessage(`loadcap: ${n} ${n === 1 ? 'job' : 'jobs'} ${done}.` +
      (direct ? ` ${direct} running without the queue ${direct === 1 ? 'goes' : 'go'} on.` : ''))
  }
  const pauseAll = () => all('pause', 'paused'), resumeAll = () => all('resume', 'resumed')

  const web = (address) => vscode.env.openExternal(vscode.Uri.parse(address))
  const start = async () => {
    const line = firstLine()
    if (line) return type(line, os.homedir())       // (not in the project: cmd.exe takes a program there before the one in PATH)
    const uv = 'Get uv', other = 'Other ways'
    const asked = await vscode.window.showInformationMessage(process.platform === 'win32' ? 'loadcap: to install it you need uv and Git.' :
      'loadcap: to install it you need Homebrew, or uv and Git.', uv, other)
    if (asked === uv) await web('https://docs.astral.sh/uv/getting-started/installation/')
    if (asked === other) await web('https://github.com/Ibrahem-al/loadcap#install')
  }
  const ownBuild = () => {
    const folder = folders().find(build)
    return { folder, line: `${loadcap()} run -- ${folder ? build(folder) : ''}` }
  }
  const run = () => { const { folder, line } = ownBuild(); return type(line, folder) }
  const init = () => type(`${loadcap()} init`, os.homedir())
  const steps = () => vscode.commands.executeCommand('workbench.action.openWalkthrough', `${context.extension.id}#start`, false)

  /** The menu while loadcap isn't running. */
  function firstSteps() {
    const here = find('loadcap')
    return { list: [], placeholder: 'This types a line into a terminal. It runs when you press Enter', more: [
      { label: here ? 'Start loadcap and watch one job wait' : 'Install loadcap and watch one job wait', detail: firstLine(), does: start },
      ...(here ? [{ label: 'Put a build in the queue', detail: ownBuild().line, does: run }] : []),
      { label: 'Step by step', does: steps },
      { label: 'What is loadcap?', does: () => web('https://github.com/Ibrahem-al/loadcap#readme') }] }
  }

  async function content() {
    let state
    try { state = await ask('GET', '/state') } catch (e) {
      if (e.message === OFF) return firstSteps()
      throw e
    }
    const list = jobs(state)
    return { list, placeholder: list.length ? 'The button at the right of a job pauses or resumes it' : 'No jobs now', more: [
      { label: 'Open dashboard', does: dashboard },
      ...(list.length ? [{ label: 'Pause all jobs', does: pauseAll }, { label: 'Resume all jobs', does: resumeAll }] : []),
      { label: 'Put a build in the queue', detail: ownBuild().line, does: run },
      ...(list.length ? [] : [{ label: 'Let your agents queue their builds by themselves', detail: `${loadcap()} init`, does: init }])] }
  }

  async function menu() {
    const { list, placeholder, more } = await content()
    const pick = vscode.window.createQuickPick()
    pick.title = 'loadcap'
    pick.placeholder = placeholder
    pick.items = [...list, { label: '', kind: vscode.QuickPickItemKind.Separator }, ...more]
    let does = null
    pick.onDidTriggerItemButton((e) => { does = () => ask('POST', e.item.route); pick.hide() })
    pick.onDidAccept(() => {
      does = pick.selectedItems[0] && pick.selectedItems[0].does
      if (does) pick.hide()         // Enter on a job does nothing: too easy to pause one by mistake
    })
    pick.show()
    await new Promise((resolve) => pick.onDidHide(resolve))
    pick.dispose()
    if (does) await does()
  }

  context.subscriptions.push(item, command('loadcap.menu', menu), command('loadcap.dashboard', dashboard),
    command('loadcap.pauseAll', pauseAll), command('loadcap.resumeAll', resumeAll),
    command('loadcap.start', start), command('loadcap.run', run), command('loadcap.init', init), command('loadcap.steps', steps),
    vscode.window.onDidChangeWindowState((s) => { if (s.focused) look() }),
    vscode.workspace.onDidChangeConfiguration((e) => { if (e.affectsConfiguration('loadcap')) look() }),
    { dispose() { over = true; clearTimeout(timer) } })
  return look().then(() => ({ text: () => item.text }))      // for the test in a real VS Code
}

module.exports = { activate, words, jobs, firstLine, build, LATE }
