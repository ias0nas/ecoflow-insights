import multiprocessing
import sqlite3
import stat
import subprocess
import sys
import threading
import time

import pytest

from ecoflow_insights import db, logger
from ecoflow_insights.modbus import Client
from ecoflow_insights.profiles import identify, load_profiles


@pytest.fixture
def recorder(conn):
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)
    return logger.Recorder(conn, device, load_profiles()[0].registers)


def events(conn):
    return [tuple(r) for r in conn.execute("SELECT kind, detail FROM event ORDER BY id")]


def test_reads_values_and_skips_missing_registers(battery):
    with Client(*battery.server_address) as client:
        reader, info, model = identify(client)
        values = reader.read(reader.profile.registers)
    assert model == "STREAM 5000"
    assert info == {"serial": "ES21TEST00000001", "firmware": "1.1.7.34"}
    assert (values["home_w"], values["battery_w"], values["soc_pct"]) == (400.0, -390.0, 55)
    assert values["pack1_soc_pct"] == 55
    assert "pack2_soc_pct" in reader.unsupported
    assert battery.functions == {3}  # read-only, always


def test_unknown_model_is_refused(battery):
    battery.put(0x0003, "16s", b"XX99TEST00000001")
    with Client(*battery.server_address) as client, pytest.raises(LookupError):
        identify(client)


def test_garbage_reading_is_dropped_but_explained(conn, recorder):
    glitch = {"home_w": 167772448.0, "grid_w": 7.0, "solar_w": 0.0, "battery_w": -400.0, "soc_pct": 50}
    recorder.live(100, glitch)
    recorder.live(105, glitch)
    recorder.flush()
    row = conn.execute("SELECT * FROM system_sample WHERE ts = 100").fetchone()
    assert row["home_w"] is None and row["grid_w"] == 7.0
    assert events(conn) == [("rejected", "home_w=167772448.0")]
    assert [tuple(r) for r in conn.execute("SELECT ts, key, raw FROM rejected_reading")] == [
        (100, "home_w", 167772448.0), (105, "home_w", 167772448.0)]


def test_not_a_number_is_kept_as_text(conn, recorder):
    recorder.live(100, {"home_w": float("nan")})
    assert recorder.flush() is None
    assert conn.execute("SELECT raw FROM rejected_reading").fetchone()[0] == "nan"


def test_readings_survive_a_busy_database(conn, recorder, tmp_path):
    conn.execute("PRAGMA busy_timeout = 50")
    other = db.connect(tmp_path / "test.db")
    other.execute("BEGIN IMMEDIATE")
    recorder.live(100, {"home_w": 1.0})
    assert "locked" in recorder.flush()
    other.rollback()
    other.close()
    assert recorder.flush() is None
    assert conn.execute("SELECT home_w FROM system_sample").fetchone()[0] == 1.0


def _open(path, barrier, results):
    barrier.wait()
    try:
        db.connect(path).close()
        results.put("ok")
    except Exception as error:
        results.put(repr(error))


