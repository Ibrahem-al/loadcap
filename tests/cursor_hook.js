// Cursor's agent needs an account, so other_agents_trial.py can't start it. This loads only its own code for hooks out of the
// `cursor-agent` package, lets it read the hooks.json and run the hook, and then does what Cursor does with the answer: run the
// command, or the one that the hook made of it, or refuse. The rule of the user (deny in .cursor/cli.json) is imitated here.
//
//     <package>/node tests/cursor_hook.js <package> 'cargo build'          # in the folder of the project
//
// Cursor's names change with each version, so its parts are found by what they do. Exit status 3: not found, this file needs a look.
const fs = require("fs"), path = require("path"), { spawn } = require("child_process")
const [folder, command] = process.argv.slice(2), project = process.cwd()

function lost(what) {
  console.log("cursor_hook.js doesn't find " + what + " in this version of cursor-agent")
  process.exit(3)
}

function modules() {
  const source = fs.readFileSync(path.join(folder, "index.js"), "utf8")
  const start = source.match(/var \w+=(\w+)\("\.\/src\/main\.tsx"\)/)            // (would start the program)
  if (!start) lost("the start of the program")
  const copy = path.join(folder, "only-the-modules.js")
  fs.writeFileSync(copy, source.replace(start[0], () => "globalThis.load=" + start[1]))
  require(copy)
  for (const file of fs.readdirSync(folder).filter((f) => /^\d+\.index\.js$/.test(f))) {
    try {
      const part = require(path.join(folder, file)).modules
      for (const name in part) globalThis.load.m[name] ??= part[name]
    } catch {}
  }
  return globalThis.load
}

const shell = {
  async *execute(_context, line, options) {
    const p = spawn("/bin/sh", ["-c", line], { cwd: options.workingDirectory, env: { ...process.env, ...options.env, ...options.scriptEnv } })
    let out = "", err = ""
    p.stdout.on("data", (d) => (out += d))
    p.stderr.on("data", (d) => (err += d))
    const end = new Promise((done) => p.on("close", done))
    if (options.pipeStdin) yield { type: "stdin_ready", stdin: p.stdin }
    else p.stdin.end()
    const code = await end
    yield { type: "stdout", data: Buffer.from(out) }
    yield { type: "stderr", data: Buffer.from(err) }
    yield { type: "exit", code, aborted: false }
  },
}

async function main() {
  const load = modules(), name = "../hooks-exec/dist/index.js"
  if (!load.m[name]) lost(name)
  const parts = Object.values(load(name)).filter((p) => typeof p === "function")
  const find = (what, is) => parts.find(is) ?? lost(what)
  const Loader = find("what reads hooks.json", (p) => p.prototype?.load && /fileReader/.test(p))
  const Runner = find("what runs the hooks", (p) => p.prototype?.executeHookForStep && /shellExecutor/.test(p))
  const places = find("the places of hooks.json", (p) => !p.prototype?.load && /userConfigPath:/.test(p) && /projectConfigPath:/.test(p))

  const reader = { exists: async (p) => fs.existsSync(p), readFile: async (p) => fs.readFileSync(p, "utf8") }
  const config = await new Loader(reader, places(project)).load()
  if (config.errors?.length) console.log("Cursor on hooks.json: " + JSON.stringify(config.errors))
  const about = { conversation_id: "c", generation_id: "g", model: "m", tool_use_id: "t", cwd: "" }
  const answer = await new Runner(config, project, { cursor_version: path.basename(folder) }, shell)
    .executeHookForStep("preToolUse", { ...about, tool_name: "Shell", tool_input: { command, cwd: "" } })
  if (answer?.permission === "deny") return console.log("Cursor refuses the command: " + JSON.stringify(answer)), 1
  const now = answer?.updated_input?.command ?? command
  const rules = path.join(project, ".cursor", "cli.json")
  const denied = fs.existsSync(rules) ? JSON.parse(fs.readFileSync(rules, "utf8")).permissions.deny : []
  if (denied.some((rule) => rule === "Shell(" + now.split(" ")[0] + ")")) return console.log("a rule of the user forbids: " + now), 1
  return new Promise((done) => spawn("/bin/sh", ["-c", now], { stdio: "inherit" }).on("close", done))
}

main().then((code) => process.exit(code ?? 0), (e) => { console.log(e); process.exit(3) })
