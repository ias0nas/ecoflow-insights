import json
import sqlite3
import stat
import threading
import time
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone

import fake_google
import pytest
from fastapi.testclient import TestClient

from ecoflow_insights import backup, cli, db, drive, household, logger
from ecoflow_insights.web import create_app

NOW = 1_798_500_000  # 28 December 2026, 21:20 UTC
HERE = {"origin": "http://localhost"}


@pytest.fixture
def google(monkeypatch):
    server = fake_google.start()
    monkeypatch.setattr(drive, "URLS", server.urls)
    monkeypatch.setattr(drive, "CLIENT_ID", "client")
    monkeypatch.setattr(drive.time, "sleep", lambda seconds: None)
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def path(conn, tmp_path):
    return tmp_path / "test.db"


@pytest.fixture
def backups(conn, path, google):
    record(conn, NOW, 50)
    made = backup.Backups(path)
    made._save(key="key-0", connected_at=NOW)
    return made


def record(conn, start, count, serial="ES21TEST00000001"):
    device = logger.register_device(conn, serial, "STREAM 5000", "127.0.0.1", 502, start)
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w) VALUES (?, ?, ?)",
                         [(device, start + 5 * n, n) for n in range(count)])
    return device


def back_up(backups):
    backups.start("backup")
    wait(backups)
    return backups._state.get("error")


def check(backups):
    backups.start("check")
    wait(backups)


def wait(backups):
    deadline = time.monotonic() + 20
    while backups.job or backups._quiet:
        assert time.monotonic() < deadline
        time.sleep(0.01)


def names(files):
    return sorted(f["name"] for f in files.values())


# ---- Which to keep
def made_on(*days):
    return [{"id": str(day), "at": number, "day": day.isoformat()} for number, day in enumerate(days)]


@pytest.mark.parametrize("plan", backup.PLANS)
def test_a_backup_every_day_for_years(plan):
    there, first = [], date(2026, 12, 27)
    for number in range(3 * 366):
        day = first + timedelta(days=number)
        there.append({"id": str(day), "at": number, "day": day.isoformat()})
        kept = backup.keep(there, plan)
        there = [b for b in there if b["id"] in kept]
        assert str(day) in kept
    count, wanted = Counter(kept.values()), backup.PLANS[plan]
    assert {name: count[name] for name in ("day", "week", "month")} == {name: wanted[name] for name in ("day", "week", "month")}
    # Every finished year, apart from what a smaller period keeps
    years = {b["day"][:4] for b in there}
    assert years == ({"2026", "2027", "2028", "2029"} if wanted["year"] is None else {"2029"})
    days = sorted(b["day"] for b in there)
    if plan == "balanced":
        assert days == ["2026-12-31", "2027-12-31", "2028-12-31",
                        *[d for d in days if "2029" <= d]]


def test_a_mac_that_was_off_loses_nothing():
    old = made_on(*[date(2026, 1, 1) + timedelta(days=n) for n in range(5)])
    new = {"id": "new", "at": 99, "day": "2026-11-01"}
    assert set(backup.keep([*old, new], "balanced")) == {"new", "2026-01-05", "2026-01-04", "2026-01-03", "2026-01-02"}


def test_only_the_last_backup_of_a_day():
    same = [{"id": n, "at": n, "day": "2026-01-01"} for n in range(4)]
    assert backup.keep(same, "maximum") == {3: "day"}


def test_the_example_on_the_page():
    assert backup.example("balanced", date(2026, 12, 29)) == [
        *[(f"2026-12-{day}", "day") for day in (29, 28, 27, 26, 25)], ("2026-12-20", "week"), ("2026-12-13", "week"),
        ("2026-11-30", "month"), ("2026-10-31", "month"), ("2026-09-30", "month"),
        ("2025-12-31", "year"), ("2024-12-31", "year"), ("2023-12-31", "year")]
    assert [why for _, why in backup.example("minimal", date(2026, 12, 29))] == ["day", "day", "week", "month"]


