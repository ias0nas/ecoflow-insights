"""Installing, updating and removing, on a Mac and a Linux computer that only exist here: nothing on this one is touched.

Whatever the installer asks of them that the real ones would refuse, they refuse too.
"""
import os
import plistlib
import re
import shlex
import signal
import sqlite3
import subprocess
from pathlib import Path

import pytest

from ecoflow_insights import cli, db, discovery, launchd, service, systemd, update


class Computer:
    """What both have in common. The services are called log and web here."""

    def __init__(self, folder):
        self.folder = folder
        self.loaded = {}  # name: process, or None if it has none at the moment
        self.leaving = {}  # name: when it is gone
        self.next_pid = 100
        self.now = 0.0  # waiting takes no time here
        self.did = []
        self.password = True
        self.stuck = False  # whether services refuse to stop
        self.refuses = None  # a name that cannot be loaded
        self.other_recorder = None  # the process of one in another window

    def sleep(self, seconds):
        self.now += seconds
        for name in [name for name, when in self.leaving.items() if self.now >= when]:
            del self.leaving[name], self.loaded[name]

    def start(self, name):
        self.next_pid += 1
        self.loaded[name] = self.next_pid

    def run(self, command, check=False, **options):
        words = [str(word) for word in command]
        root = words[0] == "sudo"
        self.did.append(" ".join(words))
        code, said = (1, "") if root and not self.password else self.answer(words[1:] if root else words, root)
        if check and code:
            raise subprocess.CalledProcessError(code, words)
        return subprocess.CompletedProcess(words, code, said, "Could not find service" if code else "")

    def kill(self, pid, sent):
        assert sent == signal.SIGTERM  # so that it can save what is pending
        name = next((name for name, known in self.loaded.items() if known == pid), None)
        if name is None:
            raise ProcessLookupError
        self.did.append(f"restart {name}")
        if self.starts_again(name):
            self.start(name)
        else:
            self.loaded[name] = None

    def recorder(self, database):
        return self.other_recorder or self.loaded.get("log")

    def words(self, name):
        """The command of a service, as the system itself would run it."""
        raise NotImplementedError


class FakeMac(Computer):
    module, platform = launchd, "darwin"
    UNKNOWN = 113  # what the real one returns for a service that is not loaded

    def __init__(self, folder):
        super().__init__(folder)
        self.enabled = set()
        self.owned = set()  # plists that launchd would accept: of root, and not writable by others

    def file(self, name):
        return self.folder / "services" / f"{launchd.LABELS[name]}.plist"

    def words(self, name):
        return plistlib.loads(self.file(name).read_bytes())["ProgramArguments"]

    def starts_again(self, name):
        return plistlib.loads(self.file(name).read_bytes()).get("KeepAlive")

    def loads(self, name):
        return f"sudo launchctl bootstrap system {self.file(name)}"

    def answer(self, words, root):
        named = lambda target: next(name for name, label in launchd.LABELS.items() if target == f"system/{label}")
        match words:
            case ["-v"] if root:
                return 0, ""
            case ["launchctl", "print", target]:
                name = named(target)
                if name not in self.loaded:
                    return self.UNKNOWN, ""
                pid = self.loaded[name]
                return 0, f"{target} = {{\n\tstate = {'running' if pid else 'waiting'}\n" + (f"\tpid = {pid}\n" if pid else "") + "}\n"
            case ["launchctl", "bootout", target] if root:
                name = named(target)
                if name not in self.loaded:
                    return self.UNKNOWN, ""
                if not self.stuck:
                    self.leaving[name] = self.now + 5  # it first saves what is pending
                return 0, ""
            case ["launchctl", "enable", target] if root:
                self.enabled.add(named(target))
                return 0, ""
            case ["launchctl", "bootstrap", "system", plist] if root:
                name = named(f"system/{plistlib.loads(Path(plist).read_bytes())['Label']}")
                if name in self.loaded or name not in self.enabled or plist not in self.owned or name == self.refuses:
                    return 5, ""
                self.start(name)
                return 0, ""
            case ["install", "-o", "root", "-g", "wheel", "-m", "644", source, target] if root:
                Path(target).write_bytes(Path(source).read_bytes())
                self.owned.add(target)
                return 0, ""
            case ["rm", "-f", target] if root:
                Path(target).unlink(missing_ok=True)
                return 0, ""
            case ["open", url]:
                return 0, ""
        pytest.fail(f"the installer should not do this: {words}")


