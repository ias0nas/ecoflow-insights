"""Command line entry point."""
import argparse
import logging
import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import backup, db, household, logger, octopus, service, update
from .discovery import Announcer, discover
from .modbus import Client, ModbusError
from .profiles import identify

DEFAULT_DB = "~/.ecoflow-insights/insights.db"
DEFAULT_PORT = "8420"
APP = "~/.ecoflow-insights/app"  # where install.sh puts the program
NOT_FOUND = ("No battery found. In the EcoFlow app, open the battery's settings and enable "
             "Modbus TCP under Third-Party Control. If it is already on, pass --host.")


def mask(serial):
    """Serials identify a real device, and this output tends to be pasted into bug reports."""
    return f"{serial[:4]}...{serial[-4:]}" if len(serial) > 8 else serial


def answers_as(serial, host, port):
    """Is this battery still at this address? Routers can hand its address to something else."""
    try:
        with Client(host, port) as client:
            return identify(client)[1]["serial"] == serial
    except (OSError, ModbusError, LookupError):
        return False


def locate(host=None, port=502, serial=None, conn=None):
    """Find the battery: an explicit host, then its last known address, then discovery."""
    if host:
        return host, port
    if conn is not None:
        known = [d for d in conn.execute("SELECT * FROM device") if serial in (None, d["serial"])]
        if len(known) == 1 and answers_as(known[0]["serial"], known[0]["host"], known[0]["port"]):
            return known[0]["host"], known[0]["port"]
    found = [f for f in discover() if serial in (None, f.serial)]
    if len(found) == 1:
        return found[0].host, found[0].port
    if found:
        options = ", ".join(f"{f.serial} ({f.host})" for f in found)
        raise LookupError(f"Several batteries found: {options}. Choose one with --serial.")
    raise ConnectionError(NOT_FOUND)


def cmd_discover(args):
    found = discover()
    for f in found:
        print(f"{f.model:16} {mask(f.serial):12} {f.host}:{f.port}")
    if not found:
        raise SystemExit(NOT_FOUND)


def cmd_probe(args):
    host, port = locate(args.host, args.port, args.serial)
    with Client(host, port) as client:
        reader, info, model = identify(client)
        values = reader.read(reader.profile.registers)
    print(f"{model} at {host}\n")
    for reg in reader.profile.registers:
        if reg.key in reader.unsupported:
            shown = "not supported"
        else:
            value = values[reg.key]
            shown = mask(value) if reg.key.endswith("serial") else f"{value:.2f}" if isinstance(value, float) else value
            shown = f"{shown} {reg.unit}" + ("" if reg.plausible(value) else "  (implausible)")
        print(f"{reg.key:24} {shown}")


def cmd_log(args):
    Path(args.db).expanduser().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    say = service_log(args.db) if args.service else lambda message: print(message, flush=True)
    say(f"Database: {os.path.expanduser(args.db)}")
    told = conn = None
    fits = True  # whether readings waiting to be saved fit the database
    announcer = Announcer()

    def find():
        where = locate(args.host, args.port, args.serial, conn)
        announcer.refresh()  # only now it is certain that there is a network
        return where

    def reopen():
        """After an error that may mean the database is damaged. Checking all of it can take a while."""
        nonlocal conn, fits
        if conn:
            conn.close()
        if db.damaged(args.db):
            aside, numbers, setup = db.start_over(args.db)
            fits = fits and numbers
            say(f"The database was damaged. It is kept as {aside}, and recording goes on in a new one"
                + ("." if setup else ", without your electricity prices."))
        conn = db.connect(args.db, upgrade=True)
        answer, fits = fits, True
        return conn, answer

    while not stop.is_set():
        try:
            with db.only_logger(args.db):
                try:
                    conn = db.connect(args.db, upgrade=True)
                except sqlite3.DatabaseError as error:
                    if not db.is_damage(error):
                        raise
                    reopen()
                logger.run(conn, find, args.interval, stop, say, reopen)
                conn.close()
        except (RuntimeError, OSError, sqlite3.Error) as error:
            if not args.service:
                raise
            if str(error) != told:  # say it once, not every few seconds
                told = str(error)
                say(told)
            stop.wait(5)
    announcer.close()


