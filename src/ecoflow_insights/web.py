"""The dashboard and its data. Reads the database only; never talks to the battery.

Everyone on the home network can look at it. Only the computer it runs on can change anything.
"""
import ipaddress
import socket
import sqlite3
import threading
import time
from datetime import date, timedelta
from importlib import resources

import uvicorn
from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from . import backup, db, discovery, history, household, octopus, update, whatif
from .logger import CLOCK_SECONDS
from .releases import Releases

FRESH_SECONDS = 90    # a sample this recent means recording is working
SILENT_SECONDS = 180  # a logger quiet for this long is not running
SETTLED_SECONDS = 3600  # readings can be saved late, but not this late
MOST_DAYS = 3700        # ten years
COMPLETE = 0.98         # of a day, the same as lacking() in format.js
COURSE_DAYS = 92        # up to here, the page draws how the charge went up and down (see bars() in days.js)
NOTICE_SECONDS = 7 * 86400  # how long to mention that the database was damaged


def logger_status(conn, last_sample, now):
    row = conn.execute("SELECT * FROM logger_state").fetchone()
    stopped = {"state": "stopped", "message": "The recorder is not running."}
    # Said after the last reading. If the clock was set back, a reading can seem to be from a little later.
    newer = row and row["updated_at"] >= (last_sample or 0) - CLOCK_SECONDS
    if newer and row["state"] == "stopped":
        return stopped
    if newer and row["state"] == "retrying" and now - row["updated_at"] <= SILENT_SECONDS:
        return {"state": "retrying", "message": row["message"]}
    if last_sample and now - last_sample < FRESH_SECONDS:
        return {"state": "recording", "message": ""}
    if row and row["state"] == "recording":  # it never said it lost the battery, or that it stopped
        return {"state": "stopped", "message": "No new readings are being saved. The recorder may have "
                "stopped, or the disk may be full. See logs/logger.log in ~/.ecoflow-insights."}
    if row is None or now - row["updated_at"] > SILENT_SECONDS:
        return stopped
    if row["state"] == "retrying":
        return {"state": "retrying", "message": row["message"]}
    return {"state": "searching", "message": "Looking for your battery."}


HOME_NAMES = (".local", ".lan", ".home", ".home.arpa", ".internal", ".localdomain")  # nobody can own these on the internet


def is_ours(request):
    """Whether a page can have been opened under this name at home.

    Another website could let its own name lead to this computer, and so read what is here with a visitor's browser. It
    cannot do that with an address, or with a name that only exists in a home network.
    """
    name = _name(request)
    return _address(name) is not None or bool(name) and ("." not in name or name.endswith(HOME_NAMES))


def _address(text):
    try:
        return ipaddress.ip_address(text.partition("%")[0].strip("[]"))
    except ValueError:
        return None


def _name(request):
    host = request.headers.get("host", "")
    return (host.rpartition(":")[0] if host.rpartition(":")[2].isdigit() else host).strip("[]").rstrip(".").lower()


