// loadcap for the Pi coding agent: heavy commands wait for their turn. Save as ~/.pi/agent/extensions/zz-loadcap.js
// https://github.com/Ibrahem-al/loadcap/blob/main/docs/works-with.md#pi
// (zz: after your other extensions, so that one of them that blocks commands gets to see them as they were. Where Pi loads one after
// this all the same, nothing is queued.)
import { spawn } from "node:child_process"
import { accessSync, constants, existsSync, readdirSync, realpathSync } from "node:fs"
import { tmpdir } from "node:os"
import { basename, dirname } from "node:path"
import { fileURLToPath } from "node:url"

@QUEUED timeout@

// Pi loads the files of this folder in the order that readdirSync gives: by name with Node, in any order in Pi's own binary, which is made with Bun.
function last() {
  const file = fileURLToPath(import.meta.url)
  const others = readdirSync(dirname(file), { withFileTypes: true }).filter((e) => !/^(\.|node_modules$)/.test(e.name) && (!e.isFile() || /\.[jt]s$/.test(e.name)))
  return others.at(-1)?.name === basename(file)
}

export default function (pi) {
  if (!works(last)) return
  // (An error in here would make Pi refuse the command, so there must be none.)
  pi.on("tool_call", async (event, ctx) => {
    if (event.toolName !== "bash" || typeof event.input?.command !== "string") return
    event.input.command = await queued(event.input.command, ctx.cwd, event.input.timeout)
  })
}