def test_two_services_can_create_the_database_together(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    for attempt in range(5):
        barrier, results = ctx.Barrier(2), ctx.Queue()
        workers = [ctx.Process(target=_open, args=(tmp_path / f"{attempt}.db", barrier, results))
                   for _ in range(2)]
        for w in workers:
            w.start()
        assert [results.get(timeout=20) for _ in workers] == ["ok", "ok"]
        for w in workers:
            w.join()


def test_database_is_private_and_has_one_logger(tmp_path):
    path = tmp_path / "data" / "private.db"
    db.connect(path).close()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    with db.only_logger(path), pytest.raises(RuntimeError, match="Another logger"):
        with db.only_logger(path):
            pass


def test_slow_values_are_stored_on_change_or_hourly(conn, recorder):
    for ts, value in [(0, 50.0), (60, 50.05), (120, 50.2), (180, 50.2), (120 + 3600, 50.2)]:
        recorder.slow(ts, {"frequency_hz": value})
    recorder.flush()
    assert [r[0] for r in conn.execute("SELECT ts FROM measurement")] == [0, 120, 3720]


def test_counter_going_backwards_is_noted(conn, recorder):
    recorder.slow(0, {"home_kwh": 122.8})
    recorder.slow(60, {"home_kwh": 118.2})
    recorder.flush()
    assert events(conn) == [("counter_decreased", "home_kwh: 122.8 -> 118.2")]


def test_logger_records_reconnects_and_never_locks_the_database(battery, tmp_path):
    path, stop, said = tmp_path / "log.db", threading.Event(), []
    attempts = iter([("127.0.0.1", 1)])  # first attempt fails

    def work():
        conn = db.connect(path)
        logger.run(conn, lambda: next(attempts, battery.server_address), 1, stop, said.append)
        conn.close()

    thread = threading.Thread(target=work)
    thread.start()
    time.sleep(3.5)
    other = db.connect(path)
    other.execute("PRAGMA busy_timeout = 100")
    with other:
        other.execute("INSERT INTO home VALUES (1, 'Home', 'UTC', 'EUR')")
    stop.set()
    thread.join(5)
    assert not thread.is_alive()
    assert "Retrying" in said[0]
    assert other.execute("SELECT count(*) FROM system_sample").fetchone()[0] >= 2
    assert [kind for kind, _ in events(other)] == ["start", "stop"]
    other.close()


@pytest.fixture
def running(battery, tmp_path):
    """Start a logger in the background; returns (start, database path, messages)."""
    path, stop, said, threads = tmp_path / "run.db", threading.Event(), [], []
    db.connect(path).close()

    def work():
        conn = db.connect(path)
        conn.execute("PRAGMA busy_timeout = 50")
        logger.run(conn, lambda: battery.server_address, 1, stop, said.append)
        conn.close()

    def start():
        threads.append(threading.Thread(target=work))
        threads[0].start()

    def finish():
        stop.set()
        threads[0].join(20)
        assert not threads[0].is_alive()

    yield start, finish, path, said
    stop.set()


def count(path, table, where="1"):
    conn = db.connect(path)
    n = conn.execute(f"SELECT count(*) FROM {table} WHERE {where}").fetchone()[0]
    conn.close()
    return n


def test_busy_database_at_start_does_not_end_the_logger(running):
    start, finish, path, said = running
    other = db.connect(path)
    other.execute("BEGIN IMMEDIATE")
    start()
    time.sleep(1.5)
    other.rollback()
    other.close()
    time.sleep(4)
    finish()
    assert "locked" in said[0]
    assert count(path, "system_sample") >= 1


def test_unreadable_serial_does_not_end_the_logger(running, battery):
    start, finish, path, said = running
    battery.put(0x0003, "16s", b"")
    start()
    time.sleep(0.5)
    battery.put(0x0003, "16s", b"ES21TEST00000001")
    time.sleep(3)
    finish()
    assert "not a supported model" in said[0]
    assert count(path, "system_sample") >= 1


def test_unsaved_readings_survive_a_reconnect(running, battery):
    start, finish, path, said = running
    start()
    time.sleep(1.5)
    before = count(path, "system_sample")
    other = db.connect(path)
    other.execute("BEGIN IMMEDIATE")
    locked_at = int(time.time())
    time.sleep(2.5)
    battery.offline = True  # drops the connection while the database is still busy
    time.sleep(1.5)
    battery.offline = False
    unlocked_at = int(time.time())
    other.rollback()
    other.close()
    time.sleep(5)
    finish()
    assert before >= 1
    assert count(path, "system_sample", f"ts > {locked_at} AND ts < {unlocked_at}") >= 1
    assert count(path, "event", "kind = 'disconnected'") == 1
    assert any("Keeping" in message for message in said)


class Clock:
    """The time of the computer, which a test can change. The other clock goes on as usual."""

    def __init__(self, monkeypatch, tmp_path):
        self.off, real = 0, time.time
        stand_in = type(time)("time")
        stand_in.__dict__.update(time.__dict__, time=lambda: real() + self.off)
        monkeypatch.setattr(logger, "time", stand_in)
        self.is_set = tmp_path / "synchronized"
        monkeypatch.setattr(logger, "CLOCK_IS_SET", self.is_set)
        self.now = stand_in.time


@pytest.fixture
def clock(monkeypatch, tmp_path):
    return Clock(monkeypatch, tmp_path)


def test_a_clock_that_is_behind_costs_no_readings(clock, battery, tmp_path, conn, monkeypatch):
    """As on a Raspberry Pi after a power cut, before it has the time from the internet."""
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", *battery.server_address, 0)
    now = int(clock.now())
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w) VALUES (?, ?, -1)", [(device, now - n) for n in range(900)])
    clock.off = -600
    stop, said = threading.Event(), []
    thread = threading.Thread(target=lambda: logger.run(db.connect(tmp_path / "test.db"), lambda: battery.server_address, 1, stop, said.append))
    real_wait = stop.wait
    monkeypatch.setattr(stop, "wait", lambda seconds: real_wait(min(seconds, 0.2)))
    thread.start()
    try:
        time.sleep(1.5)
        state = conn.execute("SELECT state, message FROM logger_state").fetchone()
        assert state["state"] == "retrying" and "clock of this computer is behind" in state["message"]
        assert conn.execute("SELECT count(*), sum(home_w) FROM system_sample").fetchone()[:] == (900, -900)
        clock.off = 5  # now it has the right time
        deadline = time.monotonic() + 10
        while conn.execute("SELECT count(*) FROM system_sample WHERE ts > ? AND home_w = 400", (now,)).fetchone()[0] < 2:
            assert time.monotonic() < deadline
            time.sleep(0.1)
        assert conn.execute("SELECT count(*) FROM system_sample WHERE home_w = -1").fetchone()[0] == 900
        assert sum("clock of this computer is behind" in line for line in said) == 1
    finally:
        stop.set()
        thread.join(20)


