"""Backups of the recording in the user's own Google Drive, and getting readings back from one.

Every backup is the whole recording, so older ones only help against damage or a mistake that is noticed late.
"""
import hashlib
import json
import lzma
import os
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import traceback
from contextlib import contextmanager, suppress
from datetime import date, datetime, timedelta
from functools import lru_cache
from zoneinfo import ZoneInfo

from . import db, drive, history

# How many to keep of each. None means all of them, for as long as they are there.
PLANS = {
    "maximum": {"day": 7, "week": 4, "month": 6, "year": None},
    "balanced": {"day": 5, "week": 2, "month": 3, "year": None},
    "minimal": {"day": 2, "week": 1, "month": 1, "year": 0},
}
PERIODS = {"day": lambda d: d, "week": lambda d: d.isocalendar()[:2], "month": lambda d: (d.year, d.month),
           "year": lambda d: d.year}
NIGHT = 3               # the hour from which the nightly backup is made
RETRY_SECONDS = 3600    # after one that failed
LATE_SECONDS = 3 * 86400  # this long without a backup is worth a message on the dashboard
NOTICE_SECONDS = 7 * 86400  # how long to mention that the settings were lost
FRESH_SECONDS = 300     # how old the list of backups may be when someone looks at it
SIGN_IN_SECONDS = 900
PIECE = 1024 * 1024
SPARE = 100_000_000     # bytes to leave free on the disk
UNFINISHED = "tmp-ecoflow-backup-"  # folders that are only there while making a backup
SETUP = ("home", "tariff", "tariff_rate", "tariff_price", "asset")


class Problem(Exception):
    """Something to tell the user."""


class Busy(Problem):
    pass


class Replaced(Exception):
    """Another Google account was connected, or none, while this was working for the one before."""


class Damaged(Problem):
    pass


# ---- Which backups to keep
def keep(backups, plan):
    """Which of these to keep and why, as {id: period}. Each is a dict with an id, a day and a time (at).

    What counts is which backups there are, not how old they are. So if the computer was off for a month, nothing is lost.
    """
    kept = {}
    # Of two made in the same second, the last in the list is the newest
    newest_first = sorted(reversed(backups), key=lambda b: b["at"], reverse=True)
    for name, count in PLANS[plan].items():
        last, found = None, 0
        for backup in newest_first:
            if found == count:
                break
            period = PERIODS[name](date.fromisoformat(backup["day"]))
            if period != last:  # the newest one of this day, week, month or year
                last = period
                if backup["id"] not in kept:  # a smaller period may keep it already
                    kept[backup["id"]] = name
                    found += 1
    return kept


def space_after_a_year(plan, bytes_a_day, days):
    """About how much a plan takes when a year more has been recorded."""
    first, end = date(2024, 1, 1), days + 365
    made = [{"id": n, "at": n, "day": (first + timedelta(days=n)).isoformat()} for n in range(int(days), int(end))]
    return round(sum((n + 1) * bytes_a_day for n in keep(made, plan)))


@lru_cache(maxsize=8)
def example(plan, today):
    """What there would be today if this had been going on for some years, newest first, as [(day, period)]."""
    made = [{"id": n, "at": -n, "day": (today - timedelta(days=n)).isoformat()} for n in range(3 * 366)]
    return [(made[n]["day"], why) for n, why in sorted(keep(made, plan).items())]


# ---- Making a copy
def _room_for(folder, size):
    if shutil.disk_usage(folder).free < size + SPARE:
        raise Problem("There is not enough free space on this computer.")


def copy(path, folder):
    """A checked copy of the recording as it is now, and what is in it. The recorder can go on meanwhile."""
    target = folder / "copy.db"
    source = db.connect_readonly(path)
    try:
        _room_for(folder, 2 * path.stat().st_size)
        result = sqlite3.connect(target)
        try:
            source.backup(result)
            result.execute("PRAGMA journal_mode = DELETE")  # one file, without working files
            if result.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":
                raise Damaged("Some of your readings are damaged, so no backup was made.")
            readings, first, last = result.execute("SELECT count(*), min(ts), max(ts) FROM system_sample").fetchone()
        finally:
            result.close()
    except sqlite3.DatabaseError as error:
        if db.is_damage(error):
            raise Damaged("Some of your readings are damaged, so no backup was made.") from None
        raise
    finally:
        source.close()
    if not readings:
        raise Problem("Nothing has been recorded yet, so there is nothing to back up.")
    return target, {"readings": readings, "first": first, "last": last}


