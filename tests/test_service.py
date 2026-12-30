import os
import signal
import sqlite3
import subprocess
import sys
import time

import pytest

from ecoflow_insights import db


def version_1(path):
    """A database as the first release left it, with a reading in it."""
    old = sqlite3.connect(path)
    old.executescript(db.migrations()[0][1])
    old.executescript("PRAGMA user_version = 1; INSERT INTO event (ts, kind) VALUES (7, 'note');")
    old.close()


def test_upgrade_keeps_data_and_makes_a_backup(tmp_path):
    path = tmp_path / "old.db"
    version_1(path)
    with pytest.raises(RuntimeError, match="install.sh"):
        db.connect(path)  # ordinary commands must leave it alone
    conn = db.connect(path, upgrade=True)
    assert db.version(conn) == db.SCHEMA_VERSION
    assert conn.execute("SELECT ts FROM event").fetchone()[0] == 7
    assert conn.execute("SELECT count(*) FROM logger_state").fetchone()[0] == 0
    conn.close()
    backup = sqlite3.connect(next(tmp_path.glob(f"old-before-v{db.SCHEMA_VERSION}-*.db")))
    assert db.version(backup) == 1
    assert backup.execute("SELECT ts FROM event").fetchone()[0] == 7
    backup.close()


def test_failed_upgrade_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    version_1(path)
    broken = [*db.migrations(), (db.SCHEMA_VERSION + 1, "CREATE TABLE extra (id INTEGER); CREATE NONSENSE;")]
    monkeypatch.setattr(db, "migrations", lambda: broken)
    monkeypatch.setattr(db, "SCHEMA_VERSION", db.SCHEMA_VERSION + 1)
    with pytest.raises(sqlite3.OperationalError):
        db.connect(path, patience=0, upgrade=True)
    after = sqlite3.connect(path)
    assert db.version(after) == 1
    assert after.execute("SELECT count(*) FROM sqlite_master WHERE name IN ('extra', 'logger_state')").fetchone()[0] == 0
    after.close()


REBUILD = """
CREATE TABLE tariff_new (id INTEGER PRIMARY KEY, key TEXT NOT NULL UNIQUE, name TEXT NOT NULL,
    direction TEXT NOT NULL CHECK (direction IN ('import', 'export', 'both')), valid_from TEXT NOT NULL, valid_to TEXT,
    timezone TEXT, standing_charge_per_day REAL NOT NULL DEFAULT 0, dynamic INTEGER NOT NULL DEFAULT 0) STRICT;
INSERT INTO tariff_new SELECT * FROM tariff{where};
DROP TABLE tariff;
ALTER TABLE tariff_new RENAME TO tariff;
"""


def with_prices(path):
    conn = db.connect(path)
    with conn:
        conn.execute("INSERT INTO tariff (id, key, name, direction, valid_from) VALUES (5, 't', 'T', 'import', '2026-01-01')")
        conn.execute("INSERT INTO tariff_rate (tariff_id, position, label, price_per_kwh, start_minute, end_minute) "
                     "VALUES (5, 0, 'all', 0.3, 0, 0)")
        conn.execute("INSERT INTO tariff_price (tariff_id, start_ts, end_ts, price_per_kwh) VALUES (5, 0, 1800, 0.2)")
    conn.close()


def next_version(monkeypatch, script):
    scripts = [*db.migrations(), (db.SCHEMA_VERSION + 1, script)]
    monkeypatch.setattr(db, "migrations", lambda: scripts)
    monkeypatch.setattr(db, "SCHEMA_VERSION", db.SCHEMA_VERSION + 1)


def test_making_a_table_again_keeps_what_refers_to_it(tmp_path, monkeypatch):
    path = tmp_path / "x.db"
    with_prices(path)
    next_version(monkeypatch, REBUILD.format(where=""))
    conn = db.connect(path, upgrade=True)
    assert [conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ("tariff", "tariff_rate", "tariff_price")] == [1, 1, 1]
    with pytest.raises(sqlite3.IntegrityError):  # and the links are guarded again
        conn.execute("INSERT INTO tariff_price (tariff_id, start_ts, end_ts, price_per_kwh) VALUES (6, 0, 1800, 0.2)")
    conn.close()


def test_an_upgrade_that_loses_something_is_undone(tmp_path, monkeypatch):
    path = tmp_path / "x.db"
    with_prices(path)
    before = db.SCHEMA_VERSION
    next_version(monkeypatch, REBUILD.format(where=" WHERE id <> 5"))
    with pytest.raises(RuntimeError, match="nothing was changed"):
        db.connect(path, upgrade=True)
    assert [f.name for f in tmp_path.iterdir() if "before" in f.name] == []  # or each new try would leave one
    after = sqlite3.connect(path)
    assert db.version(after) == before
    assert after.execute("SELECT count(*) FROM tariff").fetchone()[0] == 1
    after.close()


def test_half_a_backup_is_not_left_behind(tmp_path, monkeypatch):
    path = tmp_path / "x.db"
    with_prices(path)
    next_version(monkeypatch, "CREATE TABLE extra (id INTEGER);")

    def full_disk(self, mode):
        raise OSError("No space left on device")

    monkeypatch.setattr(type(path), "chmod", full_disk)
    with pytest.raises(OSError):
        db.connect(path, upgrade=True)
    assert [f.name for f in tmp_path.iterdir() if "before" in f.name] == []


def test_running_logger_is_identified(tmp_path):
    path = tmp_path / "x.db"
    assert db.running_logger(path) is None
    with db.only_logger(path):
        assert db.running_logger(path) == os.getpid()
        with pytest.raises(RuntimeError), db.only_logger(path):
            pass
        assert db.running_logger(path) == os.getpid()  # the refused one must not erase it
    assert db.running_logger(path) is None


def test_newer_database_is_refused(tmp_path):
    path = tmp_path / "new.db"
    db.connect(path).close()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 999")
    conn.close()
    with pytest.raises(RuntimeError, match="newer version"):
        db.connect(path)


def test_service_logger_records_and_stops_cleanly(battery, tmp_path):
    path = tmp_path / "data" / "run.db"
    host, port = battery.server_address
    process = subprocess.Popen([sys.executable, "-m", "ecoflow_insights", "log", "--service", "--db", str(path),
                                "--host", host, "--port", str(port), "--interval", "1"])
    try:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            time.sleep(0.5)
            log = path.parent / "logs" / "logger.log"
            if log.exists() and "Recording STREAM 5000" in log.read_text():
                break
        time.sleep(1.5)
        conn = db.connect_readonly(path)
        assert conn.execute("SELECT state FROM logger_state").fetchone()[0] == "recording"
        process.send_signal(signal.SIGTERM)
        assert process.wait(20) == 0
        assert conn.execute("SELECT state FROM logger_state").fetchone()[0] == "stopped"
        assert conn.execute("SELECT count(*) FROM system_sample").fetchone()[0] >= 1
        conn.close()
    finally:
        process.kill()
