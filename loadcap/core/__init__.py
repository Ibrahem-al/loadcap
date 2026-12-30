"""The coordinator's state machine, split by concern. `Core` is assembled from one mixin per module:

    config     paths, ports, isolation, settings defaults, constants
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
    waiting    what a queued lease waits for
    places     places kept for `loadcap run --max-wait`
    alone      a job that fits only without the RAM headroom
    over_use   whom the guard asks to stop first
    guard      swap/RAM guard and stop escalation (SIGTERM/SIGKILL gate)
    fans       fan limit and live CPU cap
    throttle   freezing, priority, SIGSTOP/SIGCONT slices (gate), watchdog
    anomalies  anomaly flags
    snapshot   dashboard state and the public snapshot
    relay      the optional relay

Everything that used to be a module-level name of the single-file core is still importable from
`loadcap.core`. Rebinding one of them here (`loadcap.core.now = ...`, as tests do) rebinds it in every
module of the package that uses it, exactly as it did when this was one file.
"""
import sys as _sys
import types as _types

from . import (alone, anomalies, base, config, fans, guard, jobs, learned, over_use, places, procs, progress, records, relaunch,  # noqa: F401
               relay, scheduler, scrub, sessions, sleep, snapshot, throttle, validate, waiting)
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
from .waiting import *  # noqa: F401,F403
from .alone import *  # noqa: F401,F403
from .guard import *  # noqa: F401,F403
from .fans import *  # noqa: F401,F403
from .throttle import *  # noqa: F401,F403
from .relay import *  # noqa: F401,F403
from .config import VERSION  # noqa: F401
from .procs import _libproc  # noqa: F401
from .validate import ApiError, _Local  # noqa: F401
from .anomalies import _METRIC_FLAG_RE  # noqa: F401
from .scrub import _names  # noqa: F401
from .base import CoreBase
from .sessions import SessionsMixin
from .records import RecordsMixin
from .jobs import JobsMixin
from .relaunch import RelaunchMixin
from .progress import ProgressMixin
from .sleep import SleepMixin
from .scheduler import SchedulerMixin
from .learned import LearnedMixin
from .waiting import WaitingMixin
from .places import PlacesMixin
from .alone import AloneMixin
from .over_use import OverUseMixin
from .guard import GuardMixin
from .fans import FansMixin
from .throttle import ThrottleMixin
from .anomalies import AnomaliesMixin
from .snapshot import SnapshotMixin
from .relay import RelayMixin


class Core(SessionsMixin,
           RecordsMixin,
           JobsMixin,
           RelaunchMixin,
           ProgressMixin,
           SleepMixin,
           SchedulerMixin,
           LearnedMixin,
           WaitingMixin,
           PlacesMixin,
           AloneMixin,
           OverUseMixin,
           GuardMixin,
           FansMixin,
           ThrottleMixin,
           AnomaliesMixin,
           SnapshotMixin,
           RelayMixin,
           CoreBase):
    """The coordinator: one instance per process, over one database (see loadcap/app.py)."""


_SUBMODULES = (config, scrub, procs, validate, anomalies, snapshot, base, sessions, records, jobs, relaunch, progress, sleep, scheduler, learned, waiting, places, alone, over_use, guard, fans, throttle, relay)


class _Package(_types.ModuleType):
    def __setattr__(self, name, value):
        _types.ModuleType.__setattr__(self, name, value)
        for m in _SUBMODULES:
            if name in vars(m):
                setattr(m, name, value)


_sys.modules[__name__].__class__ = _Package
