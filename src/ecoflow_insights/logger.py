"""Polls one battery and records what it says."""
import contextlib
import math
import sqlite3
import threading
import time
from importlib.metadata import version
from pathlib import Path

from . import db
from .modbus import Client, ModbusError
from .profiles import identify

SLOW_SECONDS = 60       # how often to read everything that is not live power
STORE_SECONDS = 3600    # store unchanged slow readings at least this often
MAX_BACKOFF = 60
VERSION = version("ecoflow-insights")  # read once, so an upgrade cannot mislabel running code
WARN_SECONDS = 60       # repeat a continuing problem this often
SHUTDOWN_SECONDS = 10   # how long to keep trying to save when stopping
LIVE_COLUMNS = ("home_w", "grid_w", "solar_w", "battery_w", "soc_pct",
                "inverter_w", "socket_w")
MAIN = {"home_w", "grid_w", "battery_w"}  # without any of these, a reading says nothing
CLOCK_SECONDS = 60      # further than this before the last reading, the clock of the computer must be wrong
CLOCK_PATIENCE = 2 * 3600  # how long to wait for a clock that is behind
CLOCK_IS_SET = Path("/run/systemd/timesync/synchronized")  # there once a Linux computer has the time from the internet
WORKED_SECONDS = 10     # after recording this long, a lost connection is tried again at once


class Dropped(Exception):
    """Something can never be saved, so it was left out. Connecting again looks up the numbers it refers to."""


def save(conn, pending):
    """Write everything pending. On failure, keep it all and return the reason."""
    try:
        with conn:
            for sql, params in pending:
                conn.execute(sql, params)
    except sqlite3.OperationalError as error:  # busy, disk full and so on
        return str(error)
    except sqlite3.IntegrityError:
        return _save_what_fits(conn, pending)
    pending.clear()
    return None


def _save_what_fits(conn, pending):
    """One reading that can never be saved must not keep all others from being saved."""
    left_out = []
    try:
        with conn:
            for sql, params in pending:
                try:
                    conn.execute(sql, params)
                except sqlite3.IntegrityError as error:
                    left_out.append(str(error))
                    conn.execute("INSERT INTO event (ts, kind, detail) VALUES (?, 'dropped', ?)",
                                 (int(time.time()), f"{error}: {params}"))
    except sqlite3.OperationalError as error:
        return str(error)
    pending.clear()
    raise Dropped(f"{len(left_out)} of the waiting readings could not be saved: {left_out[0]}")


def set_state(conn, state, message=""):
    """Tell the web page what is going on. Losing one update does not matter."""
    try:
        with conn:
            conn.execute("INSERT OR REPLACE INTO logger_state (id, state, message, updated_at, version) "
                         "VALUES (1, ?, ?, ?, ?)", (state, message, int(time.time()), VERSION))
    except sqlite3.DatabaseError:
        pass