def test_a_clock_that_is_put_right_stops_nothing(clock, battery, tmp_path, conn):
    """It was an hour ahead. Neither the correction nor a lost connection after it costs any readings."""
    stop = threading.Event()
    clock.off = 3600
    thread = threading.Thread(target=lambda: logger.run(db.connect(tmp_path / "test.db"), lambda: battery.server_address, 1, stop, lambda text: None))
    thread.start()
    right = "SELECT count(*) FROM system_sample WHERE ts BETWEEN ? AND ?"

    def recorded(least):
        now = int(clock.now())
        deadline = time.monotonic() + 15
        while conn.execute(right, (now, now + 60)).fetchone()[0] < least:
            assert time.monotonic() < deadline
            time.sleep(0.1)

    try:
        recorded(2)
        clock.off = 0
        recorded(2)
        battery.offline = True
        time.sleep(2)
        battery.offline = False
        recorded(2)
        assert conn.execute("SELECT count(*) FROM event WHERE kind = 'clock_ahead'").fetchone()[0] == 1
    finally:
        stop.set()
        thread.join(20)


def test_waiting_for_the_clock_is_only_done_once(clock, conn, monkeypatch):
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)
    wrong = int(clock.now()) + 86400
    with conn:
        conn.execute("INSERT INTO system_sample (device_id, ts) VALUES (?, ?)", (device, wrong))
    stop, waited = threading.Event(), []
    monkeypatch.setattr(logger, "CLOCK_PATIENCE", 0.05)
    monkeypatch.setattr(stop, "wait", lambda seconds: waited.append(seconds) or time.sleep(0.02))
    logger.wait_for_the_clock(conn, stop, lambda text: None)
    assert waited
    waited.clear()
    logger.wait_for_the_clock(conn, stop, print)  # also after a restart, as it is in the database
    assert not waited
    with conn:  # a later one is another matter
        conn.execute("INSERT INTO system_sample (device_id, ts) VALUES (?, ?)", (device, wrong + 60))
    logger.wait_for_the_clock(conn, stop, lambda text: None)
    assert waited


def test_unchanged_values_are_stored_again_after_the_clock_was_ahead(conn, recorder):
    for ts in (100_000, 90_000):
        recorder.slow(ts, {"backup_reserve_pct": 40})
    recorder.flush()
    assert conn.execute("SELECT count(*) FROM measurement").fetchone()[0] == 2


