"""The web pages: their logic with Node.js, and everything together in a real browser.

Skipped where those are missing, except on GitHub, where nobody would notice.
"""
import asyncio
import difflib
import os
import re
import shutil
import subprocess
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import fake_google
import fake_octopus
import pytest
import situations
import uvicorn

from ecoflow_insights import backup, db, drive, history, household, logger, octopus, web

PAGE = Path(__file__).parent / "page"
CHROMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser",
           "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def newest_node():
    """Node.js, if it can read the page's files without being told that they are modules."""
    node = shutil.which("node")
    said = node and subprocess.run([node, "--version"], capture_output=True, text=True).stdout
    found = re.match(r"v(\d+)", said or "")
    return node if found and int(found[1]) >= 22 else None


NODE = newest_node()
CHROME = os.environ.get("CHROME") or next((found for name in CHROMES if (found := shutil.which(name))), None)
CI = bool(os.environ.get("CI"))
needs_node = pytest.mark.skipif(not NODE and not CI, reason="needs Node.js 22 or newer")
needs_chrome = pytest.mark.skipif(not (NODE and CHROME) and not CI, reason="needs Node.js 22 or newer, and Chrome")


@needs_node
@pytest.mark.parametrize("file", sorted(PAGE.glob("*.test.mjs")), ids=lambda file: file.name.split(".")[0])
def test_logic(file):
    done = subprocess.run([NODE, "--test", str(file)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def record_two_days(conn, now):
    """A cheap night, a quiet day and a busy evening, up to this moment."""
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, now)
    rows, charge = [], 50.0
    for ts in range(now - 2 * 86400, now + 1, 30):
        hour = ts % 86400 / 3600
        home = 1500 if 17 <= hour < 19 else 300
        battery = 1200 if hour < 5.5 and charge < 100 else -min(home, 780) if hour >= 5.5 and charge > 5 else 0
        if ts % 86400 // 60 == 840:  # as much into the battery as out of it, within one minute
            battery = 300 if ts // 30 % 2 else -300
        charge = min(100, max(1, charge + battery * 30 / 3600 / 5000 * 100))
        rows.append((device, ts, home, home + battery, 0, battery, round(charge)))
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) "
                         "VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    return device


@contextmanager
def served(app):
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        assert time.monotonic() < deadline
        time.sleep(0.05)
    try:
        yield f"http://localhost:{server.servers[0].sockets[0].getsockname()[1]}"
    finally:
        server.should_exit = True
        thread.join(10)


def in_chrome(script, *args):
    return subprocess.run([NODE, str(PAGE / script), CHROME, *map(str, args)], capture_output=True, text=True, encoding="utf-8", timeout=480)


@needs_chrome
@pytest.mark.parametrize("name", situations.ALL)
def test_what_the_pages_say(name, tmp_path, monkeypatch, request):
    """Every text and figure, compared with tests/page/said. After a change that was meant: pytest --save-pages, and read the difference."""
    path = tmp_path / "x.db"
    conn = db.connect(path)
    app = web.create_app(path)
    now = situations.ALL[name](conn, app.state.backups)
    conn.close()

    class Today(date):
        @classmethod
        def today(cls):
            return datetime.fromtimestamp(now, ZoneInfo("Europe/London")).date()

    frozen = SimpleNamespace(**{key: getattr(time, key) for key in dir(time) if not key.startswith("_")} | {"time": lambda: now})
    monkeypatch.setenv("TZ", "Europe/London")
    time.tzset()
    try:
        monkeypatch.setattr(web, "time", frozen)
        monkeypatch.setattr(backup, "time", frozen)
        monkeypatch.setattr(backup, "date", Today)
        monkeypatch.setattr(history, "today", lambda zone: datetime.fromtimestamp(now, ZoneInfo(zone or "Europe/London")).date())
        with served(app) as url:
            done = in_chrome("texts.mjs", url, now)
    finally:
        monkeypatch.delenv("TZ")
        time.tzset()
    assert done.returncode == 0 and "COMPLAINT" not in done.stdout, done.stdout[:2000] + done.stderr
    saved = PAGE / "said" / f"{name}.txt"
    if request.config.getoption("--save-pages"):
        saved.parent.mkdir(exist_ok=True)
        saved.write_text(done.stdout, "utf-8")
    difference = "\n".join(difflib.unified_diff(saved.read_text("utf-8").splitlines(), done.stdout.splitlines(), "should be", "is", lineterm="", n=1))
    assert not difference, f"\n{difference}\nIf this was meant: uv run pytest tests/test_page.py --save-pages"


class Versions:
    """Plays the service's part in an update, in every state that it can be in. The browser says in which, at /test/version."""

    def __init__(self):
        self.away, self.refuses = False, None
        self.answer = {"version": "0.2.0", "on": True, "installed": True, "checked_at": int(time.time()), "newer": [], "current": None, "updating": False,
                       "busy": None, "result": None, "command": "~/.ecoflow-insights/app/bin/ecoflow-insights update", "view_only": None}

    async def reply(self, request):
        """The answer, or None if the request is about something else."""
        asked = request.method, request.url.path
        if asked == ("POST", "/test/version"):
            told = await request.json()
            self.away, self.refuses = told.pop("away", False), told.pop("refuses", None)
            self.answer.update(told)
        elif asked[1] not in ("/api/version", "/api/update"):
            return None
        elif self.away:
            return web.JSONResponse({}, 503)
        elif asked == ("POST", "/api/update"):
            if self.refuses:
                return web.JSONResponse({"detail": self.refuses}, 409)
            self.answer.update(updating=True, result=None)
            return web.JSONResponse(self.answer, 202)
        elif asked[0] == "PUT":
            self.answer.update(await request.json())
        return web.JSONResponse(self.answer)


