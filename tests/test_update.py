"""Looking for a newer version and updating to it, with a stand-in for GitHub. Nothing is installed, and the real folder is not touched."""
import fcntl
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from ecoflow_insights import launchd, releases, systemd, update
from ecoflow_insights.releases import Releases
from ecoflow_insights.web import create_app

PROJECT = Path(__file__).parents[1]
OWN = {"Origin": "http://localhost"}


class GitHub(http.server.ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Answers)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        self.releases, self.archives, self.asked = [], {}, []
        self.error = None  # what it answers with instead

    def release(self, number, install="exit 0", notes="", **more):
        """install: what the install.sh of that version does, after it has noted how it was called."""
        self.releases.insert(0, {"tag_name": f"v{number}", "published_at": "2027-01-03T10:00:00Z", "body": notes,
                                 "draft": False, "prerelease": False, **more})
        self.archives[number] = packed({f"ecoflow-insights-{number}/install.sh": f'#!/bin/sh\necho "{number} $*" >> "$HOME/called"\n{install}\n'})


class Answers(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.server.asked.append((self.path, self.headers["User-Agent"]))
        found = (json.dumps(self.server.releases).encode() if self.path == "/releases" else
                 self.server.archives.get(self.path.removeprefix("/v").removesuffix(".tar.gz")))
        status = self.server.error or (200 if found is not None else 404)
        self.send_response(status)
        self.end_headers()
        self.wfile.write(found if status == 200 else b"")

    def log_message(self, *args):
        pass


def packed(files):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        for name, text in files.items():
            about = tarfile.TarInfo(name)
            about.size = len(text.encode())
            tar.addfile(about, io.BytesIO(text.encode()))
    return out.getvalue()


@pytest.fixture
def github(monkeypatch):
    server = GitHub()
    threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
    monkeypatch.setattr(update, "LIST", f"{server.url}/releases")
    monkeypatch.setattr(update, "ARCHIVE", f"{server.url}/v{{}}.tar.gz")
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A made-up home folder in which version 0.2.0 is installed and running."""
    found = tmp_path / "my home" / ".ecoflow-insights"
    found.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(found.parent))
    monkeypatch.setattr(update, "FOLDER", found)
    monkeypatch.setattr(sys, "prefix", str(found / "app"))
    monkeypatch.setattr(os, "getuid", lambda: 501)
    monkeypatch.setattr(update, "PATIENCE", 0.2)
    monkeypatch.setattr(update, "VERSION", "0.2.0")
    monkeypatch.setattr(update, "on_disk", lambda: "0.2.0")
    return found


def called(folder):
    found = folder.parent / "called"
    return found.read_text().splitlines() if found.exists() else []


class Hold:
    """Another update that is running."""

    def __init__(self, folder):
        self.file = open(folder / "update.lock", "a")
        fcntl.flock(self.file, fcntl.LOCK_EX)

    def release(self):
        self.file.close()


@pytest.fixture
def other(folder):
    found = Hold(folder)
    yield found
    found.release()


# ---- What there is to get
def test_numbers_are_compared_as_numbers():
    assert update.number("0.10.0") == (0, 10, 0) > update.number("0.9.0")
    assert update.number("1.0.0") > update.number("0.99.99")


def test_only_real_releases_count_and_the_highest_is_first(github):
    github.release("0.9.0", notes="Older.\r\n- One\r\n")
    github.release("0.10.0", published_at=None, body=None)
    github.release("0.11.0", draft=True)
    github.release("0.12.0", prerelease=True)
    for odd in ("nightly", "v1.0", "v1.0.0-rc1", "1.0.0", "v1.0.0\n", "v1.0.0/../../x", "v٣.0.0"):
        github.release("0.0.1", tag_name=odd)
    assert update.releases() == [{"version": "0.10.0", "date": "", "notes": ""}, {"version": "0.9.0", "date": "2027-01-03", "notes": "Older.\n- One"}]
    assert github.asked == [("/releases", "ecoflow-insights")]


def test_no_releases_yet(github):
    assert update.releases() == []


def test_long_notes_are_cut_at_the_end_of_a_line(github):
    github.release("0.3.0", notes="- Something that is new\n" * 1000)
    notes = update.releases()[0]["notes"]
    assert len(notes) <= update.NOTES + 10 and notes.endswith("- Something that is new\n...")


@pytest.mark.parametrize("status, said", [(403, "busy right now"), (429, "busy right now"), (502, "busy right now"), (404, "not expected")])
def test_github_says_no(github, status, said):
    github.error = status
    with pytest.raises(update.Problem, match=said):
        update.releases()


@pytest.mark.parametrize("answer", [{"message": "odd"}, [{"tag_name": "v1.0.0"}], ["odd"], [{"tag_name": None}]])
def test_an_answer_nobody_expected(github, answer):
    github.releases = answer
    with pytest.raises(update.Problem, match="not expected"):
        update.releases()


# ---- The update itself
def test_a_newer_version_is_installed(github, folder, capfd):
    github.release("0.3.0")
    github.release("0.10.0", "echo from the installer")
    assert update.run() == 0
    assert called(folder) == ["0.10.0 --unattended"]
    said = capfd.readouterr().out
    assert said.index("Getting version 0.10.0...") < said.index("from the installer")
    assert {**update.result(), "at": 0} == {"version": "0.10.0", "code": 0, "at": 0}
    assert sorted(p.name for p in folder.iterdir()) == ["update-result.json", "update.lock"]


def test_the_same_version_is_installed_again(github, folder, capfd):
    """Because an update can have been interrupted halfway."""
    github.release("0.2.0")
    assert update.run() == 0
    assert called(folder) == ["0.2.0 --unattended"]
    assert "You have the newest version, 0.2.0. Installing it again" in capfd.readouterr().out


@pytest.mark.parametrize("there", [["0.1.9"], []])
def test_nothing_newer_changes_nothing(github, folder, there, capfd):
    for number in there:
        github.release(number)
    assert update.run() == 0
    assert not called(folder) and update.result() is None
    assert "nothing newer than what you have, 0.2.0" in capfd.readouterr().out


def test_in_a_terminal_it_may_ask_for_the_password(github, folder, monkeypatch):
    github.release("0.3.0")
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(isatty=lambda: True))
    assert update.run() == 0
    assert called(folder) == ["0.3.0 "]


def test_it_has_to_be_done_in_the_terminal(github, folder, capfd):
    github.release("0.3.0", "exit 75")
    assert update.run() == 75
    assert update.result()["version"] == "0.3.0" and update.result()["code"] == 75
    assert f"in a terminal. Nothing was changed yet. Run this there:\n  {update.COMMAND}" in capfd.readouterr().out


def test_an_update_that_fails(github, folder, capfd):
    github.release("0.3.0", "exit 3")
    assert update.run() == 3
    assert update.result()["code"] == 3 and "text" not in update.result()
    assert "did not finish" in capfd.readouterr().out
    github.releases.clear()
    github.release("0.3.1")
    assert update.run() == 0 and update.result()["code"] == 0


def test_no_internet(folder, monkeypatch, capfd):
    monkeypatch.setattr(update, "LIST", "http://127.0.0.1:1/")
    assert update.run() == 1
    found = update.result()
    assert found["version"] is None and found["code"] == 1 and found["text"] == "GitHub could not be reached. Is this computer online?"
    said = capfd.readouterr()
    assert "Is this computer online?" in said.out and "Traceback" not in said.out + said.err


def test_a_full_disk(github, folder, monkeypatch, capfd):
    def full(*args):
        raise OSError(28, "No space left on device")

    github.release("0.3.0")
    monkeypatch.setattr(update, "_unpack", full)
    assert update.run() == 1
    assert update.result()["text"] == "This computer could not do it: No space left on device."
    assert "Traceback" not in capfd.readouterr().err


def test_an_archive_that_leads_outside(github, folder):
    github.release("0.3.0")
    github.archives["0.3.0"] = packed({"x/install.sh": 'echo bad >> "$HOME/called"', "../../outside": "bad"})
    assert update.run() == 1
    assert not called(folder) and not list(folder.parent.rglob("outside"))
    assert update.result()["text"] == "The new version did not arrive in one piece."


def test_half_an_archive(github, folder):
    github.release("0.3.0", "# " + os.urandom(20000).hex())
    github.archives["0.3.0"] = github.archives["0.3.0"][:5000]
    assert update.run() == 1
    assert not called(folder) and "one piece" in update.result()["text"]
    github.archives["0.3.0"] = b"<html>"
    assert update.run() == 1 and "one piece" in update.result()["text"]


def test_what_an_interrupted_one_left_is_removed(github, folder):
    (folder / "update-old" / "ecoflow-insights-0.2.1").mkdir(parents=True)
    (folder / "update-result.json").write_text('{"version": "0.2.1", "code": 1, "at": 5}')
    (folder / "logs").mkdir()
    assert update.run() == 0
    assert sorted(p.name for p in folder.iterdir()) == ["logs", "update.lock"]


def test_the_second_one_is_refused_and_touches_nothing(github, folder, other, capfd):
    github.release("0.3.0")
    (folder / "update-busy").mkdir()
    (folder / "update-result.json").write_text('{"version": "0.3.0", "code": 1, "at": 5}')
    assert update.busy()
    assert update.run() == 1
    assert "Another update is running" in capfd.readouterr().out
    assert update.result()["at"] == 5 and (folder / "update-busy").exists() and not github.asked
    other.release()
    assert not update.busy()
    assert update.run() == 0


def test_looking_whether_one_runs_does_not_stop_one(github, folder, monkeypatch):
    github.release("0.3.0")
    monkeypatch.setattr(update, "PATIENCE", 5)
    with open(folder / "update.lock", "a") as looking:
        fcntl.flock(looking, fcntl.LOCK_SH)
        threading.Timer(0.3, fcntl.flock, (looking, fcntl.LOCK_UN)).start()
        assert update.run() == 0


@pytest.mark.parametrize("text", ["", "{", "[]", "{}", '{"version": "x", "code": 1}', '{"version": "0.3.0", "code": "1"}', '{"version": 3, "code": 1}'])
def test_a_damaged_result_is_none(folder, text):
    assert update.result() is None and not update.busy()  # there never was an update
    (folder / "update-result.json").write_text(text)
    assert update.result() is None


def test_only_the_installed_program_updates(github, folder, monkeypatch, capfd):
    github.release("0.3.0")
    monkeypatch.setattr(os, "getuid", lambda: 0)
    assert update.run() == 1 and "without sudo" in capfd.readouterr().out
    monkeypatch.setattr(sys, "prefix", "/somewhere/else")
    assert update.run() == 1 and "./install.sh" in capfd.readouterr().out
    assert not github.asked and not list(folder.iterdir())


def test_it_works_when_the_rest_cannot_be_loaded(github, folder, tmp_path):
    """From the command, and with nothing of this project but the three files it needs."""
    github.release("99.0.0")
    package = tmp_path / "broken" / "ecoflow_insights"
    package.mkdir(parents=True)
    for name in ("__init__.py", "__main__.py", "update.py"):
        shutil.copy(PROJECT / "src/ecoflow_insights" / name, package)
    (package / "cli.py").write_text("raise ImportError('damaged')")
    start = f"""import sys
sys.path.insert(0, {str(package.parent)!r})
sys.modules.update(dict.fromkeys(["fastapi", "uvicorn", "zeroconf"]))
from ecoflow_insights import update
from ecoflow_insights.__main__ import main
update.LIST, update.ARCHIVE = {update.LIST!r}, {update.ARCHIVE!r}
sys.prefix = str(update.FOLDER / "app")
sys.argv = ["ecoflow-insights", sys.argv[1]]
main()"""
    run = lambda command: subprocess.run([sys.executable, "-I", "-c", start, command], stdin=subprocess.DEVNULL, capture_output=True, text=True)
    assert "damaged" in run("status").stderr
    done = run("update")
    assert done.returncode == 0, done.stderr
    assert called(folder) == ["99.0.0 --unattended"]


# ---- Looking once a day
NOW = 1_800_000_000


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(now=NOW)
    frozen = SimpleNamespace(time=lambda: clock.now, monotonic=time.monotonic, sleep=time.sleep)
    monkeypatch.setattr(releases, "time", frozen)
    return clock


def test_it_looks_once_a_day(github, folder, clock):
    github.release("0.3.0", notes="New.")
    known = Releases()
    assert known.due(NOW) and known.status()["checked_at"] is None
    known.check()
    assert not known.due(NOW + 86399) and known.due(NOW + 86400)
    for one in known, Releases():  # also after a restart
        assert one.status()["checked_at"] == NOW and one.status()["newer"] == [{"version": "0.3.0", "date": "2027-01-03", "notes": "New."}]
    assert (folder / "releases.json").stat().st_mode & 0o777 == 0o600


def test_a_clock_that_was_ahead(github, folder, clock):
    known = Releases()
    clock.now = NOW + 10 * 86400
    known.check()
    clock.now = NOW
    assert known.due(NOW) and known.status()["checked_at"] is None
    github.error = 500
    clock.now = NOW + 10 * 86400
    known.check()
    assert known.due(NOW)


def test_a_failure_is_silent_and_tried_again_after_an_hour(github, folder, clock, capfd):
    github.release("0.3.0")
    known = Releases()
    known.check()
    github.error = 500
    clock.now += 86400
    known.check()
    assert not known.due(clock.now + 3599) and known.due(clock.now + 3600)
    assert known.status()["checked_at"] == NOW and [one["version"] for one in known.status()["newer"]] == ["0.3.0"]
    assert capfd.readouterr() == ("", "")


def test_after_a_failed_update_it_looks_every_hour(github, folder, clock):
    github.release("0.3.0")
    known = Releases()
    known.check()
    (folder / "update-result.json").write_text(json.dumps({"version": "0.3.0", "code": 1, "at": NOW}))
    assert not known.due(NOW + 3599) and known.due(NOW + 3600)
    for code in 0, update.TERMINAL:
        (folder / "update-result.json").write_text(json.dumps({"version": "0.3.0", "code": code, "at": NOW}))
        assert not known.due(NOW + 86399) and known.due(NOW + 86400)


def test_it_can_be_switched_off(github, folder, clock):
    known = Releases()
    known.switch(False)
    assert not known.due(NOW) and not Releases().due(NOW) and Releases().status()["on"] is False
    known.switch(True)
    assert known.due(NOW)


def test_a_program_started_by_hand_does_not_look(github, folder, clock, monkeypatch):
    (folder / "releases.json").write_text(json.dumps({"on": False, "checked_at": 5, "releases": []}))
    before = (folder / "releases.json").read_text()
    monkeypatch.setattr(sys, "prefix", "/somewhere/else")
    known = Releases()
    assert not known.due(NOW)
    with pytest.raises(update.Problem, match="by hand"):
        known.switch(True)
    with pytest.raises(update.Problem, match="by hand"):
        known.start()
    status = known.status()
    assert status["installed"] is status["updating"] is False and status["version"] == "0.2.0" and status["result"] is None
    assert (folder / "releases.json").read_text() == before


@pytest.mark.parametrize("text", ["", "[]", '{"on": true}', '{"on": true, "checked_at": null, "releases": [{"version": "x", "date": "", "notes": ""}]}'])
def test_damaged_memory_starts_again(folder, text):
    (folder / "releases.json").write_text(text)
    assert Releases().due(NOW)


def test_the_thread_looks_when_it_is_due(github, folder, clock):
    waits = iter([False, False, True])
    known = Releases()
    known.run(SimpleNamespace(wait=lambda seconds: next(waits)))
    assert len(github.asked) == 1


# ---- What the page gets
@pytest.fixture
def system(monkeypatch):
    """Notes what would be started, as if it then runs."""
    started = []

    def detach(command, log):
        started.append(command)
        log.write_text("Looking")

    monkeypatch.setattr(releases.service, "system", lambda: SimpleNamespace(detach=detach))
    return started


@pytest.fixture
def client(folder, github, tmp_path):
    """Without a database: it has to work then too."""
    client = TestClient(create_app(tmp_path / "missing" / "x.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    yield client
    assert not (tmp_path / "missing").exists()


def knows(client, github, *numbers):
    for number in numbers:
        github.release(number, notes=f"About {number}")
    client.app.state.releases.check()


def test_the_page_hears_what_is_newer(client, github):
    assert client.get("/api/version").json() == {
        "version": "0.2.0", "on": True, "installed": True, "checked_at": None, "newer": [], "current": None, "updating": False, "busy": None,
        "result": None, "command": "~/.ecoflow-insights/app/bin/ecoflow-insights update", "view_only": None}
    knows(client, github, "0.1.0", "0.2.0", "0.9.0", "0.10.0")
    found = client.get("/api/version").json()
    assert [one["version"] for one in found["newer"]] == ["0.10.0", "0.9.0"] and found["checked_at"]
    assert found["current"] == {"version": "0.2.0", "date": "2027-01-03", "notes": "About 0.2.0"}


def test_switching_on_the_page(client):
    assert client.put("/api/version", json={"on": False}, headers=OWN).json()["on"] is False
    assert client.get("/api/version").json()["on"] is False


def test_starting_an_update(client, github, system):
    knows(client, github, "0.3.0")
    answer = client.post("/api/update", headers=OWN)
    assert answer.status_code == 202 and answer.json().keys() == client.get("/api/version").json().keys()
    assert system == [[sys.executable, "-I", "-m", "ecoflow_insights", "update"]]


def test_an_update_that_cannot_start(client, github, system, folder, monkeypatch):
    def refused(text):
        answer = client.post("/api/update", headers=OWN)
        return answer.status_code == 409 and text in answer.json()["detail"] and not system

    assert refused("This is the newest version")
    knows(client, github, "0.3.0")
    for what in ("backup", "restore"):
        client.app.state.backups.job = {"what": what, "doing": "", "part": None}
        assert client.get("/api/version").json()["busy"] == what and refused(f"A {what} is running")
    client.app.state.backups.job = None
    running = Hold(folder)
    assert client.get("/api/version").json()["updating"] is True and refused("running already")
    running.release()

    def fails(*args):
        raise subprocess.CalledProcessError(1, "systemd-run")

    monkeypatch.setattr(releases.service, "system", lambda: SimpleNamespace(detach=fails))
    assert refused("could not be started here") and refused(update.COMMAND)
    monkeypatch.setattr(releases, "START_SECONDS", 0.1)
    monkeypatch.setattr(releases.service, "system", lambda: SimpleNamespace(detach=lambda command, log: log.touch()))
    assert refused("could not be started here")


def test_another_device_cannot_update(client, github, system):
    knows(client, github, "0.3.0")
    visitor = TestClient(client.app, base_url="http://attic.local:8420", client=("192.168.1.20", 50000))
    headers = {"Origin": "http://attic.local:8420"}
    assert visitor.post("/api/update", headers=headers).status_code == visitor.put("/api/version", json={"on": False}, headers=headers).status_code == 403
    found = visitor.get("/api/version").json()
    assert found["view_only"] and found["on"] is True and found["newer"] and not system


@pytest.mark.parametrize("version, code, running, told", [
    ("0.3.0", 0, "0.2.0", False), ("0.3.0", 75, "0.2.0", True), ("0.3.0", 75, "0.3.0", False), ("0.3.0", 75, "0.4.0", False),
    ("0.3.0", 1, "0.2.0", True), ("0.3.0", 1, "0.3.0", True), (None, 1, "0.2.0", True)])
def test_how_the_last_one_went(client, folder, monkeypatch, version, code, running, told):
    found = {"version": version, "code": code, "at": 5}
    (folder / "update-result.json").write_text(json.dumps(found))
    monkeypatch.setattr(update, "VERSION", running)
    assert client.get("/api/version").json()["result"] == (found if told else None)


# ---- Outliving the dashboard
def test_on_a_mac_it_gets_a_session_of_its_own(tmp_path):
    log = tmp_path / "update.log"
    log.write_text("of the last time\n" * 100)
    launchd.detach([sys.executable, "-c", "import os, sys; print(os.getsid(0) == os.getpid(), repr(sys.stdin.read()), flush=True)"], log)
    deadline = time.monotonic() + 20
    while not log.read_text() and time.monotonic() < deadline:
        time.sleep(0.05)
    assert log.read_text() == "True ''\n"


def test_on_linux_it_becomes_a_service_of_its_own(tmp_path, monkeypatch):
    log, did = tmp_path / "update.log", []
    log.write_text("of the last time")
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    monkeypatch.setattr(subprocess, "run", lambda command, **options: did.append((command, options)))
    systemd.detach(["python", "update"], log)
    command, options = did[0]
    assert command[:3] == ["systemd-run", "--user", "--collect"] and command[-2:] == ["python", "update"]
    assert {"--unit=ecoflow-insights-update", f"--property=StandardOutput=append:{log}", f"--property=StandardError=append:{log}"} < set(command)
    assert options["check"] and options["env"]["XDG_RUNTIME_DIR"] == f"/run/user/{os.getuid()}" and log.read_text() == ""


# ---- The install.sh of a newer version
@pytest.fixture
def installer(tmp_path):
    """The real one, in a made-up home folder. uv and the installed program only note that they were called."""
    home, tools, source = tmp_path / "another home", tmp_path / "tools", tmp_path / "new version"
    app, notes = home / ".ecoflow-insights/app/bin", tmp_path / "notes"
    for folder in (app, tools, source / "src/ecoflow_insights"):
        folder.mkdir(parents=True)
    for file, does in ((tools / "uname", "echo Linux"), (tools / "uv", f'echo "uv $1 $2" >> "{notes}"'),
                       (app / "ecoflow-insights", f'echo "program $*" >> "{notes}"'), (app / "python", f'exec "{sys.executable}" "$@"')):
        file.write_text(f"#!/bin/sh\n{does}\n")
        file.chmod(0o755)
    shutil.copy(PROJECT / "install.sh", source)
    (source / "src/ecoflow_insights/__init__.py").touch()

    def run(number, *options, needs="return False"):
        (source / "pyproject.toml").write_text(f'[project]\nname = "ecoflow-insights"\nversion = "{number}"\n')
        (source / "src/ecoflow_insights/service.py").write_text(f"def needs_password():\n    {needs}\n")
        notes.write_text("")
        done = subprocess.run(["sh", str(source / "install.sh"), *options], capture_output=True, text=True,
                              env={"HOME": str(home), "PATH": f"{tools}:/usr/bin:/bin"})
        return done.returncode, notes.read_text().splitlines(), done.stdout + done.stderr
    return run


ALL = ["uv export --quiet", "uv pip install", "uv pip install"]


def test_an_older_version_is_refused_before_anything_changes(installer):
    for options in ([], ["--unattended"]):
        status, did, said = installer("0.0.9", *options)
        assert status == 1 and not did
        assert f"This is version 0.0.9, but {update.on_disk()} is installed already. Nothing was changed." in said


def test_the_same_and_a_newer_version_are_installed(installer):
    for number in (update.on_disk(), "99.0.0"):
        status, did, said = installer(number, "--no-recording")
        assert status == 0 and did == [*ALL, "program install --no-recording"], said


def test_what_every_installed_version_relies_on(installer, github, folder):
    """Older versions call the install.sh of newer ones. So this can never change: its name, the option, and the 75."""
    github.release("0.3.0")
    update.run()
    assert called(folder) == ["0.3.0 --unattended"] and update.TERMINAL == 75
    assert installer("99.0.0", "--unattended", needs="return True")[:2] == (75, [])
    assert installer("99.0.0", "--unattended")[:2] == (0, [*ALL, "program install --unattended"])


@pytest.mark.parametrize("needs", ["import a_library_the_old_version_has_not", "raise RuntimeError('systemd does not answer')"])
def test_if_it_cannot_find_out_someone_has_to_look(installer, needs):
    status, did, said = installer("99.0.0", "--unattended", needs=needs)
    assert status == 75 and not did and "Could not find out" in said
    assert installer("99.0.0", needs=needs)[0] == 0  # in a terminal it is not asked


def test_finding_out_needs_no_library():
    """The one that is installed may not have what the newer version needs."""
    code = ("import sys; sys.modules.update(dict.fromkeys(['zeroconf', 'fastapi', 'uvicorn', 'pydantic'])); "
            "from ecoflow_insights import launchd, service, systemd; service.needs_password")
    done = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
