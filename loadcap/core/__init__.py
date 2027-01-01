"""The coordinator's state machine, split by concern. `Core` is assembled from one mixin per module:

    config     paths, ports, isolation, constants
    settings_table  every setting: default, allowed values, meaning
    scrub      scrubbing of everything that may leave the machine
    procs      process identity, groups, priority, footprint, peer throttler, external cap
    validate   input validation for API records
    base       CoreBase: database, in-memory state, settings, events, outbox
    sessions   agent sessions, heartbeats, inbox
    records    tabs, ideas, plans, metrics and other research records
    jobs       jobs, liveness, signal authority, pause/stop/resume
    relaunch   relaunching and launching jobs, Kaggle re-pushes, startup adoption
    progress   state/progress reports, resume checks, relay drains, silent jobs
    sleep      sleep and wake
    scheduler  leases, admission, queue, reaping, housekeeping
    learned    sizes learned from a command's earlier runs
    real_use   the cores running jobs really use
    over_use   jobs that use far more memory than they asked for: the guard's first, and a word to their starter
    waiting    what a queued lease waits for
    paused     what a paused job keeps, and what waits for it
    held       a job that is paused while it waits in the queue
    unwaited   running jobs that nobody waits for any more
    when       rules by situation: lower caps while somebody is there, on battery, at certain hours
    order      who is next: holds that hold up nobody, agents taking turns
    limits_lock  "limits_locked" in config.json: limits can only be made stricter
    places     places kept for `loadcap run --max-wait`
    slots      named slots: a simulator, a port, a test database
    job_limits CPU and memory limits of one job
    alone      a job that fits only without the RAM headroom
    gradle     the memory of a Gradle daemon that waits for the next build
    calm       start only while other programs leave enough of the CPU
    disk       waiting for free disk space
    guard      swap/RAM guard and stop escalation (SIGTERM/SIGKILL gate)
    fans       fan limit and live CPU cap
    throttle   freezing, priority, SIGSTOP/SIGCONT slices (gate), watchdog
    anomalies  anomaly flags
    snapshot   dashboard state and the public snapshot
    relay      the optional relay

The names of most of these modules can be imported from `loadcap.core`. Rebinding one of them here (`loadcap.core.now = ...`,
as tests do) rebinds it in every module of the package that uses it.
"""
import sys as _sys
import types as _types

from . import (alone, anomalies, base, calm, config, disk, fans, gradle, guard, held, job_limits, jobs, learned, limits_lock, order, over_use, paused, places, procs,  # noqa: F401
               progress, real_use, records, relaunch, relay, scheduler, scrub, sessions, settings_table, sleep, slots, snapshot, throttle,
               unwaited, validate, waiting, when)
from .config import *  # noqa: F401,F403
from .scrub import *  # noqa: F401,F403
from .procs import *  # noqa: F401,F403
from .validate import *  # noqa: F401,F403
from .anomalies import *  # noqa: F401,F403
from .snapshot import *  # noqa: F401,F403
from .base import *  # noqa: F401,F403
from .sessions import *  # noqa: F401,F403
from .records import *  # noqa: F401,F403
from .jobs import *  # noqa: F401,F403
from .relaunch import *  # noqa: F401,F403
from .progress import *  # noqa: F401,F403
from .sleep import *  # noqa: F401,F403
from .scheduler import *  # noqa: F401,F403
from .learned import *  # noqa: F401,F403
from .real_use import *  # noqa: F401,F403
from .waiting import *  # noqa: F401,F403
from .order import *  # noqa: F401,F403
from .alone import *  # noqa: F401,F403
from .disk import *  # noqa: F401,F403
from .guard import *  # noqa: F401,F403
from .fans import *  # noqa: F401,F403
from .throttle import *  # noqa: F401,F403
from .relay import *  # noqa: F401,F403


class Core(sessions.SessionsMixin,
           records.RecordsMixin,
           jobs.JobsMixin,
           relaunch.RelaunchMixin,
           progress.ProgressMixin,
           sleep.SleepMixin,
           scheduler.SchedulerMixin,
           learned.LearnedMixin,
           real_use.RealUseMixin,
           over_use.OverUseMixin,
           waiting.WaitingMixin,
           unwaited.UnwaitedMixin,
           when.WhenMixin,
           order.OrderMixin,
           places.PlacesMixin,
           slots.SlotsMixin,
           held.HeldMixin,
           paused.PausedMixin,
           alone.AloneMixin,
           gradle.GradleMixin,
           disk.DiskMixin,
           guard.GuardMixin,
           fans.FansMixin,
           throttle.ThrottleMixin,
           job_limits.JobLimitsMixin,
           anomalies.AnomaliesMixin,
           snapshot.SnapshotMixin,
           relay.RelayMixin,
           base.CoreBase):
    """The coordinator: one instance per process, over one database (see loadcap/app.py)."""


_SUBMODULES = (config, scrub, procs, validate, anomalies, snapshot, base, sessions, records, jobs, relaunch, progress, sleep, scheduler, learned, limits_lock, real_use, over_use, waiting, unwaited, when, order, places, slots, held, alone, gradle, calm, disk, guard, fans, throttle, job_limits, relay)


class _Package(_types.ModuleType):
    def __setattr__(self, name, value):
        _types.ModuleType.__setattr__(self, name, value)
        for m in _SUBMODULES:
            if name in vars(m):
                setattr(m, name, value)


_sys.modules[__name__].__class__ = _Package
