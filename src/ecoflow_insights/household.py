"""Home, tariffs and assets: loading them from a file, and looking up prices."""
import csv
import hashlib
import json
import re
import tomllib
from bisect import bisect_right
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

DYNAMIC = "dynamic"  # the name of prices that are given one by one
EXTRA = "Extra cheap"  # the night price at another hour, which only tariffs from Octopus have
OCTOPUS = "octopus-"  # how the key of a tariff from Octopus begins

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class SetupError(ValueError):
    """The setup file has a mistake the user can fix."""


@dataclass(frozen=True)
class Rate:
    label: str
    price: float
    start: int = 0
    end: int = 0
    weekdays: str = "0123456"
    season_from: str = "01-01"
    season_to: str = "12-31"

    def matches(self, month_day, weekday, minute):
        def within(value, first, last):
            return first <= value <= last if first <= last else value >= first or value <= last

        if str(weekday) not in self.weekdays or not within(month_day, self.season_from, self.season_to):
            return False
        if self.start == self.end:
            return True
        if self.start < self.end:
            return self.start <= minute < self.end
        return minute >= self.start or minute < self.end


@dataclass(frozen=True)
class Price:
    per_kwh: float
    label: str
    tariff: str


class PriceBook:
    """Answers one question: what did a kWh cost at this moment?"""

    def __init__(self, conn):
        home = conn.execute("SELECT timezone FROM home").fetchone()
        if home is None:
            raise SetupError("No home set up yet. Run: ecoflow-insights setup FILE")
        self._tariffs = []
        for t in conn.execute("SELECT * FROM tariff ORDER BY valid_from"):
            rates = [Rate(r["label"], r["price_per_kwh"], r["start_minute"], r["end_minute"],
                          r["weekdays"], r["season_from"], r["season_to"])
                     for r in conn.execute("SELECT * FROM tariff_rate WHERE tariff_id = ? "
                                           "ORDER BY position", (t["id"],))]
            prices = [tuple(p) for p in conn.execute(
                "SELECT start_ts, end_ts, price_per_kwh FROM tariff_price WHERE tariff_id = ? "
                "ORDER BY start_ts", (t["id"],))]
            self._tariffs.append((t, ZoneInfo(t["timezone"] or home["timezone"]), rates,
                                  prices, [p[0] for p in prices]))

    def at(self, direction, ts):
        """Return the Price, or None if nothing covers this moment. Unknown is not free."""
        for tariff, zone, rates, prices, starts in self._tariffs:
            local = datetime.fromtimestamp(ts, zone)
            day = local.date().isoformat()
            if (tariff["direction"] != direction or day < tariff["valid_from"]
                    or (tariff["valid_to"] and day > tariff["valid_to"])):
                continue
            i = bisect_right(starts, ts) - 1
            if i >= 0 and ts < prices[i][1]:
                if tariff["dynamic"] or not rates or not tariff["key"].startswith(OCTOPUS):
                    return Price(prices[i][2], DYNAMIC, tariff["key"])
                # At the night price of this tariff, also after someone corrected that
                return Price(min(rate.price for rate in rates), EXTRA, tariff["key"])
            for rate in rates:
                if rate.matches(day[5:], local.weekday(), local.hour * 60 + local.minute):
                    return Price(rate.price, rate.label, tariff["key"])
            return None
        return None

    def sells(self):
        return any(tariff["direction"] == "export" for tariff, *_ in self._tariffs)

    def standing_charge(self, day):
        """What a day costs before anything is used, or None if no tariff covers it."""
        for tariff, *_ in self._tariffs:
            if (tariff["direction"] == "import" and tariff["valid_from"] <= day.isoformat()
                    and (not tariff["valid_to"] or day.isoformat() <= tariff["valid_to"])):
                return tariff["standing_charge_per_day"]
        return None


def _take(table, where, required=(), optional=()):
    if not isinstance(table, dict):
        raise SetupError(f"{where}: expected a group of settings")
    unknown = set(table) - set(required) - set(optional)
    missing = set(required) - set(table)
    if unknown:
        raise SetupError(f"{where}: unknown setting {', '.join(sorted(unknown))}")
    if missing:
        raise SetupError(f"{where}: missing {', '.join(sorted(missing))}")
    return table


def _number(value, where):
    if not isinstance(value, bool) and isinstance(value, (int, float)) and abs(value) < 1e9:
        return float(value)  # the comparison is also false for "not a number"
    raise SetupError(f"{where}: expected a number, got {str(value)[:50]}")


def _text(value, where):
    if not isinstance(value, str) or not value.strip() or len(value) > 100:
        raise SetupError(f"{where}: expected a short text, got {value!r}")
    return value.strip()


