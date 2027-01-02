"""Getting the newest version from GitHub and installing it.

What runs here during an update is always the older version, so a mistake in it cannot be corrected by the newer one. That
is why it does so little: everything that could ever have to change is in the install.sh of the newer version. In return,
that one has to accept "--unattended" and to answer with TERMINAL for as long as there are installations with this in them.

Only Python's own library, and nothing of this project, so that it still works when the rest cannot be loaded.
"""
import gzip
import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import traceback
import urllib.error
import urllib.request
import zlib
from contextlib import contextmanager, suppress
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

REPO = "ias0nas/ecoflow-insights"
LIST = f"https://api.github.com/repos/{REPO}/releases?per_page=30"
ARCHIVE = f"https://github.com/{REPO}/archive/refs/tags/v{{}}.tar.gz"
FOLDER = Path.home() / ".ecoflow-insights"  # where install.sh puts things
COMMAND = "~/.ecoflow-insights/app/bin/ecoflow-insights update"
TERMINAL = 75  # what install.sh answers if it has to be done in the terminal, for example because of a password
TIMEOUT = 30
LARGEST = 100_000_000  # bytes, many times what a release has
NOTES = 4000  # characters
PATIENCE = 2  # seconds: busy() holds the lock too, for a moment


class Problem(Exception):
    """Something the user can read and act on."""


def on_disk():
    """The version that is installed now, which can be another than the one that runs."""
    try:
        return version("ecoflow-insights") or "0.0.0"
    except PackageNotFoundError:  # an update was interrupted, and the next one has to be able to repair that
        return "0.0.0"


VERSION = on_disk()


def number(text):
    """For comparing: as text, 0.9.0 would be higher than 0.10.0."""
    return tuple(map(int, text.split(".")))


def installed():
    """Whether this program is the one that install.sh put there, and not one that was started from its source."""
    return Path(sys.prefix).resolve() == (FOLDER / "app").resolve()


# ---- Asking GitHub
def _get(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ecoflow-insights"}), timeout=TIMEOUT) as answer:
            found = answer.read(LARGEST + 1)
    except urllib.error.HTTPError as error:
        with error:
            raise Problem("GitHub is busy right now. Please try again in an hour." if error.code in (403, 429) or error.code >= 500 else
                          f"GitHub gave an answer that was not expected (error {error.code}).") from None
    except (OSError, http.client.HTTPException) as error:
        raise Problem("GitHub could not be reached. Is this computer online?") from error
    if len(found) > LARGEST:
        raise Problem("GitHub gave an answer that was not expected.")
    return found


def releases():
    """What there is to get, highest first. An empty list is normal."""
    answer = _get(LIST)
    try:
        found = [{"version": one["tag_name"][1:], "date": (one["published_at"] or "")[:10], "notes": _shortened(one["body"] or "")}
                 for one in json.loads(answer)
                 if re.fullmatch(r"v[0-9]{1,6}(\.[0-9]{1,6}){2}", one["tag_name"]) and not one["draft"] and not one["prerelease"]]
    except (ValueError, LookupError, TypeError, AttributeError):
        raise Problem("GitHub gave an answer that was not expected.") from None
    return sorted(found, key=lambda one: number(one["version"]), reverse=True)


def _shortened(notes):
    notes = notes.replace("\r\n", "\n").strip()
    return notes if len(notes) <= NOTES else notes[:NOTES].rpartition("\n")[0] + "\n..."


# ---- One at a time
@contextmanager
def _alone():
    import fcntl  # not on Windows, where the dashboard can be started by hand

    with open(FOLDER / "update.lock", "a") as lock:
        deadline = time.monotonic() + PATIENCE
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() > deadline:
                    raise Problem("Another update is running.") from None
                time.sleep(0.05)
        yield


def busy():
    """Whether an update is running, from the page or in a terminal."""
    import fcntl

    try:
        with open(FOLDER / "update.lock") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:  # there never was one
        pass
    return False


# ---- How the last one went
def _result_file():
    return FOLDER / "update-result.json"


def result():
    """{"version", "code", "at"} and perhaps "text" of the last update, or None. The version is None if it did not get that far."""
    try:
        found = json.loads(_result_file().read_text("utf-8"))
        return found if isinstance(found["code"], int) and (found["version"] is None or number(found["version"])) else None
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        return None


def forget_result():
    with suppress(OSError):
        _result_file().unlink(missing_ok=True)


def _keep_result(wanted, code, text):
    draft = _result_file().with_suffix(".new")
    with suppress(OSError):  # a full disk was said already
        draft.write_text(json.dumps({"version": wanted, "code": code, "at": int(time.time()), **({"text": text} if text else {})}), "utf-8")
        draft.replace(_result_file())


# ---- The update
def run():
    """Update from a terminal, or from the page if there is none. Returns the exit code."""
    if not installed():
        print("This is not the installed program. Run ./install.sh to install or update it.")
        return 1
    if os.getuid() == 0:
        print("Please run this without sudo. It asks for your password when needed.")
        return 1
    try:
        with _alone():
            return _run()
    except Problem as problem:
        print(problem)
    except OSError as error:
        print(_could_not(error))
    except KeyboardInterrupt:
        print("\nStopped.")
    return 1


def _could_not(error):
    return f"This computer could not do it: {error.strerror or error}."


def _run():
    say("Looking for the newest version...")
    forget_result()
    for left in FOLDER.glob("update-*/"):  # by one that was ended halfway
        shutil.rmtree(left, ignore_errors=True)
    wanted = None
    try:
        wanted = next((one["version"] for one in releases()), None)
        have = on_disk()
        if wanted is None or number(wanted) < number(have):
            say(f"There is nothing newer than what you have, {have}. Nothing was changed.")
            return 0
        say(f"Getting version {wanted}..." if wanted != have else
            f"You have the newest version, {have}. Installing it again, in case something is missing.")
        code, text = _install(wanted), None
    except Problem as problem:
        code, text = 1, str(problem)
    except OSError as error:
        code, text = 1, _could_not(error)
    except Exception as error:  # the page has to hear of it in any case
        traceback.print_exc()
        code, text = 1, f"Something went wrong: {error}"
    _keep_result(wanted, code, text)
    if code == TERMINAL:
        say(f"This update has to be done in a terminal. Nothing was changed yet. Run this there:\n  {COMMAND}")
    elif code:
        say((f"{text} " if text else "") + f"The update did not finish. To try again:\n  {COMMAND}")
    return code


def say(text):
    print(text, flush=True)


def _install(wanted):
    """Run the install.sh of that version. Returns its exit code."""
    with tempfile.TemporaryDirectory(prefix="update-", dir=FOLDER, ignore_cleanup_errors=True) as folder:
        source = _unpack(_get(ARCHIVE.format(wanted)), Path(folder))
        terminal = sys.stdin is not None and sys.stdin.isatty()
        process = subprocess.Popen(["sh", str(source / "install.sh"), *([] if terminal else ["--unattended"])])
        while True:
            try:
                return process.wait()
            except KeyboardInterrupt:  # it gets that too, and says itself how far it came
                pass


def _unpack(packed, folder):
    archive = folder / "release.tar.gz"
    archive.write_bytes(packed)
    try:
        with tarfile.open(archive) as tar:
            tar.extractall(folder, filter="data")  # refuses what would end up outside the folder
        (source,) = [path for path in folder.iterdir() if path.is_dir()]
    except (tarfile.TarError, gzip.BadGzipFile, EOFError, zlib.error, ValueError):
        raise Problem("The new version did not arrive in one piece.") from None
    return source
