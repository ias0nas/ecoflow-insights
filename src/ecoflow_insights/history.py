"""Turns stored samples into the figures the web page shows."""
import statistics
from collections import namedtuple
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

BUCKET = 60      # seconds per point on the charts. With more, a kettle looks like a small bump
MAX_HOLD = 30    # a reading stands for at most this long; anything beyond is a gap
FOREVER = 1 << 62

PRICE_STEP = 300         # how often to look for a change of price, before finding the exact moment
LOOK_AHEAD = 36 * 3600   # how far ahead to look for the next cheaper price

WINDOW = 1800            # the battery's recent rate is measured over this long
ENOUGH = 600             # the energy counters are too coarse to give a rate over less than this
ENOUGH_MINUTES = 3       # the same for the power readings
IDLE_W = 10              # the battery uses a few watts while waiting
LOSS_HISTORY = 86400     # losses are estimated from this much recent data
RUNNING_HISTORY = 7 * 86400
RUNNING_ENOUGH = 4       # half-hours
RUNNING_LINE = 12        # the same, to draw a line through them
RESERVE_HISTORY = 7 * 86400
EMPTY_GRID_W = 30        # with less than this from the grid, the home is not short of power
RESERVE_BROKEN = 60      # seconds of supplying below the reserve on a day, after which it is clear that it is not kept. By more
                         # than 1%, because a battery at its reserve can read a little lower

SLOT = 1800              # a typical day is made of half-hours
TYPICAL_DAYS = 7         # averaged over at most this many days
SLOT_MINUTES = 20        # a half-hour counts if at least this much of it was recorded
HORIZON = 4 * 86400      # do not look further ahead than this
# The battery is at its output limit while the grid has to help for several readings in a row
LIMIT_HISTORY = 7 * 86400
LIMIT_GRID_W = 200
LIMIT_ROW = 6            # readings in a row
LIMIT_LATEST = 240       # only the latest readings count, so a changed limit is noticed soon
LIMIT_ENOUGH = 24
NO_OUTPUT_W = 50         # a battery that says it can supply less than this cannot supply anything right now
LIMIT_CHARGE_PCT = 10    # this far above the floor, because a nearly empty battery may hold back

SAVING_DAYS = 7          # what is in the battery was charged on one of this many days
SAVING_KWH = 0.5         # with less than this, a day says nothing about the price of charging
SAVING_STEP_PCT = 2      # no battery charges by more than this from one reading to the next

CAPACITY_LAG = 90        # readings go on for this long after the capacity changed before that is noticed, at most
TAKEOVER = 600           # a battery that is silent for this long can have been replaced by another in the meantime

SOLAR_DAY = 86400        # solar energy is added up per day, in UTC
SOLAR_DAYS = 30          # whether a home had panels at some time is judged by this many days on either side
SOLAR_KWH = 0.5          # this much in that time means there are panels
SOLAR_STEP_KWH = 0.01    # smaller steps than this are too small to be a jump that matters
TAPER_FROM = 95          # charging slows down from this charge on
TAPER_SECONDS = 250      # at least this long for each remaining 1%

# Home use follows from the other readings. The battery also reports it, but often a few seconds late, so when a
# kettle goes on or off its figure does not fit the others. Over a day both come to the same.
def home_use(solar):
    """SQL for it. Until it is certain that there are panels, a solar reading may be a stray one, or the first sun on
    new panels. The battery's own figure is right in both cases."""
    if solar:
        return "max(coalesce(grid_w + solar_w - battery_w, home_w), 0)"
    return "max(coalesce(CASE WHEN solar_w > 30 THEN home_w END, grid_w - battery_w, home_w), 0)"


FLOWS = {  # name: SQL for its power, always positive
    "home": "used",
    "grid_import": "max(grid_w, 0)",
    "grid_export": "max(-grid_w, 0)",
    "solar": "solar_w",
    "battery_charge": "max(battery_w, 0)",
    "battery_supply": "max(-battery_w, 0)",
}


def timezone(conn):
    """The home's timezone, or None to use this computer's."""
    row = conn.execute("SELECT timezone FROM home").fetchone()
    return row["timezone"] if row else None


def day_bounds(day, zone_name):
    """First and last moment of a local day. Not always 24 hours apart."""
    def midnight(d):
        local = datetime(d.year, d.month, d.day, tzinfo=ZoneInfo(zone_name) if zone_name else None)
        return int(local.timestamp())

    return midnight(day), midnight(day + timedelta(days=1))


def today(zone_name):
    return datetime.now(ZoneInfo(zone_name) if zone_name else None).date()


def current_device(conn, now):
    """The battery with the latest reading. If it was replaced there are more, which only matter for the past."""
    return conn.execute("SELECT * FROM device ORDER BY (SELECT max(ts) FROM system_sample WHERE device_id = device.id "
                        "AND ts <= ?) DESC, last_seen DESC LIMIT 1", (now,)).fetchone()


def devices(conn, start, end):
    """The batteries with readings in this time, the latest one last. A battery can be replaced in the middle of a day."""
    last = "(SELECT max(ts) FROM system_sample WHERE device_id = device.id AND ts >= ? AND ts < ?)"
    return [row["id"] for row in conn.execute(f"SELECT id, {last} AS last FROM device WHERE last IS NOT NULL ORDER BY last",
                                              (start, end))]


