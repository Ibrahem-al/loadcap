// loadcap for the Pi coding agent: heavy commands wait for their turn. Save as ~/.pi/agent/extensions/zz-loadcap.js
// https://github.com/Ibrahem-al/loadcap/blob/main/docs/works-with.md#pi
// (zz: after your other extensions, so that one of them that blocks commands gets to see them as they were.)
import { spawn } from "node:child_process"
import { accessSync, constants, existsSync, realpathSync } from "node:fs"
import { tmpdir } from "node:os"

@QUEUED timeout@

export default function (pi) {
  // (An error in here would make Pi refuse the command, so there must be none.)
  pi.on("tool_call", async (event, ctx) => {
    if (event.toolName !== "bash" || typeof event.input?.command !== "string") return
    event.input.command = await queued(event.input.command, ctx.cwd, event.input.timeout)
  })
}
