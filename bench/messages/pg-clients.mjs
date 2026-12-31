// "sorry, too many clients already": how many connections a test run takes, alone and beside a second one, and what each repair costs.
//   npm install pg && node bench/messages/pg-clients.mjs     (needs Docker; starts and removes a container named pg-clients-trial)
import { execSync, fork } from 'node:child_process'
import pg from 'pg'

const port = 54329, base = { host: '127.0.0.1', port, database: 'postgres', password: 'x' }
const query = async (c, q) => { const x = new pg.Client(c); await x.connect(); try { return (await x.query(q)).rows } finally { await x.end() } }

if (process.argv[2] === 'worker') {          // like one worker of a test runner: a pool, many queries at once
  const [, , , app, max, queries, ms] = process.argv
  const pool = new pg.Pool({ ...base, user: 'tests', max: Number(max), application_name: app })
  pool.on('error', () => {})
  const r = await Promise.allSettled(Array.from({ length: Number(queries) }, () => pool.query(`select pg_sleep(${ms / 1000})`)))
  const bad = r.filter(x => x.status === 'rejected').map(x => x.reason.message)
  process.send({ bad: bad.length, first: bad[0] }); await pool.end(); process.exit(0)
}

const sh = c => execSync(c, { encoding: 'utf8', stdio: ['ignore', 'pipe', 'pipe'] }).trim()
const sleep = s => new Promise(r => setTimeout(r, s * 1000))
async function server(args = '') {
  try { sh('docker rm -f pg-clients-trial') } catch {}
  sh(`docker run -d --name pg-clients-trial -e POSTGRES_PASSWORD=x -p 127.0.0.1:${port}:5432 ${args}`)
  for (let i = 0; ; i++) { try { await query({ ...base, user: 'postgres' }, 'select 1'); await sleep(1.5); await query({ ...base, user: 'postgres' }, "do $$ begin if not exists (select from pg_roles where rolname='tests') then create role tests login password 'x'; end if; end $$"); return } catch (e) { if (i > 60) throw e; await sleep(0.5) } }
}
const run = (app, workers, max, queries = 40, ms = 50) => Promise.all(Array.from({ length: workers }, () => new Promise(ok => { const p = fork(process.argv[1], ['worker', app, max, queries, ms]); p.once('message', ok) })))
async function runs(count, workers, max) {
  const t = Date.now(); let most = 0, going = true
  const admin = new pg.Client({ ...base, user: 'postgres' }); await admin.connect()
  const watch = (async () => { while (going) { most = Math.max(most, Number((await admin.query("select count(*) n from pg_stat_activity where usename = 'tests'")).rows[0].n)); await sleep(0.02) } })()
  const all = (await Promise.all(Array.from({ length: count }, (_, i) => run('worktree-' + (i + 1), workers, max)))).flat()
  const seconds = (Date.now() - t) / 1000; going = false; await watch; await admin.end()
  return { failed: all.reduce((n, x) => n + x.bad, 0), of: count * workers * 40, message: all.find(x => x.first)?.first, most_connections: most, seconds }
}
async function killed() {      // a worker that is killed in the middle of a query
  const child = fork(process.argv[1], ['worker', 'killed', 5, 5, 60000]); await sleep(1.5)
  const n = () => query({ ...base, user: 'postgres' }, "select count(*) from pg_stat_activity where application_name = 'killed'").then(r => r[0].count)
  console.log('connections of a worker:', await n()); child.kill('SIGKILL'); await sleep(2); console.log('2 s after kill -9, with a query still running:', await n())
  await query({ ...base, user: 'postgres' }, "select pg_terminate_backend(pid) from pg_stat_activity where application_name = 'killed'"); await sleep(0.5); console.log('after pg_terminate_backend:', await n())
}
const mem = () => sh(`docker exec pg-clients-trial cat /sys/fs/cgroup/memory.current`) / 1048576 | 0

await server('postgres:18')
console.log(sh('docker exec pg-clients-trial postgres --version'), 'Node', process.version, 'pg', (await import('pg/package.json', { with: { type: 'json' } })).default.version)
console.log(await query({ ...base, user: 'postgres' }, "select name, setting, context from pg_settings where name in ('max_connections','superuser_reserved_connections','reserved_connections','shared_buffers')"))

