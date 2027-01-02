"""Tells the dashboard whether there is a newer version, and starts an update from there. See update.py."""
import json
import subprocess
import sys
import threading
import time
from contextlib import suppress

from . import db, service, update
from .update import Problem

CHECK_SECONDS = 86400
RETRY_SECONDS = 3600
START_SECONDS = 15
BY_HAND = "This one was started by hand, so it does not look for new versions."


class Releases:
    """One in the dashboard's process. Asks GitHub once a day, and only if this is the installed program."""

    def __init__(self):
        self._lock = threading.Lock()  # held while changing what it remembers
        self._starting = threading.Lock()
        self._failed_at = None
        self._state = {"on": True, "checked_at": None, "releases": []}
        if update.installed():  # or the one that is installed would not notice what this one changes
            with suppress(OSError, ValueError, LookupError, TypeError, AttributeError):
                found = json.loads(self._file().read_text("utf-8"))
                found = {"on": bool(found["on"]), "checked_at": found["checked_at"] and int(found["checked_at"]),
                         "releases": [{name: str(one[name]) for name in ("version", "date", "notes")} for one in found["releases"]]}
                for one in found["releases"]:
                    update.number(one["version"])
                self._state = found

    def _file(self):
        return update.FOLDER / "releases.json"

    def _save(self, **changes):
        with self._lock:
            self._state = {**self._state, **changes}
            db.write_private(self._file(), self._state)

    # -- Once a day
    def _checked_at(self, now):
        """None if never. A time in the future is from a clock that was wrong."""
        at = self._state["checked_at"]
        return at if at and at <= now + 60 else None

    def due(self, now):
        if not self._state["on"] or not update.installed():
            return False
        if self._failed_at is not None and 0 <= now - self._failed_at < RETRY_SECONDS:
            return False
        checked = self._checked_at(now)
        failed = (self._result() or {}).get("code") not in (None, update.TERMINAL)
        often = RETRY_SECONDS if failed else CHECK_SECONDS  # a version that repairs it should not have to wait for a day
        return checked is None or now - checked >= often

    def check(self):
        """A failure is not worth telling: it tries again by itself."""
        self._failed_at = None
        try:
            self._save(releases=update.releases(), checked_at=int(time.time()))
        except (Problem, OSError):
            self._failed_at = time.time()

    def run(self, stop=None):
        stop = stop or threading.Event()
        pause = 60 if self._state["checked_at"] else 5  # not right after every start, as the network can take longer than this
        while not stop.wait(pause):
            pause = 60
            if self.due(time.time()):
                self.check()

    def switch(self, on):
        if not update.installed():
            raise Problem(BY_HAND)
        try:
            self._save(on=on)
        except OSError as error:
            raise Problem(f"This computer could not save it: {error.strerror or 'the disk may be full'}.") from None

    # -- Updating
    def start(self, backup_job=None):
        """Begin an update, which goes on by itself. It also replaces this dashboard."""
        with self._starting:
            if not update.installed():
                raise Problem(BY_HAND)
            if update.busy():
                raise Problem("An update is running already.")
            if backup_job:
                raise Problem(f"A {backup_job['what']} is running. Please wait until it is ready.")
            if not self._newer():
                raise Problem("This is the newest version.")
            log = update.FOLDER / "logs" / "update.log"
            failed = Problem(f"The update could not be started here. Run this in a terminal:\n{update.COMMAND}")
            try:
                log.parent.mkdir(mode=0o700, exist_ok=True)
                service.system().detach([sys.executable, "-I", "-m", "ecoflow_insights", "update"], log)
                # Until it holds the lock, nobody can see that it is running. What it says tells that it was there.
                deadline = time.monotonic() + START_SECONDS
                while not update.busy() and not log.stat().st_size:
                    if time.monotonic() > deadline:
                        raise failed
                    time.sleep(0.05)
            except (RuntimeError, OSError, subprocess.SubprocessError):
                raise failed from None

    # -- What the page shows
    def _newer(self):
        return [one for one in self._state["releases"] if update.number(one["version"]) > update.number(update.VERSION)]

    def _result(self):
        """How the last update went, if there is still something to do about it."""
        found = update.result()
        if not found or found["code"] == 0:
            return None
        if found["code"] == update.TERMINAL and found["version"] and update.number(found["version"]) <= update.number(update.VERSION):
            return None
        return found  # also if that version runs already, because its recorder may not

    def status(self, backup_job=None):
        here = update.installed()
        return {
            "version": update.VERSION,
            "on": self._state["on"],
            "installed": here,
            "checked_at": self._checked_at(time.time()),
            "newer": self._newer(),
            "current": next((one for one in self._state["releases"] if one["version"] == update.VERSION), None),
            "updating": here and update.busy(),
            "busy": backup_job["what"] if backup_job else None,
            "result": self._result() if here else None,
            "command": update.COMMAND,
        }