# Named one by one: "not on the internet" would also let in old ways to get to IPv6 from there
AT_HOME = [ipaddress.ip_network(network) for network in (
    "127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "100.64.0.0/10", "::1", "fe80::/10", "fc00::/7")]


def is_at_home(request):
    """Whether a visitor is on the same network, and not somewhere on the internet.

    Most routers keep those out, but with IPv6 a computer at home can have an address that everyone can reach. Every
    device at home then has one that starts in the same way.
    """
    visitor = _address(request.client.host) if request.client else None
    if visitor is None:
        return False
    if any(visitor in network for network in AT_HOME):  # one of the other kind is never in it
        return True
    here = _address((request.scope.get("server") or ("",))[0])
    return visitor.version == 6 and here is not None and here.version == 6 and int(visitor) >> 64 == int(here) >> 64


def is_here(request):
    """Whether this comes from the computer itself. That includes a tunnel, such as with ssh.

    The name counts too. Another device at home could call itself evil.local, let someone here open its page, and then let
    that name lead to this computer: the browser would ask for a change from here, without anyone knowing.
    """
    visitor, name = _address(request.client.host) if request.client else None, _name(request)
    named = _address(name)
    return visitor is not None and visitor.is_loopback and (name == "localhost" or named is not None and named.is_loopback)


def view_only(request: Request):
    """None if this visitor can change things, or else the name of the computer where that is possible."""
    return None if is_here(request) else discovery.computer()


def listen(port):
    """Sockets for both kinds of addresses, as a name can lead to either."""
    found = []
    for family, address in ((socket.AF_INET, "0.0.0.0"), (socket.AF_INET6, "::")):
        try:
            s = socket.socket(family, socket.SOCK_STREAM)
        except OSError:  # this computer has no IPv6
            continue
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if family == socket.AF_INET6:
                s.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 1)
            s.bind((address, port))
        except OSError:
            s.close()
            if family == socket.AF_INET:
                raise
            continue
        found.append(s)
        port = s.getsockname()[1]
    return found


def serve(app, port):
    # Not proxy_headers: a visitor must not be able to say where they are
    config = uvicorn.Config(app, access_log=False, log_level="warning", proxy_headers=False)
    uvicorn.Server(config).run(sockets=listen(port))


def create_app(path):
    kept = {}  # what was worked out before
    adding_up = threading.Lock()  # both cards can ask for the same days at the same time

    def past_changed():  # readings came back from a backup
        # New ones, because a request that is still busy may put what it read before in the old ones
        kept.update(habits={},  # the typical day, worked out again every half-hour
                    finished={},  # totals of past days, which take a while to add up and rarely change
                    steps={},  # the same for what whatif.py needs of them
                    sunshine={})  # solar energy of past days, to know when there were panels

    past_changed()

    backups = backup.Backups(path, past_changed)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GZipMiddleware, compresslevel=5)  # a day is 300 KB, and an open page asks for it every minute
    app.state.backups = backups
    supplier = app.state.octopus = octopus.Octopus(path)
    releases = app.state.releases = Releases()

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Another website could make the browser send changes here, but it cannot fake its Origin.
        changes = request.method not in ("GET", "HEAD")
        if not is_at_home(request):
            response = JSONResponse({"detail": "The dashboard is only for the home it is in."}, 403)
        elif not is_ours(request):
            response = JSONResponse({"detail": "The dashboard does not answer to this name."}, 400)
        elif changes and not is_here(request):
            response = JSONResponse({"detail": f"This can only be changed on {discovery.computer()}."}, 403)
        elif changes and request.headers.get("origin") != f"http://{request.headers['host']}":
            response = JSONResponse({"detail": "Changes are only accepted from the dashboard."}, 403)
        else:
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Cache-Control"] = "no-cache"
        return response

    @app.exception_handler(sqlite3.DatabaseError)
    async def unreadable(request, error):
        return JSONResponse({"detail": "Your recordings cannot be read right now. If this does not go away, see "
                                       "logs/logger.log in ~/.ecoflow-insights."}, 503)

    def database():
        try:
            conn = db.connect_readonly(path)
        except (sqlite3.OperationalError, RuntimeError, OSError):
            raise HTTPException(503, "The database is not ready yet.") from None
        try:
            yield conn
        finally:
            conn.close()

    def prices(conn):
        home = conn.execute("SELECT currency FROM home").fetchone()
        return home, household.PriceBook(conn) if home else None

    def typical_day(conn, device_id, now, zone):
        key = device_id, now // history.SLOT, zone
        habits = kept["habits"]
        latest = habits.get("latest")
        if not latest or latest[0] != key:
            latest = habits["latest"] = key, history.typical_day(conn, device_id, now, zone)
        return latest[1]

    @app.get("/api/now")
    def get_now(conn=Depends(database), view_only=Depends(view_only)):
        now = int(time.time())
        device = history.current_device(conn, now + CLOCK_SECONDS)
        solar = history.has_solar(conn, now, now, now, kept["sunshine"])
        sample = device and conn.execute(f"SELECT *, {history.home_use(solar)} AS home FROM system_sample WHERE device_id = ? "
                                         "AND ts <= ? ORDER BY ts DESC LIMIT 1",  # later ones are from a clock that was ahead
                                         (device["id"], now + CLOCK_SECONDS)).fetchone()
        zone = history.timezone(conn)
        home, book = prices(conn)
        logger = logger_status(conn, sample and sample["ts"], now)
        forecast = None
        if sample and logger["state"] == "recording":
            ts = sample["ts"]
            forecast = history.forecast(conn, device["id"], ts, book, typical_day(conn, device["id"], ts, zone))

        def price(direction):
            found = book and book.at(direction, now)
            return found and {"per_kwh": found.per_kwh, "label": found.label, "currency": home["currency"]}

        damaged = conn.execute("SELECT ts, detail AS file FROM event WHERE kind = 'damaged' AND ts > ? "
                               "ORDER BY ts DESC LIMIT 1", (now - NOTICE_SECONDS,)).fetchone()
        setup_lost = damaged and conn.execute("SELECT 1 FROM event WHERE kind = 'setup_lost' AND detail = ?",
                                              (damaged["file"],)).fetchone() is not None
        day = history.day_bounds(history.today(zone), zone)
        cheap = history.cheap_times(list(history.price_periods(book, *day))) if book else []
        since = sample["ts"] if forecast else now  # the forecast starts at the reading, and is shown together with this
        ahead = history.cheap_times(list(history.price_periods(book, since, since + 86400))) if book else []
        return {
            "logger": logger,
            "damaged": damaged and {**dict(damaged), "setup_lost": setup_lost},
            "backup": backups.notice(now),
            "view_only": view_only,
            "device": device and {"model": device["model"],
                                  "capacity_wh": history.latest_value(conn, device["id"], "capacity_wh")},
            "sample": sample and {**{k: sample[k] for k in ("ts", "grid_w", "solar_w", "battery_w", "soc_pct")},
                                  "home_w": sample["home"]},
            "has_solar": solar,
            "forecast": forecast,
            "price": price("import"),
            "export_price": price("export"),
            "cheap_rate": any(start <= now < end for start, end in cheap),  # the day's cheapest, right now
            "cheap_times": ahead,  # when it is at its lowest in the next 24 hours; empty if it never changes
            "timezone": zone,
            "today": history.today(zone).isoformat(),
            "first_sample": history.first_reading(conn),
        }

    def totals_of(conn, book, day, zone, now):
        start, stop = history.day_bounds(day, zone)
        until = max(start + 1, min(stop, now))
        periods = tuple(history.price_periods(book, start, until)) if book else ((start, until, None),)
        selling = tuple(history.price_periods(book, start, until, "export")) if book and book.sells() else ()
        cheap = tuple(history.cheap_times(list(history.price_periods(book, start, stop)))) if book else ()
        finished = kept["finished"]
        with adding_up:
            solar = history.has_solar(conn, start, stop, now, kept["sunshine"])
            # With a full disk, readings can be saved much later. They are then the last ones of a day.
            key = start, stop, periods, selling, cheap, solar, history.last_reading(conn, start, stop)
            result, parts = finished.get(key) or (history.totals(conn, start, stop, now, periods, cheap, solar, selling),
                                                  history.stretches(conn, start, stop, now))
            if now - stop > SETTLED_SECONDS:
                if len(finished) > 2 * MOST_DAYS:  # prices were edited many times
                    finished.clear()
                finished[key] = result, parts
        return {**result, "start": start}, parts, periods, cheap

    def with_savings(conn, book, day, zone, now, result):
        """The same, with what the battery saved instead of the figures for that."""
        battery = result.pop("battery")
        price = history.charging_price(battery)
        for back in range(1, history.SAVING_DAYS):
            if price is not None or not battery["rise_pct"]:
                break
            price = history.charging_price(totals_of(conn, book, day - timedelta(days=back), zone, now)[0]["battery"])
        found = history.savings(battery, price)
        return {**result, **found, "stored_value": history.stored_value(result["stored_kwh"], found["stored_price"])}

    @app.get("/api/day/{day}")
    def get_day(day: date, conn=Depends(database)):
        if not 2000 <= day.year <= 2100:
            raise HTTPException(404, "There is nothing recorded for that date.")
        zone = history.timezone(conn)
        start, end = history.day_bounds(day, zone)
        home, book = prices(conn)
        periods = list(history.price_periods(book, start, end)) if book else ()
        selling = list(history.price_periods(book, start, end, "export")) if book and book.sells() else ()
        now = int(time.time())
        result = with_savings(conn, book, day, zone, now,
                              history.day(conn, start, end, now, periods, kept["sunshine"], selling))
        return {"start": start, "end": end, "bucket": history.BUCKET, **result,
                "running_w": history.running_power_in(conn, start, end, now),
                "standing_charge": book and book.standing_charge(day),
                # None if no price is known, because then there is nothing to say about money
                "currency": home["currency"] if any(price for _, _, price in periods) else None,
                "prices": [(since, until, price.per_kwh) for since, until, price in periods if price]}

    @app.get("/api/days")
    def get_days(count: int = Query(7, ge=1, le=MOST_DAYS), end: date | None = None, conn=Depends(database)):
        now = int(time.time())
        home, book = prices(conn)
        zone = history.timezone(conn)
        last = min(end or date.max, history.today(zone))
        if last.year < 2000:
            raise HTTPException(404, "There is nothing recorded for that date.")
        days, charge, priced, varies = [], [], False, False
        for back in reversed(range(count)):
            day = last - timedelta(days=back)
            result, parts, periods, cheap = totals_of(conn, book, day, zone, now)
            varies = varies or bool(cheap)
            priced = priced or any(price for _, _, price in periods)
            charge += parts
            course = history.charge_course(conn, *history.day_bounds(day, zone), now) if count <= COURSE_DAYS else None
            days.append({"day": day.isoformat(), "course": course, **with_savings(conn, book, day, zone, now, result),
                         "standing_charge": book and book.standing_charge(day)})
        whole = days[0]["start"], history.day_bounds(last, zone)[1]
        stored = history.stored(charge)
        return {"days": days, "running_w": history.running_power_in(conn, *whole, now),
                "has_solar": any(day["has_solar"] for day in days), "stored_kwh": stored,
                "stored_value": history.stored_value(stored, days[-1]["stored_price"]),
                "cheap_rate": varies, "currency": home["currency"] if priced else None,
                "sells": any(day["sells"] for day in days)}

    @app.get("/api/whatif")
    def get_whatif(count: int = Query(0, ge=0, le=MOST_DAYS), conn=Depends(database)):
        """What could be added to the battery, and with a count, what that would have saved on each of the last complete days."""
        now = int(time.time())
        home, book = prices(conn)
        zone, device = history.timezone(conn), history.current_device(conn, now + CLOCK_SECONDS)
        nothing = {"module_wh": None, "limit_w": None, "most_w": None, "charge_w": None, "reason": None, "days": []}
        # With solar, a larger battery would also take more of that, which whatif.py does not count
        if not device or not book or history.has_solar(conn, now, now, now, kept["sunshine"]):
            return nothing
        device = device["id"]
        measured = typical_day(conn, device, now, zone)["limit_w"]
        found = whatif.options(conn, device, measured, now)
        if not count or not (found["module_wh"] or found["limit_w"]):
            return {**nothing, **found}
        limit = measured and round(measured / 50) * 50
        days, today = [], history.today(zone)
        for back in reversed(range(1, count + 1)):
            day = today - timedelta(days=back)
            days.append((day.isoformat(), steps_of(conn, book, device, day, zone, now, limit, found["most_w"])))
        capacity, more = history.latest_value(conn, device, "capacity_wh", now), found["module_wh"]
        changes = {}
        if more:
            changes["module"] = whatif.Battery(capacity + more, "below")
        if found["limit_w"] and capacity:
            changes["limit"] = whatif.Battery(capacity, "more")
            changes["both"] = whatif.Battery(capacity + more, "more")
        reason, result = whatif.replay(days, capacity, changes) if capacity else ("few", [])
        return {**found, "charge_w": whatif.charging_power([day for _, day in days]), "reason": reason, "days": result}

    def steps_of(conn, book, device, day, zone, now, limit, most):
        """One day for whatif.replay(), or None if it was not recorded completely or a price is missing."""
        start, stop = history.day_bounds(day, zone)
        periods = tuple(history.price_periods(book, start, stop))
        last = history.last_reading(conn, start, stop)
        if last is None or not all(price for _, _, price in periods):
            return None
        capacity = history.latest_value(conn, device, "capacity_wh", now)  # only days with the capacity of now count
        key = start, stop, periods, device, last, limit, most, capacity and round(capacity / 100)
        finished = kept["steps"]
        with adding_up:
            if key not in finished:
                if len(finished) > 2 * MOST_DAYS:  # the prices or the limit changed many times
                    finished.clear()
                found = whatif.read_day(conn, device, start, stop, now, periods, history.cheap_times(periods), limit, most)
                recorded = sum(step.seconds for step in found.steps) if found else 0
                if now - stop <= SETTLED_SECONDS:
                    return found if recorded >= COMPLETE * (stop - start) else None
                finished[key] = found if recorded >= COMPLETE * (stop - start) else None
            return finished[key]

    @app.get("/api/setup")
    def get_setup(conn=Depends(database), view_only=Depends(view_only)):
        data = household.document(conn)
        first = conn.execute("SELECT min(first_seen) FROM device").fetchone()[0]
        return {"document": data, "revision": household.revision(data), "recording_since": first, "view_only": view_only}

    @app.put("/api/setup")
    def put_setup(document: dict = Body(), revision: str = Body()):
        try:
            conn = db.connect(path)
        except (sqlite3.Error, RuntimeError, OSError):
            raise HTTPException(503, "The database is not ready. Please try again.") from None
        try:
            supplier.refuse_changes(conn, document)
            household.save(conn, document, revision, replace=True)  # what is no longer on the page was deleted there
            saved = household.document(conn)
            return {"document": saved, "revision": household.revision(saved)}
        except household.SetupError as error:
            raise HTTPException(422, str(error)) from None
        except household.Conflict:
            raise HTTPException(409, "These settings were changed somewhere else. "
                                     "Reload the page to see the latest version.") from None
        except sqlite3.OperationalError:
            raise HTTPException(503, "The database is busy. Please try again.") from None
        finally:
            conn.close()

    @app.get("/api/octopus")
    def get_octopus(view_only=Depends(view_only)):
        status = supplier.status()
        if view_only:
            status["account"] = None  # whose it is concerns nobody else
        return {**status, "view_only": view_only}

    @app.post("/api/octopus/look")
    def look_at_octopus(key: str = Body(embed=True)):
        return supplier.look(key)

    @app.post("/api/octopus/connect")
    def connect_octopus(key: str = Body(embed=True)):
        supplier.connect(key)
        return supplier.status()

    @app.post("/api/octopus/disconnect")
    def disconnect_octopus():
        supplier.disconnect()
        return supplier.status()

    @app.exception_handler(octopus.Problem)
    @app.exception_handler(household.SetupError)
    @app.exception_handler(household.Conflict)
    @app.exception_handler(backup.Problem)
    @app.exception_handler(update.Problem)
    async def cannot(request, error):
        return JSONResponse({"detail": str(error) or "Your prices were changed at the same time. Please try again."}, 409)

    @app.get("/api/backup")
    def get_backup(view_only=Depends(view_only)):
        status = backups.status()
        if view_only:
            status["account"] = status["folder"] = None  # whose it is concerns nobody else
        return {**status, "view_only": view_only}

    @app.post("/api/backup/connect")
    def connect_drive(request: Request):
        return {"url": backups.connect(f"http://{request.headers['host']}/api/backup/connected")}

    @app.get("/api/backup/connected")
    def connected_drive(request: Request, state: str = "", code: str = "", error: str = ""):
        """Google sends the browser back here. Only the one who started it knows the state."""
        if is_here(request):
            backups.finish(state, code, error)
        return RedirectResponse("/backups.html", 303)

    @app.post("/api/backup/disconnect")
    def disconnect_drive():
        backups.disconnect()
        return backups.status()

    @app.put("/api/backup/plan")
    def choose_plan(plan: str = Body(embed=True)):
        backups.choose(plan)
        return backups.status()

    @app.post("/api/backup/run")
    def back_up_now():
        backups.start("backup")
        return backups.status()

    @app.post("/api/backup/restore")
    def restore(id: str = Body(embed=True)):
        backups.start("restore", id)
        return backups.status()

    @app.get("/api/version")
    def get_version(view_only=Depends(view_only)):
        return {**releases.status(backups.job), "view_only": view_only}

    @app.put("/api/version")
    def look_for_versions(on: bool = Body(embed=True)):
        releases.switch(on)
        return get_version(None)

    @app.post("/api/update", status_code=202)
    def start_update():
        releases.start(backups.job)
        return get_version(None)

    app.mount("/", StaticFiles(directory=str(resources.files(__package__).joinpath("static")), html=True))
    return app
