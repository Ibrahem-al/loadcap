"""Paths, ports, instance isolation, default settings and the timing constants every part uses."""
import json
import logging
import os
import platform
import re
import shutil

from .. import __version__ as VERSION, system  # noqa: F401  (VERSION: re-exported)


HOME = os.path.expanduser("~")
# BASE is the installed package (the built dashboard, the Swift helper sources). DATA is where this
# instance writes (logs/, run/, bin/, the default state.db): ~/.loadcap, or LOADCAP_HOME.
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA = os.path.join(HOME, ".loadcap")
DATA = os.path.abspath(os.path.expanduser(os.environ.get("LOADCAP_HOME") or DEFAULT_DATA))
LOG_DIR = os.path.join(DATA, "logs")
RUN_DIR = os.path.join(DATA, "run")
PORT = int(os.environ.get("LOADCAP_PORT", "7777"))
DB_PATH = os.path.abspath(os.path.expanduser(os.environ.get("LOADCAP_DB") or os.path.join(DATA, "state.db")))
# Anything but the default instance (port 7777, ~/.loadcap/state.db) is a test instance: it must
# not read the relay token, call the real kaggle CLI or run the sleep watcher (which talks
# to :7777) unless that is asked for explicitly.
# LOADCAP_ISOLATED=1 forces test-instance behaviour, LOADCAP_ISOLATED=0 turns it off (a real second instance).
_ISO = os.environ.get("LOADCAP_ISOLATED", "")
ISOLATED = _ISO == "1" or (_ISO != "0" and (PORT != 7777 or bool(os.environ.get("LOADCAP_DB"))
                                             or DATA != os.path.abspath(DEFAULT_DATA)))
ALLOW_RELAY_TOKEN = not ISOLATED or os.environ.get("LOADCAP_ALLOW_RELAY_TOKEN") == "1"
ALLOW_KAGGLE = not ISOLATED or os.environ.get("LOADCAP_ALLOW_KAGGLE") == "1"
# ...nor does it start the fan monitor (tests feed readings in) or ask a peer throttler
ALLOW_FANWATCH = not ISOLATED or os.environ.get("LOADCAP_ALLOW_FANWATCH") == "1"
ALLOW_PEER = not ISOLATED or os.environ.get("LOADCAP_ALLOW_PEER") == "1"
# A peer throttler is another tool on this machine that slows processes by itself (a battery guard, a
# job queue). LOADCAP_PEER_PIDS_CMD names a command that prints the process groups it controls, one id
# per line; loadcap never slices those, so two throttlers never fight over one process. Unset: none.
PEER_PIDS_CMD = os.environ.get("LOADCAP_PEER_PIDS_CMD", "")




def _read_user_config():
    """LOADCAP_HOME/config.json: settings only the user changes, outside the HTTP API. Read once, at startup."""
    try:
        with open(os.path.join(DATA, "config.json")) as f:
            cfg = json.load(f)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


USER_CONFIG = _read_user_config()
# Relaunching a job's resume_cmd from the coordinator (Resume of a job whose process has exited) runs a
# shell command that came in over the local HTTP API. Off unless the user turns it on outside that API:
# LOADCAP_ALLOW_RELAUNCH=1 in the service's environment, or "allow_relaunch": true in LOADCAP_HOME/config.json
# (the environment variable wins). PUT /settings refuses to change it. Off: Resume of an exited job asks
# its agent session to relaunch it (the "relaunch" command), as for a job without a resume_cmd.
_RELAUNCH_ENV = os.environ.get("LOADCAP_ALLOW_RELAUNCH", "").strip().lower()
if _RELAUNCH_ENV in ("1", "true", "yes", "on"):
    ALLOW_RELAUNCH = True
elif _RELAUNCH_ENV in ("0", "false", "no", "off"):
    ALLOW_RELAUNCH = False
else:
    ALLOW_RELAUNCH = USER_CONFIG.get("allow_relaunch") is True
if system.refuse("relaunch"):
    ALLOW_RELAUNCH = False
RELAUNCH_SOURCE = ("LOADCAP_ALLOW_RELAUNCH" if _RELAUNCH_ENV else
                   "config.json" if "allow_relaunch" in USER_CONFIG else "default")
# jobs.reason of a job whose Resume would have relaunched it here, with relaunch off
RELAUNCH_OFF = system.refuse("relaunch") or (
                "relaunch from the coordinator is off: its agent session (or you) must start it again; "
                "to let loadcap relaunch it, set LOADCAP_ALLOW_RELAUNCH=1 or allow_relaunch in config.json")