@pytest.mark.parametrize("why", ["it is known to be right", "it took too long", "it is hardly behind", "nothing was recorded"])
def test_a_clock_does_not_stop_everything(clock, conn, monkeypatch, why):
    """The last reading can also be from a clock that was once ahead."""
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)
    ahead = {"it is hardly behind": 50}.get(why, 10**7)
    if why != "nothing was recorded":
        with conn:
            conn.execute("INSERT INTO system_sample (device_id, ts) VALUES (?, ?)", (device, int(clock.now()) + ahead))
    if why == "it is known to be right":
        clock.is_set.touch()
    if why == "it took too long":
        monkeypatch.setattr(logger, "CLOCK_PATIENCE", 0)
    stop = threading.Event()
    monkeypatch.setattr(stop, "wait", lambda seconds: pytest.fail("this should not wait"))
    logger.wait_for_the_clock(conn, stop, print)


def test_what_was_read_once_is_never_replaced(conn, recorder):
    recorder.live(100, {"home_w": 1.0})
    recorder.slow(100, {"battery_charge_kwh": 5.0})
    recorder.flush()
    recorder.last.clear()
    recorder.live(100, {"home_w": 2.0})
    recorder.slow(100, {"battery_charge_kwh": 6.0})
    assert recorder.flush() is None
    assert conn.execute("SELECT home_w FROM system_sample").fetchone()[0] == 1.0
    assert conn.execute("SELECT value FROM measurement").fetchone()[0] == 5.0


def test_opening_twice_keeps_sqlite_locks(tmp_path):
    path = tmp_path / "twice.db"
    script = "import sqlite3, sys; c = sqlite3.connect(sys.argv[1]); print(c.execute({!r}).fetchone()[0]); c.close()"

    def elsewhere():
        return subprocess.run([sys.executable, "-c", script.format("SELECT count(*) FROM event"), path],
                              capture_output=True, text=True, check=True).stdout.strip()

    first = db.connect(path)
    first.execute("SELECT count(*) FROM event").fetchone()
    db.connect(path).close()
    elsewhere()  # would delete the WAL if our lock had been lost
    with first:
        first.execute("INSERT INTO event (ts, kind) VALUES (0, 'note')")
    assert elsewhere() == "1"
    first.close()


def test_unexpected_discovery_error_does_not_end_the_logger(battery, conn):
    stop, said, calls = threading.Event(), [], []

    def locate():
        calls.append(1)
        if len(calls) == 1:
            raise RuntimeError("discovery broke")
        stop.set()
        return battery.server_address

    logger.run(conn, locate, 1, stop, said.append)
    assert len(calls) == 2
    assert "discovery broke (RuntimeError)" in said[0]


def test_a_register_that_gives_an_error_does_not_stop_the_others(running, battery):
    start, finish, path, said = running
    battery.put(0x0872, "f", 1.0)
    battery.errors[0x0870] = 4  # a counter
    battery.errors[0x020A] = 4  # and a live reading in the middle of a block
    start()
    time.sleep(3.5)
    finish()
    assert not said[1:]  # one connection, all the time
    assert count(path, "system_sample", "home_w = 400 AND solar_w IS NULL AND soc_pct = 55 AND inverter_w = 390") >= 3
    assert count(path, "measurement", "metric_id = (SELECT id FROM metric WHERE key = 'pack1_soc_pct')") == 1
    conn = db.connect(path)
    assert sorted(detail for kind, detail in events(conn) if kind == "refused") == [
        "grid_import_kwh: modbus exception 4", "solar_w: modbus exception 4"]
    conn.close()


@pytest.mark.parametrize("code", [2, 6])  # no such register, busy
def test_without_the_main_readings_it_connects_again(running, battery, code):
    start, finish, path, said = running
    start()
    time.sleep(1.5)
    for offset in range(0x0206, 0x020F):  # the inverter and the sockets still answer
        battery.errors[offset] = code
    time.sleep(1.5)
    battery.errors.clear()
    time.sleep(5)
    finish()
    assert f"modbus exception {code}" in said[1]
    assert count(path, "system_sample") >= 4
    assert count(path, "system_sample", "home_w IS NULL") == 0


def test_a_register_that_answered_before_is_not_given_up(battery):
    with Client(*battery.server_address) as client:
        reader, _, _ = identify(client)
        live, refused = reader.profile.polled("live"), {}
        assert reader.read(live)["home_w"] == 400
        battery.errors[0x0206] = 2
        assert "home_w" not in reader.read(live, refused) and "home_w" in refused
        battery.errors.clear()
        assert reader.read(live)["home_w"] == 400


