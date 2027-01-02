import json
import sqlite3
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest
import uvicorn
from fastapi.testclient import TestClient

from ecoflow_insights import db, history, logger, web
from ecoflow_insights.web import create_app

DAY = date(2026, 1, 15)


@pytest.fixture
def client(conn, tmp_path):
    return TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))


def add_home(conn, zone="UTC"):
    with conn:
        conn.execute("INSERT INTO home VALUES (1, 'Home', ?, 'EUR')", (zone,))


def add_samples(conn, samples):
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) "
                         "VALUES (?, ?, ?, ?, 0, ?, 50)", [(device, *s) for s in samples])


def test_day_totals_and_gaps(conn, client):
    add_home(conn)
    start, _ = history.day_bounds(DAY, "UTC")
    # An hour of charging, a two-hour gap, then an hour on battery
    add_samples(conn, [(start + s, 400, 1600, 1200) for s in range(0, 3600, 5)]
                + [(start + 10800 + s, 300, -100, -400) for s in range(0, 3600, 5)])
    day = client.get(f"/api/day/{DAY}").json()
    held = history.MAX_HOLD - 5  # the last reading before each gap stands for a little longer
    assert day["recorded_seconds"] == 7200 + 2 * held
    assert day["elapsed_seconds"] == 86400
    assert day["flows"]["grid_import"] == pytest.approx(1.6 * (3600 + held) / 3600)
    assert day["flows"]["battery_charge"] == pytest.approx(1.2 * (3600 + held) / 3600)
    assert day["flows"]["battery_supply"] == pytest.approx(0.4 * (3600 + held) / 3600)
    assert day["flows"]["grid_export"] == pytest.approx(0.1 * (3600 + held) / 3600)
    assert len(day["points"]) == 120  # one a minute
    assert client.get(f"/api/day/{DAY}").headers["content-encoding"] == "gzip"
    assert day["points"][0]["grid_w"] == 1600


def test_missing_home_use_is_worked_out(conn, client):
    add_home(conn)
    start, _ = history.day_bounds(DAY, "UTC")
    add_samples(conn, [(start, None, 1500, 1200)])
    day = client.get(f"/api/day/{DAY}").json()
    assert day["points"][0]["home_w"] == 300
    assert day["recorded_seconds"] == history.MAX_HOLD


def test_missing_values_are_not_zero(conn, client):
    add_home(conn)
    start, _ = history.day_bounds(DAY, "UTC")
    add_samples(conn, [(start, None, None, 0)])
    day = client.get(f"/api/day/{DAY}").json()
    assert day["points"][0]["home_w"] is None
    assert day["recorded_seconds"] == 0


def test_impossible_dates(client):
    assert client.get("/api/day/0001-01-01").status_code == 404
    assert client.get("/api/day/nonsense").status_code == 422


def test_days_follow_the_home_timezone():
    start, end = history.day_bounds(date(2026, 3, 29), "Europe/Berlin")
    assert end - start == 23 * 3600  # clocks go forward


@pytest.mark.parametrize("day, hours", [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25), (date(2026, 10, 26), 24)])
def test_a_day_when_the_clocks_change(conn, client, day, hours):
    """Every hour counts once, also the one that comes twice, and the cheap night keeps its hours on the clock."""
    add_home(conn, "Europe/London")
    with conn:
        conn.execute("INSERT INTO tariff (id, key, name, direction, valid_from, standing_charge_per_day) VALUES (1, 't', 'T', 'import', '2026-01-01', 0.5)")
        conn.executemany("INSERT INTO tariff_rate (tariff_id, position, label, price_per_kwh, start_minute, end_minute) VALUES (1, ?, ?, ?, ?, ?)",
                         [(0, "night", 0.1, 23 * 60 + 30, 5 * 60 + 30), (1, "day", 0.3, 0, 0)])
    start, end = history.day_bounds(day, "Europe/London")
    add_samples(conn, [(ts, 1000, 1000, 0) for ts in range(start, end, 30)])
    one = client.get(f"/api/day/{day}").json()
    assert one["elapsed_seconds"] == one["end"] - one["start"] == hours * 3600
    assert one["flows"]["grid_import"] == pytest.approx(hours, abs=0.02)
    night = hours - 18  # from 05:30 to 23:30 is 18 hours on every day
    assert one["cost"] == pytest.approx(night * 0.1 + 18 * 0.3, abs=0.01)
    assert sum(until - since for since, until, price in one["prices"] if price == 0.1) == night * 3600
    several = client.get("/api/days", params={"count": 3, "end": day.isoformat()}).json()["days"]
    assert several[-1]["day"] == day.isoformat() and several[-1]["cost"] == pytest.approx(one["cost"])


