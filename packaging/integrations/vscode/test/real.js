// The packaged extension in a real VS Code, from the installation to the first job that waits. It opens a window, so it runs only on a CI
// machine: .github/workflows/vscode.yml.       node test/real.js loadcap-0.1.0.vsix /folder/of/the/loadcap/program
const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { runTests } = require('@vscode/test-electron')

if (!process.env.CI) throw new Error('This opens a window and writes into the home folder. It runs on GitHub: see .github/workflows/vscode.yml')
const [vsix, program] = process.argv.slice(2).map((p) => path.resolve(p))
const top = fs.realpathSync(fs.mkdtempSync(path.join(os.tmpdir(), 'lc-')))      // short: a socket's path may have about 100 characters
const project = path.join(top, 'shop')
fs.mkdirSync(project)
fs.writeFileSync(path.join(project, 'package.json'), JSON.stringify({ scripts: { build: 'node build.js' } }))
// A build that runs until inside.js has seen enough of it
fs.writeFileSync(path.join(project, 'build.js'), `const end = Date.now() + 120000
setInterval(() => { if (require('fs').existsSync('enough') || Date.now() > end) process.exit() }, 200)
`)

const env = { ...process.env, LOADCAP_PORT: '8700', LOADCAP_HOME: path.join(top, 'home'), VSIX: vsix, PROGRAM: program || '',
  SHOTS: path.resolve('shots') }
for (const name of ['CI', 'GITHUB_ACTIONS']) env[name] = undefined         // a person's terminal has none
const PATH = Object.keys(env).find((name) => /^path$/i.test(name))
env[PATH] = env[PATH].split(path.delimiter).filter((dir) => !program || path.resolve(dir) !== program).join(path.delimiter)     // not installed yet
fs.mkdirSync(env.SHOTS, { recursive: true })

runTests({ version: process.env.VSCODE || 'stable', extensionDevelopmentPath: __dirname, extensionTestsPath: path.join(__dirname, 'inside.js'),
  launchArgs: [project, '--user-data-dir', path.join(top, 'u'), '--extensions-dir', path.join(top, 'x')], extensionTestsEnv: env })
  .catch((e) => { console.error(e); process.exitCode = 1 })