def lost_since(copied, backups):
    """Whether readings that are in one of these backups are not in the copy.

    New ones must not hide that, so this counts up to the last reading of each backup.
    """
    conn = sqlite3.connect(copied)
    try:
        devices = [row[0] for row in conn.execute("SELECT id FROM device")]
        count, since = 0, -1
        for backup in sorted(backups, key=lambda b: b["last"]):
            for device in devices:
                count += conn.execute("SELECT count(*) FROM system_sample WHERE device_id = ? AND ts > ? AND ts <= ?",
                                      (device, since, backup["last"])).fetchone()[0]
            since = backup["last"]
            if count < backup["readings"]:
                return True
        return False
    finally:
        conn.close()


def _digest(file, into=None, progress=None):
    found, done = hashlib.sha256(), 0
    while piece := file.read(PIECE):
        found.update(piece)
        if into:
            into.write(piece)
        done += len(piece)
        if progress:
            progress(done)
    return found.hexdigest()


def pack(source, progress=lambda part: None):
    """Make it a fraction of its size, and check that it can be turned back. Returns the file and its checksum."""
    target, size = source.with_name("copy.db.xz"), source.stat().st_size
    with open(source, "rb") as file, lzma.open(target, "wb") as packed:
        before = _digest(file, packed, lambda done: progress(done / size))
    with lzma.open(target) as packed:
        if _digest(packed) != before:
            raise Problem("The backup did not pass its check.")
    with open(target, "rb") as file:
        return target, _digest(file)


# ---- Getting readings back
def unpack(source, folder):
    """Turn a backup into a database that can be read, checked and brought up to date."""
    target = folder / "backup.db"
    try:
        with open(source, "rb") as file:
            packed = file.read(6) == b"\xfd7zXZ\0"
        with (lzma.open if packed else open)(source, "rb") as file, open(target, "wb") as out:
            while piece := file.read(PIECE):
                _room_for(folder, 0)
                out.write(piece)
    except (lzma.LZMAError, EOFError):
        raise Problem("This backup is not complete, so it cannot be used.") from None
    try:
        conn = sqlite3.connect(target)
        try:
            known = db.version(conn) and conn.execute("SELECT 1 FROM sqlite_schema WHERE name = 'system_sample'").fetchone()
            whole = conn.execute("PRAGMA quick_check(1)").fetchone()[0] == "ok"
        finally:
            conn.close()
    except sqlite3.DatabaseError:
        known = whole = False
    if not known or not whole:
        raise Problem("This is not a backup of your recording, or it is damaged.")
    db.open_copy(target).close()
    return target