class Recorder:
    """Decides what is worth storing. Knows nothing about networking."""

    def __init__(self, conn, device_id, registers, pending=None):
        self.conn = conn
        self.device_id = device_id
        self.registers = {r.key: r for r in registers}
        self.rejecting = set()
        self.refusing = set()
        self.metric_ids = {}
        self.last = {}  # key -> (ts, value) as last stored
        self.pending = [] if pending is None else pending  # shared, so it outlives a reconnect
        for reg in registers:
            if reg.poll == "live":
                continue
            conn.execute("INSERT INTO metric (key, unit, kind) VALUES (?, ?, ?) "
                         "ON CONFLICT (key) DO UPDATE SET unit = excluded.unit, kind = excluded.kind",
                         (reg.key, reg.unit, reg.kind))
            metric_id = conn.execute("SELECT id FROM metric WHERE key = ?", (reg.key,)).fetchone()[0]
            self.metric_ids[reg.key] = metric_id
            row = conn.execute("SELECT ts, value FROM measurement WHERE device_id = ? AND metric_id = ? "
                               "ORDER BY ts DESC LIMIT 1", (device_id, metric_id)).fetchone()
            if row:
                self.last[reg.key] = (row["ts"], row["value"])

        conn.commit()

    def _write(self, sql, *params):
        self.pending.append((sql, params))

    def flush(self):
        return save(self.conn, self.pending)

    def event(self, ts, kind, detail=""):
        self._write("INSERT INTO event (device_id, ts, kind, detail) VALUES (?, ?, ?, ?)",
                    self.device_id, ts, kind, detail)

    def refused(self, ts, asked, errors):
        """Note which of the registers asked for gave an error instead of a value, once per episode."""
        for key, error in errors.items():
            if key not in self.refusing:
                self.event(ts, "refused", f"{key}: {error}")
        self.refusing = self.refusing - {reg.key for reg in asked} | set(errors)

    def _accept(self, ts, key, value):
        if self.registers[key].plausible(value):
            self.rejecting.discard(key)
            return True
        raw = value if math.isfinite(value) else str(value)
        self._write("INSERT INTO rejected_reading (device_id, ts, key, raw) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT (device_id, ts, key) DO NOTHING",
                    self.device_id, ts, key, raw)
        if key not in self.rejecting:  # one event per episode, not one per sample
            self.rejecting.add(key)
            self.event(ts, "rejected", f"{key}={value}")
        return False

    def live(self, ts, values):
        row = [values[k] if k in values and self._accept(ts, k, values[k]) else None
               for k in LIVE_COLUMNS]
        # What was read once is never replaced, whatever the clock says
        self._write("INSERT INTO system_sample "
                    f"(device_id, ts, {', '.join(LIVE_COLUMNS)}) "
                    f"VALUES (?, ?{', ?' * len(LIVE_COLUMNS)}) ON CONFLICT (device_id, ts) DO NOTHING",
                    self.device_id, ts, *row)

    def slow(self, ts, values):
        for key, value in values.items():
            if not self._accept(ts, key, value):
                continue
            reg = self.registers[key]
            if key in self.last:
                last_ts, last_value = self.last[key]
                if reg.kind == "counter" and value < last_value:
                    self.event(ts, "counter_decreased", f"{key}: {last_value} -> {value}")
                changed = (value != last_value if isinstance(value, str)
                           else abs(value - last_value) > reg.deadband)
                if not changed and 0 <= ts - last_ts < STORE_SECONDS:  # the last can be from a clock that was ahead
                    continue
            self._write("INSERT INTO measurement (device_id, metric_id, ts, value) VALUES (?, ?, ?, ?) "
                        "ON CONFLICT (device_id, metric_id, ts) DO NOTHING",
                        self.device_id, self.metric_ids[key], ts, value)
            self.last[key] = (ts, value)


def register_device(conn, serial, model, host, port, ts):
    conn.execute("INSERT INTO device (serial, model, host, port, first_seen, last_seen) "
                 "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (serial) DO UPDATE SET model = excluded.model, "
                 "host = excluded.host, port = excluded.port, last_seen = excluded.last_seen",
                 (serial, model, host, port, ts, ts))
    return conn.execute("SELECT id FROM device WHERE serial = ?", (serial,)).fetchone()[0]


class Progress:
    """What has to outlive a reconnect, besides the readings that are not saved yet."""

    def __init__(self):
        # When the slow values are next read. If reading them is what breaks the connection, there is still a minute
        # of recording between one time and the next.
        self.slow_due = 0.0
        self.doubtful = set()  # see Reader
        self.recorded = 0.0  # seconds of recording in this session


def _session(conn, host, port, interval, stop, say, pending, progress):
    """Record until stopped. Any connection problem is raised to the caller."""
    with Client(host, port) as client:
        reader, info, model = identify(client)
        reader.doubtful = progress.doubtful
        profile = reader.profile
        now = int(time.time())
        device_id = register_device(conn, info["serial"], model, host, port, now)
        recorder = Recorder(conn, device_id, profile.registers, pending)
        recorder.event(now, "start", f"interval={interval}s firmware={info.get('firmware', '?')} "
                                     f"version={VERSION}")
        recorder.slow(now, info)
        recorder.flush()
        set_state(conn, "recording")
        say(f"Recording {model} at {host} every {interval:g}s. Press Ctrl+C to stop.")

        reason, kind = "", "stop"
        live, slow = profile.polled("live"), profile.polled("slow")
        started = next_sample = time.monotonic()
        ts = now
        next_warning = 0.0
        try:
            while not stop.is_set():
                errors = {}
                values = reader.read(live, errors)
                if not MAIN & values.keys():  # better to connect again
                    raise next(iter(errors.values()), None) or ConnectionError("the battery gives no power readings")
                before, ts, tick = ts, int(time.time()), time.monotonic()  # after reading, which can stall
                if ts < before - CLOCK_SECONDS:  # something has just put it right
                    recorder.event(ts, "clock_ahead", str(before))
                recorder.live(ts, values)
                recorder.refused(ts, live, errors)
                progress.recorded = tick - started
                if tick >= progress.slow_due:
                    progress.slow_due = tick + SLOW_SECONDS
                    values, errors = {}, {}
                    try:
                        reader.read(slow, errors, values)
                    finally:  # keep what was read before a connection broke
                        recorder.slow(ts, values)
                        recorder.refused(ts, slow, errors)
                problem = recorder.flush()
                if problem and tick >= next_warning:
                    say(f"Could not save ({problem}). Keeping {len(pending)} readings in memory.")
                    next_warning = tick + WARN_SECONDS
                next_sample = max(next_sample + interval, time.monotonic())
                stop.wait(next_sample - time.monotonic())
        except (OSError, ModbusError, Dropped) as error:
            kind, reason = "disconnected", str(error) or type(error).__name__
            raise
        finally:
            recorder.event(int(time.time()), kind, reason)
            recorder.flush()