def _list(value, where):
    if not isinstance(value, list):
        raise SetupError(f"{where}: expected a list")
    return value


def _day(value, where):
    if value is None:
        return None
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise SetupError(f"{where}: expected a date like 2026-01-31, got {value!r}") from None


def _zone(value, where):
    try:
        ZoneInfo(value)
    except Exception:
        raise SetupError(f"{where}: unknown timezone {value!r}") from None
    return value


def _minute(value, where):
    try:
        hours, minutes = (int(x) for x in value.split(":"))
        if 0 <= minutes < 60 and 0 <= hours * 60 + minutes <= 1440:
            return hours * 60 + minutes
    except (AttributeError, ValueError):
        pass
    raise SetupError(f"{where}: expected a time like 23:30, got {value!r}")


def _month_day(value, where):
    try:
        date.fromisoformat(f"2028-{value}")  # a leap year, so 02-29 is allowed
        return value
    except ValueError:
        raise SetupError(f"{where}: expected a month and day like 10-31, got {value!r}") from None


def _rate(raw, where):
    _take(raw, where, ("price_per_kwh",), ("label", "from", "to", "days", "season_from", "season_to"))
    if ("from" in raw) != ("to" in raw) or ("season_from" in raw) != ("season_to" in raw):
        raise SetupError(f"{where}: a time or season needs both a start and an end")
    days = raw.get("days", list(DAYS))
    if not isinstance(days, list) or not days or any(d not in DAYS for d in days):
        raise SetupError(f"{where}: days must be a list from {', '.join(DAYS)}")
    return Rate(_text(raw.get("label", "standard"), where), _number(raw["price_per_kwh"], where),
                _minute(raw.get("from", "00:00"), where), _minute(raw.get("to", "00:00"), where),
                "".join(str(i) for i, d in enumerate(DAYS) if d in days),
                _month_day(raw.get("season_from", "01-01"), where),
                _month_day(raw.get("season_to", "12-31"), where))


def _check_no_gaps(rates, where):
    """Every minute of every possible day needs a price, so check each point where one can change."""
    minutes = sorted({0} | {m % 1440 for r in rates for m in (r.start, r.end)})
    for ordinal in range(date(2028, 1, 1).toordinal(), date(2029, 1, 1).toordinal()):
        month_day = date.fromordinal(ordinal).isoformat()[5:]
        for weekday in range(7):
            for minute in minutes:
                if not any(r.matches(month_day, weekday, minute) for r in rates):
                    raise SetupError(f"{where}: no price for {DAYS[weekday]} {month_day} at "
                                     f"{minute // 60:02}:{minute % 60:02}. Add a final rate without "
                                     "times to cover everything else.")


def _check_no_overlaps(tariffs):
    for direction in ("import", "export"):
        ordered = sorted((t for t in tariffs if t["direction"] == direction), key=lambda t: t["valid_from"])
        for a, b in zip(ordered, ordered[1:]):
            if a["valid_to"] is None or a["valid_to"] >= b["valid_from"]:
                raise SetupError(f"Tariffs {a['key']} and {b['key']} overlap. Give {a['key']} an "
                                 f"earlier valid_to.")


def _unique(rows, what):
    keys = [r["key"] for r in rows]
    for key in keys:
        if keys.count(key) > 1:
            raise SetupError(f"Two {what} share the key {key!r}")


