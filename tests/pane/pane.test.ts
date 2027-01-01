// Runs inside Claude Code's own test kit: python tests/claude_pane.py
import type { On } from 'claude-code'
import { expect, mock, test } from 'claude-code/testing'

const PANE = {
  plugin: 'loadcap',
  component: 'Pane',
  requestId: 'loadcap',
  surface: 'terminal',
  props: { title: 'loadcap', isFocused: false, bodyColumns: 60, placement: 'dock', scroll: { offset: 0, bodyRows: 30 }, view: {} },
} as const
const TYPED = { command: 'loadcap-queue', args: '', origin: { kind: 'composer' }, presentation: { isFullscreen: true, columns: 150 } } as const
const JOBS = {
  schema: 1,
  snapshot_status: 'fresh',
  jobs: [
    { label: 'cargo build', state: 'running', position: null, reason: null, cwd: '/h/me/w/shop', asked: { cpu_cores: 16, ram_gb: 8 } },
    { label: 'npm run build', state: 'queued', position: 1, reason: 'waiting for CPU cores (16 of 18 asked for)', cwd: '/h/me/w/app' },
  ],
}
const LEFT = {
  leftovers: [
    { id: '4821-3fa1', kind: 'dev server', certain: true, command: 'node vite --port 5173', folder: '/h/me/w/app', ports: [5173], agent: 'claude', age_s: 720, memory_mb: 90 },
  ],
}

const SLOW = 'aborted: still running after 10000ms'

/** Stands for the engine. `answer` is what a program prints, null when it isn't there, or SLOW. */
function engine(on: On, answer: (args: readonly string[]) => string | null, env: Record<string, string> = {}) {
  const registered: string[] = []
  const ran: string[] = []
  let isOpen = false
  mock.env(on, { HOME: '/h/me', ...env })
  const clock = mock.clock(on)
  on('command.register', (_, e) => (registered.push(e.name), { value: { command: e.name } }))
  on('session.start', (_, e) => ({ cwd: e.cwd }))
  on('ui.open', () => ((isOpen = true), { value: { isPlaced: true as const } }))
  on('ui.close', () => ((isOpen = false), { value: undefined }))
  on('ui.panes', () => ({ value: isOpen ? [{ id: 'loadcap', title: 'loadcap', isShown: true, isFocused: false, isPlaced: true }] : [] }))
  on('process.run', (_, e) => {
    const stdout = answer(e.argv)
    ran.push(e.argv.slice(2).join(' '))
    if (stdout === null) return { value: { exitCode: 127, stdout: 'no loadcap\n', stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
    if (stdout === SLOW) return { deny: SLOW }
    return { value: { exitCode: 0, stdout, stderr: '', isStdoutTruncated: false, isStderrTruncated: false } }
  })
  return { ran, clock, registered }
}

test('no look before the pane is open, none after it is closed', async ($, on) => {
  const { ran, clock } = engine(on, args => JSON.stringify(args.includes('status') ? JOBS : LEFT))
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  await clock.advance(60000)
  expect(ran).toEqual([])
  await $.command.run(TYPED)
  await clock.advance(6500)
  expect(ran.slice(0, 3)).toEqual(['status --json', 'leftovers --json', 'status --json'])
  const ui = await $.ui.mount(PANE)
  await ui.press({ key: 'close' })
  await ui.unmount()
  await clock.advance(10)
  const then = ran.length
  await clock.advance(120000)
  expect(ran.length).toBe(then)
})

test('it says what runs, what waits and why, and what was left', async ($, on) => {
  const { clock } = engine(on, args => JSON.stringify(args.includes('status') ? JOBS : LEFT))
  await $.command.run(TYPED)
  await clock.advance(10)
  const ui = await $.ui.mount(PANE)
  for (const text of ['Runs (1)', 'cargo build', '  16 cores, 8 GB · ~/w/shop', 'Waits (1)', '1. npm run build', '  waiting for CPU cores (16 of 18 asked for)', 'Left running by agents (1)',
    'dev server · port 5173 · 12 min · 90 MB · claude', '  4821-3fa1 · ~/w/app'])
    expect((await ui.find({ type: 'Text', text: new RegExp('^' + text.replace(/[()./]/g, '\\$&') + '$') }))?.text).toBe(text)
  await ui.unmount()
})

test('without loadcap it says so, and looks no more', async ($, on) => {
  const { ran, clock } = engine(on, () => null)
  await $.command.run(TYPED)
  await clock.advance(10)
  const then = ran.length
  await clock.advance(120000)
  expect(ran.length).toBe(then)
  const ui = await $.ui.mount(PANE)
  expect(await ui.find({ type: 'Text', text: /isn't installed/ })).toBeDefined()
  await ui.unmount()
})

test('a slow loadcap is not a missing one, and it looks again', async ($, on) => {
  let isSlow = true
  const { ran, clock } = engine(on, args => (isSlow ? SLOW : JSON.stringify(args.includes('status') ? JOBS : LEFT)))
  await $.command.run(TYPED)
  await clock.advance(10)
  expect(ran).toEqual(['status --json'])
  const ui = await $.ui.mount(PANE)
  expect(await ui.find({ type: 'Text', text: /doesn't answer/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /isn't installed/ })).toBeUndefined()
  isSlow = false
  await clock.advance(16000)
  expect(await ui.find({ type: 'Text', text: /^Runs \(1\)$/ })).toBeDefined()
  await ui.unmount()
})

test('what was left running is not said for long when loadcap no longer answers', async ($, on) => {
  let isSlow = false
  const { clock } = engine(on, args => (isSlow && args.includes('leftovers') ? SLOW : JSON.stringify(args.includes('status') ? JOBS : LEFT)))
  await $.command.run(TYPED)
  await clock.advance(10)
  const ui = await $.ui.mount(PANE)
  expect(await ui.find({ type: 'Text', text: /^Left running/ })).toBeDefined()
  isSlow = true
  await clock.advance(130000)
  expect(await ui.find({ type: 'Text', text: /^Runs \(1\)$/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^Left running/ })).toBeUndefined()
  await ui.unmount()
})

test('opened again, it does not show what it saw the last time', async ($, on) => {
  let isSlow = false
  const { clock } = engine(on, args => (isSlow ? SLOW : JSON.stringify(args.includes('status') ? JOBS : LEFT)))
  await $.command.run(TYPED)
  await clock.advance(10)
  const before = await $.ui.mount(PANE)
  await before.press({ key: 'close' })
  await before.unmount()
  isSlow = true
  await clock.advance(30000)
  await $.command.run(TYPED)
  await clock.advance(10)
  const ui = await $.ui.mount(PANE)
  expect(await ui.find({ type: 'Text', text: /doesn't answer/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /^Left running/ })).toBeUndefined()
  await ui.unmount()
})

test('its command is not the name of the skill', async ($, on) => {
  const { registered } = engine(on, () => null)
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(registered).toEqual(['loadcap-queue'])
})

test('no command on Windows', async ($, on) => {
  const { registered } = engine(on, () => null, { OS: 'Windows_NT' })
  await $.session.start({ cwd: '/', surface: 'terminal', isInteractive: true })
  expect(registered).toEqual([])
})
