"""Made-up recordings at a fixed moment, each with other things for the pages to show."""
from datetime import datetime
from math import pi, sin
from zoneinfo import ZoneInfo

from ecoflow_insights import household, logger


def at(text, zone="Europe/London"):
    return int(datetime.fromisoformat(text).replace(tzinfo=ZoneInfo(zone)).timestamp())


def store(conn, device, key, readings):
    conn.execute("INSERT OR IGNORE INTO metric (key, unit, kind) VALUES (?, '', 'gauge')", (key,))
    metric = conn.execute("SELECT id FROM metric WHERE key = ?", (key,)).fetchone()[0]
    conn.executemany("INSERT INTO measurement (device_id, metric_id, ts, value) VALUES (?, ?, ?, ?)",
                     [(device, metric, ts, value) for ts, value in readings])


def record(conn, start, now, zone, cheap, sun=0, gaps=(), charge=20.0, serial="ES21TEST00000001"):
    """Every 30 seconds, by a simple home and battery. The battery loses some, as a real one does."""
    device = logger.register_device(conn, serial, "STREAM 5000", "127.0.0.1", 502, now)
    rows, counters = [], {"battery_charge_kwh": [], "battery_discharge_kwh": [], "solar_kwh": []}
    into = out = made = 0.0
    for number, ts in enumerate(range(start, now + 1, 30)):
        local = datetime.fromtimestamp(ts, ZoneInfo(zone))
        hour = local.hour + local.minute / 60
        home = 220 + 40 * (local.day % 3) + (1400 if 18 <= hour < 19.5 else 0) + (2100 if 12 <= hour < 12.5 and local.day % 2 else 0)
        solar = round(max(0, sun * sin((hour - 6) / 14 * pi))) if 6 < hour < 20 else 0
        if cheap(hour) and charge < 100:
            battery = 1200
        elif solar > home and charge < 100:
            battery = min(1000, solar - home)
        else:
            battery = -min(780, max(0, home - solar)) if charge > 1 and not cheap(hour) else 0
        charge = min(100, max(1, charge + (battery * 0.91 if battery > 0 else (battery * 1.04 - 45 if battery else 0)) / 120 / 5000 * 100))
        into, out, made = into + max(battery, 0) / 120, out + (45 - battery * 1.04 if battery < 0 else 0) / 120, made + solar / 120
        if any(since <= ts < until for since, until in gaps):
            continue
        rows.append((device, ts, home, home - solar + battery, solar, battery, round(charge)))
        if number % 10 == 0:
            for key, value in (("battery_charge_kwh", into), ("battery_discharge_kwh", out), ("solar_kwh", made)):
                counters[key].append((ts, 100 + round(value / 1000, 3)))
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
        for key, readings in counters.items():
            store(conn, device, key, readings)
        for key, value in (("capacity_wh", 5000), ("soc_min_pct", 1), ("soc_max_pct", 100), ("backup_reserve_pct", 0)):
            store(conn, device, key, [(start, value)])
    logger.set_state(conn, "recording")
    with conn:
        conn.execute("UPDATE logger_state SET updated_at = ?", (now,))
    return device


NIGHT = [{"label": "Night", "price_per_kwh": 0.08, "from": "23:30", "to": "05:30"}, {"label": "Day", "price_per_kwh": 0.3}]


def at_night(hour):
    return hour >= 23.5 or hour < 5.5


def evening(conn, backups):
    """On battery until it runs out, a week with one gap, two prices, and backups."""
    now = at("2026-12-16T17:42:10")
    record(conn, at("2026-12-09T15:00"), now, "Europe/London", at_night, gaps=[(at("2026-12-12T08:00"), at("2026-12-12T11:00"))])
    household.save(conn, {"home": {"timezone": "Europe/London", "currency": "GBP"}, "tariff": [
        {"key": "a", "direction": "import", "valid_from": "2026-10-01", "standing_charge_per_day": 0.5, "rate": NIGHT}],
        "asset": [{"key": "payback", "kind": "battery", "status": "owned", "cost": 1000, "acquired_on": "2026-12-01"},
                  {"key": "cable", "name": "Cable", "kind": "other", "status": "owned", "cost": 49.5}]})
    days = [("2026-12-16", 3), ("2026-12-15", 3), ("2026-12-14", 3), ("2026-12-13", 3), ("2026-12-12", 3), ("2026-12-11", 3)]
    files = [{"id": day, "recording": "this", "day": day, "at": at(f"{day}T0{hour}:01"), "readings": 20000 - n * 2880, "first": at("2026-12-09T15:00"),
              "last": at(f"{day}T0{hour}:00"), "size": 900_000 - n * 120_000} for n, (day, hour) in enumerate(days)]
    files.append({**files[-1], "id": "other", "recording": "other"})
    backups._save(key="key-0", recording="this", files=files, listed_at=now, success_at=files[0]["at"], connected_at=now - 9 * 86400,
                  account="someone@example.com", taken=6 * 10**9, limit=15 * 10**9, folder="folder")
    return now


