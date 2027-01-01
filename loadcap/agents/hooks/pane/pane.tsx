// /loadcap-queue in Claude Code: the queue, and what agents left running, in a pane beside the chat. hooks.json names this file.
// It only looks: `loadcap status --json` and `loadcap leftovers --json`, and only while the pane is open. Nothing of it reaches the model.
// By hand, with the real Claude Code: python tests/claude_pane.py
import type { EngineInterface, Register } from 'claude-code'

import { HEADING, leftovers, queue, words } from './words'
import type { Seen } from './words'

const PANE = 'loadcap'
const BUSY_MS = 3000 // between two looks while something runs or waits
const QUIET_MS = 15000 // ...and while nothing does
const LEFT_MS = 60000 // looking through all processes costs more, so seldom

// For this session. A reload starts them over
let seen: Seen | null = null
let home = ''
let leftAt = 0
let isLooking = false
let timer: { cancel: () => void } | null = null

/** Its output, or null when there is no loadcap. '' when it was too slow, as on a computer that is full of builds. */
async function loadcap($: EngineInterface, ...args: string[]): Promise<string | null> {
  try {
    const { stdout } = await $.process.run(['/bin/sh', `${$.plugin.root}/hooks/pane/loadcap.sh`, ...args], { timeoutMs: 10000 })
    return stdout.trim() === 'no loadcap' ? null : stdout
  } catch {
    return ''
  }
}

async function look($: EngineInterface, isAsked: boolean): Promise<void> {
  if (isLooking) return
  isLooking = true
  try {
    home ||= (await $.env.get('HOME')) ?? ''
    const now = await $.clock.now()
    const status = await loadcap($, 'status', '--json')
    let left = now - leftAt < LEFT_MS ? (seen?.left ?? null) : null // (older: it may have ended since)
    if (status && (isAsked || now - leftAt >= LEFT_MS)) {
      const text = await loadcap($, 'leftovers', '--json')
      if (text) left = leftovers(text)
      leftAt = now
    }
    seen = { queue: status === null ? { is: 'none' } : queue(status), left, at: new Date(now).toTimeString().slice(0, 8) }
  } finally {
    isLooking = false
  }
  $.ui.invalidate('ui.render')
}

function rest(): void {
  timer?.cancel()
  timer = null
}

/** Looks, and again after a while, for as long as the pane is there. */
async function follow($: EngineInterface, isAsked: boolean): Promise<void> {
  rest()
  const pane = (await $.ui.panes()).find(one => one.id === PANE)
  if (!pane) return
  if (pane.isShown || isAsked) await look($, isAsked)
  if (seen?.queue.is === 'none') return // nothing will change until somebody installs it and presses "look again"
  const isBusy = seen?.queue.is === 'ok' && seen.queue.jobs.length > 0
  rest()
  timer = $.clock.after(isBusy ? BUSY_MS : QUIET_MS, () => void follow($, false))
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    // (the plugin does nothing on Windows: its hook is for sh, and so is loadcap.sh)
    if ((await $.env.get('OS')) === 'Windows_NT') return next(e)
    try {
      // Not "loadcap": the skill has that name, and Claude Code refuses it then
      await $.command.register({ name: 'loadcap-queue', description: 'Show beside the chat what builds, waits and was left running on this computer', immediate: true })
      void follow($, false) // (after a reload the pane can still be there)
    } catch {
      // Somebody else has the name. Said at every start, that would only be in the way
    }
    return next(e)
  })

  on('command.run', { command: 'loadcap-queue' }, async $ => {
    seen = null // what the pane saw when it was open the last time can be hours old
    const { isPlaced } = await $.ui.open({ id: PANE, title: 'loadcap', rows: 16 })
    if (isPlaced) {
      void follow($, true)
      return {}
    }
    await look($, true) // claude -p and others that draw no pane
    return { text: words(seen, home).join('\n'), isTextDisplayOnly: true }
  })

  on('ui.close', { id: PANE }, async (_, e, next) => {
    const closed = await next(e)
    rest()
    return closed
  })

  on('ui.render', { component: 'Pane', requestId: PANE }, ($, e) => {
    const { Box, Button, Text } = $.ui.resolve(e)
    return (
      <Box flexDirection="column">
        {/* first, as a small pane shows only its first 12 rows */}
        <Box gap={2}>
          <Button key="again" label="look again" hotkey="r" plain onPress={() => follow($, true)} />
          <Button key="close" label="close" hotkey="q" plain onPress={() => $.ui.close({ id: PANE })} />
          {seen && <Text dimColor>{seen.at}</Text>}
        </Box>
        {words(seen, home).map(line => (
          <Text wrap="truncate-end" dimColor={line.startsWith('  ')} bold={HEADING.test(line)}>
            {line || ' '}
          </Text>
        ))}
      </Box>
    )
  })
}
