// loadcap for Kilo Code: heavy commands wait for their turn. Save as ~/.config/kilo/plugins/loadcap.js
// https://github.com/Ibrahem-al/loadcap/blob/main/docs/works-with.md#kilo-code
import { spawn } from "node:child_process"
import { accessSync, constants, existsSync, realpathSync } from "node:fs"
import { tmpdir } from "node:os"
import { resolve as absolute } from "node:path"

const installed = [process.env.HOME + "/.local/bin", "/opt/homebrew/bin", "/usr/local/bin", "/opt/local/bin"]
const env = {
  ...process.env,
  PATH: [process.env.PATH, ...installed].join(":"),
  PYTHONPATH: "",
  PYTHONHOME: "",
}

const works = (f, ...args) => {
  try {
    return f(...args) ?? true
  } catch {
    return ""
  }
}
const inside = (path, folder) => (path + "/").startsWith(folder + "/")

// The loadcap that an installer put into its usual folder, else the one in PATH: but none from the project (the Git repository
// around the folder) or a temporary folder, where a command of the agent may have put it. When the project is the home
// folder itself, its folders count, but no .venv, venv or node_modules.
function program(cwd) {
  const home = works(realpathSync.native, process.env.HOME)
  const not = ["/tmp", "/var/tmp", "/var/folders", "/dev/shm", tmpdir()].map((d) => works(realpathSync.native, d))
  let inHome = false
  for (const folder of [process.cwd(), cwd].map((d) => works(realpathSync.native, d))) {
    let top = folder
    for (let d = folder; d && d !== home; d = d.slice(0, d.lastIndexOf("/"))) if (existsSync(d + "/.git")) top = d
    if (inside(home, top)) inHome = true
    else not.push(top)
  }
  const others = (process.env.PATH ?? "").split(":").filter((d) => d.startsWith("/")).map((d) => works(realpathSync.native, d))
  return [...installed, ...others.filter((d) => d && !not.some((n) => n && inside(d, n)) && !(inHome && /\/(\.?venv\/bin|node_modules\/\.bin)$/.test(d)))]
    .map((d) => d + "/loadcap")
    .find((file) => works(accessSync, file, constants.X_OK))
}

// The command to run instead, or the same one: also when loadcap is missing or anything goes wrong.
function queued(command, cwd, rules, defaults) {
  return new Promise((resolve) => {
    const loadcap = program(cwd)
    if (!loadcap) return resolve(command)
    let out = ""
    const p = spawn(loadcap, ["hook", "kilo"], { stdio: ["pipe", "pipe", "ignore"], env })
    p.on("error", () => resolve(command))
    p.stdin.on("error", () => {})
    p.stdout.on("data", (part) => (out += part))
    p.on("close", () => {
      try {
        resolve(JSON.parse(out).command || command)
      } catch {
        resolve(command)
      }
    })
    p.stdin.end(JSON.stringify({ command, cwd, rules, defaults }))
  })
}

// A command that one of your permission rules names stays as it is: behind `loadcap run` the rule would not match.
// (The name in front of the rules can be a pattern too: "*" or "ba*".)
const names = (pattern, name) => new RegExp("^" + pattern.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".") + "$").test(name)
const patterns = (permission) =>
  Object.entries(permission ?? {}).flatMap(([k, rules]) => (rules && typeof rules === "object" && names(k, "bash") ? Object.keys(rules) : []))

// Kilo's own rules (they allow `tsc`, for example) count until one of yours is about every command.
const forEvery = (p) => typeof p === "string" || typeof p?.bash === "string" || p?.["*"] !== undefined || p?.bash?.["*"] !== undefined

export default {
  id: "loadcap",
  async server({ client, directory }) {
    return {
      "tool.execute.before": async (input, output) => {
        const args = output.args
        // (background_process has a command when it starts one: Kilo tells its models to use it for builds and tests)
        if (!["bash", "background_process"].includes(input.tool) || typeof args.command !== "string") return
        const { data } = await client.config.get().catch(() => ({}))
        if (!data) return
        const owners = [data, ...Object.values(data.agent ?? {}), ...Object.values(data.mode ?? {})]
        const rules = owners.flatMap((c) => patterns(c?.permission))
        args.command = await queued(args.command, absolute(directory, args.workdir ?? ""), rules, !forEvery(data.permission))
      },
    }
  },
}