def test_empty_database(client):
    now = client.get("/api/now").json()
    assert now["sample"] is None and now["device"] is None
    assert now["logger"]["state"] == "stopped"
    assert client.get(f"/api/day/{DAY}").json()["points"] == []


def test_logger_status(conn, client):
    def state():
        return client.get("/api/now").json()["logger"]

    logger.set_state(conn, "retrying", "No battery found.")
    assert state() == {"state": "retrying", "message": "No battery found."}
    with conn:
        conn.execute("UPDATE logger_state SET updated_at = 0")
    assert state()["state"] == "stopped"  # silent for too long
    add_samples(conn, [(int(time.time()) - 1, 1, 1, 0)])
    assert state()["state"] == "recording"
    logger.set_state(conn, "retrying", "timed out")
    assert state()["state"] == "retrying"
    logger.set_state(conn, "stopped")
    assert state()["state"] == "stopped"  # at once, not when the last sample gets old


def test_a_clock_that_is_behind_is_mentioned(conn, client):
    """The last readings then seem to be from the future."""
    now = int(time.time())
    add_samples(conn, [(now + s, 400, 0, -400) for s in range(-60, 600, 5)])
    logger.set_state(conn, "retrying", "The clock of this computer is behind.")
    said = client.get("/api/now").json()
    assert said["logger"] == {"state": "retrying", "message": "The clock of this computer is behind."}
    assert said["sample"]["ts"] <= now + 65
    logger.set_state(conn, "recording")  # after waiting long enough
    assert client.get("/api/now").json()["logger"]["state"] == "recording"


def test_silence_while_recording_is_not_blamed_on_the_battery(conn, client):
    add_samples(conn, [(int(time.time()) - 300, 1, 1, 0)])
    logger.set_state(conn, "recording")
    assert "disk may be full" in client.get("/api/now").json()["logger"]["message"]


def test_a_damaged_database_is_mentioned_for_a_week(conn, client):
    assert client.get("/api/now").json()["damaged"] is None
    now = int(time.time())
    with conn:
        conn.execute("INSERT INTO event (ts, kind, detail) VALUES (?, 'damaged', 'old.db')", (now - 8 * 86400,))
    assert client.get("/api/now").json()["damaged"] is None
    with conn:
        conn.execute("INSERT INTO event (ts, kind, detail) VALUES (?, 'damaged', 'new.db')", (now - 60,))
    assert client.get("/api/now").json()["damaged"] == {"ts": now - 60, "file": "new.db", "setup_lost": False}
    with conn:
        conn.execute("INSERT INTO event (ts, kind, detail) VALUES (?, 'setup_lost', 'new.db')", (now - 60,))
    assert client.get("/api/now").json()["damaged"]["setup_lost"] is True


def test_an_unreadable_database_is_explained(tmp_path):
    path = tmp_path / "broken.db"
    path.write_bytes(b"this is not a database at all" * 500)
    response = TestClient(create_app(path), base_url="http://localhost", client=("127.0.0.1", 50000), raise_server_exceptions=False).get("/api/now")
    assert response.status_code == 503 and "cannot be read" in response.json()["detail"]