def first_reading(conn):
    return conn.execute("SELECT min((SELECT min(ts) FROM system_sample WHERE device_id = device.id)) FROM device").fetchone()[0]


def last_reading(conn, start, end):
    return conn.execute("SELECT max((SELECT max(ts) FROM system_sample WHERE device_id = device.id AND ts >= ? AND ts < ?)) "
                        "FROM device", (start, end)).fetchone()[0]


def latest_value(conn, device_id, key, now=None):
    row = conn.execute("SELECT value FROM measurement WHERE device_id = ? AND metric_id = "
                       "(SELECT id FROM metric WHERE key = ?) AND ts <= ? ORDER BY ts DESC LIMIT 1",
                       (device_id, key, FOREVER if now is None else now)).fetchone()
    return row["value"] if row else None


def _solar_kwh(conn, day, now):
    """The solar energy of one day in UTC by the energy counter, as far as it can be true. Stops at SOLAR_KWH.

    The counter can jump, so a larger step only counts if solar power was recorded at the time.
    """
    start, total = day * SOLAR_DAY, 0
    for device in conn.execute("SELECT id FROM device").fetchall():
        after = None
        for row in conn.execute("SELECT ts, value FROM measurement WHERE device_id = ? AND metric_id = (SELECT id FROM "
                                "metric WHERE key = 'solar_kwh') AND ts < ? AND ts <= ? ORDER BY ts DESC",
                                (device["id"], start + SOLAR_DAY, now)):
            rise = after["value"] - row["value"] if after else 0
            if rise >= SOLAR_STEP_KWH:
                power = conn.execute("SELECT avg(solar_w) FROM system_sample WHERE device_id = ? AND ts > ? AND ts <= ?",
                                     (device["id"], row["ts"], after["ts"])).fetchone()[0] or 0
                if rise > 2 * power * (after["ts"] - row["ts"]) / 3600000:
                    rise = 0
            total += max(rise, 0)
            if total >= SOLAR_KWH:
                return total
            if row["ts"] < start:  # the last one before this day, where its first step began
                break
            after = row
    return total


def has_solar(conn, start, end, now, known=None):
    """Whether the home had solar panels in this time, going by the days around it.

    Panels can be added or taken away, and that must not change what is said about other years. Without panels, stray
    readings still add a few Wh a day. It is about the home, so readings of a battery that was replaced count too.
    known keeps the energy of days that are over, for whoever asks about many of them.
    """
    known = {} if known is None else known

    def energy(day):
        if day not in known:
            found = _solar_kwh(conn, day, now)
            if now < (day + 1) * SOLAR_DAY + SOLAR_DAY:  # readings can still be added
                return found
            known[day] = found
            return found
        return known[day]

    first, last, today = start // SOLAR_DAY, max(start, end - 1) // SOLAR_DAY, now // SOLAR_DAY
    # The nearest days first, because with panels those usually are enough
    near = [*range(last, first - 1, -1), *(day for away in range(1, SOLAR_DAYS + 1) for day in (first - away, last + away))]
    total = 0
    for day in near:
        total += energy(day) if day <= today else 0
        if total >= SOLAR_KWH:
            return True
    return False


# Each sample with the number of seconds it stands for. Naming only the columns needed is much faster. Later ones than
# now are from a clock that was ahead, and would stand for less than nothing.
HELD = f"""
    SELECT {{columns}}, min(lead(ts, 1, :now) OVER (ORDER BY ts) - ts, {MAX_HOLD}, :end - ts) AS seconds,
           CASE WHEN lead(ts) OVER (ORDER BY ts) - ts <= {MAX_HOLD} THEN lead(soc_pct) OVER (ORDER BY ts) - soc_pct END AS step
    FROM system_sample WHERE device_id IN ({{devices}}) AND ts >= :start AND ts < :end AND ts <= :now"""

# Where each sample's power went. Solar is used by the home first, then the grid's share is whatever
# it supplied up to what the home still needed. What the grid supplied beyond that went into the
# battery, and what the home used beyond that came from it. So the parts always add up to home use
# and to grid import.
# What the grid supplied to the home is split again: at the day's cheapest price, and at any other time.
SPLIT = ("battery_to_home", "solar_to_home", "grid_to_home", "cheap_to_home", "grid_to_battery")
BOUGHT = ("grid_to_home", "cheap_to_home", "grid_to_battery")  # the parts that come from the grid, which add up to it


def cheap_times(periods):
    """When the price was at its lowest, as [(start, end)]. Empty if it never changed or is not known."""
    known = {price.per_kwh for _, _, price in periods if price}
    if len(known) < 2:
        return []
    result = []
    for start, end, price in periods:
        if price and price.per_kwh == min(known):
            if result and result[-1][1] == start:  # the same price under another name
                start = result.pop()[0]
            result.append((start, end))
    return result