def test_slow_values_that_break_the_connection_leave_time_to_record(running, battery, monkeypatch):
    # Ten times as fast, to see that it stays like this once the wait could have grown
    for name in ("SLOW_SECONDS", "MAX_BACKOFF", "WORKED_SECONDS"):
        monkeypatch.setattr(logger, name, getattr(logger, name) / 10)
    monkeypatch.setattr("ecoflow_insights.modbus.RECONNECT_GAP", 0.1)
    start, finish, path, said = running
    battery.drops.add(0x0821)
    start()
    time.sleep(22)
    half = count(path, "system_sample")
    time.sleep(12)
    finish()
    assert count(path, "event", "kind = 'disconnected'") >= 3
    assert count(path, "system_sample") - half >= 8
    # What comes after the one that breaks it is read too, from the second time on
    assert count(path, "measurement", "metric_id = (SELECT id FROM metric WHERE key = 'grid_import_kwh')") == 1


def test_one_reading_that_cannot_be_saved_does_not_block_the_rest(conn, recorder):
    recorder.live(100, {"home_w": 1.0})
    recorder._write("INSERT INTO measurement (device_id, metric_id, ts, value) VALUES (?, ?, ?, ?)", 1, 9999, 100, 5)
    recorder.live(105, {"home_w": 2.0})
    with pytest.raises(logger.Dropped, match="1 of the waiting"):  # so that the log says so
        recorder.flush()
    assert not recorder.pending
    assert conn.execute("SELECT count(*) FROM system_sample").fetchone()[0] == 2
    assert [kind for kind, _ in events(conn)] == ["dropped"]


def test_a_missing_device_is_registered_again(running, battery):
    start, finish, path, said = running
    start()
    time.sleep(1.5)
    conn = db.connect(path)
    conn.execute("PRAGMA foreign_keys = OFF")
    with conn:
        conn.execute("DELETE FROM device")
        conn.execute("DELETE FROM system_sample")
    conn.close()
    time.sleep(4)
    finish()
    assert any("could not be saved" in message for message in said)
    assert count(path, "device") == 1 and count(path, "system_sample") >= 1


def break_table(path, table):
    """Overwrite the first page of a table. Nothing may have the file open."""
    conn = db.connect(path)
    page = conn.execute("SELECT rootpage FROM sqlite_master WHERE name = ?", (table,)).fetchone()[0]
    size = conn.execute("PRAGMA page_size").fetchone()[0]
    conn.close()
    with open(path, "r+b") as f:
        f.seek((page - 1) * size)
        f.write(b"\xff" * size)


def filled(path):
    conn = db.connect(path)
    with conn:
        device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)
        conn.execute("INSERT INTO metric (key, unit, kind) VALUES ('old', '', 'gauge')")  # so that the numbers matter
        conn.execute("INSERT INTO system_sample (device_id, ts, home_w) VALUES (?, 7, 1)", (device,))
        conn.execute("INSERT INTO home (id, name, timezone, currency) VALUES (1, 'Home', 'UTC', 'EUR')")
        conn.execute("INSERT INTO tariff (id, key, name, direction, valid_from) VALUES (5, 't', 'T', 'import', '2026-01-01')")
        conn.execute("INSERT INTO tariff_rate (tariff_id, position, label, price_per_kwh, start_minute, end_minute) "
                     "VALUES (5, 0, 'all', 0.3, 0, 0)")
    conn.close()


@pytest.mark.parametrize("table", ["system_sample", "measurement", "tariff_rate", "device"])
def test_a_damaged_database_is_put_aside(tmp_path, table):
    path = tmp_path / "x.db"
    filled(path)
    assert not db.damaged(path)
    break_table(path, table)
    assert db.damaged(path)
    aside, numbers, setup = db.start_over(path)
    conn = db.connect(path)
    assert (tmp_path / aside).exists() and not db.damaged(path)
    assert (numbers, setup) == (table != "device", table != "tariff_rate")
    assert conn.execute("SELECT count(*) FROM event WHERE kind = 'setup_lost'").fetchone()[0] == (not setup)
    assert sorted(f.name for f in tmp_path.glob("*.db*") if f.suffix == ".db") == ["x-" + aside[2:], "x.db"]
    assert conn.execute("SELECT count(*) FROM metric").fetchone()[0] == (table != "device")
    # Prices without their rates would be wrong, so it is all of them or none
    assert conn.execute("SELECT count(*) FROM tariff").fetchone()[0] == (table != "tariff_rate")
    assert conn.execute("SELECT detail FROM event WHERE kind = 'damaged'").fetchone()[0] == aside
    conn.close()