def bring_back(path, source, progress=lambda part: None):
    """Add what a backup has and the recording has not. No reading that is there is changed or removed.

    Electricity prices come along if there are none here, and the currency and time zone with them.

    So it is safe to do while recording, and to do again if it was interrupted. Returns the number of readings added,
    and whether the electricity prices came along.
    """
    _room_for(path.parent, 2 * source.stat().st_size)
    conn = db.connect(path)
    try:
        conn.execute("ATTACH DATABASE ? AS old", (str(source),))

        def columns(table, without=()):
            return [c[1] for c in conn.execute(f"PRAGMA main.table_info({table})") if c[1] not in without]

        with conn:
            # A home that was filled in here is never mixed with an older one
            # A currency and a time zone alone are what stays after deleting all prices
            filled = {place: [table for table in SETUP if conn.execute(f"SELECT 1 FROM {place}.{table} LIMIT 1").fetchone()] for place in ("main", "old")}
            setup = "home" in filled["old"] and (not filled["main"] or filled["main"] == ["home"] != filled["old"])
            if setup:
                conn.execute("DELETE FROM main.home")
            for table in SETUP if setup else ():
                names = ", ".join(columns(table))
                conn.execute(f"INSERT INTO main.{table} ({names}) SELECT {names} FROM old.{table}")
            setup = setup and conn.execute("SELECT 1 FROM main.home").fetchone() is not None
            names = ", ".join(columns("device", ["id"]))
            conn.execute(f"INSERT INTO main.device ({names}) SELECT {names} FROM old.device WHERE true "
                         "ON CONFLICT (serial) DO UPDATE SET first_seen = min(first_seen, excluded.first_seen)")
            names = ", ".join(columns("metric", ["id"]))
            conn.execute(f"INSERT INTO main.metric ({names}) SELECT {names} FROM old.metric WHERE true "
                         "ON CONFLICT (key) DO NOTHING")
        # The numbers of batteries and measurements can differ between the two
        devices = conn.execute("SELECT o.id, n.id FROM old.device o JOIN main.device n USING (serial)").fetchall()
        metrics = conn.execute("SELECT o.id, n.id FROM old.metric o JOIN main.metric n USING (key)").fetchall()
        parts = [(table, {"device_id": device}, 7) for table in ("system_sample", "rejected_reading") for device in devices]
        parts += [("measurement", {"device_id": device, "metric_id": metric}, 90) for device in devices for metric in metrics]
        added = 0
        for number, (table, numbers, days) in enumerate(parts):
            names = columns(table, numbers)
            where = " AND ".join(f"{name} = {int(old)}" for name, (old, _) in numbers.items())
            new = ", ".join(str(int(new)) for _, new in numbers.values())
            first, last = conn.execute(f"SELECT min(ts), max(ts) FROM old.{table} WHERE {where}").fetchone()
            begin = first
            # In pieces, so that the recorder can save its readings in between
            while first is not None and first <= last:
                until = first + days * 86400
                with conn:
                    found = conn.execute(
                        f"INSERT OR IGNORE INTO main.{table} ({', '.join([*numbers, *names])}) "
                        f"SELECT {new}, {', '.join(names)} FROM old.{table} WHERE {where} AND ts >= ? AND ts < ?",
                        (first, until))
                if table == "system_sample":
                    added += found.rowcount
                    progress(min(1, (until - begin) / max(1, last - begin)) * 0.9)
                first = until
        with conn:
            conn.execute(
                "INSERT INTO main.event (device_id, ts, kind, detail) SELECT n.id, e.ts, e.kind, e.detail FROM old.event e "
                "LEFT JOIN old.device o ON o.id = e.device_id LEFT JOIN main.device n USING (serial) "
                # what happened to a file that is not here says nothing about this one
                "WHERE e.kind NOT IN ('damaged', 'setup_lost') AND NOT EXISTS (SELECT 1 FROM main.event m WHERE m.ts = e.ts "
                "AND m.kind = e.kind AND m.detail = e.detail AND m.device_id IS n.id)")
        return added, setup
    finally:
        conn.close()


def bring_back_file(path, source):
    path = db.located(path)
    with tempfile.TemporaryDirectory(prefix="restore-", dir=path.parent) as folder:
        return bring_back(path, unpack(source, type(path)(folder)))