class FakeLinux(Computer):
    module, platform = systemd, "linux"

    def __init__(self, folder):
        super().__init__(folder)
        self.known = {}  # unit: its file, as systemd last read it
        self.enabled = set()
        self.may_linger = False  # whether that can be done without a password

    def file(self, name):
        return self.folder / "services" / "systemd" / "user" / systemd.UNITS[name]

    def words(self, name):
        line = re.search("^ExecStart=(.*)$", self.file(name).read_text(), re.M)[1]
        return [word.replace("%%", "%").replace("$$", "$") for word in shlex.split(line)]

    def starts_again(self, name):
        return "Restart=always" in self.known[systemd.UNITS[name]]

    def loads(self, name):
        return f"systemctl --user enable --now {systemd.UNITS[name]}"

    def answer(self, words, root):
        name = next((name for name, unit in systemd.UNITS.items() if unit == words[-1]), None)
        match words:
            case ["loginctl", "--no-ask-password", "enable-linger"] | ["loginctl", "enable-linger", _] if root or self.may_linger:
                (self.folder / "linger" / "me").touch()
                return 0, ""
            case ["loginctl", "--no-ask-password", "enable-linger"]:
                return 1, ""
            case ["systemctl", "--user", *_] if root:
                pytest.fail("the services of root are not those of the user")
            case ["systemctl", "--user", "show-environment"]:
                return 0, ""
            case ["systemctl", "--user", "daemon-reload"]:
                self.known = {unit: self.file(n).read_text() for n, unit in systemd.UNITS.items() if self.file(n).exists()}
                return 0, ""
            case ["systemctl", "--user", "show", "--property=MainPID", "--value", _] if name:
                return 0, f"{self.loaded.get(name) or 0}\n"  # also for one that does not exist
            case ["systemctl", "--user", "is-active", _] if name:
                return (0, "active\n") if self.loaded.get(name) else (3, "activating\n" if name in self.loaded else "inactive\n")
            case ["systemctl", "--user", "disable", "--now", unit] if name:
                if unit not in self.known:
                    return 1, ""
                self.enabled.discard(name)
                if not self.stuck and name in self.loaded:
                    self.leaving[name] = self.now + 5
                return 0, ""
            case ["systemctl", "--user", "enable", "--now", unit] if name:
                if self.known.get(unit) != (self.file(name).read_text() if self.file(name).exists() else None) or name == self.refuses:
                    return 1, ""
                assert "WantedBy=default.target" in self.known[unit]
                self.enabled.add(name)
                if not self.loaded.get(name):
                    self.start(name)
                return 0, ""
        pytest.fail(f"the installer should not do this: {words}")


