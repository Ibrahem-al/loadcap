// What loadcap's two JSON answers mean, as rows for the pane. No drawing and no program here, so it can be tested alone.

export type Job = {
  label: string
  state: string
  position: number | null
  reason: string | null
  cwd?: string | null
  asked?: { cpu_cores: number | null; ram_gb: number | null } | null
}
export type Left = {
  id: string
  kind: string
  certain: boolean
  command: string
  folder: string | null
  ports: readonly number[]
  agent: string | null
  age_s: number | null
  memory_mb: number
}
/** `none`: loadcap isn't on this computer. `off`: it is, but no answer came: not running, or too slow. */
export type Queue = { is: 'ok'; jobs: Job[] } | { is: 'none' } | { is: 'off' }
export type Seen = { queue: Queue; left: Left[] | null; at: string }

export const HEADING = /^(Runs|Waits|Left running by agents|Maybe left running) \(\d+\)$/

function object(text: string): Record<string, unknown> {
  try {
    const value: unknown = JSON.parse(text)
    return typeof value === 'object' && value !== null ? (value as Record<string, unknown>) : {}
  } catch {
    return {}
  }
}

/** `loadcap status --json`. No "fresh" means no answer, which is not an empty queue. */
export function queue(text: string): Queue {
  const answer = object(text)
  if (answer.schema !== 1 || answer.snapshot_status !== 'fresh' || !Array.isArray(answer.jobs)) return { is: 'off' }
  return { is: 'ok', jobs: answer.jobs as Job[] }
}

/** `loadcap leftovers --json`. null: this loadcap or this system can't say, or there are only test runs that something starts
 *  again, which the pane doesn't show: "nothing" would be wrong then. */
export function leftovers(text: string): Left[] | null {
  const { leftovers: list, restarted } = object(text)
  if (!Array.isArray(list) || (!list.length && Array.isArray(restarted) && restarted.length)) return null
  return list as Left[]
}

/** One line without control characters: labels and command lines come from other programs. */
export function plain(text: unknown): string {
  return String(text ?? '')
    .replace(/[\p{Cc}\p{Cf}\u2028\u2029]+/gu, ' ')
    .trim()
}

/** `~/w/shop`, and of a long path only its end, where it differs from others. */
export function folder(path: string | null | undefined, home: string): string {
  const at = plain(path)
  const short = home !== '' && (at === home || at.startsWith(home + '/')) ? '~' + at.slice(home.length) : at
  return short.length <= 40 ? short : '…/' + short.split('/').slice(-2).join('/')
}

export function age(seconds: number | null): string {
  if (seconds === null) return ''
  if (seconds < 3600) return `${Math.floor(seconds / 60)} min`
  return seconds < 172800 ? `${Math.floor(seconds / 3600)} h` : `${Math.floor(seconds / 86400)} days`
}

export function memory(mb: number): string {
  return mb >= 1000 ? `${(mb / 1024).toFixed(1)} GB` : `${Math.round(mb)} MB`
}

export function asked(job: Job): string {
  const { cpu_cores: cores, ram_gb: gb } = job.asked ?? { cpu_cores: null, ram_gb: null }
  return [cores ? `${cores} ${cores === 1 ? 'core' : 'cores'}` : '', gb ? `${gb} GB` : ''].filter(Boolean).join(', ')
}

/** The pane as lines: a heading, a thing, and dim lines with two spaces that belong to it. */
export function words(seen: Seen | null, home: string): string[] {
  if (!seen) return ['Looking...']
  if (seen.queue.is === 'none')
    return ["loadcap isn't installed, so there is nothing to show.", '  brew install ibrahem-al/tap/loadcap', '  or: github.com/Ibrahem-al/loadcap#install']
  const out: string[] = []
  if (seen.queue.is === 'off') out.push("loadcap's queue doesn't answer.", '  loadcap doctor says why')
  else {
    const waits = seen.queue.jobs.filter(job => job.state === 'queued')
    const runs = seen.queue.jobs.filter(job => job.state !== 'queued')
    out.push(runs.length ? `Runs (${runs.length})` : 'Nothing builds in the queue.')
    for (const job of runs) {
      const about = [job.state === 'running' ? '' : job.state, asked(job), folder(job.cwd, home)].filter(Boolean).join(' · ')
      out.push(plain(job.label), ...(about ? [`  ${about}`] : []))
    }
    if (waits.length) out.push(`Waits (${waits.length})`)
    for (const job of waits) {
      out.push(`${job.position ? `${job.position}. ` : ''}${plain(job.label)}`)
      if (job.reason) out.push(`  ${plain(job.reason)}`)
      if (job.cwd) out.push(`  ${folder(job.cwd, home)}`)
    }
  }
  if (!seen.left) return out
  const certain = seen.left.filter(one => one.certain)
  const maybe = seen.left.filter(one => !one.certain)
  // (without an ID, --stop ends only the certain ones; it asks first)
  if (certain.length) out.push(`Left running by agents (${certain.length})`, ...things(certain, home), 'End them in a terminal: loadcap leftovers --stop')
  if (maybe.length) out.push(`Maybe left running (${maybe.length})`, ...things(maybe, home), 'Look first, then end one: loadcap leftovers --stop ID')
  if (!seen.left.length) out.push('Nothing was left running.')
  return out
}

function things(list: readonly Left[], home: string): string[] {
  return list.flatMap(one => [
    [plain(one.kind), one.ports.length ? `port ${one.ports.join(', ')}` : '', age(one.age_s), memory(one.memory_mb), plain(one.agent)].filter(Boolean).join(' · '),
    `  ${plain(one.command)}`,
    `  ${[plain(one.id), folder(one.folder, home)].filter(Boolean).join(' · ')}`,
  ])
}