def _split(batteries, cheap, solar):
    """The start of a query: `held` has every sample, how long it lasted and where its power went.

    Readings of more than one battery are taken as one series, because one took over from the other.
    """
    batteries = ", ".join(str(int(device)) for device in batteries)
    cheap = " OR ".join(f"ts >= {int(a)} AND ts < {int(b)}" for a, b in cheap) or "0"
    return f"""
        WITH reading AS (SELECT *, {home_use(solar)} AS used, max(grid_w, 0) AS bought FROM ({HELD.format(columns="*", devices=batteries)})),
        sunny AS (SELECT *, min({"max(solar_w, 0)" if solar else "0"}, used + 0 * bought) AS solar_to_home FROM reading),
        shared AS (SELECT *, min(bought, used - solar_to_home) AS from_grid, ({cheap}) AS cheap FROM sunny),
        held AS (SELECT *, bought - from_grid AS grid_to_battery,
                        used - solar_to_home - from_grid AS battery_to_home,
                        from_grid * cheap AS cheap_to_home, from_grid * (1 - cheap) AS grid_to_home FROM shared)"""


# Energy in kWh of every flow and every part of the split. The last two are what was cheap of a part, not other parts.
CHEAP_SHARES = {"cheap_to_battery": "grid_to_battery", "cheap_from_battery": "battery_to_home"}
SUMS = ", ".join(f"sum({power} * seconds) / 3600000.0 AS {name}" for name, power in
                 [*FLOWS.items(), *zip(SPLIT, SPLIT), *((name, f"{part} * cheap") for name, part in CHEAP_SHARES.items())])


def day(conn, start, end, now, periods=(), known=None, selling=()):
    """Average power of every minute, plus the totals, between two moments.

    periods and selling are the prices of that day, from price_periods(). known: see has_solar().
    """
    cheap, solar = cheap_times(periods), has_solar(conn, start, end, now, known)
    points = [dict(r) for r in conn.execute(f"""{_split(devices(conn, start, end), cheap, solar)}
        SELECT :start + (ts - :start) / {BUCKET} * {BUCKET} AS ts,
               avg(used) AS home_w, avg(grid_w) AS grid_w, avg(solar_w) AS solar_w,
               avg(battery_w) AS battery_w, avg(max(battery_w, 0)) AS charging_w, avg(soc_pct) AS soc_pct, sum(seconds) AS seconds,
               {", ".join(f"avg({part}) AS {part}" for part in SPLIT)}
        FROM held GROUP BY (ts - :start) / {BUCKET} ORDER BY 1""",
        {"start": start, "end": end, "now": max(now, start)})]
    return {"points": points, "cheap_rate": bool(cheap),
            **totals(conn, start, end, now, periods or [(start, end, None)], cheap, solar, selling)}


def charge_course(conn, start, end, now, count=96):
    """The charge at this many moments of a day, None where there is no reading. Looking up single readings is quick."""
    result = [None] * count
    for device in devices(conn, start, end):
        for i, soc in enumerate(conn.execute(f"""
            WITH RECURSIVE moment(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM moment WHERE i < {int(count) - 1})
            SELECT (SELECT soc_pct FROM system_sample WHERE device_id = :device AND ts >= :start + i * :step
                    AND ts < :start + (i + 1) * :step AND ts <= :now AND soc_pct IS NOT NULL ORDER BY ts LIMIT 1) FROM moment""",
                {"device": device, "start": start, "step": (end - start) / count, "now": now})):
            if soc[0] is not None:
                result[i] = round(soc[0])
    return result


def price_periods(book, start, end, direction="import"):
    """Yield (start, end, Price or None) for every stretch with the same price, in order."""
    def same(a, b):
        return (a and (a.per_kwh, a.label)) == (b and (b.per_kwh, b.label))

    since, price, ts = start, book.at(direction, start), start
    while ts < end:
        following = min(ts + PRICE_STEP, end)
        new = book.at(direction, following)
        if not same(price, new):
            low, high = ts, following
            while high - low > 1:
                middle = (low + high) // 2
                low, high = (middle, high) if same(price, book.at(direction, middle)) else (low, middle)
            if high < end:
                yield since, high, price
                since, price = high, new
        ts = following
    yield since, end, price


def _with_selling(periods, selling):
    """[(end, buying price, selling price)] for every stretch in which neither changes."""
    def at(prices, end):
        return next((price for since, until, price in prices if since < end <= until), None)

    ends = sorted({until for _, until, _ in (*periods, *selling) if until <= periods[-1][1]})
    return [(end, at(periods, end), at(selling, end)) for end in ends]


def _place(ends):
    """SQL for which of these periods a reading is in, by the moments on which they end."""
    return " ".join(["CASE WHEN ts < :start THEN 0", *(f"WHEN ts < {int(until)} THEN {i}" for i, until in enumerate(ends[:-1])),
                     f"ELSE {len(ends) - 1} END"])


def _setting(conn, batteries, key, start, end):
    """SQL for the value of a setting at each reading, or None if one of these batteries never told it."""
    cases = []
    for device in batteries:
        values = _values(conn, device, key, start, end)
        if values[0][1] is None:
            return None
        cases += [f"WHEN device_id = {int(device)} AND ts >= {int(since)} THEN {float(value)}" for since, value in reversed(values)]
    return f"CASE {' '.join(cases)} END" if cases else None