# ---- Everything together, for the dashboard
class Backups:
    """One per database, in the dashboard's process. Does one thing at a time, in the background.

    What it has to remember is in a file of its own next to the database, readable only by the user. It cannot be in the
    database: that is what gets uploaded, and the key to the user's Drive must not be.
    """

    def __init__(self, path, changed=lambda: None):
        self.path = db.located(path)
        self.file = self.path.with_name(f"{self.path.stem}-backup.json")
        self.changed = changed  # called after readings were added to the past
        self.job = None  # what it is doing now, for the page
        self._quiet = False  # whether it is doing something nobody asked for, which others need not know
        self._turn = threading.Lock()  # held while doing either
        self.told = None  # how the last thing the user asked for went
        self._lock = threading.RLock()
        self._sign_in = {}
        self._drive = None
        self._state = {"plan": "balanced", "files": []}
        self._load()

    def _load(self):
        text = ""
        try:
            text = self.file.read_bytes().decode(errors="replace")
            self._state.update(json.loads(text))
        except FileNotFoundError:
            pass
        except (OSError, ValueError, TypeError):
            # The key comes first in the file, so half a file still tells whether there was a connection
            lost = '"key": "' in text or not text.strip()
            self._state["forgotten_at"] = int(time.time()) if lost else None
            with suppress(OSError):  # such as a full disk, which is no reason not to show the dashboard
                self.file.replace(self.path.with_name(f"{self.path.stem}-unreadable-{time.strftime('%Y%m%d-%H%M%S')}-backup.json"))
                self._save()

    def _save(self, **changes):
        with self._lock:
            self._state = {"key": None, **self._state, **changes}
            db.write_private(self.file, self._state)

    def _save_for(self, google, **changes):
        """Save what was found out with this connection, unless it was ended or replaced meanwhile."""
        with self._lock:
            if self._drive is not google:
                raise Replaced
            self._save(**changes)

    def _when(self, name, now):
        """A moment that was saved. One in the future is from a clock that was wrong, so it counts as never."""
        at = self._state.get(name) or 0
        return at if at <= now + 60 else 0

    @property
    def connected(self):
        return bool(self._state.get("key"))

    def _google(self):
        with self._lock:
            if not self.connected:
                raise Problem("Google Drive is not connected.")
            if not self._drive:
                self._drive = drive.Drive(self._state["key"])
            return self._drive

    def _zone(self):
        conn = db.connect_readonly(self.path)
        try:
            return history.timezone(conn)
        finally:
            conn.close()

    # -- Connecting
    def connect(self, redirect):
        if not drive.available():
            raise Problem("This copy of the program is not registered with Google yet.")
        url, state, verifier = drive.sign_in(redirect)
        now = time.time()
        with self._lock:
            self._sign_in = {s: v for s, v in self._sign_in.items() if now - v[2] < SIGN_IN_SECONDS}
            self._sign_in[state] = verifier, redirect, now
        return url

    def finish(self, state, code, error):
        """Back from Google's page. Returns whether it is connected now."""
        with self._lock:
            verifier, redirect, since = self._sign_in.pop(state or "", (None, None, 0))
        if not verifier or time.time() - since > SIGN_IN_SECONDS:
            self.told = {"ok": False, "text": "Connecting took too long. Please try again."}
            return False
        if error or not code:
            self.told = {"ok": False, "text": "Google Drive was not connected."}
            return False
        try:
            key = drive.finish_sign_in(code, verifier, redirect)
        except drive.DriveError as problem:
            self.told = {"ok": False, "text": str(problem)}
            return False
        with self._lock:
            self._drive = None
            self._save(key=key, connected_at=int(time.time()), error=None, account=None, files=[], listed_at=0,
                       success_at=None, forgotten_at=None)
        self.told = None
        try:
            self.start("backup")  # the first one at once
        except Busy:
            pass  # the nightly one makes up for it
        return True

    def disconnect(self):
        with self._lock:
            if self.job:
                raise Busy("Please wait until it is ready.")
            google = self._google()
            self._drive = None
            self._save(key=None, account=None, files=[], error=None)
            for left in self.path.parent.glob(f"{self.path.stem}-unreadable-*-backup.json"):  # these can have a key too
                left.unlink(missing_ok=True)
        self.told = None
        try:
            google.disconnect()
        except drive.DriveError:
            self.told = {"ok": True, "text": "Disconnected here, but Google could not be told. You can also remove "
                                             "the access in your Google account."}

    def choose(self, plan):
        if plan not in PLANS:
            raise Problem("There is no such choice.")
        self._save(plan=plan)

    # -- Working in the background
    def start(self, what, *details):
        """Do a backup, restore, list or check. The last two are quiet: they never keep anyone waiting."""
        quiet = what in ("list", "check")
        with self._lock:
            if self.job or quiet and self._quiet:
                raise Busy("Please wait until it is ready.")
            google = self._google() if what != "check" else None  # says so if it is not connected
            if quiet:
                self._quiet = True
            else:
                self.job, self.told = {"what": what, "doing": "", "part": None}, None
        threading.Thread(target=self._work, args=(what, google, details), daemon=True).start()

    def _step(self, doing):
        """Say what it is doing. Returns what to call with how much is done, from 0 to 1."""
        self.job = {**self.job, "doing": doing, "part": None}

        def progress(part):
            self.job = {**self.job, "part": round(part, 3)}
        return progress

    def _work(self, what, google, details):
        try:
            with self._turn:
                getattr(self, f"_do_{what}")(*([google] if google else []), *details)
        except Replaced:
            pass  # the new connection gets its own backup, see due()
        except Exception as error:
            if isinstance(error, (Problem, drive.DriveError)):
                text = str(error)
            elif isinstance(error, OSError):
                text = f"This computer could not do it: {error.strerror or error}."
            else:
                traceback.print_exc()  # goes to the log of the service
                text = f"Something went wrong: {error}"
            if what == "restore":
                self.told = {"ok": False, "text": text}
            elif what != "list" or isinstance(error, drive.NoAccess):  # an old list is no reason to worry anyone
                with suppress(Replaced):
                    self._save_for(google, error={"at": int(time.time()), "text": text, "reconnect": isinstance(error, drive.NoAccess)})
        finally:
            if what in ("list", "check"):
                self._quiet = False
            else:
                self.job = None

    @contextmanager
    def _folder(self):
        with tempfile.TemporaryDirectory(prefix=UNFINISHED, dir=self.path.parent) as folder:
            yield type(self.path)(folder)

    def _do_check(self):
        """Without backups the recording still gets its daily check: the recorder does not notice old damage."""
        damaged = db.damaged(self.path)
        self._save(checked_at=int(time.time()), damaged=damaged)

    def _do_list(self, google):
        self._list(google)

    def _list(self, google):
        """Returns the backups that are there, and those of this recording that did not arrive in one piece."""
        found, spoiled = [], []
        for file in google.files():
            tags = file.get("appProperties", {})
            try:
                entry = {"id": file["id"], "recording": tags["recording"], "day": date.fromisoformat(tags["day"]).isoformat(),
                         "at": int(tags["at"]), "readings": int(tags["readings"]), "first": int(tags["first"]),
                         "last": int(tags["last"]), "size": int(file["size"])}
                whole = file["sha256Checksum"] == tags["sha256"]
            except (KeyError, ValueError):
                continue  # not one of these, so leave it alone
            if whole:
                found.append(entry)
            elif entry["recording"] == self._state.get("recording"):
                spoiled.append(entry["id"])
        self._save_for(google, files=found, listed_at=int(time.time()), **google.about())
        return found, spoiled

    def _do_backup(self, google):
        self._step("Looking at your Google Drive")
        there, spoiled = self._list(google)
        with self._folder() as folder:
            self._step("Checking your recording")
            try:
                made, about = copy(self.path, folder)
            except Damaged:
                self._save(checked_at=int(time.time()), damaged=True)
                raise
            self._save(checked_at=int(time.time()), damaged=False)
            now = int(time.time())
            zone = self._zone()
            local = datetime.fromtimestamp(now, ZoneInfo(zone) if zone else None)
            recording = self._recording(google, there, made, about)
            packed, checksum = pack(made, self._step("Making it smaller"))
            made.unlink()
            since = date.fromtimestamp(about["first"]) if not zone else datetime.fromtimestamp(about["first"], ZoneInfo(zone)).date()
            home = google.folder(self._state.get("folder"), f"EcoFlow Insights backups, since {since}", {"recording": recording})
            self._save_for(google, folder=home)
            tags = {"recording": recording, "day": local.date().isoformat(), "at": now, "sha256": checksum, **about}
            file = google.upload(packed, f"ecoflow-insights-{local:%Y-%m-%d-%H%M%S}.db.xz", home,
                                 {key: str(value) for key, value in tags.items()}, self._step("Uploading"))
            if file.get("sha256Checksum") != checksum or int(file.get("size", 0)) != packed.stat().st_size:
                google.delete(file["id"])
                raise Problem("The backup did not arrive in one piece, so it was removed again.")
        # Only now that there is a new one that was checked
        self._step("Removing what is not needed")
        mine = [b for b in there if b["recording"] == recording] + [{"id": file["id"], **tags}]
        kept = keep(mine, self._state["plan"])
        if file["id"] in kept:
            for backup in mine:
                if backup["id"] not in kept:
                    google.delete(backup["id"])
        for file_id in spoiled:
            google.delete(file_id)
        self._save_for(google, success_at=now, error=None)
        try:
            self._list(google)
        except drive.Offline:
            self._save_for(google, listed_at=0)  # the backup is there, and the list can wait

    def _recording(self, google, there, made, about):
        """Which recording this is. If it lost readings, it counts as another one, with a folder of its own.

        So the backups from before the loss are never removed to make room for those after it.
        """
        known = self._state.get("recording")
        before = [b for b in there if b["recording"] == known]
        if known and all(about["first"] <= b["first"] for b in before) and not lost_since(made, before):
            return known
        self._save_for(google, recording=secrets.token_hex(8), folder=None)
        return self._state["recording"]

    def _do_restore(self, google, file_id):
        backup = next((b for b in self._state["files"] if b["id"] == file_id), None)
        if not backup:
            raise Problem("This backup is no longer there.")
        with self._folder() as folder:
            _room_for(folder, 6 * backup["size"])
            google.download(file_id, folder / "backup.db.xz", self._step("Downloading"))
            self._step("Checking the backup")
            source = unpack(folder / "backup.db.xz", folder)
            try:
                added, setup = bring_back(self.path, source, self._step("Adding readings"))
            finally:
                self.changed()  # also if it stopped halfway: what was added by then stays
        self.told = {"ok": True, "text": (f"{added:,} readings were added." if added else
                                          "Your recording already had everything in this backup.")
                                         + (" Your electricity prices are back too." if setup else "")}

    # -- Every night
    def due(self, now, zone):
        """Whether the check or backup of last night is still to be done, also if the computer was off then."""
        local = datetime.fromtimestamp(now, ZoneInfo(zone) if zone else None)
        night = local.replace(hour=NIGHT, minute=0, second=0, microsecond=0)
        if night > local:
            night -= timedelta(days=1)
        done = self._when("success_at" if self.connected else "checked_at", now)
        error = self._state.get("error") or {}
        waiting = self.connected and (error.get("reconnect") or 0 <= now - error.get("at", 0) < RETRY_SECONDS)
        return done < night.timestamp() and not waiting

    def run(self, stop=None):
        """Look every minute whether there is something to do."""
        stop = stop or threading.Event()
        for left in self.path.parent.glob(f"{UNFINISHED}*/"):  # by a process that was ended halfway
            shutil.rmtree(left, ignore_errors=True)
        while not stop.wait(60):
            try:
                if self.due(time.time(), self._zone()):
                    self.start("backup" if self.connected else "check")
            except (Problem, sqlite3.Error, RuntimeError, OSError):
                pass  # busy, or there is no database yet
            except Exception:  # whatever it is, tomorrow there has to be a backup again
                traceback.print_exc()

    # -- What the pages show
    def status(self):
        with self._lock:
            state, job, now = dict(self._state), self.job, time.time()
            if self.connected and not job and not self._quiet and now - self._when("listed_at", now) > FRESH_SECONDS:
                self._state["listed_at"] = now  # also if it fails, or every look would try again
                self.start("list")
        kept = keep([b for b in state["files"] if b["recording"] == state.get("recording")], state["plan"])
        files = sorted(reversed(state["files"]), key=lambda b: b["at"], reverse=True)
        mine = [b for b in files if b["recording"] == state.get("recording")]
        later = {}
        if mine:
            days = max(1, (mine[0]["last"] - mine[0]["first"]) / 86400)
            later = {plan: space_after_a_year(plan, mine[0]["size"] / days, days) for plan in PLANS}
        return {
            "available": drive.available(),
            "connected": self.connected,
            "account": state.get("account"),
            "plan": state["plan"],
            "plans": [{"id": plan, "keeps": counts, "later": later.get(plan), "example": example(plan, date.today())}
                      for plan, counts in PLANS.items()],
            "folder": state.get("folder") if self.connected else None,
            "backups": [{**{key: b[key] for key in ("id", "day", "at", "first", "last", "readings", "size")},
                         "kept": kept.get(b["id"]), "earlier": b not in mine} for b in files],
            "used": sum(b["size"] for b in files),
            "taken": state.get("taken"), "limit": state.get("limit"),
            "success_at": state.get("success_at"),
            "error": state.get("error"),
            "damaged": bool(state.get("damaged")),
            "forgotten": self._forgotten(now),
            "job": job,
            "told": self.told,
        }

    def _forgotten(self, now):
        """Whether to say that the settings were lost. Not for ever: perhaps nobody wants the connection any more."""
        return 0 < self._when("forgotten_at", now) > now - NOTICE_SECONDS

    def notice(self, now):
        """What the dashboard should say about it, or None if all is well."""
        state = self._state
        if state.get("damaged"):
            return {"kind": "damaged", "since": state.get("success_at"), "connected": self.connected}
        if self._forgotten(now):
            return {"kind": "forgotten"}
        success = self._when("success_at", now)
        since = success or self._when("connected_at", now)
        if self.connected and now - since > LATE_SECONDS:
            return {"kind": "late", "since": success or None, "text": (state.get("error") or {}).get("text")}
        return None
