"""Installs the recorder and the dashboard as services that start with the computer.

The steps are the same everywhere. What is different on each system is in launchd.py and systemd.py.
"""
import contextlib
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import db  # discovery only where it is used: install.sh asks needs_password() before its library is there

STOP_SECONDS = 45  # time to finish a stalled read and save what is pending
INSTALL = "~/.ecoflow-insights/app/bin/ecoflow-insights install"  # the folder with install.sh can be gone


def system():
    """The part that knows this computer's way of running services."""
    if sys.platform == "darwin":
        from . import launchd as found
    elif sys.platform.startswith("linux"):
        from . import systemd as found
    else:
        raise RuntimeError("Installing as a service only works on macOS and Linux for now.")
    if os.getuid() == 0:
        raise RuntimeError("Please run this without sudo. It asks for your password when needed.")
    found.check()
    return found


def definitions(on, database, port, names):
    folder = Path(database).expanduser().resolve().parent
    database = folder / Path(database).name
    base = [sys.executable, "-I", "-m", "ecoflow_insights"]
    commands = {"log": ["log", "--service", "--db", str(database)],
                "web": ["web", "--db", str(database), "--port", str(port)]}
    return {name: on.definition(name, base + commands[name], folder, folder / "logs" / f"{name}-errors.log", STOP_SECONDS)
            for name in names}


def _wait(condition, seconds, every=0.5):
    deadline = time.monotonic() + seconds
    while not (result := condition()):
        if time.monotonic() > deadline:
            return None
        time.sleep(every)
    return result


def _stop(on, name):
    if not on.loaded(name):
        return
    on.unload(name)
    if not _wait(lambda: not on.loaded(name), STOP_SECONDS + 15):
        raise RuntimeError(f"The {NAMES[name]} did not stop. Restart this computer and try again.")


def _restart(on, name):
    """End the process and let the system start it again. Needs no password.

    Returns False if there was no process and none came. One that keeps crashing has none most of the time.
    """
    old = on.pid(name)
    if old:
        with contextlib.suppress(ProcessLookupError):  # it ended by itself just now
            os.kill(old, signal.SIGTERM)
    if _wait(lambda: on.pid(name) not in (None, old), STOP_SECONDS + 15):
        return True
    if old:
        raise RuntimeError(f"The {NAMES[name]} did not restart. Restart this computer to finish.")
    return False


NAMES = {"log": "recorder", "web": "dashboard"}


def _port_is_free(port):
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def _page_answers(port):
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/now", timeout=5):
            return True
    except (urllib.error.URLError, OSError):
        return False


def _hand_over(on, database, logs):
    """Wait until the installed logger, and not one in another window, is the one recording."""
    asked = False
    missing_since = None
    while True:
        holder = db.running_logger(database)
        if holder and holder == on.pid("log"):
            break
        if holder is None:
            missing_since = missing_since or time.monotonic()
            if time.monotonic() - missing_since > 40:
                raise RuntimeError(f"The recorder did not start. See {logs}.")
        else:
            missing_since = None
            if not asked:
                print("Last step: a recorder is still running in another window.\n"
                      "Press Ctrl+C there, and the installed one takes over within seconds.", flush=True)
                asked = True
        time.sleep(1)
    time.sleep(6)  # a logger that keeps failing would have been replaced by now
    if db.running_logger(database) != holder or on.pid("log") != holder:
        raise RuntimeError(f"The recorder keeps stopping. See {logs}.")


def _records(database, since):
    try:
        conn = db.connect_readonly(database)
    except (sqlite3.Error, RuntimeError):
        return False
    try:
        return conn.execute("SELECT 1 FROM logger_state WHERE state = 'recording' AND updated_at >= ?",
                            (since,)).fetchone() is not None
    finally:
        conn.close()


def installed(on):
    """What the services use now, each None if not known: the database, the port, and whether they record.

    An update keeps all three.
    """
    def after(name, option, kind):
        words = on.command(name)
        try:
            return kind(words[words.index(option) + 1])
        except (ValueError, IndexError):
            return None

    port = after("web", "--port", int)
    return after("log", "--db", str) or after("web", "--db", str), port, on.installed("log") is not None if port else None