def totals(conn, start, end, now, periods, cheap=(), solar=False, selling=()):
    """Energy between two moments, and what the part bought from the grid cost.

    periods comes from price_periods(), or is a single stretch with no price, and selling is the same for what is sent to
    the grid. cheap is cheap_times() of the whole day, also of a day that is not over yet.

    "battery" is what savings() needs. Without the battery, the grid would have supplied or taken grid_w - battery_w.

    "empty_seconds" is how long the battery had nothing left to give while the home needed the grid, without the time at the
    cheapest price. None if the lowest charge allowed is not known. The backup reserve also counts as empty, unless the
    battery supplied power below it on this day: then it is not kept, and a battery that waits there is not empty.
    """
    batteries = devices(conn, start, end)
    lowest, reserve = (_setting(conn, batteries, key, start, end) for key in ("soc_min_pct", "backup_reserve_pct"))
    short = f"abs(battery_w) <= {IDLE_W} AND grid_to_home > {EMPTY_GRID_W}"  # the part at the cheapest price is not in this
    stretch = _with_selling(periods, selling)
    # Each reading belongs to the period it was taken in, so the parts add up to the day's total
    index = _place([until for until, _, _ in stretch])
    rows = conn.execute(f"""{_split(batteries, cheap, solar)}
        SELECT {index} AS period, {SUMS}, min(soc_pct) AS low, max(soc_pct) AS high,
               sum(CASE WHEN used + grid_w + battery_w IS NOT NULL THEN seconds END) AS recorded,
               sum(CASE WHEN battery_w < -{IDLE_W} THEN seconds END) AS supplying,
               sum(CASE WHEN {short} AND soc_pct <= {lowest or "NULL"} THEN seconds END) AS at_lowest,
               sum(CASE WHEN {short} AND soc_pct <= max({lowest or "NULL"}, {reserve or 0}) THEN seconds END) AS at_reserve,
               sum(CASE WHEN soc_pct < {reserve or 0} - 1 AND battery_w < -{IDLE_W} THEN seconds END) AS below_reserve,
               sum((max(grid_w - battery_w, 0) - max(grid_w, 0)) * seconds) / 3600000.0 AS not_bought,
               sum((max(battery_w - grid_w, 0) - max(-grid_w, 0)) * seconds) / 3600000.0 AS not_sold,
               sum(CASE WHEN abs(step) <= {SAVING_STEP_PCT} THEN step END) AS rise_pct
        FROM held GROUP BY 1""", {"start": start, "end": end, "now": max(now, start)}).fetchall()
    flows = dict.fromkeys([*FLOWS, *SPLIT, *CHEAP_SHARES], 0)
    costs, unpriced = dict.fromkeys([*BOUGHT, "cheap_to_battery"], 0), 0
    battery = {"saved": 0, "saved_cheap": 0, "charged_kwh": 0, "charging_cost": 0, "rise_pct": 0, "unpriced_kwh": 0,
               "lowest_price": min((price.per_kwh for _, price, _ in stretch if price), default=None), "cheap": bool(cheap)}
    for row in rows:
        until, price, sold_at = stretch[row["period"]]
        for name in flows:
            flows[name] += row[name] or 0
        if price:
            for name in costs:
                costs[name] += (row[name] or 0) * price.per_kwh
            earned = sold_at.per_kwh if sold_at else 0  # nobody pays for it if there is no such price
            charged, bought = row["battery_charge"] or 0, row["grid_to_battery"] or 0
            saved = (row["not_bought"] or 0) * price.per_kwh - (row["not_sold"] or 0) * earned
            battery["saved"] += saved
            if any(since < until <= end_ for since, end_ in cheap):
                battery["saved_cheap"] += saved
            battery["charged_kwh"] += charged
            battery["charging_cost"] += bought * price.per_kwh + max(charged - bought, 0) * earned
            battery["rise_pct"] += row["rise_pct"] or 0
        else:  # an unknown price is not zero
            unpriced += row["grid_import"] or 0
            battery["unpriced_kwh"] += (row["battery_charge"] or 0) + (row["battery_supply"] or 0)
    if not solar:
        flows["solar"] = 0  # stray readings, which would add up over a year
    kept = sum(row["below_reserve"] or 0 for row in rows) < RESERVE_BROKEN
    parts = stretches(conn, start, end, now)
    battery["capacity_wh"] = parts[-1].capacity if parts else None
    return {
        "has_solar": solar, "flows": flows, "costs": costs, "cost": sum(costs[name] for name in BOUGHT), "unpriced_kwh": unpriced,
        "stored_kwh": stored(parts), "battery": battery, "cheap_rate": bool(cheap), "sells": any(price for _, _, price in stretch),
        "recorded_seconds": sum(row["recorded"] or 0 for row in rows),
        "supplying_seconds": sum(row["supplying"] or 0 for row in rows),
        "empty_seconds": sum(row["at_reserve" if kept else "at_lowest"] or 0 for row in rows) if lowest else None,
        "elapsed_seconds": max(0, min(now, end) - start),
        "low_pct": min((row["low"] for row in rows if row["low"] is not None), default=None),
        "high_pct": max((row["high"] for row in rows if row["high"] is not None), default=None),
    }


def charging_price(battery):
    """What a kWh in the battery cost on average on this day, or None if hardly any was charged."""
    if battery["charged_kwh"] < SAVING_KWH:
        return None
    return max(battery["charging_cost"] / battery["charged_kwh"], 0)