def parse(data):
    """Validate a setup document. Returns (home, tariffs, assets) ready to store."""
    _take(data, "setup file", ("home",), ("tariff", "asset"))
    home = _take(data["home"], "[home]", ("timezone", "currency"), ("name",))
    home = {"name": _text(home.get("name", "Home"), "[home]"), "timezone": _zone(home["timezone"], "[home]"),
            "currency": home["currency"]}
    if not isinstance(home["currency"], str) or not re.fullmatch("[A-Z]{3}", home["currency"]):
        raise SetupError(f"[home]: expected a currency code like EUR, got {home['currency']!r}")

    tariffs = []
    for i, raw in enumerate(_list(data.get("tariff", []), "tariff"), 1):
        where = f"tariff {raw.get('key', i) if isinstance(raw, dict) else i}"
        _take(raw, where, ("key", "direction", "valid_from"),
              ("name", "valid_to", "timezone", "standing_charge_per_day", "dynamic", "rate"))
        if raw["direction"] not in ("import", "export"):
            raise SetupError(f"{where}: direction must be import or export")
        rates = [_rate(r, f"{where}, rate {n}") for n, r in enumerate(_list(raw.get("rate", []), where), 1)]
        if rates:
            _check_no_gaps(rates, where)
        elif not raw.get("dynamic"):
            raise SetupError(f"{where}: add at least one rate, or set dynamic = true")
        tariffs.append({
            "key": _text(raw["key"], where), "name": _text(raw.get("name", raw["key"]), where),
            "direction": raw["direction"], "valid_from": _day(raw["valid_from"], where), "valid_to": _day(raw.get("valid_to"), where),
            "timezone": _zone(raw["timezone"], where) if "timezone" in raw else None,
            "standing_charge_per_day": _number(raw.get("standing_charge_per_day", 0), where),
            "dynamic": int(bool(raw.get("dynamic"))), "rates": rates})
        if tariffs[-1]["valid_to"] and tariffs[-1]["valid_to"] < tariffs[-1]["valid_from"]:
            raise SetupError(f"{where}: valid_to is before valid_from")
    _unique(tariffs, "tariffs")
    _check_no_overlaps(tariffs)

    kinds = ("battery", "expansion", "solar", "meter", "installation", "other")
    assets = []
    for i, raw in enumerate(_list(data.get("asset", []), "asset"), 1):
        where = f"asset {raw.get('key', i) if isinstance(raw, dict) else i}"
        _take(raw, where, ("key", "kind", "status", "cost"), ("name", "acquired_on", "capacity_wh"))
        if raw["kind"] not in kinds:
            raise SetupError(f"{where}: kind must be one of {', '.join(kinds)}")
        if raw["status"] not in ("owned", "planned"):
            raise SetupError(f"{where}: status must be owned or planned")
        assets.append({
            "key": _text(raw["key"], where), "name": _text(raw.get("name", raw["key"]), where), "kind": raw["kind"],
            "status": raw["status"], "cost": _number(raw["cost"], where),
            "acquired_on": _day(raw.get("acquired_on"), where),
            "capacity_wh": _number(raw["capacity_wh"], where) if "capacity_wh" in raw else None})
    _unique(assets, "assets")
    return home, tariffs, assets


def _upsert(conn, table, row):
    columns = list(row)
    conn.execute(f"INSERT INTO {table} ({', '.join(columns)}) VALUES ({', '.join('?' * len(columns))}) "
                 f"ON CONFLICT (key) DO UPDATE SET {', '.join(f'{c} = excluded.{c}' for c in columns)}",
                 list(row.values()))


def document(conn):
    """Everything the user has entered, in the same form that parse() accepts. None if nothing yet."""
    home = conn.execute("SELECT name, timezone, currency FROM home").fetchone()
    if home is None:
        return None

    def clock(minute):
        return f"{minute // 60:02}:{minute % 60:02}"

    def present(row, *keys):
        return {k: row[k] for k in keys if row[k] is not None}

    tariffs = []
    for t in conn.execute("SELECT * FROM tariff ORDER BY direction DESC, valid_from"):
        rates = []
        for r in conn.execute("SELECT * FROM tariff_rate WHERE tariff_id = ? ORDER BY position", (t["id"],)):
            rate = {"label": r["label"], "price_per_kwh": r["price_per_kwh"]}
            if r["start_minute"] != r["end_minute"]:
                rate |= {"from": clock(r["start_minute"]), "to": clock(r["end_minute"])}
            if r["weekdays"] != "0123456":
                rate["days"] = [DAYS[int(d)] for d in r["weekdays"]]
            if (r["season_from"], r["season_to"]) != ("01-01", "12-31"):
                rate |= {"season_from": r["season_from"], "season_to": r["season_to"]}
            rates.append(rate)
        tariffs.append(present(t, "key", "name", "direction", "valid_from", "valid_to", "timezone",
                               "standing_charge_per_day")
                       | ({"dynamic": True} if t["dynamic"] else {}) | {"rate": rates})
    assets = [present(a, "key", "name", "kind", "status", "cost", "acquired_on", "capacity_wh")
              for a in conn.execute("SELECT * FROM asset ORDER BY id")]
    return {"home": dict(home), "tariff": tariffs, "asset": assets}


def revision(data):
    """Changes whenever the document does, so one browser tab cannot silently undo another."""
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:16]


def to_toml(data):
    """Write a document as a setup file. JSON strings, numbers and lists are also valid TOML."""
    def lines(table):
        return [f"{k} = {json.dumps(v, ensure_ascii=False)}" for k, v in table.items() if k != "rate"]

    out = ["[home]", *lines(data["home"])]
    for tariff in data["tariff"]:
        out += ["", "[[tariff]]", *lines(tariff)]
        for rate in tariff["rate"]:
            out += ["", "[[tariff.rate]]", *lines(rate)]
    for asset in data["asset"]:
        out += ["", "[[asset]]", *lines(asset)]
    return "\n".join(out) + "\n"