def test_a_full_disk_while_starting_over_changes_nothing(tmp_path, monkeypatch):
    path = tmp_path / "x.db"
    filled(path)
    break_table(path, "system_sample")
    before = path.read_bytes()
    monkeypatch.setattr(db, "_bring_over", lambda *_: (_ for _ in ()).throw(OSError("No space left on device")))
    with pytest.raises(OSError):
        db.start_over(path)
    assert not list(tmp_path.glob("*damaged*")) and not list(tmp_path.glob("*.new*")) and path.read_bytes() == before


@pytest.mark.parametrize("moved", [0, 1, 2])
def test_an_interruption_at_the_very_end_is_finished_later(tmp_path, monkeypatch, moved):
    path = tmp_path / "x.db"
    filled(path)
    break_table(path, "system_sample")
    path.with_name("x.db-wal").write_bytes(b"readings that were not in the main file yet")
    path.with_name("x.db-shm").write_bytes(b"")
    rename, done = type(path).rename, []

    def crash(self, target):
        if len(done) == moved:
            raise KeyboardInterrupt
        done.append(self)
        return rename(self, target)

    monkeypatch.setattr(db, "_bring_over", lambda *_: True)
    monkeypatch.setattr(type(path), "rename", crash)
    with pytest.raises(KeyboardInterrupt):
        db.start_over(path)
    monkeypatch.setattr(type(path), "rename", rename)
    if not moved:
        db.start_over(path)
    conn = db.connect(path)
    aside = conn.execute("SELECT detail FROM event WHERE kind = 'damaged'").fetchone()[0]
    assert (tmp_path / f"{aside}-wal").read_bytes().startswith(b"readings")
    assert (tmp_path / aside).exists() and not path.with_name("x.db.new").exists()
    conn.close()


def test_two_services_can_finish_it_together(tmp_path, monkeypatch):
    ctx = multiprocessing.get_context("spawn")
    monkeypatch.setattr(db, "_put_in_place", lambda path: None)  # interrupted before the first move
    for attempt in range(6):
        path = tmp_path / f"{attempt}.db"
        filled(path)
        aside = db.start_over(path)[0]
        path.rename(tmp_path / aside)  # and this was the first move
        barrier, results = ctx.Barrier(2), ctx.Queue()
        workers = [ctx.Process(target=_open, args=(path, barrier, results)) for _ in range(2)]
        for w in workers:
            w.start()
        assert [results.get(timeout=20) for _ in workers] == ["ok", "ok"]
        for w in workers:
            w.join()
        assert count(tmp_path / aside, "system_sample") == 1  # the only copy of the recordings
        assert count(path, "event", "kind = 'damaged'") == 1 and count(path, "tariff_rate") == 1


def test_the_kept_file_is_never_replaced(tmp_path, monkeypatch):
    path = tmp_path / "x.db"
    filled(path)
    monkeypatch.setattr(db, "_beside", lambda path, what: path.with_name("kept.db"))
    (tmp_path / "kept.db").write_text("recordings")
    with pytest.raises(FileExistsError):
        db.start_over(path)
    assert (tmp_path / "kept.db").read_text() == "recordings" and count(path, "system_sample") == 1


def test_opening_waits_while_files_are_moved(tmp_path):
    path = tmp_path / "x.db"
    filled(path)
    opened = []
    with db._swap_lock(path, alone=True):
        threads = [threading.Thread(target=lambda f=f: opened.append(f(path).close())) for f in (db.connect, db.connect_readonly)]
        for thread in threads:
            thread.start()
        time.sleep(0.5)
        assert not opened
    for thread in threads:
        thread.join(5)
    assert len(opened) == 2