def savings(battery, price):
    """What the battery saved: the cost of the same home use without it, minus the cost with it.

    What was charged but not used yet counts at what it cost, or every day would begin with a loss. That goes by how far the
    charge changed while it was recorded, so a night that was not recorded does not look like free charging. price comes from
    charging_price() of this day or the last one before it with an answer. If there is none, charging was never recorded, and
    probably happened at the lowest price.
    """
    if price is None:
        price = max(battery["lowest_price"] or 0, 0)
    kept = battery["rise_pct"] / 100 * (battery["capacity_wh"] or 0) / 1000 * price
    # The part at the lowest price is mostly what charging cost, so less than nothing. What is still in the battery was charged then.
    return {"saved": battery["saved"] + kept, "saved_cheap": battery["saved_cheap"] + kept if battery["cheap"] else 0, "saved_kept": kept, "saved_unpriced_kwh": battery["unpriced_kwh"], "stored_price": price}


def stored_value(stored_kwh, price):
    """What the change of the charge from the start to the end is worth, or None if it is not known."""
    before, after = stored_kwh
    return None if before is None or after is None else (after - before) * price


# Some time in which the charge only changed by charging, supplying and losses. capacity is None if it is not known.
Stretch = namedtuple("Stretch", "device capacity first last first_pct last_pct")


def _values(conn, device_id, key, start, end):
    """What was measured from the start on, and each time it became another: [(moment, value or None)]."""
    query = ("SELECT ts, value FROM measurement WHERE device_id = ? AND metric_id = "
             "(SELECT id FROM metric WHERE key = ?) AND ts > ? ")
    value = latest_value(conn, device_id, key, start)
    if value is None:  # it can come later than the first readings
        first = conn.execute(query + "ORDER BY ts LIMIT 1", (device_id, key, start)).fetchone()
        value = first and first["value"]
    result = [(start, value)]
    for row in conn.execute(query + "AND ts < ? ORDER BY ts", (device_id, key, start, end)):
        if row["value"] != result[-1][1]:
            result.append((row["ts"], row["value"]))
    return result


def stretches(conn, start, end, now):
    """The charge at the start and end of every stretch in this time, for stored().

    More capacity means another module, which came with a charge of its own.
    """
    end = min(end, now + 1)
    batteries, result = devices(conn, start, end), []
    query = "SELECT ts, soc_pct FROM system_sample WHERE device_id = ? AND ts >= ? AND ts < ? AND soc_pct IS NOT NULL ORDER BY ts "
    for device in batteries:
        capacities = _values(conn, device, "capacity_wh", start, end)
        for i, (since, capacity) in enumerate(capacities):
            until = capacities[i + 1][0] if i + 1 < len(capacities) else end
            last = conn.execute("SELECT max(ts) FROM system_sample WHERE device_id = ? AND ts >= ? AND ts < ?",
                                (device, since, until)).fetchone()[0]
            if last is None:
                continue
            # Another module can break the connection, and then the capacity is only read long after, or on another day
            after = conn.execute("SELECT value FROM measurement WHERE device_id = ? AND metric_id = (SELECT id FROM metric "
                                 "WHERE key = 'capacity_wh') AND ts > ? ORDER BY ts LIMIT 1", (device, last)).fetchone()
            if after and after["value"] != capacity:
                until = last - CAPACITY_LAG
            during = device, since, until
            if len(batteries) == 1:
                rows = [row for order in ("ASC", "DESC") for row in conn.execute(query + order + " LIMIT 1", during)]
                parts = [rows] if rows else []
            else:  # another one can have taken over in every gap
                parts = []
                for row in conn.execute(query, during):
                    if not parts or row["ts"] - parts[-1][-1]["ts"] > TAKEOVER:
                        parts.append([row])
                    parts[-1][1:] = [row]
            result += [Stretch(device, capacity, a["ts"], b["ts"], a["soc_pct"], b["soc_pct"]) for a, b in parts]
    return result


def stored(parts):
    """What was in the battery before and after these stretches, in kWh, each None if not known.

    With what went in and came out, this tells how much was lost. If the battery was replaced or got another module, both
    are sums: what was left in an old one was not lost, and what a new one came with did not come from the grid. If the
    same battery was just not recorded for a while, what happened then does count.
    """
    capacities, complete = {}, []
    for part in sorted(parts, key=lambda part: part.first, reverse=True):
        capacities[part.device] = part.capacity or capacities.get(part.device)
        complete.append(part._replace(capacity=capacities[part.device]))
    if not parts or None in [part.capacity for part in complete]:
        return [None, None]
    joined, latest = [], {}
    for part in reversed(complete):
        i = latest.get(part.device)
        before = None if i is None else joined[i]
        if before and before.capacity == part.capacity and (part.first - before.last <= TAKEOVER or not any(
                joined[other].last > before.last for device, other in latest.items() if device != part.device)):
            joined[i] = before._replace(last=part.last, last_pct=part.last_pct)
        else:
            latest[part.device] = len(joined)
            joined.append(part)
    return [sum(getattr(part, end) * part.capacity for part in joined) / 100000 for end in ("first_pct", "last_pct")]


def _power(conn, device_id, since, now):
    """Average battery power for each of the last minutes, newest first: [(first ts, watts)]."""
    return [(r["ts"], r["w"]) for r in conn.execute(
        "SELECT min(ts) AS ts, avg(battery_w) AS w FROM system_sample WHERE device_id = ? AND ts > ? AND ts <= ? "
        "AND battery_w IS NOT NULL GROUP BY (? - ts) / 60 ORDER BY 1 DESC", (device_id, since, now, now))]