def test_space_after_a_year():
    space = {plan: backup.space_after_a_year(plan, 110_000, 2) for plan in backup.PLANS}
    assert 100e6 < space["minimal"] < space["balanced"] < space["maximum"] < 700e6


# ---- Making them
def test_a_backup_can_be_read_again(backups, google, path, tmp_path):
    assert back_up(backups) is None
    (file,) = google.backups().values()
    assert file["name"].startswith("ecoflow-insights-") and file["name"].endswith(".db.xz")
    assert google.files[file["parents"][0]]["name"] == "EcoFlow Insights backups, since 2026-12-28"
    assert file["appProperties"]["readings"] == "50"
    stored = tmp_path / "stored.db.xz"
    stored.write_bytes(file["content"])
    fresh = tmp_path / "new" / "insights.db"
    added, setup = backup.bring_back_file(fresh.parent.mkdir() or db.connect(fresh).close() or fresh, stored)
    assert (added, setup) == (50, False)
    rows = "SELECT ts, home_w FROM system_sample ORDER BY ts"
    assert sqlite3.connect(fresh).execute(rows).fetchall() == sqlite3.connect(path).execute(rows).fetchall()
    assert not list(path.parent.glob("tmp-*")) and not list(fresh.parent.glob("restore-*"))


def test_old_ones_go_only_after_a_new_one_arrived(backups, google):
    backups.choose("minimal")
    back_up(backups)
    for file in list(google.backups().values()):  # as if made on earlier days
        for number in range(1, 9):
            day = date.today() - timedelta(days=number)
            tags = {**file["appProperties"], "day": day.isoformat(), "at": str(NOW - number * 86400)}
            google.files[f"old-{number}"] = {**file, "id": f"old-{number}", "appProperties": tags}
    google.spoil = True
    assert "one piece" in back_up(backups)["text"]
    assert len(google.backups()) == 9  # nothing lost, and the bad one is gone
    google.spoil = False
    assert back_up(backups) is None
    assert 2 <= len(google.backups()) <= 4
    assert len(backups._state["files"]) == len(google.backups())


def test_a_full_drive_deletes_nothing(backups, google):
    back_up(backups)
    google.failures = [("POST", "/upload", 403)]
    assert "full" in back_up(backups)["text"]
    assert len(google.backups()) == 1 and "DELETE" not in dict(google.log)


def test_fewer_readings_get_a_folder_of_their_own(backups, google, conn):
    back_up(backups)
    first = backups._state["recording"]
    with conn:
        conn.execute("DELETE FROM system_sample WHERE ts > ?", (NOW + 100,))
    backups.choose("minimal")
    assert back_up(backups) is None and back_up(backups) is None
    found = Counter(f["appProperties"]["recording"] for f in google.backups().values())
    assert found == {first: 1, backups._state["recording"]: 1} and first != backups._state["recording"]
    assert len({f["parents"][0] for f in google.backups().values()}) == 2
    assert [b["earlier"] for b in backups.status()["backups"]] == [False, True]


def test_new_readings_do_not_hide_lost_ones(backups, google, conn):
    back_up(backups)
    with conn:
        conn.execute("DELETE FROM system_sample WHERE ts < ? AND ts > ?", (NOW + 100, NOW))
    record(conn, NOW + 1000, 500)
    backups.choose("minimal")
    for _ in range(3):
        assert back_up(backups) is None
    readings = sorted(int(f["appProperties"]["readings"]) for f in google.backups().values())
    assert readings == [50, 531]


def test_a_file_that_was_spoiled_does_not_count(backups, google):
    """Such as one that arrived damaged just before the connection was lost."""
    back_up(backups)
    (file,) = google.backups().values()
    google.files["bad"] = {**file, "id": "bad", "content": b"?", "appProperties": {**file["appProperties"], "at": str(int(time.time()) + 50)}}
    backups.start("list")
    wait(backups)
    assert [b["id"] for b in backups._state["files"]] == [file["id"]]
    back_up(backups)
    assert "bad" not in google.backups() and len(google.backups()) == 1