HOME = "http://attic.local:8420"


@pytest.fixture
def visitor(conn, tmp_path):
    """Another device on the home network."""
    return TestClient(create_app(tmp_path / "test.db"), base_url=HOME, client=("192.168.1.20", 50000))


@pytest.mark.parametrize("host", ["localhost", "localhost:8420", "127.0.0.1:8420", "[::1]:8420", "192.168.1.50:8420", "[fe80::1]:8420",
                                  "attic", "attic:8420", "Attic.local.", "attic.lan", "attic.home.arpa:8420"])
def test_names_at_home_are_served(client, host):
    assert client.get("/api/now", headers={"host": host}).status_code == 200


@pytest.mark.parametrize("host", ["evil.example", "evil.example:8420", "localhost.evil.example", "192.168.1.50.evil.example", "local", ".local.evil", ""])
def test_a_name_from_the_internet_is_refused(client, visitor, host):
    """Or a website could let its own name lead here, and read everything with the browser of someone at home."""
    allowed = host == "local"  # one word can only be a name at home
    for who in (client, visitor):
        assert who.get("/api/now", headers={"host": host}).status_code == (200 if allowed else 400)
        assert who.get("/", headers={"host": host}).status_code == (200 if allowed else 400)


def test_other_devices_can_look_at_everything(visitor, monkeypatch):
    monkeypatch.setattr(web.discovery, "computer", lambda: "attic")
    for page in ("/", "/prices.html", "/payback.html", "/backups.html"):
        assert visitor.get(page).status_code == 200
    for path in ("/api/now", "/api/setup", "/api/backup", "/api/version"):
        assert visitor.get(path).json()["view_only"] == "attic"
    assert visitor.get(f"/api/day/{DAY}").status_code == visitor.get("/api/days").status_code == 200


def test_other_devices_cannot_change_anything(client, visitor, conn, monkeypatch):
    """Whatever they send, and also for anything that is added later: each address that changes something is tried."""
    monkeypatch.setattr(web.discovery, "computer", lambda: "attic")
    before = client.get("/api/setup").json(), client.get("/api/backup").json()
    changing = [(method, route.path) for route in visitor.app.routes for method in getattr(route, "methods", None) or () if method not in ("GET", "HEAD")]
    assert len(changing) >= 6
    for method, path in changing:
        for headers in ({"origin": HOME}, {"origin": HOME, "x-forwarded-for": "127.0.0.1", "forwarded": "for=127.0.0.1"},
                        {"origin": "http://localhost:8420", "host": "localhost:8420"}):
            answer = visitor.request(method, path, headers=headers, json={"plan": "minimal", "id": "x"})
            assert answer.status_code == 403 and answer.json()["detail"] == "This can only be changed on attic."
    visitor.get("/api/backup/connected", params={"state": "x", "code": "y"}, follow_redirects=False)
    assert (client.get("/api/setup").json(), client.get("/api/backup").json()) == before


@pytest.mark.parametrize("host", ["localhost:8420", "127.0.0.1:8420", "[::1]:8420"])
def test_this_computer_can_change_things(client, host):
    assert client.get("/api/now", headers={"host": host}).json()["view_only"] is None
    answer = client.put("/api/backup/plan", json={"plan": "minimal"}, headers={"host": host, "origin": f"http://{host}"})
    assert answer.json()["plan"] == "minimal"


@pytest.mark.parametrize("host", ["evil.local:8420", "evil.lan", "evil", "192.168.1.50:8420", "attic.local"])
def test_a_name_that_another_device_can_claim_changes_nothing(client, host):
    """It could call itself evil.local, and once its page is open here, let that name lead to this computer."""
    assert client.get("/api/now", headers={"host": host}).json()["view_only"]
    answer = client.put("/api/backup/plan", json={"plan": "minimal"}, headers={"host": host, "origin": f"http://{host}"})
    assert answer.status_code == 403
    client.app.state.backups._sign_in["s"] = "verifier", "x", time.time()
    client.get("/api/backup/connected", params={"state": "s", "code": "c"}, headers={"host": host}, follow_redirects=False)
    assert "s" in client.app.state.backups._sign_in and client.app.state.backups.told is None