def chosen_database():
    """Where the installed services keep the recording, or None. The other commands also work without installing."""
    if sys.platform == "darwin":
        from . import launchd as on
    elif sys.platform.startswith("linux"):
        from . import systemd as on
    else:
        return None
    try:
        on.require_own()
    except RuntimeError:  # that is somebody else's
        return None
    return installed(on)[0]


def _differences(on, names, wanted):
    """Which services have to be loaded again, and which have to go. Not having a process is no difference: see _restart()."""
    return ([name for name in names if not (on.installed(name) == wanted[name] and on.loaded(name))],
            [name for name in NAMES if name not in names and on.installed(name) is not None])


def needs_password():
    """Whether installing this version over what is there would ask for a password. Changes nothing."""
    on = system()
    database, port, recording = installed(on)
    if not database or not port:  # nothing is installed, or it is damaged
        return on.needs_password()
    names = ["log", "web"] if recording else ["web"]
    changed, unwanted = _differences(on, names, definitions(on, database, port, names))
    return bool(changed or unwanted) and on.needs_password()


def install(on, database, port, recording=True, force=False, unattended=False):
    from . import discovery

    # Not if one is running here in another window, which would find itself
    if recording and on.installed("log") is None and not force and db.running_logger(database) is None:
        # The battery answers one computer at a time, so two would keep interrupting each other
        if others := discovery.recorders():
            raise RuntimeError(f"{others[0]} is already recording on your network, and only one computer can. "
                               "Nothing was changed.\nUninstall it there first. Or use --no-recording to install only the "
                               "dashboard here, or --force if that is a different battery.")
    try:
        _install(on, database, port, recording, unattended)
    except (Exception, KeyboardInterrupt):
        print("\nThe installation did not finish. "
              + ("Recording is still running. " if db.running_logger(database) is not None else
                 "Nothing is being recorded right now. " if recording else "") + f"To try again, run {INSTALL}", flush=True)
        raise


def _install(on, database, port, recording, unattended):
    from . import discovery

    since = int(time.time())
    names = ["log", "web"] if recording else ["web"]
    wanted = definitions(on, database, port, names)

    changed, unwanted = _differences(on, names, wanted)
    ours = installed(on)[1] == port and on.pid("web")  # the dashboard that is about to be replaced
    if "web" in changed and not ours and not _port_is_free(port):
        raise RuntimeError(f"Port {port} is in use. Choose another with --port.")

    if changed or unwanted:
        on.ask()
    # The recorder that is running goes on with the changed database until it is replaced below
    db.connect(database, upgrade=True).close()
    logs = Path(database).expanduser().resolve().parent / "logs"
    logs.mkdir(mode=0o700, exist_ok=True)
    for name in unwanted:
        _stop(on, name)
        on.remove(name)
    for name in names:
        if name not in changed:
            if _restart(on, name):
                continue
            on.ask()
        _stop(on, name)
        on.load(name, wanted[name], logs)

    if not _wait(lambda: _page_answers(port), 40):
        raise RuntimeError(f"The dashboard did not start. See {logs}.")
    if not recording:
        print(f"Installed without recording. To start that too, run {INSTALL} --recording")
    else:
        _hand_over(on, database, logs)
        if _wait(lambda: _records(database, since), 45):
            print("Done, and recording.")
        else:
            print("Installed, but your battery has not answered yet. It keeps looking by itself.\n"
                  "Check that the battery is on and connected to Wi-Fi.")
    url = f"http://localhost:{port}"
    print(f"Your dashboard is at {url}")
    if address := discovery.own_address():
        print(f"Other devices on your network can look at it, but not change anything: http://{address}:{port}")
    if unattended:  # by the dashboard itself, so it is open already
        return
    if sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    elif os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        if shutil.which("xdg-open"):
            subprocess.run(["xdg-open", url], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def uninstall(on, database, app):
    """Remove the services and the program. Recordings are always kept."""
    on.ask(removing=True)
    for name in NAMES:
        _stop(on, name)
        on.remove(name)
    if app and Path(app).expanduser().resolve() == Path(sys.prefix).resolve():
        shutil.rmtree(sys.prefix)
    print(f"Removed. Your recordings are still in {Path(database).expanduser().parent}, and so are the connections to "
          "Google Drive and Octopus if you made them.")
    if stays := on.leftover():
        print(stays)