def sunny(conn, backups):
    """Charging from solar and selling the rest, with a peak price, in euros."""
    now = at("2026-06-17T10:05:10", "Europe/Berlin")
    record(conn, at("2026-06-14T10:00", "Europe/Berlin"), now, "Europe/Berlin", lambda hour: False, sun=3600, charge=30.0)
    household.save(conn, {"home": {"timezone": "Europe/Berlin", "currency": "EUR"}, "tariff": [
        {"key": "a", "direction": "import", "valid_from": "2026-01-01", "standing_charge_per_day": 0.31, "rate": [
            {"label": "Peak", "price_per_kwh": 0.42, "from": "17:00", "to": "20:00", "days": ["mon", "tue", "wed", "thu", "fri"]},
            {"label": "Night", "price_per_kwh": 0.19, "from": "22:00", "to": "06:00"}, {"label": "Day", "price_per_kwh": 0.31}]},
        {"key": "b", "direction": "export", "valid_from": "2026-01-01", "rate": [{"label": "Feed-in", "price_per_kwh": 0.08}]}]})
    return now


def charging(conn, backups):
    """At night, with prices that are only known for the last days, and a connection to Google that has ended."""
    now = at("2026-12-16T01:10:10")
    record(conn, at("2026-12-12T09:00"), now, "Europe/London", at_night)
    household.save(conn, {"home": {"timezone": "Europe/London", "currency": "GBP"}, "tariff": [
        {"key": "a", "direction": "import", "valid_from": "2026-12-14", "rate": NIGHT}]})
    backups._save(key="key-0", files=[], listed_at=now, success_at=now - 4 * 86400, connected_at=now - 9 * 86400,
                  error={"at": now, "text": "Google no longer accepts the connection. Please connect again.", "reconnect": True})
    return now


def trouble(conn, backups):
    """Nothing filled in, the recorder has stopped, the file was damaged, and the last reading is not complete."""
    now = at("2026-12-16T15:20:10")
    device = record(conn, at("2026-12-15T20:00"), now - 1800, "Europe/London", at_night)
    logger.set_state(conn, "stopped")
    with conn:
        conn.execute("UPDATE logger_state SET updated_at = ?", (now - 1790,))
        conn.execute("UPDATE system_sample SET grid_w = NULL WHERE ts = (SELECT max(ts) FROM system_sample)")
        conn.execute("DELETE FROM measurement")
        conn.executemany("INSERT INTO event (device_id, ts, kind, detail) VALUES (?, ?, ?, 'insights-damaged-20261215-195900.db')",
                         [(device, now - 70000, "damaged"), (device, now - 70000, "setup_lost")])
    return now


def replaced(conn, backups):
    """A new battery without panels, two months after an old one that had them."""
    now = at("2026-06-17T20:15:10")
    record(conn, at("2026-04-15T10:00"), at("2026-04-17T14:00"), "Europe/London", lambda hour: False, sun=3000, charge=30.0)
    record(conn, at("2026-06-15T11:00"), now, "Europe/London", at_night, serial="ES21TEST00000002")
    household.save(conn, {"home": {"timezone": "Europe/London", "currency": "GBP"}, "tariff": [
        {"key": "a", "direction": "import", "valid_from": "2026-04-01", "rate": NIGHT}]})
    return now


ALL = {"evening": evening, "sunny": sunny, "charging": charging, "trouble": trouble, "replaced": replaced}