THIS_COMPUTER = "2a02:1234:5678:9a00:1111:2222:3333:4444"


@pytest.mark.parametrize("address, at_home", [
    ("192.168.1.20", True), ("10.0.0.7", True), ("172.20.1.1", True), ("169.254.3.4", True), ("100.101.102.103", True), ("127.0.0.1", True), ("::1", True),
    ("fe80::1234%en0", True), ("fd12:3456::9", True), ("2a02:1234:5678:9a00:aaaa:bbbb:cccc:dddd", True),
    ("2a02:1234:5678:9a01:aaaa:bbbb:cccc:dddd", False), ("2a00:1450:4009:81f::200e", False), ("8.8.8.8", False), ("nonsense", False),
    ("2002:808:808::1", False), ("2001:0:4136:e378:8000:63bf:3fff:fdd2", False), ("::ffff:8.8.8.8", False), ("0.0.0.0", False)])
def test_only_visitors_at_home_get_an_answer(conn, tmp_path, address, at_home):
    """With IPv6 this computer can have an address that everyone on the internet can reach."""
    app = create_app(tmp_path / "test.db")

    async def on_the_network(scope, receive, send):
        await app({**scope, "server": (THIS_COMPUTER, 8420)}, receive, send)

    visitor = TestClient(on_the_network, base_url="http://attic.local:8420", client=(address, 50000))
    for path in ("/", "/style.css", "/api/now", "/api/days", "/api/backup"):
        assert visitor.get(path).status_code == (200 if at_home else 403)


def test_the_account_is_only_shown_here(client, visitor):
    for who, shown in ((client, "someone@example.com"), (visitor, None)):
        who.app.state.backups._save(key="key-0", account="someone@example.com", listed_at=time.time())
        assert who.get("/api/backup").json()["account"] == shown


def test_the_real_server_is_there_for_the_network_and_knows_who_is_here(conn, tmp_path):
    """Without a stand-in for the connection: it is only what the network says that counts."""
    sockets = web.listen(0)
    port = sockets[0].getsockname()[1]
    assert {s.getsockname()[0] for s in sockets} <= {"0.0.0.0", "::"} and {s.getsockname()[1] for s in sockets} == {port}
    config = uvicorn.Config(create_app(tmp_path / "test.db"), log_level="error", proxy_headers=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": sockets}, daemon=True)
    thread.start()
    try:
        while not server.started:
            time.sleep(0.05)
        here = ["127.0.0.1"] + ["[::1]"] * (len(sockets) - 1)
        for address, elsewhere in [(a, False) for a in here] + [(a, True) for a in [web.discovery.own_address()] if a]:
            request = urllib.request.Request(f"http://{address}:{port}/api/now", headers={"X-Forwarded-For": "127.0.0.1" if elsewhere else "8.8.8.8"})
            with urllib.request.urlopen(request, timeout=5) as answer:
                assert bool(json.load(answer)["view_only"]) is elsewhere, address
    finally:
        server.should_exit = True
        thread.join(10)


def test_missing_database_is_explained_and_not_created(tmp_path):
    path = tmp_path / "missing.db"
    client = TestClient(create_app(path), base_url="http://localhost", client=("127.0.0.1", 50000))
    assert client.get("/api/now").status_code == 503
    assert client.get("/api/version").json()["version"]  # an update may be what repairs it
    assert not path.exists()


def test_many_requests_at_once_on_a_real_server(conn, tmp_path):
    add_samples(conn, [(int(time.time()), 1, 1, 0)])
    server = uvicorn.Server(uvicorn.Config(create_app(tmp_path / "test.db"), port=0, log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.05)
    port = server.servers[0].sockets[0].getsockname()[1]
    paths = ["/api/now", f"/api/day/{DAY}"] * 50

    def get(path):
        with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=10) as response:
            return json.load(response)

    try:
        with ThreadPoolExecutor(20) as pool:
            assert len(list(pool.map(get, paths))) == 100
    finally:
        server.should_exit = True
        thread.join(10)


def test_stray_solar_readings_do_not_count_as_panels(conn, client):
    now = int(time.time())
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)
    with conn:
        conn.execute("INSERT INTO metric VALUES (1, 'solar_kwh', 'kWh', 'counter')")
        conn.executemany("INSERT INTO measurement VALUES (?, 1, ?, ?)", [(device, now - 7200, 0.1), (device, now - 3600, 0.104)])
    assert client.get("/api/now").json()["has_solar"] is False
    with conn:
        conn.execute("INSERT INTO system_sample (device_id, ts, solar_w) VALUES (?, ?, 900)", (device, now - 1800))
        conn.execute("INSERT INTO measurement VALUES (?, 1, ?, 0.95)", (device, now))
    assert client.get("/api/now").json()["has_solar"] is True