for (const user of ['tests', 'postgres']) {
  const open = []; let error
  while (!error) { const c = new pg.Client({ ...base, user }); c.on('error', () => {}); try { await c.connect(); open.push(c) } catch (e) { error = `${e.code} ${e.message}` } }
  console.log(`user ${user}: ${open.length} connections, then: ${error}`)
  if (user === 'tests') {
    console.log('psql as postgres then:', sh(`docker exec pg-clients-trial psql -U postgres -Atc "select count(*) from pg_stat_activity where backend_type = 'client backend'"`))
    let psql; try { psql = sh('docker exec -e PGPASSWORD=x pg-clients-trial psql -h 127.0.0.1 -U tests postgres -c "select 1" 2>&1') } catch (e) { psql = String(e.stdout || e.stderr).trim() }
    console.log('psql as tests then:', psql)
  }
  await Promise.all(open.map(c => c.end())); await sleep(1)
}

for (const [count, workers, max] of [[1, 7, 10], [2, 7, 10], [2, 7, 6], [2, 7, 3], [4, 7, 3], [4, 7, 10]])
  console.log(`${count} run(s), ${workers} workers, pool of ${max}:`, JSON.stringify(await runs(count, workers, max)))

{ // who has them
  const pools = ['worktree-login', 'worktree-api'].map((app, i) => new pg.Pool({ ...base, user: 'tests', max: 5 + i, application_name: app, idleTimeoutMillis: 0 }))
  await Promise.all(pools.flatMap((p, i) => Array.from({ length: 5 + i }, () => p.query('select pg_sleep(0.2)'))))
  console.log(sh(`docker exec pg-clients-trial psql -U postgres -c "select application_name, state, count(*), max(now() - state_change) as longest from pg_stat_activity where backend_type = 'client backend' group by 1, 2 order by 3 desc"`))
  await Promise.all(pools.map(p => p.end()))
  await killed()
}
{ // a limit for each checkout: its own role
  await query({ ...base, user: 'postgres' }, "create role limited login password 'x' connection limit 3")
  const cs = Array.from({ length: 5 }, () => new pg.Client({ ...base, user: 'limited' })), r = await Promise.allSettled(cs.map(c => c.connect()))
  console.log('role with connection limit 3:', r.map(x => x.status === 'fulfilled' ? 'ok' : x.reason.code + ' ' + x.reason.message)); await Promise.allSettled(cs.map(c => c.end()))
}
for (const m of [100, 300, 1000]) {
  await server(`postgres:18 -c max_connections=${m}`)
  const before = mem(), open = []
  for (let i = 0; i < m - 5; i++) { const c = new pg.Client({ ...base, user: 'postgres' }); c.on('error', () => {}); try { await c.connect(); open.push(c) } catch (e) { console.log(i, e.message); break } }
  console.log(`max_connections=${m}: container ${before} MB when idle, ${mem()} MB with ${open.length} idle connections`)
  await Promise.all(open.map(c => c.end()))
}
await server('postgres:18 -c max_connections=300 -c client_connection_check_interval=1000')
console.log('with client_connection_check_interval=1000:'); await killed()
console.log('4 runs, 7 workers, pool of 10, max_connections=300:', JSON.stringify(await runs(4, 7, 10)))
await query({ ...base, user: 'postgres' }, "alter system set max_connections = 400"); await query({ ...base, user: 'postgres' }, 'select pg_reload_conf()')
console.log('alter system, reload:', (await query({ ...base, user: 'postgres' }, 'show max_connections'))[0].max_connections, '| pending restart:', (await query({ ...base, user: 'postgres' }, "select pending_restart from pg_settings where name = 'max_connections'"))[0].pending_restart)
sh('docker restart pg-clients-trial'); await sleep(4); console.log('after restart:', (await query({ ...base, user: 'postgres' }, 'show max_connections'))[0].max_connections, '(the command line of this container says 300)')
sh('docker rm -f pg-clients-trial'); process.exit(0)