def wait_for_the_clock(conn, stop, say):
    """A small computer such as a Raspberry Pi can have no clock of its own.

    After a power cut it goes on from the time it last wrote down, until it gets the right one from the internet. Readings
    from before that would have the wrong time. Without internet it never comes, but by then the clock has at least
    passed the last reading. A last reading from a clock that was once ahead must not stop everything either.
    """
    # For each battery, or all readings would have to be looked through
    last = conn.execute("SELECT max((SELECT max(ts) FROM system_sample WHERE device_id = device.id)) FROM device").fetchone()[0] or 0
    ahead = conn.execute("SELECT max(CAST(detail AS INTEGER)) FROM event WHERE kind = 'clock_ahead'").fetchone()[0] or 0
    if last <= ahead:
        return  # it is known that this one is from a clock that was ahead
    started, told = time.monotonic(), False
    while time.time() < last - CLOCK_SECONDS and not CLOCK_IS_SET.exists() and not stop.is_set():
        if time.monotonic() - started >= CLOCK_PATIENCE:
            with conn:  # or every new connection would wait again
                conn.execute("INSERT INTO event (ts, kind, detail) VALUES (?, 'clock_ahead', ?)", (int(time.time()), str(last)))
            return
        message = "The clock of this computer is behind, so nothing is being saved until it has the right time."
        set_state(conn, "retrying", message)
        if not told:
            say(message)
            told = True
        stop.wait(5)


def run(conn, locate, interval=5, stop=None, say=print, reopen=None):
    """Record until stopped, reconnecting as needed. locate() returns (host, port).

    reopen() is called after an error that can mean the database is damaged. It returns a new connection, and whether
    the readings that are waiting to be saved still fit. If it fails, they are kept and it is called again.
    """
    stop = stop or threading.Event()
    pending = []
    progress = Progress()
    suspect = False  # whether the database has to be opened again first

    def mend():
        nonlocal conn, suspect
        conn, fits = reopen()
        suspect = False
        if not fits and pending:
            say(f"{len(pending)} readings that were not saved yet are lost.")
            pending.clear()

    backoff = 1
    set_state(conn, "searching")
    while not stop.is_set():
        progress.recorded = 0.0
        try:
            if suspect:
                mend()
            wait_for_the_clock(conn, stop, say)
            if stop.is_set():
                break
            host, port = locate()
            _session(conn, host, port, interval, stop, say, pending, progress)
        except Exception as error:  # whatever went wrong, a gap is worse than another try
            suspect = suspect or bool(reopen) and db.is_damage(error)
            with contextlib.suppress(sqlite3.Error):  # it is closed if reopen() failed
                conn.rollback()
            if progress.recorded >= WORKED_SECONDS:
                backoff = 1  # it was working, so retry quickly
            set_state(conn, "retrying", str(error) or type(error).__name__)
            say(f"Not connected: {error} ({type(error).__name__})\nRetrying in {backoff}s.")
            stop.wait(backoff)
            backoff = min(backoff * 2, MAX_BACKOFF)

    deadline = time.monotonic() + SHUTDOWN_SECONDS
    try:
        if suspect:
            mend()
        while (problem := save(conn, pending)) and time.monotonic() < deadline:
            time.sleep(0.2)
    except (sqlite3.DatabaseError, OSError, Dropped) as error:
        problem = str(error)
    if problem:
        say(f"Stopped, but {len(pending)} readings could not be saved: {problem}")
    set_state(conn, "stopped")