def read_setup(path):
    try:
        return tomllib.loads(Path(path).read_text("utf-8"))
    except tomllib.TOMLDecodeError as error:
        raise SetupError(f"{path} is not valid TOML: {error}") from None


def removals(conn, data):
    """What saving this document would delete, as text for the user."""
    _, tariffs, assets = parse(data)
    kept = {("tariff", t["key"]) for t in tariffs} | {("asset", a["key"]) for a in assets}
    current = document(conn) or {"tariff": [], "asset": []}
    return [f"{kind} {row['name']} ({row['key']})" for kind in ("tariff", "asset")
            for row in current[kind] if (kind, row["key"]) not in kept]


class Conflict(Exception):
    """The document changed since it was read."""


def same(a, b):
    """Whether two documents mean the same, however they are written."""
    def known(data):
        home, tariffs, assets = parse(data)
        return home, sorted(tariffs, key=lambda t: t["key"]), assets
    return known(a) == known(b)


def save(conn, data, expected=None, replace=False):
    """Make the database match the document. Imported dynamic prices are kept.

    replace: also remove a tariff that has them, because something better took its place.
    """
    home, tariffs, assets = parse(data)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if expected is not None and revision(document(conn)) != expected:
            raise Conflict
        conn.execute("INSERT INTO home (id, name, timezone, currency) VALUES (1, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET "
                     "name = excluded.name, timezone = excluded.timezone, currency = excluded.currency",
                     (home["name"], home["timezone"], home["currency"]))
        keep = {t["key"] for t in tariffs}
        for row in conn.execute("SELECT id, key, (dynamic OR key NOT LIKE ?) AND EXISTS (SELECT 1 FROM tariff_price WHERE tariff_id = "
                                "tariff.id) AS priced FROM tariff", (OCTOPUS + "%",)).fetchall():
            if row["key"] in keep:
                continue
            if row["priced"] and not replace:
                raise SetupError(f"Tariff {row['key']} has imported prices but is not in the file. "
                                 "Put it back, with a valid_to if it has ended.")
            conn.execute("DELETE FROM tariff WHERE id = ?", (row["id"],))
        for tariff in tariffs:
            rates = tariff.pop("rates")
            _upsert(conn, "tariff", tariff)
            tariff_id = conn.execute("SELECT id FROM tariff WHERE key = ?", (tariff["key"],)).fetchone()[0]
            conn.execute("DELETE FROM tariff_rate WHERE tariff_id = ?", (tariff_id,))
            conn.executemany("INSERT INTO tariff_rate (tariff_id, position, label, price_per_kwh, start_minute, end_minute, "
                             "weekdays, season_from, season_to) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             [(tariff_id, n, r.label, r.price, r.start, r.end, r.weekdays,
                               r.season_from, r.season_to) for n, r in enumerate(rates)])
        conn.execute("DELETE FROM asset")
        for asset in assets:
            _upsert(conn, "asset", asset)
    return len(tariffs), len(assets)


def import_prices(conn, tariff_key, path):
    """Load dynamic prices from CSV columns start, end, price_per_kwh. Repeats overwrite."""
    if conn.execute("SELECT 1 FROM tariff WHERE key = ?", (tariff_key,)).fetchone() is None:
        raise SetupError(f"No tariff with the key {tariff_key!r}")
    prices = []
    with open(path, newline="", encoding="utf-8-sig") as f:
        for line, record in enumerate(csv.DictReader(f), 2):
            try:
                start, end = (datetime.fromisoformat(record[k]) for k in ("start", "end"))
                price = float(record["price_per_kwh"])
            except (KeyError, TypeError, ValueError) as error:
                raise SetupError(f"{path} line {line}: {error}") from None
            if start.tzinfo is None or end.tzinfo is None:
                raise SetupError(f"{path} line {line}: times need a UTC offset, e.g. 2026-01-31T14:00+01:00")
            if end <= start:
                raise SetupError(f"{path} line {line}: end must be after start")
            prices.append((int(start.timestamp()), int(end.timestamp()), price))
    return store_prices(conn, tariff_key, prices)


def store_prices(conn, tariff_key, prices):
    """Keep these prices, as [(start, end, price)], for a tariff that is already there. Repeats overwrite."""
    row = conn.execute("SELECT id FROM tariff WHERE key = ?", (tariff_key,)).fetchone()
    rows = [(row["id"], *price) for price in prices]
    with conn:
        conn.executemany("INSERT OR REPLACE INTO tariff_price (tariff_id, start_ts, end_ts, price_per_kwh) "
                         "VALUES (?, ?, ?, ?)", rows)
        conn.execute("UPDATE tariff SET dynamic = 1 WHERE id = ?", (row["id"],))
    return len(rows)
