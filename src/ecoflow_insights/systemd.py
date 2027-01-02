"""Services on Linux: those of the user, by systemd. They need no administrator.

Only for running them while nobody is signed in, one may have to agree once.
"""
import getpass
import os
import shlex
import subprocess
from pathlib import Path

UNITS = {"log": "ecoflow-insights-logger.service", "web": "ecoflow-insights-web.service"}
TITLES = {"log": "EcoFlow Insights recorder", "web": "EcoFlow Insights dashboard"}
UPDATE = "ecoflow-insights-update"  # one name, so that there cannot be two
LINGER = Path("/var/lib/systemd/linger")


def _environment():
    # Not set in every kind of session, such as after "su"
    return {**os.environ, "XDG_RUNTIME_DIR": os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"}


def _systemctl(*command, check=True):
    return subprocess.run(["systemctl", "--user", *command], check=check, capture_output=True, text=True, env=_environment())


def check():
    """Whether services can be installed here. Raises RuntimeError with the reason if not."""
    try:
        said = _systemctl("show-environment", check=False)
    except FileNotFoundError:
        raise RuntimeError("This needs a Linux with systemd, such as Ubuntu, Debian or Raspberry Pi OS.") from None
    if said.returncode:
        raise RuntimeError("systemd does not answer for this user, so nothing was changed. Sign in as the user that "
                           f"should run this, on the computer or with ssh, and try again. ({said.stderr.strip()})")


def _file(name):
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "systemd" / "user" / UNITS[name]


def _quoted(word):
    """As systemd reads it, for which % and $ have a meaning too."""
    escaped = str(word).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%").replace("$", "$$")
    return f'"{escaped}"'


def definition(name, command, folder, errors, patience):
    # Every path can have a space in it. The last two are taken as they are, without quotes.
    plain = lambda path: str(path).replace("%", "%%")
    return f"""[Unit]
Description={TITLES[name]}
StartLimitIntervalSec=0

[Service]
ExecStart={" ".join(map(_quoted, command))}
WorkingDirectory={plain(folder)}
Restart=always
RestartSec=2
TimeoutStopSec={patience}
UMask=0077
StandardOutput=null
StandardError=append:{plain(errors)}

[Install]
WantedBy=default.target
""".encode()


def installed(name):
    """The definition that is there, or None."""
    try:
        return _file(name).read_bytes()
    except OSError:
        return None


def command(name):
    for line in (installed(name) or b"").decode(errors="replace").splitlines():
        if line.startswith("ExecStart="):
            try:
                return [word.replace("%%", "%").replace("$$", "$") for word in shlex.split(line.partition("=")[2])]
            except ValueError:  # damaged, which installing again has to be able to repair
                pass
    return []


def require_own():
    """Every user has their own services here."""


def pid(name):
    return int(_systemctl("show", "--property=MainPID", "--value", UNITS[name]).stdout.strip() or 0) or None


def loaded(name):
    return _systemctl("is-active", UNITS[name], check=False).stdout.strip() not in ("inactive", "failed", "unknown", "")


def needs_password():
    """Whether the next ask() would keep someone waiting at the keyboard."""
    return not (LINGER / getpass.getuser()).exists()


def ask(removing=False):
    """Let the services run while nobody is signed in. Only the first time, and before anything is touched."""
    user = getpass.getuser()
    if removing or (LINGER / user).exists():
        return
    if subprocess.run(["loginctl", "--no-ask-password", "enable-linger"], capture_output=True).returncode:
        print("Your password is needed once, so that this also runs while you are not signed in.\n"
              "The services themselves run as you, not as an administrator.", flush=True)
        try:
            subprocess.run(["sudo", "loginctl", "enable-linger", user], check=True)
        except (FileNotFoundError, subprocess.CalledProcessError):  # not every Linux has sudo, and not everyone may use it
            raise RuntimeError("Nothing was changed, because that was not allowed. Ask an administrator of this computer to run "
                               f"this once, and then try again:\n  loginctl enable-linger {user}") from None


def leftover():
    """What stays after uninstalling, because something else may need it."""
    user = getpass.getuser()
    if (LINGER / user).exists():
        return ("Your services may still run while you are not signed in. If nothing else needs that, you can undo it with:\n"
                f"  loginctl disable-linger {user}")
    return None


def detach(command, log):
    """Start something that goes on when the service that started it is stopped.

    systemd ends everything a service has started along with it, so this becomes a service of its own, for once.
    """
    with open(log, "wb"):
        pass
    subprocess.run(["systemd-run", "--user", "--collect", "--quiet", f"--unit={UPDATE}", f"--property=StandardOutput=append:{log}",
                    f"--property=StandardError=append:{log}", *command], check=True, capture_output=True, text=True, env=_environment())


def unload(name):
    _systemctl("disable", "--now", UNITS[name], check=False)


def load(name, content, drafts):
    target = _file(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(content)
    _systemctl("daemon-reload")
    _systemctl("enable", "--now", UNITS[name])


def remove(name):
    _file(name).unlink(missing_ok=True)
    _systemctl("daemon-reload")
