"""Services on macOS: LaunchDaemons that run as the current user, not as root.

macOS lets daemons reach devices on the local network, but not LaunchAgents. Adding one needs an administrator.
"""
import getpass
import plistlib
import subprocess
import threading
from pathlib import Path

FOLDER = Path("/Library/LaunchDaemons")
LABELS = {"log": "com.ecoflow-insights.logger", "web": "com.ecoflow-insights.web"}
NOT_LOADED = 113  # what launchctl returns for a service it does not know


def check():
    """Whether services can be installed here. Raises RuntimeError with the reason if not."""


def _file(name):
    return FOLDER / f"{LABELS[name]}.plist"


def definition(name, command, folder, errors, patience):
    return plistlib.dumps({
        "Label": LABELS[name],
        "ProgramArguments": command,
        "UserName": getpass.getuser(),
        "EnvironmentVariables": {"HOME": str(Path.home())},
        "WorkingDirectory": str(folder),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ExitTimeOut": patience,
        "StandardOutPath": "/dev/null",
        "StandardErrorPath": str(errors),
        "Umask": 0o077,
    })


def installed(name):
    """The definition that is there, or None."""
    try:
        return _file(name).read_bytes()
    except OSError:
        return None


def _read(name, key):
    try:
        return plistlib.loads(installed(name))[key]
    except Exception:  # there is none, or it is damaged, which installing again has to be able to repair
        return None


def command(name):
    return _read(name, "ProgramArguments") or []


def leftover():
    """What stays after uninstalling, because something else may need it."""


def require_own():
    """Everyone on this Mac shares the names of the services, so another user's would be replaced or removed."""
    for name in LABELS:
        owner = _read(name, "UserName")
        if owner and owner != getpass.getuser():
            raise RuntimeError(f"{owner} has already installed this on this Mac, and only one user can. "
                               f"Nothing was changed. To use it yourself, {owner} has to uninstall it first.")


def _describe(name):
    result = subprocess.run(["launchctl", "print", f"system/{LABELS[name]}"], capture_output=True, text=True)
    if result.returncode == NOT_LOADED:
        return None
    if result.returncode:
        raise RuntimeError(f"macOS could not report on {LABELS[name]}: {result.stderr.strip()}")
    return result.stdout


def pid(name):
    for line in (_describe(name) or "").splitlines():
        key, _, value = line.strip().partition(" = ")
        if key == "pid":
            return int(value)
    return None


def loaded(name):
    return _describe(name) is not None


def _sudo(*command, check=True):
    subprocess.run(["sudo", *command], check=check, stderr=None if check else subprocess.DEVNULL)


def needs_password():
    """Whether the next ask() would keep someone waiting at the keyboard."""
    return True


def ask(removing=False):
    """For permission, before anything is touched, so that a wrong password changes nothing."""
    print("Your Mac password is needed to remove the services." if removing else
          "Your Mac password is needed to start this automatically with your computer.\n"
          "The services themselves run as you, not as an administrator.", flush=True)
    _sudo("-v")


def detach(command, log):
    """Start something that goes on when the service that started it is stopped."""
    with open(log, "wb") as out:
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
    threading.Thread(target=process.wait, daemon=True).start()  # so that nothing is left of it once it has ended


def unload(name):
    _sudo("launchctl", "bootout", f"system/{LABELS[name]}", check=False)


def load(name, content, drafts):
    target = _file(name)
    draft = drafts / target.name
    draft.write_bytes(content)
    try:
        _sudo("install", "-o", "root", "-g", "wheel", "-m", "644", str(draft), str(target))
    finally:
        draft.unlink()
    _sudo("launchctl", "enable", f"system/{LABELS[name]}")
    _sudo("launchctl", "bootstrap", "system", str(target))


def remove(name):
    _sudo("rm", "-f", str(_file(name)))