def service_log(database):
    """Messages go to a file that cannot grow without limit."""
    folder = Path(database).expanduser().parent / "logs"
    folder.mkdir(mode=0o700, exist_ok=True)
    handler = RotatingFileHandler(folder / "logger.log", maxBytes=1_000_000, backupCount=2)
    handler.setFormatter(logging.Formatter("%(asctime)s %(message)s"))
    log = logging.getLogger("ecoflow_insights")
    log.setLevel(logging.INFO)
    log.addHandler(handler)
    return log.info


def cmd_web(args):
    from .web import create_app, serve

    db.connect(args.db).close()  # create it if this is the first run
    print(f"Open http://localhost:{args.web_port}", flush=True)
    app = create_app(args.db)
    for job in app.state.backups, app.state.octopus, app.state.releases:
        threading.Thread(target=job.run, daemon=True).start()
    serve(app, args.web_port)


def cmd_install(args):
    on = service.system()
    on.require_own()
    database, port, recording = service.installed(on)  # an update keeps what was chosen before
    if args.recording is not None:
        recording = args.recording
    service.install(on, args.db or database or DEFAULT_DB, args.web_port or port or int(DEFAULT_PORT),
                    recording is not False, args.force, args.unattended)
    if update.installed():
        update.forget_result()  # an update that failed before is made up for


def cmd_update(args):
    sys.exit(update.run())


def cmd_uninstall(args):
    on = service.system()
    on.require_own()
    service.uninstall(on, args.db or service.installed(on)[0] or DEFAULT_DB, APP)


def cmd_setup(args):
    conn = db.connect(args.db)
    data = household.read_setup(args.file)
    octopus.Octopus(args.db).refuse_changes(conn, data)
    removed = household.removals(conn, data)
    if removed and not args.yes:
        print("This file would remove:\n  " + "\n  ".join(removed))
        if not sys.stdin.isatty() or input("Continue? [y/N] ").strip().lower() != "y":
            sys.exit("Nothing was changed.")
    tariffs, assets = household.save(conn, data)
    print(f"Saved your home, {tariffs} tariff(s) and {assets} asset(s).")
    show_prices(conn)


def cmd_export(args):
    data = household.document(db.connect(args.db))
    if data is None:
        sys.exit("Nothing has been set up yet.")
    print(household.to_toml(data), end="")


def cmd_prices(args):
    conn = db.connect(args.db)
    print(f"Imported {household.import_prices(conn, args.tariff, args.file)} prices.")


def cmd_restore(args):
    print("Adding what your recording does not have yet. This can take a few minutes.", flush=True)
    added, setup = backup.bring_back_file(args.db, args.file)
    print(f"{added} readings were added{' and your electricity prices are back' if setup else ''}. "
          f"Restart the dashboard to see them in earlier totals, with: {APP}/bin/ecoflow-insights install")


def cmd_note(args):
    conn = db.connect(args.db)
    with conn:
        conn.execute("INSERT INTO event (ts, kind, detail) VALUES (?, 'note', ?)",
                     (int(time.time()), args.text))
    print("Noted.")


def show_prices(conn):
    book = household.PriceBook(conn)
    currency = conn.execute("SELECT currency FROM home").fetchone()[0]
    for direction in ("import", "export"):
        price = book.at(direction, time.time())
        print(f"{direction.capitalize()} price now: "
              + (f"{price.per_kwh:g} {currency}/kWh ({price.label})" if price else "not set"))


def cmd_status(args):
    conn = db.connect(args.db)
    for d in conn.execute("SELECT * FROM device").fetchall():
        n, first, last = conn.execute("SELECT count(*), min(ts), max(ts) FROM system_sample "
                                      "WHERE device_id = ?", (d["id"],)).fetchone()
        print(f"{d['model']} {mask(d['serial'])}: {n} samples")
        if n:
            print(f"  from {datetime.fromtimestamp(first):%Y-%m-%d %H:%M:%S} "
                  f"to {datetime.fromtimestamp(last):%Y-%m-%d %H:%M:%S}")
            s = conn.execute("SELECT * FROM system_sample WHERE device_id = ? AND ts = ?",
                             (d["id"], last)).fetchone()
            print("  latest: " + ", ".join(f"{c} {s[c]:g}" if s[c] is not None else f"{c} missing"
                                           for c in logger.LIVE_COLUMNS))
    for e in conn.execute("SELECT kind, count(*) AS n FROM event GROUP BY kind ORDER BY kind"):
        print(f"  {e['kind']}: {e['n']}")
    if conn.execute("SELECT 1 FROM home").fetchone():
        show_prices(conn)
    else:
        print("No tariff set up yet. Run: ecoflow-insights setup FILE")