# `loadcap run` inside an agent's sandbox that blocks 127.0.0.1 queues through loadcap/sandbox_queue.py.
# "sandbox_queue": false in LOADCAP_HOME/config.json turns that off. The folder belongs to this home and this port.
SANDBOX_QUEUE = USER_CONFIG.get("sandbox_queue") is not False
SANDBOX_DIR = os.path.join(RUN_DIR, "sandbox-%d" % PORT)
ENDINGS_DIR = os.path.join(RUN_DIR, "endings-%d" % PORT)     # ends that `loadcap run` could not report (run_endings.py)


def check_instance():
    """A test instance may never open the live database."""
    live = os.path.join(os.path.realpath(DEFAULT_DATA), "state.db")
    if ISOLATED and os.path.realpath(DB_PATH) == live:
        raise SystemExit("refusing to start: a non-default instance (LOADCAP_PORT=%d) would open the live "
                         "database %s; set LOADCAP_HOME (and LOADCAP_DB) to a temp dir" % (PORT, live))

DEFAULT_SETTINGS = {
    "backends": {"mac": True, "colab": True, "kaggle": True},
    "ram_headroom_gb": 8,            # placeholder: the default scales with the machine (default_ram_headroom_gb)
    "guard_mode": "growth",          # growth | strict
    "swap_growth_mb": 64,
    "pause_cloud_on_sleep": False,
    "keep_warm_minutes": 20,
    "stall_steps": 500,
    "public_site_url": "",           # (publishing is manual: there is no timed publish, see REMOVED_SETTINGS)
    "wake_grace_s": 180,
    "mac_gpu_slots": 1,              # Mac GPU jobs at once (0 = none)
    # the fan limit: quiet | balanced | full (no limit) | custom (fan_max_rpm). See Core.heat_tick.
    "fan_limit": "full",
    "fan_max_rpm": 3000,
    # caps on what Mac leases may add up to; 0 = no cap
    "max_cpu_cores": 0,
    "max_ram_gb": 0,
    "max_mac_jobs": 0,               # granted Mac leases at once (1 = one Mac job at a time)
    # live CPU-% cap (0 = off, or 10..95) and Tier 3 agent-child throttling
    "cpu_cap_pct": 0,
    "throttle_agent_children": True,
    "throttle_agent_duty": False,
    # `loadcap run` without --cpu/--ram: measure commands and size their next lease by it (core/learned.py)
    "learn_sizes": True,
    # Health, plan, facts, recaps and metrics written before the visibility boundary (Core: visibility_boundary)
    # are withheld from the public snapshot: an older version stored them without the "private" of the
    # envelope they came in. True: the user has looked at them and wants them published.
    "publish_pre_2026_11_30": False,
}


def default_ram_headroom_gb(total_gb):
    """The RAM headroom when the user has not set one: 15% of the machine's RAM, at least 1.5 GB and at
    most 8 GB (8 GB -> 1.5, 16 GB -> 2.4, 32 GB -> 4.8, 64 GB and up -> 8). A fixed 8 GB would refuse every
    lease on an 8 GB laptop and keep the guard tripped on a busy 16 GB one."""
    try:
        total = float(total_gb)
    except (TypeError, ValueError):
        return 8.0
    if not total > 0:
        return 8.0
    return min(8.0, max(1.5, round(total * 0.15, 1)))


FAN_PRESETS = {"quiet": 2000, "balanced": 3500, "full": None}
# whole numbers, with their bounds
INT_SETTINGS = {"fan_max_rpm": (1500, 7000), "max_cpu_cores": (0, None), "max_mac_jobs": (0, None), "mac_gpu_slots": (0, None),
                "cpu_cap_pct": (0, 95)}
# settings that are nobody's business but the user's: a change is logged in a private event
LOCAL_SETTINGS = {"fan_limit", "fan_max_rpm", "max_cpu_cores", "max_ram_gb", "max_mac_jobs", "mac_gpu_slots",
                  "cpu_cap_pct", "throttle_agent_children", "throttle_agent_duty", "learn_sizes", "publish_pre_2026_11_30"}
# Settings that no longer exist: a stored value is removed at startup, and PUT /settings refuses them.
REMOVED_SETTINGS = {"publish_auto_minutes": "timed auto-publish was removed: publishing is manual, a snapshot is "
                                            "sent only when Publish is pressed (POST /publish)"}