def test_page_works_without_a_logger_and_cannot_write(tmp_path):
    path = tmp_path / "closed.db"
    db.connect(path).close()  # nobody has it open now, so SQLite's working files are gone
    client = TestClient(create_app(path), base_url="http://localhost", client=("127.0.0.1", 50000))
    assert client.get("/api/now").status_code == 200
    conn = db.connect_readonly(path)
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        conn.execute("INSERT INTO event (ts, kind) VALUES (0, 'note')")
    conn.close()


SETUP = {"home": {"name": "Home", "timezone": "UTC", "currency": "GBP"}, "asset": [], "tariff": [
    {"key": "t", "name": "t", "direction": "import", "valid_from": "2020-01-01", "standing_charge_per_day": 0.5,
     "rate": [{"label": "standard", "price_per_kwh": 0.25}]}]}
OWN = {"Origin": "http://localhost"}


def put(client, document, revision, headers=OWN):
    return client.put("/api/setup", json={"document": document, "revision": revision}, headers=headers)


def test_saving_a_tariff(client, conn):
    empty = client.get("/api/setup").json()
    assert empty["document"] is None
    saved = put(client, SETUP, empty["revision"])
    assert saved.status_code == 200 and saved.json()["document"] == SETUP
    assert client.get("/api/setup").json()["revision"] == saved.json()["revision"]
    assert client.get("/api/now").json()["price"] == {"per_kwh": 0.25, "label": "standard", "currency": "GBP"}


def test_a_stale_page_cannot_overwrite(client):
    old = client.get("/api/setup").json()["revision"]
    put(client, SETUP, old)
    assert put(client, SETUP | {"tariff": []}, old).status_code == 409
    assert client.get("/api/setup").json()["document"] == SETUP


def test_mistakes_are_explained(client):
    revision = client.get("/api/setup").json()["revision"]
    response = put(client, SETUP | {"home": {"timezone": "Mars", "currency": "GBP"}}, revision)
    assert response.status_code == 422 and "unknown timezone" in response.json()["detail"]


@pytest.mark.parametrize("headers", [{}, {"Origin": "http://attacker.example"}, {"Origin": "null"}, {"Origin": "http://localhost:3000"}])
def test_other_websites_cannot_make_changes(client, headers):
    revision = client.get("/api/setup").json()["revision"]
    assert put(client, SETUP, revision, headers).status_code == 403
    assert client.get("/api/setup").json()["document"] is None


def test_home_use_right_now_fits_the_other_readings(conn, client):
    now = int(time.time())
    add_samples(conn, [(now, 551, 1755, 4)])
    assert client.get("/api/now").json()["sample"]["home_w"] == 1751