@needs_chrome
def test_in_a_browser(tmp_path, monkeypatch):
    google = fake_google.start()
    monkeypatch.setattr(drive, "URLS", google.urls)
    monkeypatch.setattr(drive, "CLIENT_ID", "client")
    supplier = fake_octopus.start()
    monkeypatch.setattr(octopus, "URL", supplier.url)
    supplier.sell("IOG-1", "Intelligent Octopus Go", "between 23:30 - 05:30 every night", day_unit_rates=[fake_octopus.rate(30, "2026-01-01T00:00:00Z")],
                  night_unit_rates=[fake_octopus.rate(8, "2026-01-01T00:00:00Z")], standing_charges=[fake_octopus.rate(50, "2026-01-01T00:00:00Z")])
    supplier.agree(("IOG-1", "2026-06-01T00:00:00Z", None))
    path = tmp_path / "x.db"
    conn = db.connect(path)
    device = record_two_days(conn, int(time.time()))
    with conn:  # so that the payback page offers another module
        situations.store(conn, device, "capacity_wh", [(int(time.time()) - 2 * 86400, 5000)])
    logger.set_state(conn, "recording")
    household.save(conn, {"home": {"timezone": "UTC", "currency": "GBP"}, "tariff": [{
        "key": "t", "direction": "import", "valid_from": "2020-01-01", "standing_charge_per_day": 0.5,
        "rate": [{"label": "Night", "price_per_kwh": 0.07, "from": "00:00", "to": "05:30"}, {"label": "Day", "price_per_kwh": 0.35}]}]})
    app = web.create_app(path)
    backups = app.state.backups
    versions = Versions()

    @app.middleware("http")
    async def for_the_test(request, call_next):
        if (answer := await versions.reply(request)) is not None:
            return answer
        if request.url.path == "/test/connect":
            backups._save(key="key-0", connected_at=int(time.time()))
            backups.start("backup")
            while backups.job:
                await asyncio.sleep(0.05)
            (file,) = google.backups().values()  # and one of the day before
            google.files["older"] = {**file, "id": "older", "appProperties": {**file["appProperties"], "at": str(int(time.time()) - 86400)}}
            backups._list(backups._google())
            return web.JSONResponse({})
        if request.url.path == "/test/visitor":  # from now on every request comes from another device
            monkeypatch.setattr(web, "is_here", lambda request: False)
            monkeypatch.setattr(web.discovery, "computer", lambda: "attic")
            return web.JSONResponse({})
        if request.url.path == "/test/many-prices":
            writer = db.connect(path)
            today = datetime.now().date()
            soon, later = (today + timedelta(days=n) for n in (40, 80))
            day = lambda moment: (moment - timedelta(days=1)).isoformat()
            tariff = lambda name, start, end, *rates, **more: {"key": name.lower(), "name": name, "direction": "import", "valid_from": start, **({"valid_to": end} if end else {}), "rate": list(rates), **more}
            usual = {"label": "Usual", "price_per_kwh": 0.28}
            household.save(writer, {**household.document(writer), "tariff": [
                tariff("Later", later.isoformat(), None, usual), tariff("Soon", soon.isoformat(), day(later), usual),
                tariff("Now", "2025-01-16", day(soon), {"label": "Weekend", "price_per_kwh": 0.2, "from": "00:00", "to": "24:00", "days": ["sat", "sun"]}, usual),
                tariff("Winter", "2024-03-01", "2025-01-15", {"label": "Cold", "price_per_kwh": 0.4, "season_from": "11-01", "season_to": "02-28"}, usual),
                tariff("Changing", "2023-01-01", "2024-02-29", usual, dynamic=True),
                {**tariff("Sold", "2023-01-01", "2024-01-01", usual), "direction": "export"}]}, replace=True)
            writer.close()
            return web.JSONResponse({})
        if request.url.path == "/test/requests":
            return web.JSONResponse([path for _, path in google.log])
        return await call_next(request)

    stop = threading.Event()

    def recorder():
        writer = db.connect(path)
        while not stop.wait(3):
            with writer:
                writer.execute("INSERT OR REPLACE INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) "
                               "SELECT device_id, ?, home_w + 7, grid_w + 7, solar_w, battery_w, soc_pct FROM system_sample "
                               "WHERE device_id = ? ORDER BY ts DESC LIMIT 1", (int(time.time()), device))
        writer.close()

    recording = threading.Thread(target=recorder)
    recording.start()
    try:
        with served(app) as url:
            done = in_chrome("browser.mjs", url)
    finally:
        stop.set()
        recording.join()
        conn.close()
        for server in google, supplier:
            server.shutdown()
            server.server_close()
    assert done.returncode == 0, done.stdout + done.stderr