def _counter_rate(conn, device_id, key, since, now, most):
    """Average watts according to a lifetime energy counter, or None if there is too little to go on.

    The counter includes losses, and carries on during gaps in the recording. It can jump, backwards
    and forwards again, so steps that go down or need more than `most` watts are left out.
    """
    rows = conn.execute("SELECT ts, value FROM measurement WHERE device_id = ? AND metric_id = "
                        "(SELECT id FROM metric WHERE key = ?) AND ts >= ? AND ts <= ? ORDER BY ts",
                        (device_id, key, since, now)).fetchall()
    joules = seconds = 0
    for before, after in zip(rows, rows[1:]):
        step, rise = after["ts"] - before["ts"], (after["value"] - before["value"]) * 3600000
        if 0 <= rise <= most * step:
            joules += rise
            seconds += step
    return joules / seconds if seconds >= ENOUGH else None


def _plausible(watts):
    return max(watts) * 1.5 + 500


def _losses(conn, device_id, key, sign, now, history):
    """For each recent half-hour, how many more watts the counter shows than battery_w, and battery_w itself."""
    found = []
    for i in range(1, history // WINDOW + 1):
        start = now - i * WINDOW
        watts = [sign * w for _, w in _power(conn, device_id, start, start + WINDOW)]
        if len(watts) < 25 or min(watts) < IDLE_W:
            continue  # not doing the same thing throughout, or not all recorded
        rate = _counter_rate(conn, device_id, key, start, start + WINDOW, _plausible(watts))
        if rate:
            usual = sum(watts) / len(watts)
            found.append((rate - usual, usual))
    return found


def _loss(conn, device_id, key, sign, now):
    """The usual loss in watts. None if unknown."""
    found = sorted(loss for loss, _ in _losses(conn, device_id, key, sign, now, LOSS_HISTORY))
    return found[len(found) // 2] if len(found) >= 2 else None


def running_power_in(conn, start, end, now):
    """running_power() for a past time: by the last battery there was, in the last days that it was used."""
    batteries = devices(conn, start, min(end, now + 1))
    if not batteries:
        return None
    last = conn.execute("SELECT max(ts) FROM system_sample WHERE device_id = ? AND ts <= ?", (batteries[-1], now)).fetchone()[0]
    return running_power(conn, batteries[-1], last)


def running_power(conn, device_id, now):
    """The watts the battery needs itself while it supplies the home, however little that is. None if unknown.

    The loss grows with the output, so a line through the half-hours shows what would be left without any.
    If there are too few for that, or all are much the same, the lowest losses have to do, which is a little
    too much. Not the very lowest, because the counter is too coarse for a single half-hour.
    """
    now = now // WINDOW * WINDOW  # the same half-hours, and so the same answer, until the next one is over
    found = _losses(conn, device_id, "battery_discharge_kwh", -1, now, RUNNING_HISTORY)
    if len(found) < RUNNING_ENOUGH:
        return None
    result = sorted(loss for loss, _ in found)[len(found) // 10]
    outputs = [watts for _, watts in found]
    if len(found) >= RUNNING_LINE and max(outputs) >= 2 * min(outputs):
        slope, constant = statistics.linear_regression(outputs, [loss for loss, _ in found])
        result = min(result, constant)
    return max(result, 0)


def _ignores_reserve(conn, device_id, reserve, now):
    """Whether the battery was recently somewhere a working reserve would not have let it go."""
    changed = 0  # when the reserve was set to what it is now; what happened before that says nothing
    for ts, value in conn.execute("SELECT ts, value FROM measurement WHERE device_id = ? AND metric_id = (SELECT id FROM "
                                  "metric WHERE key = 'backup_reserve_pct') AND ts <= ? ORDER BY ts DESC", (device_id, now)):
        if value != reserve or ts < now - RESERVE_HISTORY:
            break
        changed = ts
    enough = 12  # not just one odd reading
    return conn.execute("SELECT count(*) FROM (SELECT 1 FROM system_sample WHERE device_id = ? AND ts > ? "
                        # Supplying power below the reserve, or sitting nearly empty. A new battery can
                        # arrive a little below its reserve, so just being under it proves nothing.
                        "AND ts <= ? AND (soc_pct < ? AND battery_w < ? OR soc_pct < ? AND battery_w <= ?) LIMIT ?)",
                        (device_id, max(changed - 1, now - RESERVE_HISTORY), now, reserve, -IDLE_W,
                         reserve / 2, IDLE_W, enough)
                        ).fetchone()[0] >= enough


def _charge_limits(conn, device_id, now):
    """The lowest and highest charge allowed, the backup reserve, and where the battery really stops."""
    def value(key, default):
        found = latest_value(conn, device_id, key, now)
        return default if found is None else found

    low, high, reserve = value("soc_min_pct", 0), value("soc_max_pct", 100), value("backup_reserve_pct", 0)
    on = reserve > low and not _ignores_reserve(conn, device_id, reserve, now)
    return low, high, reserve, reserve if on else low


def most_output(conn, device_id, now):
    """The most the battery says it can supply, in watts, or None if it never told.

    When it is empty or being charged it says 0 or 1, and one reading can be odd, so the middle one of what it said in the last
    days counts, without those.
    """
    found = [row["value"] for row in conn.execute(
        "SELECT value FROM measurement WHERE device_id = ? AND metric_id = (SELECT id FROM metric WHERE key = 'max_output_w') "
        "AND ts > ? AND ts <= ? AND value > ? ORDER BY value", (device_id, now - LIMIT_HISTORY, now, NO_OUTPUT_W))]
    last = latest_value(conn, device_id, "max_output_w", now) or 0  # from before, if it told nothing in these days
    return found[len(found) // 2] if found else last if last > NO_OUTPUT_W else None


def output_limit(conn, device_id, now):
    """The most the battery supplies, in watts, or None if there is nothing to go on.

    No register gives the limit in force: a battery sold for plugging in can be limited well below
    what max_output_w says. So see what it supplied whenever the grid had to help.
    """
    floor = _charge_limits(conn, device_id, now)[3]
    rows = conn.execute("""
        SELECT ts, -battery_w AS watts FROM (
            SELECT ts, battery_w, soc_pct, min(coalesce(grid_w, 0)) OVER latest AS grid_w,
                   max(coalesce(battery_w, 0)) OVER latest AS least_w, count(*) OVER latest AS readings,
                   min(ts) OVER latest AS since
            FROM system_sample WHERE device_id = ? AND ts > ? AND ts <= ?
            WINDOW latest AS (ORDER BY ts ROWS ? PRECEDING))
        WHERE readings = ? AND ts - since <= ? AND grid_w > ? AND least_w < ? AND soc_pct > ?
        ORDER BY ts DESC LIMIT ?""", (device_id, now - LIMIT_HISTORY, now, LIMIT_ROW - 1, LIMIT_ROW,
                                      LIMIT_ROW * MAX_HOLD, LIMIT_GRID_W, -IDLE_W, floor + LIMIT_CHARGE_PCT,
                                      LIMIT_LATEST)).fetchall()
    if len(rows) < LIMIT_ENOUGH:
        return most_output(conn, device_id, now)
    limit = sorted(row["watts"] for row in rows)[int(len(rows) * 0.9)]
    # It may have supplied more since, without needing the grid's help
    more = conn.execute("SELECT max(w) FROM (SELECT avg(-battery_w) AS w FROM system_sample WHERE device_id = ? "
                        "AND ts > ? AND ts <= ? GROUP BY ts / 60 HAVING count(*) > 2)",
                        (device_id, rows[0]["ts"], now)).fetchone()[0]
    return max(limit, more or 0)


def typical_day(conn, device_id, now, zone_name):
    """What the battery would usually have to supply at each time of day, from the last days' home use.

    Going by home use rather than by what the battery did, evenings count even if it was empty by then. That is also why
    readings of an earlier battery count.
    This reads several days of samples but only changes every half-hour, so callers should keep it.
    """
    limit = output_limit(conn, device_id, now)
    solar = has_solar(conn, now, now, now)
    need = f"max({home_use(solar)} - {'max(solar_w, 0)' if solar else '0'}, 0)"
    if limit:  # for each reading, because a kettle needs more than the limit but its half-hour does not
        need = f"min({need}, {float(limit)})"
    zone = ZoneInfo(zone_name) if zone_name else None
    current = now // SLOT * SLOT
    first = current - TYPICAL_DAYS * 86400
    batteries = ", ".join(map(str, devices(conn, first, current)))
    use = {}
    for slot, watts, minutes in conn.execute(
            f"SELECT ts / {SLOT} * {SLOT}, avg({need}), count(DISTINCT ts / 60) FROM system_sample "
            f"WHERE device_id IN ({batteries}) AND ts >= ? AND ts < ? AND {need} IS NOT NULL GROUP BY 1", (first, current)):
        if minutes >= SLOT_MINUTES:
            local = datetime.fromtimestamp(slot, zone)
            use.setdefault((local.hour, local.minute), {})[local.date()] = watts
    return {"use": use, "zone": zone, "limit_w": limit, "loss_w": _loss(conn, device_id, "battery_discharge_kwh", -1, now)}


def _usual(typical, slot):
    """The watts of this half-hour on a typical day, and the days they are from. None if it is not known.

    One that was never recorded is taken to be between those around it. With more missing that would be a guess.
    """
    def recorded(ts):
        local = datetime.fromtimestamp(ts, typical["zone"])
        return typical["use"].get((local.hour, local.minute))

    found = [recorded(slot)] if recorded(slot) else [recorded(slot - SLOT), recorded(slot + SLOT)]
    if not all(found):
        return None
    return sum(sum(days.values()) / len(days) for days in found) / len(found), set().union(*found)


def _typical_end(typical, joules, now, stop):
    """When this much energy is used up if the coming hours are typical: (moment, days it is based on).

    The moment is `stop` if it lasts until then. None if a half-hour on the way is not known.
    """
    ts, days = now, set()
    while ts < stop:
        slot = ts // SLOT * SLOT
        usual = _usual(typical, slot)
        if not usual:
            return None
        watts = usual[0] + typical["loss_w"]
        days |= usual[1]
        until = min(slot + SLOT, stop)
        if watts > 0 and watts * (until - ts) >= joules:
            return ts + joules / watts, days
        joules -= max(watts, 0) * (until - ts)
        ts = until
    return stop, days


def _next_cheaper(book, now):
    """The next time grid electricity gets cheaper: (moment, new price, whether it is the lowest soon).

    Cheaper than now, that is: the end of an evening peak does not count in the afternoon before it.
    While the price is at its lowest, the next time it is that low again counts.
    """
    periods = list(price_periods(book, now, now + LOOK_AHEAD))
    lowest = min((p.per_kwh for _, _, p in periods if p), default=None)
    current = periods[0][2]
    for (_, _, before), (start, _, after) in zip(periods, periods[1:]):
        if before and after and after.per_kwh < before.per_kwh and (
                after.per_kwh == lowest or current and after.per_kwh < current.per_kwh):
            return start, after, after.per_kwh == lowest
    return None


def _against_price(book, cheaper, at):
    """How running out at this moment compares with the next time grid electricity gets cheaper."""
    start, after, cheapest = cheaper
    result = {"cheaper_from": start, "cheapest": cheapest}
    if at >= start:
        return {"when": "lasts", **result}
    then = book.at("import", int(at))
    if then and then.per_kwh <= after.per_kwh:
        return {"when": "already_cheap", **result}
    return {"when": "before", "seconds": start - at, **result}


def forecast(conn, device_id, now, book=None, typical=None):
    """What the battery is doing at the moment of its latest reading and, if that can be worked out,
    when it will be empty or full. None if there is no reading in the minute before `now`.

    With typical_day(), there is a second answer that does not assume the last half-hour will go on.
    """
    row = conn.execute("SELECT soc_pct FROM system_sample WHERE device_id = ? AND ts > ? AND ts <= ? "
                       "AND soc_pct IS NOT NULL ORDER BY ts DESC LIMIT 1", (device_id, now - 60, now)).fetchone()
    minutes = _power(conn, device_id, now - WINDOW, now)
    if row is None or not minutes or minutes[0][0] <= now - 60:
        return None
    soc, capacity = row["soc_pct"], latest_value(conn, device_id, "capacity_wh", now)
    low, high, reserve, floor = _charge_limits(conn, device_id, now)

    def doing(watts):
        return "charging" if watts > IDLE_W else "discharging" if watts < -IDLE_W else "idle"

    state = doing(minutes[0][1])
    result = {"soc_pct": soc, "floor_pct": floor, "reserve": floor > low, "at": None,
              "reserve_ignored_pct": reserve if reserve > low and floor == low else None}
    if state == "idle":
        full, empty, held = soc >= high, soc <= low, floor > low and soc <= floor
        if (empty or held) and not full:
            cheaper = _next_cheaper(book, now) if book else None
            result["price"] = cheaper and _against_price(book, cheaper, now)
        return {**result, "state": "full" if full else "empty" if empty else "reserve" if held else "idle"}
    if state == "discharging" and soc < floor:
        floor = low  # it is going below the reserve right now
        result |= {"floor_pct": floor, "reserve": False, "reserve_ignored_pct": reserve}

    same = []
    for ts, watts in minutes:
        if doing(watts) != state:
            if len(same) > 1:
                same.pop()  # the change came part of the way through this minute
            break
        same.append((ts, abs(watts)))
    since = same[-1][0]
    key, sign = ("battery_charge_kwh", 1) if state == "charging" else ("battery_discharge_kwh", -1)
    watts = [w for _, w in same]
    rate, source = _counter_rate(conn, device_id, key, since, now, _plausible(watts)), "counter"
    if rate is None and len(watts) >= ENOUGH_MINUTES:
        loss = _loss(conn, device_id, key, sign, now)
        rate, source = None if loss is None else sum(watts) / len(watts) + loss, "power"
    result |= {"state": state, "target_pct": high if state == "charging" else floor}
    if not capacity:
        return result

    def lasting(percent, rate):
        return max(percent, 0) / 100 * capacity * 3600 / rate

    cheaper = _next_cheaper(book, now) if book and state == "discharging" else None
    if state == "discharging" and typical and typical["loss_w"] is not None:
        end = _typical_end(typical, max(soc - floor, 0) / 100 * capacity * 3600, now,
                           cheaper[0] if cheaper else now + HORIZON)
        if end:
            at, days = end
            yesterday = datetime.fromtimestamp(now, typical["zone"]).date() - timedelta(days=1)
            result["typical"] = {"at": round(at), "days": len(days), "yesterday": days == {yesterday},
                                 "price": cheaper and _against_price(book, cheaper, at)}
    if not rate or rate <= 0:
        return result

    if state == "charging":
        seconds = lasting(min(high, TAPER_FROM) - soc, rate)
        slow = max(high - max(soc, TAPER_FROM), 0)
        seconds += max(lasting(slow, rate), slow * TAPER_SECONDS)
    else:
        seconds = lasting(soc - floor, rate)
    at = now + seconds
    result |= {"at": round(at), "rate_w": round(rate), "rate_from": source,
               "minutes": max(1, round((now - since) / 60))}
    if state == "discharging":
        if floor > low:
            result["at_without_reserve"] = round(now + lasting(soc - low, rate))
        result["price"] = cheaper and _against_price(book, cheaper, at)
    return result
