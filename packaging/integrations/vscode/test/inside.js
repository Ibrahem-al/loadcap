// Runs in VS Code itself: see real.js
const assert = require('node:assert')
const { execFileSync } = require('node:child_process')
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const vscode = require('vscode')

const { VSIX, PROGRAM, SHOTS } = process.env
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
const go = (command, ...args) => vscode.commands.executeCommand(command, ...args)
const exe = process.platform === 'win32' ? '.exe' : ''

const began = Date.now()
const say = (text) => console.log(`${((Date.now() - began) / 1000).toFixed(1).padStart(6)} s  ${text}`)

/** The window in front, as it is for a person: the extension looks every 5 s then, and only every 30 s in a window behind others. A program
 * that a CI machine starts on macOS stays behind. */
async function front() {
  if (process.platform !== 'darwin' || vscode.window.state.focused) return
  execFileSync('open', [vscode.env.appRoot.replace(/\.app\/.*/, '.app')])
  for (let i = 0; i < 20 && !vscode.window.state.focused; i++) await sleep(250)
  say(`the window is ${vscode.window.state.focused ? 'in front now' : 'still behind others'}`)
}

let shots = 0
/** A picture of the screen for whoever reads the run. No test depends on it. */
function shot(name) {
  const file = path.join(SHOTS, `${process.platform}-${++shots}-${name}.png`)
  const windows = `Add-Type -AssemblyName System.Windows.Forms, System.Drawing; $s = [Windows.Forms.Screen]::PrimaryScreen.Bounds;
    $b = New-Object Drawing.Bitmap $s.Width, $s.Height; [Drawing.Graphics]::FromImage($b).CopyFromScreen(0, 0, 0, 0, $b.Size); $b.Save('${file}')`
  const [program, ...args] = { darwin: ['screencapture', '-x', file], win32: ['powershell', '-NoProfile', '-Command', windows] }[process.platform] ||
    ['import', '-window', 'root', file]
  try { execFileSync(program, args, { timeout: 30000, stdio: 'ignore' }) } catch (e) { say(`no picture: ${e.message}`) }
  say(`picture: ${name}`)
}

async function until(what, get, seconds = 60) {
  for (const end = Date.now() + 1000 * seconds; ;) {
    const got = await get()
    if (got) return got
    if (Date.now() > end) throw new Error(`waited ${seconds} s for: ${what}\n${await screen()}`)
    await sleep(250)
  }
}

/** What the terminal in front shows, its wrapped lines in one piece. */
async function screen() {
  if (!vscode.window.activeTerminal) return 'no terminal'
  await go('workbench.action.terminal.selectAll')
  await go('workbench.action.terminal.copySelection')
  await go('workbench.action.terminal.clearSelection')
  return vscode.env.clipboard.readText()
}

/** The command types this line and doesn't run it. -> its terminal */
async function types(command, line) {
  const before = vscode.window.terminals.length
  await go(command)
  assert.equal(vscode.window.terminals.length, before + 1)
  await until(`the line: ${line}`, async () => (await screen()).replace(/\r?\n/g, '').includes(line))
  say(`typed: ${line}`)
  return vscode.window.activeTerminal
}

exports.run = async () => {
  const id = 'ibrahem-al.loadcap'
  assert.equal(vscode.extensions.getExtension(id), undefined)
  await go('workbench.action.openWalkthrough')          // as in a window where somebody looks at the Welcome page
  await sleep(2000)
  await go('workbench.extensions.installExtension', vscode.Uri.file(VSIX))
  const extension = await until('the extension runs', () => { const e = vscode.extensions.getExtension(id); return e && e.isActive && e })
  const seen = []
  const bar = () => {
    const text = extension.exports.text()
    if (text !== seen.at(-1)) { seen.push(text); say(`status bar: ${text}${vscode.window.state.focused ? '' : ' (window behind others)'}`) }
    return text
  }
  const says = async (text, seconds = 90) => {
    await front()
    return until(`status bar: ${text}`, () => text.test(bar()), seconds)
  }

  // 1. No loadcap on this computer
  await says(/^loadcap: set up$/)
  await sleep(8000)
  const tabs = vscode.window.tabGroups.all.flatMap((g) => g.tabs).map((t) => t.label)
  say(`tabs after the installation: ${tabs.join(', ') || 'none'}`)
  shot('installed')
  let menu = go('loadcap.menu')
  await sleep(1500)
  shot('menu-set-up')
  await go('workbench.action.closeQuickOpen')
  await menu
  const install = process.platform === 'darwin' ? 'brew install ibrahem-al/tap/loadcap' : 'install git+https://github.com/Ibrahem-al/loadcap'
  let terminal = await types('loadcap.start', install)
  await sleep(2000)
  assert.equal(bar(), 'loadcap: set up')          // typed, not run
  shot('install-line')

  if (PROGRAM) {           // what the installer would do, but with the loadcap of this checkout
    terminal.dispose()
    const bin = path.join(os.homedir(), '.local', 'bin')
    fs.mkdirSync(bin, { recursive: true })
    fs.copyFileSync(path.join(PROGRAM, `loadcap${exe}`), path.join(bin, `loadcap${exe}`))
    await says(/^loadcap off$/)
    terminal = await types('loadcap.start', 'doctor')
  }

  // 2. Enter: one job waits for another
  terminal.sendText('', true)
  if (!PROGRAM && process.platform === 'darwin') {
    await until('Homebrew asks whether to trust the formula', async () => (await screen()).includes('[y/n]'), 120)
    shot('homebrew-asks')
    terminal.sendText('y', true)
  }
  await says(/^loadcap (idle|\d)/, PROGRAM ? 90 : 480)
  // (Between `start` and `doctor` the status bar can say idle too: only these words say that both jobs are over.)
  await until('one job waits for the other', async () => (bar(), /works: the second job\s+waited/.test(await screen())), 90)
  await says(/^loadcap idle$/)
  shot('one-waited')
  terminal.dispose()              // loadcap doesn't end with the terminal it was started in
  await sleep(8000)
  assert.equal(bar(), 'loadcap idle')

  // 3. The project's own build
  terminal = await types('loadcap.run', 'run -- npm run build')
  assert.equal(bar(), 'loadcap idle')
  terminal.sendText('', true)
  await says(/^loadcap 1 running$/)
  menu = go('loadcap.menu')
  await sleep(1500)
  shot('menu-running')
  await go('workbench.action.closeQuickOpen')
  await menu
  await go('loadcap.steps')
  await sleep(2000)
  shot('steps')
  assert.equal(bar(), 'loadcap 1 running')
  fs.writeFileSync(path.join(vscode.workspace.workspaceFolders[0].uri.fsPath, 'enough'), '')        // the build ends: see real.js
  await says(/^loadcap idle$/, vscode.window.state.focused ? 20 : 90)        // (after 30 s an event of VS Code would hide that it looks no more)
  await types('loadcap.init', 'init')
  say(`the status bar said: ${seen.join(' | ')}`)
}
