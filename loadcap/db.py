"""SQLite (WAL) storage. One connection guarded by a lock; all calls are short."""
import contextlib
import json
import logging
import os
import shutil
import sqlite3
import threading
import time

from . import system

LOG = logging.getLogger("loadcap")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  id TEXT PRIMARY KEY, name TEXT, task TEXT, priority INTEGER DEFAULT 2, cwd TEXT,
  status TEXT DEFAULT 'active', holding TEXT DEFAULT '', created_at REAL, last_heartbeat REAL,
  ended_at REAL, source TEXT DEFAULT 'agent', private INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS tabs (
  id TEXT PRIMARY KEY, session_id TEXT, title TEXT, source TEXT DEFAULT 'agent',
  private INTEGER DEFAULT 0, created_at REAL, updated_at REAL, idea TEXT, plan TEXT,
  health TEXT, health_checked_at REAL, facts TEXT);
CREATE TABLE IF NOT EXISTS recaps (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tab_id TEXT, msg TEXT, source TEXT DEFAULT 'agent',
  private INTEGER DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS decisions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tab_id TEXT, session_id TEXT, what TEXT, why TEXT,
  source TEXT DEFAULT 'agent', private INTEGER DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS jobs (
  id TEXT PRIMARY KEY, session_id TEXT, tab_id TEXT, backend TEXT, label TEXT,
  state TEXT DEFAULT 'running', reason TEXT, end_reason TEXT, needs_mac INTEGER DEFAULT 0,
  resume_cmd TEXT, checkpoint_dir TEXT, pid INTEGER, job_token TEXT, token_hash TEXT,
  step INTEGER, total_steps INTEGER, epoch REAL, last_checkpoint_at REAL, last_progress_at REAL,
  compute_s REAL, vram_pct REAL, desired TEXT DEFAULT 'running', exit_after_save INTEGER DEFAULT 0,
  stop_after_epoch INTEGER DEFAULT 0, cancel_requested INTEGER DEFAULT 0, exited INTEGER DEFAULT 0,
  released INTEGER DEFAULT 0, paused_at REAL, running_since REAL, relay_sent TEXT,
  created_at REAL, updated_at REAL, source TEXT DEFAULT 'agent', private INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS leases (
  id TEXT PRIMARY KEY, session_id TEXT, job_id TEXT, backend TEXT, cpu_cores REAL DEFAULT 0,
  ram_gb REAL DEFAULT 0, gpu INTEGER DEFAULT 0, vram_gb REAL DEFAULT 0, est_minutes REAL,
  status TEXT, reason TEXT, created_at REAL, granted_at REAL, released_at REAL);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, tab_id TEXT, msg TEXT,
  level TEXT DEFAULT 'info', source TEXT DEFAULT 'agent', private INTEGER DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS metrics (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, tab_id TEXT, job_id TEXT, run TEXT,
  version TEXT, step REAL, name TEXT, value REAL, source TEXT DEFAULT 'agent',
  private INTEGER DEFAULT 0, created_at REAL);
CREATE INDEX IF NOT EXISTS metrics_series ON metrics(run, name, step);
CREATE INDEX IF NOT EXISTS metrics_recent ON metrics(run, name, id);
CREATE TABLE IF NOT EXISTS versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT, artifact TEXT, version TEXT, kind TEXT, session_id TEXT,
  tab_id TEXT, where_ TEXT, metric TEXT, change TEXT, source TEXT DEFAULT 'agent',
  private INTEGER DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS baselines (
  id INTEGER PRIMARY KEY AUTOINCREMENT, tab_id TEXT, data TEXT, source TEXT DEFAULT 'research',
  private INTEGER DEFAULT 0, created_at REAL);
CREATE TABLE IF NOT EXISTS panels (
  panel_id TEXT PRIMARY KEY, tab_id TEXT, title TEXT, kind TEXT, spec TEXT,
  source TEXT DEFAULT 'agent', zone TEXT, private INTEGER DEFAULT 0, updated_at REAL);
CREATE TABLE IF NOT EXISTS flags (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, job_id TEXT, tab_id TEXT, rule TEXT,
  key TEXT, msg TEXT, created_at REAL, resolved_at REAL);
CREATE TABLE IF NOT EXISTS outbox (
  id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, kind TEXT, payload TEXT,
  created_at REAL, delivered_at REAL);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS capacity (backend TEXT PRIMARY KEY, data TEXT, session_id TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS command_sizes (key TEXT PRIMARY KEY, name TEXT, data TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS sandbox_sizes (key TEXT PRIMARY KEY, name TEXT, data TEXT, updated_at REAL);
CREATE TABLE IF NOT EXISTS quarantine (
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, kind TEXT, item TEXT, error TEXT, created_at REAL);
"""

JSON_COLS = {"idea", "plan", "health", "facts", "spec", "data", "payload", "value", "resources", "relay_seq", "slots", "nested", "elsewhere"}
BOOL_COLS = {"private", "needs_mac", "exit_after_save", "stop_after_epoch", "cancel_requested",
             "exited", "released", "gpu", "reported", "pid_self", "resume_owed", "relaunch_wait", "presumed_gone",
             "follows", "claimed", "fresh_pending", "fresh_start", "relaunch_confirm", "older_pending", "accept_older", "unnamed"}


MIGRATIONS = (      # additive only; each one fails harmlessly once it has been applied
    "ALTER TABLE jobs ADD COLUMN reported INTEGER DEFAULT 0",
    "ALTER TABLE baselines ADD COLUMN session_id TEXT",
    "ALTER TABLE panels ADD COLUMN session_id TEXT",
    "ALTER TABLE flags ADD COLUMN private INTEGER DEFAULT 0",
    "ALTER TABLE leases ADD COLUMN private INTEGER DEFAULT 0",
    "ALTER TABLE events ADD COLUMN job_id TEXT",
    # when the process behind jobs.pid was created (psutil create_time): tells a job's process from
    # another one that got the same pid later
    "ALTER TABLE jobs ADD COLUMN pid_started REAL",
    # jobs.pid was reported by client.py about itself ("self_pid": true): one of the two kinds of process
    # the guard may signal (the running coordinator must also have heard that report itself)
    "ALTER TABLE jobs ADD COLUMN pid_self INTEGER DEFAULT 0",
    # the process group the coordinator created for the job (launch_mac_job) and its leader's start time
    "ALTER TABLE jobs ADD COLUMN launch_pgid INTEGER",
    "ALTER TABLE jobs ADD COLUMN launch_started REAL",
    "ALTER TABLE jobs ADD COLUMN stop_gen INTEGER DEFAULT 0",       # the guard's stop requests for this job, counted
    "ALTER TABLE jobs ADD COLUMN resume_owed INTEGER DEFAULT 0",    # Resume arrived after a SIGTERM: relaunch once
    "ALTER TABLE jobs ADD COLUMN relaunch_wait INTEGER DEFAULT 0",  # a Mac relaunch waiting for admission
    "ALTER TABLE jobs ADD COLUMN relaunch_lease TEXT",              # ...and the lease requested for it
    "ALTER TABLE jobs ADD COLUMN launch_gen INTEGER DEFAULT 0",     # Kaggle: Resumes that queued a push
    "ALTER TABLE jobs ADD COLUMN dispatched_gen INTEGER DEFAULT 0",  # Kaggle: the last launch_gen that was pushed
    "ALTER TABLE capacity ADD COLUMN private INTEGER DEFAULT 0",
    # the coordinator took the job's runtime/process to be gone because it had been silent (Core.check_silent);
    # cleared by the next report from the job
    "ALTER TABLE jobs ADD COLUMN presumed_gone INTEGER DEFAULT 0",
    # what the job's lease asked for (JSON: cpu_cores, ram_gb, gpu, vram_gb, est_minutes, private), kept on the
    # job so that a relaunch can ask again after housekeeping has deleted the old lease rows
    "ALTER TABLE jobs ADD COLUMN resources TEXT",
    "ALTER TABLE jobs ADD COLUMN step_rate REAL",                   # recent steps per second of compute
    # the last relay item applied per list (JSON: {p, m, pt, mt}): a drained item is applied once (app.relay_drain)
    "ALTER TABLE jobs ADD COLUMN relay_seq TEXT",
    "ALTER TABLE jobs ADD COLUMN cwd TEXT",                         # where the job was started (client.py sends os.getcwd()): a relaunch runs there
    # a relaunch reported that it found no checkpoint although the job had made progress: it is held until
    # the user presses Resume (fresh_pending), which lets it start from step 0 (fresh_start, in the control doc)
    "ALTER TABLE jobs ADD COLUMN fresh_pending INTEGER DEFAULT 0",
    "ALTER TABLE jobs ADD COLUMN fresh_start INTEGER DEFAULT 0",
    # Resume of a job that was only taken to be gone, with nobody to confirm that its old run has stopped:
    # the first Resume asks, the second one launches
    "ALTER TABLE jobs ADD COLUMN relaunch_confirm INTEGER DEFAULT 0",
    # (no longer written or read: an unmeasured reservation stays charged until the lease is released)
    "ALTER TABLE leases ADD COLUMN first_report_at REAL",
    # when a tab's plan and facts were last written (health has health_checked_at): what was written before the
    # visibility boundary (Core: visibility_boundary) is withheld from the public snapshot
    "ALTER TABLE tabs ADD COLUMN plan_at REAL",
    "ALTER TABLE tabs ADD COLUMN facts_at REAL",
    # a relaunch reported that it resumed from a checkpoint more than 15 minutes of work behind the last known
    # step (older_step): it is held (older_pending) until the user's Resume accepts that checkpoint (accept_older,
    # in the control doc); until then jobs.step keeps the last known step
    "ALTER TABLE jobs ADD COLUMN older_pending INTEGER DEFAULT 0",
    "ALTER TABLE jobs ADD COLUMN accept_older INTEGER DEFAULT 0",
    "ALTER TABLE jobs ADD COLUMN older_step INTEGER",
    # for the dashboard's board: when the job finished (cleared if it is started again), since when its relaunch
    # has been waiting for admission, and how often it was relaunched (by the coordinator itself, or handed to its session)
    "ALTER TABLE jobs ADD COLUMN ended_at REAL",
    "ALTER TABLE jobs ADD COLUMN waiting_since REAL",
    "ALTER TABLE jobs ADD COLUMN relaunches INTEGER DEFAULT 0",
    # an anomaly flag computed from metric rows, and its event: the lowest metric id among its inputs (published
    # only while those rows would be; NULL on rows from before: withheld, see core.METRIC_RULES)
    "ALTER TABLE flags ADD COLUMN inputs_from INTEGER",
    "ALTER TABLE events ADD COLUMN inputs_from INTEGER",
    "ALTER TABLE leases ADD COLUMN disk_gb REAL DEFAULT 0",         # `loadcap run --disk` (core/disk.py)
    # a finished cloud job whose relay lists may still hold items: drained until a drain finds them empty
    "ALTER TABLE jobs ADD COLUMN final_drain INTEGER DEFAULT 0",
    # a Mac job said it exited while its process is still there (a notebook kernel): since when (NULL: not so).
    # Its lease stays and its stop is not complete until that process has gone (Core._lingering)
    "ALTER TABLE jobs ADD COLUMN linger_since REAL",
    # the sizes of the lease that loadcap chose itself ("cpu_cores,ram_gb"): cut to fit (Core.fit_guess)
    "ALTER TABLE leases ADD COLUMN guessed TEXT",
    # the latest stop request (stop_gen) is the user's Stop, not the guard's: a restarted coordinator goes on with it
    "ALTER TABLE jobs ADD COLUMN stop_forced INTEGER DEFAULT 0",
    # the `loadcap run` that waits to start the command (process_id.py): once it is gone, nobody will (Core._reap_waiters)
    "ALTER TABLE jobs ADD COLUMN waiter_pid INTEGER",
    "ALTER TABLE jobs ADD COLUMN waiter_birth REAL",
    # its processes in a container that shares the host's network (JSON: [[pid, birth], ...] as they are in there: the `loadcap
    # run`, or client.py). Such a job has no pid here: nothing is signalled, and only its silence tells that it is gone
    "ALTER TABLE jobs ADD COLUMN elsewhere TEXT",
    # a lease that was granted although it goes below the RAM headroom, because nothing of ours ran: the GB that are
    # expected to stay free next to it (Core._alone). NULL: an ordinary lease
    "ALTER TABLE leases ADD COLUMN alone REAL",
    # how long the command of a `loadcap run` ran, in seconds, without its time in the queue (Core._run_seconds).
    # NULL: not known, or a job of another kind (compute_s)
    "ALTER TABLE jobs ADD COLUMN run_s REAL",
    # whose turn a lease takes (core/order.py). NULL: not known
    "ALTER TABLE leases ADD COLUMN agent TEXT",
    # when another job first started before it, while only a rule by situation kept it waiting (others do for a while:
    # when.RULE_PATIENCE_S). NULL: none has
    "ALTER TABLE leases ADD COLUMN passed INTEGER",
    "CREATE INDEX IF NOT EXISTS leases_agent ON leases(agent, created_at)",
    # the named slots of a lease (JSON: {name: the value it got or null}; core/slots.py). NULL: none
    "ALTER TABLE leases ADD COLUMN slots TEXT",
    # the limits of one job in cores and GB (NULL: none), and whether its `loadcap run` looks for changes (job_limits.py)
    "ALTER TABLE jobs ADD COLUMN max_cpu REAL",
    "ALTER TABLE jobs ADD COLUMN max_ram REAL",
    "ALTER TABLE jobs ADD COLUMN follows INTEGER DEFAULT 0",
    # when the process behind jobs.pid was started, by the clock as it was then: pid_started only tells processes apart
    "ALTER TABLE jobs ADD COLUMN started_at REAL",
    # what every round of the background loops looks for: a few rows among all the finished ones, which are kept
    "CREATE INDEX IF NOT EXISTS leases_status ON leases(status)",
    "CREATE INDEX IF NOT EXISTS jobs_open ON jobs(created_at) WHERE state != 'finished'",
    "CREATE INDEX IF NOT EXISTS jobs_relaunch_wait ON jobs(relaunch_wait) WHERE relaunch_wait=1",
    "CREATE INDEX IF NOT EXISTS jobs_lingering ON jobs(linger_since) WHERE linger_since IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS jobs_final_drain ON jobs(final_drain) WHERE final_drain=1",
    # the newest finished jobs, in the state and in the pages of the history (core/snapshot.py, LAST_CHANGE)
    "CREATE INDEX IF NOT EXISTS jobs_finished ON jobs(COALESCE(ended_at, updated_at, created_at), updated_at) WHERE state='finished'",
    "CREATE INDEX IF NOT EXISTS jobs_tab ON jobs(tab_id) WHERE tab_id IS NOT NULL",
    # the open sessions and those of the last day, and the leases of the last hour (each `loadcap run` leaves one of both)
    "CREATE INDEX IF NOT EXISTS sessions_status ON sessions(status, ended_at)",
    "CREATE INDEX IF NOT EXISTS leases_released ON leases(released_at)",
    # what a session has not fetched yet: each heartbeat looks for it
    "CREATE INDEX IF NOT EXISTS outbox_unread ON outbox(session_id) WHERE delivered_at IS NULL",
    # how a relaunch starts resume_cmd with a memory limit: the `loadcap run -q` in front of it. NULL: nobody said (relaunch_cmd)
    "ALTER TABLE jobs ADD COLUMN resume_run TEXT",
    # a `loadcap run` job: may its command start at any moment (core/held.py)? 0: not before it has asked (POST
    # /jobs/{id}/claim), or never any more; 1: it has asked; NULL: an older one, that doesn't ask: as soon as it has its lease
    "ALTER TABLE jobs ADD COLUMN claimed INTEGER",
    # why nobody holds its memory limit, as its `loadcap run` said (a key of run_memory.TROUBLE), or NULL
    "ALTER TABLE jobs ADD COLUMN ram_watch TEXT",
    # every `loadcap run` inside the job of a lease (JSON: [[pid, birth], ...]; core/nested.py). NULL: there was none
    "ALTER TABLE leases ADD COLUMN nested TEXT",
    # what a job waited for in the queue most of the time, in words (Core.note_wait). NULL: it didn't wait, or that is not known
    "ALTER TABLE jobs ADD COLUMN waited_for TEXT",
    # its label is only its command line, so it isn't published (sandbox_status.command_name)
    "ALTER TABLE jobs ADD COLUMN unnamed INTEGER DEFAULT 0",
    # the priority at granted_at (core/order.py). NULL before the grant or if it predates this column
    "ALTER TABLE leases ADD COLUMN grant_priority INTEGER",
)


FULL = "database or disk is full"       # (sqlite's words; Python 3.9 doesn't give its error codes)
LOCKED = "database is locked"
MEMORY_MOST = 256 * 1024 * 1024         # a longer history is not copied into memory
ROOM = 32 * 1024 * 1024                 # free space beside the copy, before it is written back


def _put_aside_damaged(path):
    """A file that sqlite can't read is renamed, so that loadcap starts with a new one: otherwise it never would again, or answered
    with errors. (The check takes about 0.02 s for 50 MB.)"""
    if not os.path.exists(path):
        return
    conn = sqlite3.connect(path)
    try:
        said = conn.execute("PRAGMA quick_check(1)").fetchone()[0]
    except sqlite3.DatabaseError as e:
        if type(e) is not sqlite3.DatabaseError:        # (its subclasses: locked, not readable, ...)
            return
        said = str(e)
    finally:
        conn.close()
    if said == "ok":
        return
    aside = "%s.damaged-%s" % (path, time.strftime("%Y%m%d-%H%M%S"))
    for end in ("-wal", "-shm", ""):
        if os.path.exists(path + end):
            os.replace(path + end, aside + end)
    LOG.error("%s was damaged (%s). It is now %s, and loadcap starts with empty data", path, said.split("\n")[-1], aside)


def _not_locked(status, _left, _pages):
    """For Connection.backup(), which would try for ever to read or write a file that somebody has locked."""
    if status & 255 in (5, 6):          # (SQLITE_BUSY, SQLITE_LOCKED)
        raise sqlite3.OperationalError(LOCKED)


class DB:
    """The file, except while its disk is full: then everything goes on in a copy in memory. The guard, Stop and the queue need
    each step of theirs stored, and a full disk is no reason for them to stand still. What was in memory is written back when
    there is room (back_to_disk); if the coordinator ends before that, the changes since are lost. The same while another program
    has locked the file for longer than sqlite waits: whoever may read it can do that, a command in an agent's sandbox too."""

    def __init__(self, path, _reader=False):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        if not _reader:
            system.private_file(path)
            _put_aside_damaged(path)
            system.private_file(path)
        self.path = path
        self.locked = False             # is a lock the reason for the copy in memory, and not a full disk?
        self._file, self._written = None, 0         # the connection to the file while the copy is in use; rows written by earlier ones
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            if _reader:
                self.conn.execute("PRAGMA query_only=ON")
                self.conn.execute("PRAGMA cache_size=-2000")
                return
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA cache_size=-4000")  # ~4 MB page cache, keeps RSS small
            self.conn.executescript(SCHEMA)
            for sql in MIGRATIONS:
                try:
                    self.conn.execute(sql)
                except sqlite3.OperationalError:
                    pass
        self._opened = os.stat(path)

    def gone(self):
        """Has the file been deleted, or another one put in its place? What is open is then of no use any more."""
        try:
            return not os.path.samestat(os.stat(self.path), self._opened)
        except FileNotFoundError:
            return True
        except OSError:
            return False

    @property
    def in_memory(self):
        return self._file is not None

    def _to_memory(self, why=FULL):
        """The disk is full, or the file LOCKED: from now on `conn` is a copy in memory. -> did that work? (With the lock, and in no transaction.)"""
        if self.in_memory:
            return False
        copy = None
        try:
            if self._size() > MEMORY_MOST:
                return False
            copy = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
            copy.row_factory = sqlite3.Row
            self.conn.backup(copy, progress=_not_locked)
        except (sqlite3.Error, MemoryError):
            if copy is not None:
                copy.close()
            return False
        self._file, self.locked = self._swap(copy), why == LOCKED
        if self.locked:
            LOG.error("another program keeps %s locked: going on in memory until it lets go", self.path)
        else:
            LOG.error("the disk with %s is full: going on in memory until there is room", self.path)
        return True

    def back_to_disk(self):
        """Write the copy in memory back into the file, if there is room for it now. -> did it?"""
        with self.lock:
            if not self.in_memory or self.conn.in_transaction:
                return False
            try:
                # (the copy goes through the WAL first. One that doesn't fit would fill the disk again)
                if shutil.disk_usage(os.path.dirname(self.path)).free < 2 * self._size() + ROOM:
                    return False
                self._file.execute("PRAGMA busy_timeout=0")         # (tried again and again: nobody is to wait for that)
                self.conn.backup(self._file, progress=_not_locked)
            except (OSError, sqlite3.Error):
                return False
            self._file.execute("PRAGMA busy_timeout=5000")
            self._swap(self._file).close()
            self._file, self.locked = None, False
            LOG.warning("%s can be written to again, and is up to date", self.path)
            return True

    def _swap(self, conn):
        """Go on with this connection. -> the one before"""
        old, self.conn = self.conn, conn
        self._written += old.total_changes - conn.total_changes       # (so that writes() goes on from where it was)
        return old

    def _size(self):
        return self.conn.execute("PRAGMA page_count").fetchone()[0] * self.conn.execute("PRAGMA page_size").fetchone()[0]

    def _run(self, sql, args=()):
        try:
            return self.conn.execute(sql, args)
        except sqlite3.OperationalError as e:
            if str(e) not in (FULL, LOCKED) or self.conn.in_transaction or not self._to_memory(str(e)):     # (in a transaction: write_tx)
                raise
            return self.conn.execute(sql, args)

    def reader(self):
        """A second, read-only connection with its own lock, for long reads (state and snapshot
        building) in a worker thread: in WAL mode it never waits for, or blocks, the writer."""
        return DB(self.path, _reader=True)

    @staticmethod
    def _decoder(cursor):
        """-> what makes a dict of one row of this result. (A job has over 60 columns. Which of them need a look is worked out once, and
        dict(row) would search the row for each name: both together took most of the time that a long history needs.)"""
        names = [c[0] for c in cursor.description or ()]
        in_json, in_bool = [k for k in names if k in JSON_COLS], [k for k in names if k in BOOL_COLS and k not in JSON_COLS]

        def decode(row):
            d = dict(zip(names, row))
            for k in in_json:
                if isinstance(d[k], str):
                    try:
                        d[k] = json.loads(d[k])
                    except ValueError:
                        pass
            for k in in_bool:
                if d[k] is not None:
                    d[k] = bool(d[k])
            return d
        return decode

    def q(self, sql, args=()):
        with self.lock:
            cursor = self.conn.execute(sql, args)
            return list(map(self._decoder(cursor), cursor.fetchall()))

    def one(self, sql, args=()):
        with self.lock:
            cursor = self.conn.execute(sql, args)
            row = cursor.fetchone()
            return None if row is None else self._decoder(cursor)(row)

    def writes(self):
        """How many rows this connection has written. (Every write goes through it: the same number means nothing changed.)"""
        with self.lock:
            return self._written + self.conn.total_changes

    def x(self, sql, args=()):
        with self.lock:
            return self._run(sql, args).lastrowid

    @contextlib.contextmanager
    def read_tx(self):
        """`with db.read_tx():` everything read inside sees one consistent state of the database (one
        WAL read transaction). The connection's lock is held throughout, so no other thread's read
        lands inside the transaction; calls may nest."""
        with self.lock:
            outer = not self.conn.in_transaction
            if outer:
                self.conn.execute("BEGIN")
            try:
                yield self
            finally:
                if outer:
                    self.conn.execute("COMMIT")

    @contextlib.contextmanager
    def savepoint(self):
        """`with db.savepoint():` inside a write_tx: what is written inside is undone if it raises (the
        exception is raised again), without undoing the rest of the transaction."""
        with self.lock:
            self.conn.execute("SAVEPOINT part")
            try:
                yield self
            except BaseException:
                self.conn.execute("ROLLBACK TO part")
                self.conn.execute("RELEASE part")
                raise
            self.conn.execute("RELEASE part")

    def tx(self, statements):
        """Run several (sql, args) statements as one transaction: all of them or none."""
        def store():
            for sql, args in statements:
                self.conn.execute(sql, args)
        self.whole(store)

    @contextlib.contextmanager
    def write_tx(self):
        """`with db.write_tx():` every statement inside is committed together, or none of them (an
        exception rolls back and is raised again). The connection's lock is held throughout, so another
        thread's statements wait instead of landing inside the transaction; calls may nest (the
        outermost one commits). A full disk undoes it and raises, too; the next one is made in memory."""
        with self.lock:
            outer = not self.conn.in_transaction
            if outer:
                self._run("BEGIN IMMEDIATE")
            try:
                yield self
                if outer:
                    self.conn.execute("COMMIT")
            except BaseException as e:
                if outer:
                    if self.conn.in_transaction:        # (sqlite may have ended it by itself)
                        self.conn.execute("ROLLBACK")
                    if isinstance(e, sqlite3.OperationalError) and str(e) == FULL:
                        self._to_memory()
                raise

    def whole(self, write):
        """write() in one write_tx. If that is where the disk turns out to be full, it is done once more, in memory."""
        before = self.in_memory
        try:
            with self.write_tx():
                return write()
        except sqlite3.OperationalError:
            if before or not self.in_memory:
                raise
        with self.write_tx():
            return write()

    @staticmethod
    def _enc(k, v):
        if k in JSON_COLS and not isinstance(v, str) and v is not None:
            return json.dumps(v)
        if isinstance(v, bool):
            return int(v)
        return v

    def insert(self, table, row, replace=False):
        keys = list(row.keys())
        sql = "INSERT %s INTO %s (%s) VALUES (%s)" % (
            "OR REPLACE" if replace else "", table, ",".join(keys), ",".join("?" * len(keys)))
        return self.x(sql, [self._enc(k, row[k]) for k in keys])

    def update(self, table, key_col, key, fields):
        if not fields:
            return
        sets = ",".join("%s=?" % k for k in fields)
        self.x("UPDATE %s SET %s WHERE %s=?" % (table, sets, key_col),
               [self._enc(k, v) for k, v in fields.items()] + [key])

    def kv_get(self, key, default=None):
        r = self.one("SELECT value FROM kv WHERE key=?", (key,))
        return default if r is None else r["value"]  # already JSON-decoded by _decoder

    def kv_set(self, key, value):
        self.x("INSERT OR REPLACE INTO kv (key, value) VALUES (?, ?)", (key, json.dumps(value)))