def test_files_of_others_are_left_alone(backups, google):
    back_up(backups)
    (file,) = google.backups().values()
    google.files["other"] = {**file, "id": "other", "appProperties": {**file["appProperties"], "recording": "other", "at": "1"}}
    google.files["odd"] = {**file, "id": "odd", "appProperties": {}}
    for _ in range(3):
        back_up(backups)
    assert {"other", "odd"} < google.backups().keys() and len(google.backups()) == 3


def test_a_folder_that_was_deleted_is_made_again(backups, google):
    back_up(backups)
    google.files.clear()
    assert back_up(backups) is None
    assert len(google.backups()) == 1 and len(google.files) == 2


def test_damage_is_noticed_and_stops_backups(backups, google, conn, path):
    back_up(backups)
    record(conn, NOW + 1000, 20000)
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    with open(path, "r+b") as file:
        file.seek(path.stat().st_size // 2)
        file.write(b"\xff" * 8192)
    assert "damaged" in back_up(backups)["text"]
    assert len(google.backups()) == 1
    assert backups.notice(NOW)["kind"] == "damaged"
    check(backups)
    assert backups._state["damaged"]


def test_a_bad_connection(backups, google, monkeypatch, conn):
    monkeypatch.setattr(drive, "CHUNK", 256)
    google.failures = [("GET", "/about", 503), ("POST", "/upload", 0), ("PUT", "/session", 0), ("PUT", "/session", 500)]
    google.takes = 100  # and only part of a piece arrives
    assert back_up(backups) is None
    assert not google.failures and len(google.backups()) == 1


def test_offline_ends(backups, google, monkeypatch):
    google.failures = [("PUT", "/session", 0)] * 50
    assert "reached" in back_up(backups)["text"]
    monkeypatch.setitem(drive.URLS, "api", "http://127.0.0.1:1")
    assert "reached" in back_up(backups)["text"]


def test_a_connection_that_google_ended(backups, google):
    google.keys.clear()
    error = back_up(backups)
    assert error["reconnect"] and "connect again" in error["text"]
    assert not backups.due(time.time() + 5 * 86400, "UTC")  # trying again is no use


def test_access_that_ran_out_is_renewed(backups, google):
    google.failures = [("GET", "/files", 401), ("POST", "/upload", 401)]
    assert back_up(backups) is None
    assert [path for _, path in google.log].count("/token") == 3
    google.failures = [("GET", "/files", 401)] * 2  # it goes on: that is no reason to connect again either
    assert back_up(backups)["reconnect"] is False


def test_another_account_during_a_backup(backups, google, monkeypatch):
    """What is found out for the old one says nothing about the new one."""
    pack = backup.pack

    def switch(*args):
        assert backups.finish(state, "code-1", None)
        return pack(*args)

    google.agree(backups.connect("http://localhost"))
    (state,) = backups._sign_in
    monkeypatch.setattr(backup, "pack", switch)
    back_up(backups)
    assert backups._state["success_at"] is None and backups._state["error"] is None
    assert backups._state["key"] == "key-1" and backups.due(time.time(), "UTC")


def test_settings_that_cannot_be_read(backups, path):
    backups._save(success_at=NOW)
    whole = backups.file.read_text()
    backups.file.write_text(whole[: len(whole) // 2])
    now = time.time()
    again = backup.Backups(path)
    assert not again.connected and again.notice(now)["kind"] == "forgotten" and again.status()["forgotten"]
    assert again.notice(now + 8 * 86400) is None  # not for ever
    assert len(list(path.parent.glob("*-unreadable-*"))) == 1
    again = backup.Backups(path)
    assert again.notice(now)["kind"] == "forgotten"  # also after a restart
    again._save(key="key-0")
    again.disconnect()
    assert not list(path.parent.glob("*-unreadable-*"))  # it had the old key in it
    backups._save(key=None)
    whole = backups.file.read_text()
    backups.file.write_text(whole[: len(whole) // 2])
    assert backup.Backups(path).notice(now) is None  # there was no connection


def test_settings_that_cannot_be_read_or_written(backups, path, monkeypatch):
    backups.file.write_text("")

    def full(*args):
        raise OSError("No space left on device")

    monkeypatch.setattr(backup.os, "fsync", full)
    assert backup.Backups(path).status()["connected"] is False


def test_a_checksum_that_takes_a_moment(backups, google):
    google.slow_checksums = 3
    assert back_up(backups) is None and len(google.backups()) == 1


# ---- When
def test_a_clock_that_was_ahead(backups):
    backups._save(success_at=NOW + 10**8, error={"at": NOW + 10**8, "text": "", "reconnect": False})
    assert backups.due(NOW, "UTC")
    assert backups.notice(NOW + 5 * 86400)["kind"] == "late"


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


def test_once_a_night_or_as_soon_as_possible(backups):
    backups._save(success_at=at("2026-12-29T03:01"))
    assert not backups.due(at("2026-12-30T02:59"), "UTC")
    assert backups.due(at("2026-12-30T03:00"), "UTC")
    assert backups.due(at("2027-01-08T01:00"), "UTC")
    backups._save(error={"at": at("2026-12-30T03:00"), "text": "", "reconnect": False})
    assert not backups.due(at("2026-12-30T03:59"), "UTC")
    assert backups.due(at("2026-12-30T04:00"), "UTC")


def test_the_check_goes_on_without_google(backups):
    backups._save(key=None)
    assert backups.due(NOW, "UTC")
    check(backups)
    assert not backups.due(time.time(), "UTC") and backups._state["damaged"] is False


def test_a_message_if_backups_stay_away(backups):
    backups._save(success_at=NOW)
    assert backups.notice(NOW + 2 * 86400) is None
    assert backups.notice(NOW + 4 * 86400)["kind"] == "late"
    backups._save(key=None)
    assert backups.notice(NOW + 4 * 86400) is None


# ---- Getting readings back
def test_two_recordings_are_joined(conn, path, tmp_path):
    """The numbers of batteries and measurements are different in both, and prices filled in here stay."""
    other = db.connect(tmp_path / "old.db")
    record(other, NOW - 5000, 10, serial="ANOTHER")
    device = record(other, NOW, 30)
    with other:
        other.execute("INSERT INTO metric (key, unit, kind) VALUES ('x', '', 'gauge'), ('capacity_wh', 'Wh', 'setting')")
        other.execute("INSERT INTO measurement SELECT ?, id, ?, 5008 FROM metric WHERE key = 'capacity_wh'", (device, NOW))
        other.execute("INSERT INTO event (device_id, ts, kind) VALUES (?, ?, 'start'), (NULL, ?, 'damaged')", (device, NOW, NOW))
        other.execute("INSERT INTO home VALUES (1, 'Old', 'UTC', 'EUR')")
    other.close()
    record(conn, NOW + 100, 30)  # ten of them are in both
    with conn:
        conn.execute("INSERT INTO metric (key, unit, kind) VALUES ('capacity_wh', 'Wh', 'setting')")
        conn.execute("INSERT INTO home VALUES (1, 'New', 'UTC', 'GBP')")
        conn.execute("UPDATE system_sample SET home_w = -1")
    assert backup.bring_back_file(path, tmp_path / "old.db") == (30, False)
    assert backup.bring_back_file(path, tmp_path / "old.db") == (0, False)
    counts = conn.execute("SELECT serial, count(*), sum(home_w = -1) FROM system_sample JOIN device ON id = device_id "
                          "GROUP BY serial ORDER BY serial").fetchall()
    assert [tuple(row) for row in counts] == [("ANOTHER", 10, 0), ("ES21TEST00000001", 50, 30)]
    assert conn.execute("SELECT key, value FROM measurement JOIN metric ON id = metric_id").fetchall()[0][:] == ("capacity_wh", 5008)
    assert [tuple(e) for e in conn.execute("SELECT kind, device_id IS NOT NULL FROM event")] == [("start", 1)]
    assert conn.execute("SELECT name FROM home").fetchone()[0] == "New"


def test_prices_come_back_if_there_are_none(conn, path, tmp_path):
    other = db.connect(tmp_path / "old.db")
    record(other, NOW, 1)
    with other:
        other.execute("INSERT INTO home VALUES (1, 'Old', 'UTC', 'EUR')")
        other.execute("INSERT INTO tariff (id, key, name, direction, valid_from) VALUES (7, 'a', 'A', 'import', '2026-01-01')")
        other.execute("INSERT INTO tariff_rate (tariff_id, position, label, price_per_kwh, start_minute, end_minute) VALUES (7, 0, 'x', 0.2, 0, 0)")
    other.close()
    assert backup.bring_back_file(path, tmp_path / "old.db") == (1, True)
    assert conn.execute("SELECT price_per_kwh FROM tariff JOIN tariff_rate ON id = tariff_id").fetchone()[0] == 0.2


def test_what_is_not_a_backup(conn, path, tmp_path, capsys):
    sqlite3.connect(tmp_path / "other.db").execute("CREATE TABLE t (a)")
    (tmp_path / "text.db").write_text("hello" * 1000)
    (tmp_path / "half.db.xz").write_bytes(b"\xfd7zXZ\0" + b"1234")
    for name in ("other.db", "text.db", "half.db.xz", "missing.db"):
        with pytest.raises(SystemExit) as stopped:
            cli.main(["restore", str(tmp_path / name), "--db", str(path)])
        assert stopped.value.code not in (0, None)
    assert conn.execute("SELECT count(*) FROM system_sample").fetchone()[0] == 0


# ---- The page
@pytest.fixture
def client(conn, path, google):
    record(conn, NOW, 50)
    return TestClient(create_app(path), base_url="http://localhost", client=("127.0.0.1", 50000), headers=HERE)


def test_connecting_and_everything_after(client, google, path, conn):
    backups = client.app.state.backups
    assert client.get("/api/backup").json()["connected"] is False
    assert client.post("/api/backup/run").status_code == 409
    url = client.post("/api/backup/connect").json()["url"]
    back = client.get("/api/backup/connected", params=google.agree(url), follow_redirects=False)
    assert (back.status_code, back.headers["location"]) == (303, "/backups.html")
    wait(backups)
    now = client.get("/api/backup").json()
    assert now["connected"] and now["error"] is None and now["account"] == "someone@example.com"
    assert [b["kept"] for b in now["backups"]] == ["day"] and now["used"] == now["backups"][0]["size"]
    assert all(plan["later"] for plan in now["plans"])
    # The key is only in its own file, which nobody else can read, and never on the page or in what is uploaded
    file = path.with_name("test-backup.json")
    assert json.loads(file.read_text())["key"] == "key-1" and stat.S_IMODE(file.stat().st_mode) == 0o600
    assert "key-1" not in client.get("/api/backup").text

    with conn:
        conn.execute("DELETE FROM system_sample WHERE ts > ?", (NOW + 100,))
    assert client.post("/api/backup/restore", json={"id": now["backups"][0]["id"]}).status_code == 200
    wait(backups)
    assert client.get("/api/backup").json()["told"] == {"ok": True, "text": "29 readings were added."}
    assert client.put("/api/backup/plan", json={"plan": "maximum"}).json()["plan"] == "maximum"
    assert client.put("/api/backup/plan", json={"plan": "nonsense"}).status_code == 409
    assert client.post("/api/backup/disconnect").json()["connected"] is False
    assert not google.keys and len(google.backups()) == 1
    assert backup.Backups(path)._state["plan"] == "maximum"


def test_nobody_else_can_finish_connecting(client, google):
    url = client.post("/api/backup/connect").json()["url"]
    answer = google.agree(url)
    client.get("/api/backup/connected", params={**answer, "state": "guess"}, follow_redirects=False)
    assert client.get("/api/backup").json()["connected"] is False
    client.get("/api/backup/connected", params={"state": answer["state"], "error": "access_denied"}, follow_redirects=False)
    now = client.get("/api/backup").json()
    assert now["connected"] is False and "not connected" in now["told"]["text"]
    assert client.post("/api/backup/run", headers={"origin": "http://elsewhere"}).status_code == 403


def test_not_registered_with_google(client, monkeypatch):
    monkeypatch.setattr(drive, "CLIENT_ID", "")
    assert client.get("/api/backup").json()["available"] is False
    assert client.post("/api/backup/connect").status_code == 409


def test_looking_never_keeps_anyone_waiting(client, google, monkeypatch):
    backups = client.app.state.backups
    backups._save(key="key-0")
    go, files = threading.Event(), drive.Drive.files
    monkeypatch.setattr(drive.Drive, "files", lambda *args: go.wait(10) and files(*args))
    assert client.get("/api/backup").json()["job"] is None and backups._quiet
    assert client.post("/api/backup/run").json()["job"]["what"] == "backup"
    go.set()
    wait(backups)
    assert backups._state["success_at"] and len(google.backups()) == 1


@pytest.mark.parametrize("here, back", [(None, True), ([], True), (["mine"], False)])
def test_prices_come_back_unless_there_are_others(tmp_path, here, back):
    document = lambda *keys, currency="GBP": {"home": {"timezone": "Europe/London", "currency": currency}, "tariff": [
        {"key": key, "direction": "import", "valid_from": f"202{n}-01-01", "valid_to": f"202{n}-12-31", "rate": [{"label": "all", "price_per_kwh": 0.2}]} for n, key in enumerate(keys)]}
    old, new = tmp_path / "old.db", tmp_path / "new.db"
    with closing(db.connect(old)) as conn:
        household.save(conn, document("a", "b"))
    with closing(db.connect(new)) as conn:
        if here is not None:
            household.save(conn, document(*here, currency="EUR"))
    assert backup.bring_back_file(new, old) == (0, back)
    found = household.document(db.connect(new))
    assert [t["key"] for t in found["tariff"]] == (["a", "b"] if back else here) and found["home"]["currency"] == ("GBP" if back else "EUR")


def test_totals_are_right_after_a_restore_that_stopped(client, google, monkeypatch):
    backups = client.app.state.backups
    backups._save(key="key-0")
    back_up(backups)
    told = []
    backups.changed = lambda: told.append(True)

    def stops(*args):
        raise OSError("full")

    monkeypatch.setattr(backup, "bring_back", stops)
    backups.start("restore", backups._state["files"][0]["id"])
    wait(backups)
    assert told and backups.told["ok"] is False


def test_one_thing_at_a_time(client):
    backups = client.app.state.backups
    backups._save(key="key-0")
    backups.job = {"what": "backup", "doing": "", "part": None}
    for call in ("run", "disconnect"):
        assert client.post(f"/api/backup/{call}").status_code == 409


def test_a_linked_database(tmp_path):
    (tmp_path / "real").mkdir()
    real, link = tmp_path / "real" / "a.db", tmp_path / "b.db"
    db.connect(real).close()
    link.symlink_to(real)
    db.connect(link).close()
    assert not (tmp_path / "b.db.swap").exists()
    with db.only_logger(real):
        assert db.running_logger(link)
