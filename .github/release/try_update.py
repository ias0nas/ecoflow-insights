"""The steps of trying an update. Only for a computer without a recording of its own.

seed             puts the made-up battery and some old readings in the recording
update VERSION   what "ecoflow-insights update" does, as if VERSION was released already. For the installed Python
expect VERSION   waits until that version shows and records, and the old readings are still there
"""
import json
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

from battery import PORT, SERIAL

DATABASE = Path.home() / ".ecoflow-insights/insights.db"
PAGE = f"http://localhost:{os.environ.get('ECOFLOW_WEB_PORT', 8420)}"
LONG_AGO = 1_790_000_000
OLD = 100  # readings
SECONDS = 90


def query(sql, *values):
    conn = sqlite3.connect(f"{DATABASE.as_uri()}?mode=rw", uri=True, timeout=20)
    try:
        with conn:
            return conn.execute(sql, values).fetchall()
    finally:
        conn.close()


def page(path):
    with urllib.request.urlopen(PAGE + path, timeout=10) as answer:
        return json.load(answer)


def seed():
    # The recorder tries the last known address first, so it does not have to search
    query("INSERT INTO device (id, serial, model, host, port, first_seen, last_seen) VALUES (1, ?, 'STREAM 5000', '127.0.0.1', ?, ?, ?)",
          SERIAL, PORT, LONG_AGO, LONG_AGO)
    for i in range(OLD):
        query("INSERT INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) VALUES (1, ?, 300, 0, 0, -300, 50)",
              LONG_AGO + 5 * i)


def update(version):
    from ecoflow_insights import update as updater

    updater.releases = lambda: [{"version": version, "date": time.strftime("%Y-%m-%d"), "notes": ""}]
    return updater.run()


def found(since):
    dashboard = page("/api/version")
    return {
        "dashboard": dashboard["version"],
        "recorder": query("SELECT version FROM logger_state")[0][0],
        "state": page("/api/now")["logger"]["state"],
        "old readings": query("SELECT count(*) FROM system_sample WHERE ts < ?", LONG_AGO + 5 * OLD)[0][0],
        "new readings": min(3, query("SELECT count(*) FROM system_sample WHERE ts > ?", since)[0][0]),
        "failed update": dashboard["result"],
    }


def expect(version):
    since = int(time.time())
    wanted = {"dashboard": version, "recorder": version, "state": "recording", "old readings": OLD, "new readings": 3, "failed update": None}
    while True:
        try:
            now = found(since)
        except (OSError, LookupError, ValueError, sqlite3.Error) as error:
            now = repr(error)
        if now == wanted:
            print(f"Version {version} shows and records.")
            return 0
        if time.time() > since + SECONDS:
            print(f"Wanted: {wanted}\nFound:  {now}\n::error::Version {version} does not work here.")
            return 1
        time.sleep(2)


if __name__ == "__main__":
    what, *version = sys.argv[1:]
    sys.exit({"seed": seed, "update": update, "expect": expect}[what](*version))