def pretend(fake, monkeypatch):
    tmp_path = fake.folder
    (tmp_path / "services").mkdir()
    (tmp_path / "linger").mkdir()
    for name in ("ECOFLOW_DB", "ECOFLOW_WEB_PORT", "DISPLAY", "WAYLAND_DISPLAY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "services"))
    monkeypatch.setattr(launchd, "FOLDER", tmp_path / "services")
    monkeypatch.setattr(systemd, "LINGER", tmp_path / "linger")
    monkeypatch.setattr(systemd.getpass, "getuser", lambda: "me")
    monkeypatch.setattr(service.sys, "platform", fake.platform)
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(service.os, "kill", fake.kill)
    monkeypatch.setattr(service.os, "getuid", lambda: 501)
    monkeypatch.setattr(service.db, "running_logger", fake.recorder)
    monkeypatch.setattr(discovery, "recorders", lambda: [])
    monkeypatch.setattr(discovery, "own_address", lambda: "192.168.1.50")
    monkeypatch.setattr(service, "_page_answers", lambda port: bool(fake.loaded.get("web")))
    monkeypatch.setattr(service, "_port_is_free", lambda port: "web" not in fake.loaded or str(port) not in fake.words("web"))
    monkeypatch.setattr(service, "_records", lambda database, since: True)
    monkeypatch.setattr(service.time, "monotonic", lambda: fake.now)
    monkeypatch.setattr(service.time, "sleep", fake.sleep)
    monkeypatch.setattr(cli, "DEFAULT_DB", str(tmp_path / "default" / "x.db"))
    return fake


@pytest.fixture(params=[FakeMac, FakeLinux], ids=["mac", "linux"])
def computer(request, tmp_path, monkeypatch):
    return pretend(request.param(tmp_path), monkeypatch)


@pytest.fixture
def mac(tmp_path, monkeypatch):
    return pretend(FakeMac(tmp_path), monkeypatch)


@pytest.fixture
def linux(tmp_path, monkeypatch):
    return pretend(FakeLinux(tmp_path), monkeypatch)


@pytest.fixture
def path(tmp_path):
    return tmp_path / "my data" / "100%.db"  # names that have to be written with care


def install(path=None, port=None, *more):
    cli.main(["install", *(["--db", str(path)] if path else []), *(["--port", str(port)] if port else []), *more])


def refused(command):
    with pytest.raises(SystemExit) as stopped:
        cli.main(command)
    return stopped.value.code


def test_the_first_time(computer, path, capsys):
    install(path, 9000)
    assert computer.loaded.keys() == {"log", "web"} and all(computer.loaded.values())
    assert computer.words("web")[1:] == ["-I", "-m", "ecoflow_insights", "web", "--db", str(path.resolve()), "--port", "9000"]
    assert computer.words("log")[4:] == ["log", "--service", "--db", str(path.resolve())]
    assert db.version(db.connect(path)) == db.SCHEMA_VERSION
    said = capsys.readouterr().out
    assert "Done, and recording.\nYour dashboard is at http://localhost:9000" in said
    assert "Other devices on your network can look at it, but not change anything: http://192.168.1.50:9000" in said
    password = next(i for i, step in enumerate(computer.did) if step.startswith("sudo"))
    assert password < computer.did.index(computer.loads("log"))
    assert not list((path.parent / "logs").iterdir())  # no drafts are left


def test_an_update_needs_no_password(computer, path):
    install(path, 9000)
    before, computer.did, computer.password = dict(computer.loaded), [], False
    install()
    assert not [step for step in computer.did if step.startswith("sudo")]
    assert all(computer.loaded[name] != before[name] for name in before)  # both run the new version


def test_an_update_keeps_what_was_chosen(computer, path, capsys):
    install(path, 9000)
    before = [computer.file(name).read_bytes() for name in ("log", "web")]
    install()
    assert [computer.file(name).read_bytes() for name in ("log", "web")] == before
    install(port=9001)
    assert service.installed(computer.module) == (str(path.resolve()), 9001, True)
    capsys.readouterr()
    cli.main(["uninstall"])
    assert str(path.parent) in capsys.readouterr().out
    install()  # and the first time there is nothing to keep
    assert service.installed(computer.module) == (str(Path(cli.DEFAULT_DB).resolve()), 8420, True)


def test_other_commands_use_the_installed_recording(computer, path, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "DEFAULT_DB", str(tmp_path / "default.db"))
    def noted(where):
        cli.main(["note", "hello"])
        with sqlite3.connect(where) as conn:
            return conn.execute("SELECT count(*) FROM event WHERE detail = 'hello'").fetchone()[0]
    assert noted(tmp_path / "default.db") == 1  # nothing is installed
    install(path, 9000)
    assert noted(path) == 1
    install(path, 9000, "--no-recording")
    assert noted(path) == 2
    monkeypatch.setenv("ECOFLOW_DB", str(tmp_path / "other.db"))
    assert noted(tmp_path / "other.db") == 1
    monkeypatch.delenv("ECOFLOW_DB")
    cli.main(["uninstall"])
    assert noted(tmp_path / "default.db") == 2


def test_the_recording_of_another_user_is_not_used(mac, path, monkeypatch):
    install(path, 9000)
    monkeypatch.setattr(launchd.getpass, "getuser", lambda: "somebody")
    assert service.chosen_database() is None


def test_only_the_dashboard(computer, path, capsys, monkeypatch):
    monkeypatch.setattr(discovery, "recorders", lambda: pytest.fail("two dashboards do not disturb each other"))
    install(path, 9000, "--no-recording")
    assert computer.loaded.keys() == {"web"}
    assert "Installed without recording" in capsys.readouterr().out
    install()  # an update keeps that, and where the database is
    assert computer.loaded.keys() == {"web"}
    assert service.installed(computer.module) == (str(path.resolve()), 9000, False)
    monkeypatch.setattr(discovery, "recorders", lambda: [])
    install(None, None, "--recording")
    assert computer.loaded.keys() == {"log", "web"} and str(path.resolve()) in computer.words("log")
    install(None, None, "--no-recording")
    assert computer.loaded.keys() == {"web"} and not computer.file("log").exists()


def test_another_computer_that_records(computer, path, monkeypatch, capsys):
    monkeypatch.setattr(discovery, "recorders", lambda: ["attic"])
    said = refused(["install", "--db", str(path)])
    assert said.startswith("attic is already recording on your network") and "--no-recording" in said
    assert "did not finish" not in capsys.readouterr().out  # as it never began
    assert not computer.loaded and not path.exists()
    install(path, 9000, "--force")
    computer.did = []
    install()  # who records already is not asked again
    cli.main(["uninstall"])
    computer.other_recorder = 77  # one in another window here: that is the one that was found
    monkeypatch.setattr(service.time, "sleep", lambda s: computer.sleep(s) or computer.now > 200 and setattr(computer, "other_recorder", None))
    install(path, 9000)
    assert computer.loaded.keys() == {"log", "web"}


def test_another_port_only_changes_the_dashboard(computer, path):
    install(path, 9000)
    computer.did = []
    install(port=9001)
    assert computer.loads("web") in computer.did and computer.loads("log") not in computer.did
    assert "restart log" in computer.did


def test_a_new_way_to_start_the_dashboard(computer, path, monkeypatch):
    """The port is in use then, but by the dashboard that is replaced."""
    install(path, 9000)
    monkeypatch.setattr(service, "STOP_SECONDS", 46)
    install()
    assert b"46" in computer.file("web").read_bytes()


def test_a_port_that_is_taken_changes_nothing(computer, path, monkeypatch, capsys):
    monkeypatch.setattr(service, "_port_is_free", lambda port: False)
    assert "Port 9000 is in use" in refused(["install", "--db", str(path), "--port", "9000"])
    assert not computer.loaded and not path.exists()
    assert "Nothing is being recorded right now" in capsys.readouterr().out


def test_a_wrong_password_changes_nothing(computer, path):
    computer.password = False
    assert re.search("password|administrator", refused(["install", "--db", str(path)]))
    assert not computer.loaded and not path.exists()


def test_a_wrong_password_leaves_an_older_database_as_it_is(computer, path):
    """Or the version that is still installed could not open it any more."""
    path.parent.mkdir()
    old = sqlite3.connect(path)
    old.executescript(db.migrations()[0][1] + "PRAGMA user_version = 1;")
    computer.password = False
    refused(["install", "--db", str(path)])
    assert db.version(old) == 1
    old.close()


def test_a_service_that_does_not_stop(computer, path, capsys, monkeypatch):
    install(path, 9000)
    monkeypatch.setattr(service, "STOP_SECONDS", 46)
    computer.stuck = True
    assert "recorder did not stop" in refused(["install"])
    assert "Recording is still running" in capsys.readouterr().out


def test_a_service_that_never_gets_a_process_is_loaded_again(computer, path):
    """Such as after it was stopped by hand: there is nothing to restart."""
    install(path, 9000)
    computer.loaded["log"] = None
    computer.did = []
    install()
    assert computer.loaded["log"] and computer.loads("log") in computer.did and "restart web" in computer.did
    assert computer.now > service.STOP_SECONDS  # it got the time to come back by itself


def test_loading_it_again_can_need_a_password(mac, path):
    install(path, 9000)
    mac.loaded["log"], mac.did, mac.password = None, [], False
    assert "password" in refused(["install"])
    assert mac.loads("log") not in mac.did and "log" in mac.loaded


def test_a_recorder_that_keeps_crashing_needs_no_password(computer, path, monkeypatch):
    """It has no process most of the time. The system starts it again by itself, and then it is the new version."""
    install(path, 9000)
    computer.loaded["log"], computer.did, computer.password = None, [], False

    def wait(seconds):
        computer.sleep(seconds)
        if computer.loaded["log"] is None and computer.now > since + 10:
            computer.start("log")

    since = computer.now
    monkeypatch.setattr(service.time, "sleep", wait)
    assert not service.needs_password()
    install()
    assert computer.loaded["log"] and computer.loads("log") not in computer.did
    assert not [step for step in computer.did if step.startswith("sudo")]


def test_a_process_that_ends_just_before_it_is_ended(computer, path, monkeypatch):
    install(path, 9000)

    def too_late(pid, sent):
        computer.start(next(name for name, known in computer.loaded.items() if known == pid))
        computer.kill(pid, sent)  # refuses, as that process is gone

    monkeypatch.setattr(service.os, "kill", too_late)
    before, computer.did = dict(computer.loaded), []
    install()
    assert all(computer.loaded[name] not in (None, before[name]) for name in before) and computer.loads("log") not in computer.did


def test_a_process_that_does_not_come_back(computer, path, monkeypatch):
    install(path, 9000)
    monkeypatch.setattr(computer, "starts_again", lambda name: False)
    assert "recorder did not restart" in refused(["install"])


def test_whether_an_update_needs_a_password(computer, path, monkeypatch):
    """Known before anything is touched. On Linux it is only needed once, to keep running while nobody is signed in."""
    is_mac = computer.platform == "darwin"
    assert service.needs_password()  # nothing is installed
    install(path, 9000)
    computer.did = []
    assert not service.needs_password()
    del computer.loaded["web"]
    assert service.needs_password() is is_mac
    computer.start("web")
    monkeypatch.setattr(service, "STOP_SECONDS", 46)  # so that the definitions differ
    assert service.needs_password() is is_mac
    if not is_mac:
        (computer.folder / "linger" / "me").unlink()
        assert service.needs_password()
    assert not [step for step in computer.did if not re.match("launchctl print|systemctl --user (show|is-active)", step)]


def test_an_update_of_only_the_dashboard_needs_no_password(computer, path):
    install(path, 9000, "--no-recording")
    computer.password = False
    assert not service.needs_password()
    install(None, None, "--unattended")
    assert computer.loaded.keys() == {"web"}


def test_an_update_from_the_page_opens_no_other_one(mac, path):
    install(path, 9000)
    assert [step for step in mac.did if step.startswith("open")] == ["open http://localhost:9000"]
    mac.did = []
    install(None, None, "--unattended")
    assert not [step for step in mac.did if step.startswith("open")]


def test_installing_makes_up_for_an_update_that_failed(computer, path, tmp_path, monkeypatch):
    monkeypatch.setattr(update, "FOLDER", tmp_path)
    failed = tmp_path / "update-result.json"
    failed.write_text('{"version": "0.3.0", "code": 1, "at": 5}')
    install(path, 9000)
    assert failed.exists()  # this Python is not the installed one
    monkeypatch.setattr(update, "installed", lambda: True)
    install()
    assert not failed.exists()


def test_a_new_service_that_is_refused(computer, path, monkeypatch, capsys):
    """The one moment where the old recorder is gone and there is no new one: that has to be said."""
    install(path, 9000)
    capsys.readouterr()
    computer.refuses = "log"
    monkeypatch.setattr(service, "STOP_SECONDS", 46)  # so that the definitions differ
    refused(["install"])
    assert "log" not in computer.loaded
    assert "Nothing is being recorded right now. To try again, run ~/.ecoflow-insights/app/bin/ecoflow-insights install\n" in capsys.readouterr().out
    computer.refuses = None
    install()  # which then works
    assert computer.loaded["log"]


@pytest.mark.parametrize("content", [b"<?xml version='1.0'?><plist><di", plistlib.dumps(["odd"]), b"", b'[Service]\nExecStart="half'])
def test_installing_again_repairs_a_damaged_service(computer, path, content):
    install(path, 9000)
    computer.file("log").write_bytes(content)
    install(path)
    assert service.installed(computer.module) == (str(path.resolve()), 9000, True)


def test_a_recorder_in_another_window_has_to_stop_first(computer, path, monkeypatch, capsys):
    computer.other_recorder = 77

    def patience(seconds):  # someone presses Ctrl+C there after a while
        computer.sleep(seconds)
        if computer.now > 30:
            computer.other_recorder = None

    monkeypatch.setattr(service.time, "sleep", patience)
    install(path, 9000)
    said = capsys.readouterr().out
    assert said.count("Press Ctrl+C there") == 1 and "Done, and recording" in said


def test_a_recorder_that_does_not_start(computer, path, monkeypatch):
    monkeypatch.setattr(service.db, "running_logger", lambda database: None)
    assert "recorder did not start" in refused(["install", "--db", str(path)])


def test_a_recorder_that_keeps_stopping(computer, path, monkeypatch):
    def crash(seconds):
        computer.sleep(seconds)
        if seconds == 6:
            computer.start("log")

    monkeypatch.setattr(service.time, "sleep", crash)
    assert "keeps stopping" in refused(["install", "--db", str(path)])


def test_a_dashboard_that_does_not_start(computer, path, monkeypatch):
    monkeypatch.setattr(service, "_page_answers", lambda port: False)
    assert "dashboard did not start" in refused(["install", "--db", str(path)])


def test_a_battery_that_does_not_answer_is_no_failure(computer, path, monkeypatch, capsys):
    monkeypatch.setattr(service, "_records", lambda database, since: False)
    install(path, 9000)
    assert "has not answered yet" in capsys.readouterr().out


def test_removing_keeps_the_recordings(computer, path, monkeypatch, capsys):
    install(path, 9000)
    app = computer.folder / "app"
    app.mkdir()
    monkeypatch.setattr(service.sys, "prefix", str(app))
    monkeypatch.setattr(cli, "APP", str(app))
    cli.main(["uninstall"])
    assert not computer.loaded and not computer.file("log").exists() and not computer.file("web").exists() and not app.exists()
    assert path.exists() and str(path.parent) in capsys.readouterr().out


def test_removing_from_the_project_folder_keeps_the_project(computer, path):
    install(path, 9000)
    cli.main(["uninstall"])  # this Python is not the installed one
    assert Path(os.sys.prefix).exists()


@pytest.fixture
def uninstall(tmp_path):
    """uninstall.sh on a computer where only this folder exists, as Linux because the services of a Mac have a fixed place."""
    home, tools = tmp_path / "my home", tmp_path / "tools"
    tools.mkdir()
    (home / ".ecoflow-insights").mkdir(parents=True)
    (tools / "uname").write_text("#!/bin/sh\necho Linux\n")
    (tools / "uname").chmod(0o755)
    def run(*options):
        found = subprocess.run(["sh", str(Path(__file__).parents[1] / "uninstall.sh"), *options], capture_output=True, text=True,
                               env={"HOME": str(home), "PATH": f"{tools}:/usr/bin:/bin"})
        return found.returncode, found.stdout + found.stderr
    return home, run


def test_the_script_runs_the_command(uninstall):
    home, run = uninstall
    app = home / ".ecoflow-insights/app/bin"
    app.mkdir(parents=True)
    for name, does in ("python", "exit 0"), ("ecoflow-insights", 'echo "$# $*"; exit 3'):
        (app / name).write_text(f"#!/bin/sh\n{does}\n")
        (app / name).chmod(0o755)
    assert run("--db", "my file.db") == (3, "3 uninstall --db my file.db\n")


def test_the_script_without_the_program(uninstall):
    home, run = uninstall
    assert run() == (0, "EcoFlow Insights is not installed here.\n")
    (home / ".ecoflow-insights/insights.db").touch()
    status, said = run()
    assert status == 0 and f"There are recordings in {home}/.ecoflow-insights." in said
    unit = home / ".config/systemd/user/ecoflow-insights-web.service"
    unit.parent.mkdir(parents=True)
    unit.touch()
    status, said = run()
    assert status == 1 and "run ./install.sh to repair it" in said and "another user" in said and unit.exists()


@pytest.mark.parametrize("platform, user, message", [("win32", 501, "only works on macOS and Linux"), ("darwin", 0, "without sudo"),
                                                     ("linux", 0, "without sudo")])
def test_where_it_cannot_be_installed(computer, path, monkeypatch, platform, user, message):
    monkeypatch.setattr(service.sys, "platform", platform)
    monkeypatch.setattr(service.os, "getuid", lambda: user)
    assert message in refused(["install", "--db", str(path)])
    assert not computer.did


# ---- Only on a Mac
def test_the_services_run_as_the_user(mac, path):
    install(path, 9000)
    for name in ("log", "web"):
        plist = plistlib.loads(mac.file(name).read_bytes())
        assert plist["UserName"] == "me" and plist["KeepAlive"] and plist["RunAtLoad"]
        assert plist["ExitTimeOut"] == 45 and plist["Umask"] == 0o077


def test_the_services_of_another_user_are_left_alone(mac, path, monkeypatch):
    install(path, 9000)
    monkeypatch.setattr(launchd.getpass, "getuser", lambda: "somebody")
    mac.did = []
    for command in ("install", "uninstall"):
        assert "has already installed this on this Mac" in refused([command])
    assert not mac.did and mac.loaded.keys() == {"log", "web"}


# ---- Only on Linux
def test_the_services_start_again_and_keep_things_private(linux, path):
    install(path, 9000)
    for name in ("log", "web"):
        unit = linux.file(name).read_text()
        assert {"Restart=always", "StartLimitIntervalSec=0", "TimeoutStopSec=45", "UMask=0077"} <= set(unit.splitlines())
        # These two are taken as they are, so a space needs no quotes, but a % does need another one
        assert f"WorkingDirectory={path.resolve().parent}" in unit and f"StandardError=append:{path.resolve().parent}/logs/{name}-errors.log" in unit


def test_the_password_is_only_asked_if_it_is_needed(linux, path):
    linux.may_linger, linux.password = True, False
    install(path, 9000)
    assert (linux.folder / "linger" / "me").exists()
    assert not [step for step in linux.did if step.startswith("sudo")]


def test_the_password_is_asked_once(linux, path):
    install(path, 9000)
    cli.main(["uninstall"])
    linux.password = False
    install(path, 9000)


@pytest.mark.parametrize("problem, message", [(FileNotFoundError(), "needs a Linux with systemd"), (None, "systemd does not answer for this user")])
def test_a_linux_without_these_services(linux, path, monkeypatch, problem, message):
    def fails(command, **options):
        if problem:
            raise problem
        return subprocess.CompletedProcess(command, 1, "", "Failed to connect to bus")

    monkeypatch.setattr(subprocess, "run", fails)
    assert message in refused(["install", "--db", str(path)])
    assert not path.exists()


@pytest.mark.parametrize("without", ["sudo", "permission"])
def test_someone_who_is_not_an_administrator(linux, path, monkeypatch, without):
    def run(command, **options):
        if without == "sudo" and command[0] == "sudo":
            raise FileNotFoundError("sudo")
        return linux.run(command, **options)

    monkeypatch.setattr(subprocess, "run", run)
    linux.password = False
    said = refused(["install", "--db", str(path)])
    assert "Ask an administrator" in said and said.endswith("loginctl enable-linger me")
    assert not linux.loaded and not path.exists()


def test_what_stays_is_said(linux, path, capsys):
    install(path, 9000)
    cli.main(["uninstall"])
    assert "loginctl disable-linger me" in capsys.readouterr().out


def test_a_session_that_does_not_know_where_systemd_is(linux, monkeypatch):
    """Such as after "su": the folder is always in the same place."""
    seen = []
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda command, **options: seen.append(options["env"]) or linux.run(command))
    systemd.check()
    assert seen[0]["XDG_RUNTIME_DIR"] == "/run/user/501"


# ---- The small parts
def test_what_is_recorded_counts_from_the_installation(path):
    from ecoflow_insights import logger

    assert not service._records(path, 0)  # there is no database
    conn = db.connect(path)
    logger.set_state(conn, "recording")
    now = conn.execute("SELECT updated_at FROM logger_state").fetchone()[0]
    assert service._records(path, now) and not service._records(path, now + 1)


def test_a_port_that_is_in_use_is_seen():
    import socket

    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        assert not service._port_is_free(taken.getsockname()[1])
    assert not service._page_answers(1)


def test_recorders_find_each_other(monkeypatch):
    """With the real thing. Where the network does not allow it, there is nothing to test."""
    import time

    monkeypatch.setattr(discovery, "computer", lambda: "a test in the attic")
    announcer = discovery.Announcer()
    announcer._announce()
    if not announcer._zc:
        pytest.skip("no network here")
    try:
        deadline = time.monotonic() + 15
        while "a test in the attic" not in discovery.recorders(1):
            if time.monotonic() > deadline and os.environ.get("CI"):
                pytest.skip("GitHub's machines do not always pass these messages on")
            assert time.monotonic() < deadline
    finally:
        announcer.close()