def test_a_full_disk_is_not_taken_for_unreadable_prices(tmp_path, monkeypatch):
    path = tmp_path / "x.db"
    filled(path)
    real = db._open

    def small(target, *more, **options):
        conn = real(target, *more, **options)
        if target.name.endswith(".new"):
            conn.execute(f"PRAGMA max_page_count = {conn.execute('PRAGMA page_count').fetchone()[0]}")
        return conn

    conn = db.connect(path)
    with conn:
        conn.executemany("INSERT INTO tariff_price (tariff_id, start_ts, end_ts, price_per_kwh) VALUES (5, ?, ?, 0.2)",
                         [(n * 1800, (n + 1) * 1800) for n in range(3000)])
    conn.close()
    monkeypatch.setattr(db, "_open", small)
    with pytest.raises(sqlite3.OperationalError, match="full"):
        db.start_over(path)
    monkeypatch.setattr(db, "_open", real)
    assert db.start_over(path)[1:] == (True, True)
    assert count(path, "tariff_price") == 3000


def test_what_broke_the_connection_once_gets_its_place_back(battery):
    with Client(*battery.server_address) as client:
        reader, _, _ = identify(client)
        slow = reader.profile.polled("slow")
        battery.drops.add(0x0870)
        with pytest.raises(OSError):
            reader.read(slow)
    assert reader.doubtful == {"grid_import_kwh"}
    battery.drops.clear()
    with Client(*battery.server_address) as client:
        reader.client = client
        assert list(reader.read(slow))[-1] == "grid_import_kwh"
        assert not reader.doubtful


def test_an_unfinished_new_database_is_not_used(tmp_path):
    db.connect(tmp_path / "x.db.new").close()
    conn = db.connect(tmp_path / "x.db")
    assert conn.execute("SELECT count(*) FROM event").fetchone()[0] == 0
    assert not (tmp_path / "x.db.new").exists()
    conn.close()


def test_two_copies_in_one_second_get_different_names(tmp_path, monkeypatch):
    monkeypatch.setattr(db.time, "strftime", lambda _: "20260101-000000")
    path = tmp_path / "x.db"
    names = set()
    for _ in range(3):
        filled(path)
        names.add(db.start_over(path)[0])
        path.unlink()
    assert names == {"x-damaged-20260101-000000.db", "x-damaged-20260101-000000-2.db", "x-damaged-20260101-000000-3.db"}


def test_waiting_readings_are_kept_if_starting_over_fails(battery, tmp_path):
    path = tmp_path / "x.db"
    conn, stop, said, calls = db.connect(path), threading.Event(), [], []
    pending_seen = []
    real = logger.save

    def save(connection, pending):
        if not calls:
            raise sqlite3.DatabaseError("database disk image is malformed")
        pending_seen.append(len(pending))
        return real(connection, pending)

    def reopen():
        calls.append(1)
        if len(calls) == 1:
            conn.close()
            raise OSError("No space left on device")
        stop.set()
        return db.connect(path), True

    logger.save = save
    try:
        logger.run(conn, lambda: battery.server_address, 1, stop, said.append, reopen)
    finally:
        logger.save = real
    assert len(calls) == 2 and any("No space left" in message for message in said)
    assert count(path, "event", "kind = 'start'") >= 1  # what was waiting since before the damage


def test_a_busy_or_missing_database_is_not_damaged(tmp_path):
    path = tmp_path / "x.db"
    assert not db.damaged(path)
    filled(path)
    other = db.connect(path)
    other.execute("BEGIN EXCLUSIVE")
    assert not db.damaged(path)
    other.close()


@pytest.mark.parametrize("broken", ["system_sample", None])
def test_recording_goes_on_after_damage(battery, tmp_path, broken):
    path = tmp_path / "data" / "run.db"
    path.parent.mkdir()
    if broken:
        filled(path)
        break_table(path, broken)
    else:
        path.write_bytes(b"this is not a database at all" * 500)
    host, port = battery.server_address
    process = subprocess.Popen([sys.executable, "-m", "ecoflow_insights", "log", "--service", "--db", str(path),
                                "--host", host, "--port", str(port), "--interval", "1"])
    try:
        time.sleep(7)
        process.terminate()
        assert process.wait(20) == 0
    finally:
        process.kill()
    assert len(list(path.parent.glob("run-damaged-*.db"))) == 1
    assert "recording goes on in a new one" in (path.parent / "logs" / "logger.log").read_text()
    assert count(path, "system_sample", "home_w = 400") >= 2
    assert count(path, "tariff_rate") == bool(broken)