# Settings the HTTP API may never change, whoever asks (an agent can reach the API): PUT /settings refuses them.
API_LOCKED_SETTINGS = {"allow_relaunch": "can only be changed by you, outside the API: set LOADCAP_ALLOW_RELAUNCH=1 "
                                         "in the service's environment or \"allow_relaunch\": true in "
                                         "LOADCAP_HOME/config.json, then restart loadcap"}
JOB_STATES = {"running", "pausing", "paused", "resuming", "needs_relaunch", "finished"}
PAUSE_REASONS = {"user", "sleep", "guard", "quota", "heat"}
SOURCES = {"agent", "research", "user"}
LOWER_IS_BETTER = re.compile(r"loss|err|perplex|ppl|mse|mae|rmse|wer|cer|nll", re.I)
CKPT_MAX_AGE_S = 15 * 60
HEARTBEAT_TIMEOUT_S = 120
GUARD_GRACE_S = 45                   # how long the guard waits for a job it asked to save and stop
GUARD_TERM_GRACE_S = 60              # ...then SIGTERM; this long after it, SIGKILL (see Core._stops_tick)
GUARD_KILL_WAIT_S = 10               # a process still there this long after SIGKILL is given up on
PID_START_TOLERANCE_S = 0.001        # a pid is the job's process only if its creation time is exactly the stored one
GUARD_IDLE_S = 60                    # free RAM is short, no job of ours is there: the trip is over after this (guard_tick)
ALONE_AFTER_S = 30                   # a job that fits, but not next to the headroom, starts alone after this (alone.py)
ALONE_AFTER_STOP_S = 600             # ...and not before this long after the guard stopped a job
COOP_ONLY = "its process wasn't started by the coordinator or by client.py"
WAITING = "waiting for resources"    # jobs.reason of a Mac job whose relaunch waits for admission
JOB_ALIVE_S = 120                    # a job that reported this recently keeps its lease without session heartbeats
SILENT_S = 600                       # a job that should be reporting and has said nothing for this long is taken to be gone
DRAIN_FRESH_S = 300                  # ...for a cloud job only while the last relay drain that covered it is no older than this
KAGGLE_FIRST_REPORT_S = 1800         # ...but a Kaggle notebook that was just re-pushed gets this long for its first report
CONFIRM_STOPPED = "confirm the old run has stopped"             # jobs.reason: Resume asked for once more (request_resume)
NO_CHECKPOINT = "no checkpoint found; press Resume to start fresh"   # jobs.reason: a relaunch that found nothing to restore
# jobs.reason: a relaunch that resumed far behind the last known step (step X of Y, minutes of work lost)
OLDER_CHECKPOINT = "resumed from an older checkpoint (step %d of %d, about %d min lost); press Resume to continue from it"
DETACHED = "detached: its process now runs"                     # jobs.reason: see Core._attached
# ...as it is stored (and published): it never names the other job, which may be private. The successor's
# label goes into the job's event only (private when either job is). Older rows named it: see _public_reason.
DETACHED_REASON = DETACHED + " another job"
OLD_RUNNING = "the old process is still running"                # a relaunch waits for the job's previous process
DECLARE = "declare its resources: POST /leases for this job first"   # a relaunch under a cap with no known sizes
# a job that said it exited while its process is still there (a notebook kernel): flagged after this long
# (at once when the report says so itself, "process_alive": true)
LINGER_FLAG_S = 30
MAX_CWD = 1000
QUARANTINE_KEEP_DAYS = 30            # relay items and rows that could not be applied (table quarantine)
COOP_QUIET_S = 600                   # a guard stop request for a job without a pid whose session went quiet is given up on after this
STALE_EXPIRE_S = 86400               # a session without heartbeats for this long is as good as ended for its jobs without a pid
RELAY_SEQ_RESET_S = 60               # a lower relay seq this much later than the last applied one: the relay's counter started over
RESUME_LOSS_S = 15 * 60              # a relaunch that lost more work than this (at the job's recent rate) is flagged
# housekeeping (Core.housekeeping): what is deleted, and how often. Events and metrics are kept for good.
OUTBOX_KEEP_DAYS = 14                # delivered heartbeat items (commands, notes, changes)
SANDBOX_END_S = 15                   # `loadcap run` says how its command ended within this time
# how a finished job ended. "refused": its lease was; "not_started": the command could not be started; "unknown": the
# command of a `loadcap run` ended and nobody could say how. It may have succeeded, so nothing starts it again
END_REASONS = ("done", "failed", "cancelled", "stopped", "refused", "not_started", "unknown")
ENDED_AWAY = "ended while loadcap was away: check the output"
ENDED_UNSEEN = "ended, but its loadcap run could not say how: check the output"
LEASE_KEEP_DAYS = 30                 # released and refused leases
FLAG_KEEP_DAYS = 90                  # resolved anomaly flags
SIZE_KEEP_DAYS = 60                  # learned sizes of a command that has not run since
FLAG_COOLDOWN_MAX_S = 3600           # the longest flag cooldown in use: older in-memory cooldown entries are dropped
PLACE_KEEP_S = 600                   # the place in the queue of a `loadcap run --max-wait` that gave up (places.py)
HOUSEKEEPING_EVERY_S = 3600
# the fan limit & unified throttle controller (Core.heat_tick / Core.cpu_cap_tick)
HEAT_OVER_S = 6                      # a fan above the limit for this long: over the limit (cut fast)
HEAT_STEP_S = 12                     # one level up per this while over
HEAT_COOL_STEP_S = 30                # one level down per this below the release threshold (recover slowly)
HEAT_MARGIN_RPM = 300                # the release threshold: this far under the limit...
HEAT_MIN_MARGIN_RPM = 150            # ...but never less than this above the fans' own minimum speed (they never spin slower)
HEAT_LIMIT_OVER_MIN_RPM = 300        # a custom limit must be at least this far above the fans' minimum speed
HEAT_ATLIMIT_S = 60                  # at or under the limit (not under the release threshold) for this long: one level down
HEAT_PAUSE_S = 60                    # still over this long at level 5: a job is paused (and every this long, the next one)
HEAT_RESUME_S = 120                  # below the release threshold for this long: a job paused for heat is resumed
HEAT_STALE_S = 30                    # no reading from the fan monitor for this long: there are no readings
HEAT_NODATA_S = 1800                 # no usable reading for this long: the limit is suspended (everything released and resumed)
HEAT_DUTY = {2: 0.75, 3: 0.50, 4: 0.35, 5: 0.20}   # levels 2-5: the share of every slice a slowed job runs
HEAT_SLICE_S = 2.0
CPU_DUTY_FLOOR = 0.20                # hard duty floor (max ~1.6 s stop on a 2 s slice: no DataLoader/RPC timeouts)
CPU_RECOVER_STEP = 0.10              # recover slowly: +10% duty per CPU_RECOVER_S while under target
CPU_RECOVER_S = 5.0
TIER3_DUTY_FLOOR = 0.50              # opt-in agent-child slicing never drops below 50%
TIER3_HOT_CPU_PCT = 200.0            # opt-in agent-child slicing requires >200% CPU (2+ cores)...
TIER3_HOT_HOLD_S = 30.0              # ...sustained for at least 30 s
TIER3_BG_CPU_PCT = 15.0              # default Tier 3 taskpolicy -b threshold (% of one core)
PAUSING_FREEZE_S = 90                # client.py pausing fallback: freeze after 90 s without confirmation
STOP_TERM_GRACE_S = 30               # user Stop: SIGTERM -> SIGKILL grace
DESC_SCAN_S = 5.0                    # Tier 1 descendant rescan interval
PEER_STALE_S = 60                      # the peer throttler's answer older than this: nothing is sliced (level 1 at most)
TASKPOLICY = "/usr/sbin/taskpolicy"  # macOS, level 1 and up: background priority (-b), undone with -B (absent on Linux:
                                     # level 1 is then a no-op and slowing is done by the slices alone)
PS = "/bin/ps" if os.path.exists("/bin/ps") else (shutil.which("ps") or "/bin/ps")
# Tier 2: the active CPU cap, published for cooperating tools to read (see docs/configuration.md)
EXTERNAL_CAP_PATH = os.path.join(RUN_DIR, "external_cap.json")
# The local backend is called "mac" in the API; what people read names the machine they are on
ON_MAC = platform.system() == "Darwin"
THE_MACHINE = "the Mac" if ON_MAC else "this machine"
LOCAL = "Mac " if ON_MAC else ""                 # "one Mac job at a time" / "one job at a time"
ONE_AT_A_TIME = "one %sjob at a time (your setting)" % LOCAL
LOG = logging.getLogger("loadcap")