def interval(text):
    value = float(text)
    if not 1 <= value <= 15:  # longer would look like gaps to the dashboard
        raise argparse.ArgumentTypeError("must be between 1 and 15 seconds")
    return value


def main(argv=None):
    env = os.environ.get
    parser = argparse.ArgumentParser(prog="ecoflow-insights", description=__doc__)
    parser.add_argument("--version", action="version", version=f"%(prog)s {update.VERSION}")
    commands = parser.add_subparsers(required=True, metavar="COMMAND")

    def add(name, func, text, *, database=False, device=False, web=False, keep=False):
        """keep: install and uninstall find out themselves what is there."""
        p = commands.add_parser(name, help=text, description=text)
        p.set_defaults(func=func, keep=keep)
        if database:
            p.add_argument("--db", default=env("ECOFLOW_DB"), help="database file (ECOFLOW_DB)")
        if web:
            p.add_argument("--port", dest="web_port", type=int, default=env("ECOFLOW_WEB_PORT", None if keep else DEFAULT_PORT),
                           help="web page port (ECOFLOW_WEB_PORT)")
        if device:
            p.add_argument("--host", default=env("ECOFLOW_HOST"), help="skip discovery (ECOFLOW_HOST)")
            p.add_argument("--port", type=int, default=int(env("ECOFLOW_PORT", "502")), help="(ECOFLOW_PORT)")
            p.add_argument("--serial", default=env("ECOFLOW_SERIAL"), help="which battery (ECOFLOW_SERIAL)")
        return p

    add("discover", cmd_discover, "Find batteries on your network")
    add("probe", cmd_probe, "Show every reading once, without saving", device=True)
    p = add("log", cmd_log, "Record readings until stopped", database=True, device=True)
    p.add_argument("--interval", type=interval, default=env("ECOFLOW_INTERVAL", "5"),
                   help="seconds between samples (ECOFLOW_INTERVAL)")
    p.add_argument("--service", action="store_true", help=argparse.SUPPRESS)
    add("web", cmd_web, "Serve the dashboard on this computer", database=True, web=True)
    p = add("install", cmd_install, "Start recording and the dashboard with your computer", database=True, web=True, keep=True)
    p.add_argument("--recording", action=argparse.BooleanOptionalAction, default=None,
                   help="without it, only the dashboard is installed. An update keeps your choice")
    p.add_argument("--unattended", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--force", action="store_true", help="also if another computer on the network is recording")
    add("update", cmd_update, "Get the newest version and install it")
    add("uninstall", cmd_uninstall, "Remove the services, keeping your recordings", database=True, keep=True)
    p = add("setup", cmd_setup, "Load your home, tariffs and costs from a TOML file", database=True)
    p.add_argument("file")
    p.add_argument("--yes", action="store_true", help="do not ask before removing something")
    add("export", cmd_export, "Print your home, tariffs and costs as a setup file", database=True)
    p = add("prices", cmd_prices, "Import dynamic prices from a CSV file", database=True)
    p.add_argument("tariff", help="the tariff's key")
    p.add_argument("file")
    p = add("restore", cmd_restore, "Add readings from a backup, without changing what is there", database=True)
    p.add_argument("file", help="a file from your Google Drive, ending in .db.xz")
    p = add("note", cmd_note, "Record something the battery cannot report, with the current time",
            database=True)
    p.add_argument("text", help='for example "meter 12345.6 kWh" or "charging 00:30-04:30"')
    add("status", cmd_status, "Summarise what has been recorded", database=True)

    args = parser.parse_args(argv)
    try:
        if "db" in args and args.db is None and not args.keep:  # the recording that the dashboard shows
            args.db = service.chosen_database() or DEFAULT_DB
        args.func(args)
    except (backup.Problem, octopus.Problem, household.SetupError, LookupError, ModbusError, OSError, RuntimeError, sqlite3.Error) as error:
        sys.exit(str(error))
    except subprocess.CalledProcessError:
        sys.exit("Stopped: a step that needs your password did not finish.")
    except KeyboardInterrupt:
        sys.exit("\nStopped.")


if __name__ == "__main__":
    main()
