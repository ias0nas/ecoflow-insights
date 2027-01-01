"""What the battery would have saved with another module, or with a higher output limit.

The recorded days are gone through again, once with the battery as it is and once with each change, by the same rules. Only
the difference between the two is used, so what the rules get wrong mostly cancels out. How far the battery as it is comes
from what really happened is told as well, because a difference that is not much larger than that says nothing.
"""
from collections import namedtuple

from . import history

STEP = 300             # seconds. The home's use above a limit is added up per reading, so a kettle is not lost in a step
TOP_PCT = 5            # this close to full, a battery charges more slowly, and a larger one would not do that yet
CHARGE_SHARE = 0.9     # this much of the charging has to be at the cheapest price, or it is not known when more would be charged
CALIBRATE_KWH = 5      # with less than this in and out, the losses are not known
PER_WATT = 1.07        # what leaves the battery for each watt it supplies. Measured on one battery, below 800 W. A fixed loss alone would
                       # make a higher limit look better than it is, because then nothing is lost by supplying more at once
AT_LIMIT = 600         # seconds on a day at the limit of now, or at another one, after which that is certain
NO_LIMIT = 1e6         # watts, for a battery of which no limit is known
SAME_CAPACITY = 0.02   # a battery slowly holds less. More than this is another module, or another battery
HIGHER = 1.1           # a limit only counts as one if the battery could supply this many times as much

Step = namedtuple("Step", "period slot seconds need below more late charged charging supplied supplying bought ts soc")
Day = namedtuple("Day", "steps prices cheap low high reserve broken usual other")
Battery = namedtuple("Battery", "capacity limit")  # Wh, and "below" or "more": which of the two limits


def _charges(step):
    """Whether it was charging. An empty battery takes a few watts too, and a larger one would supply the home at that time."""
    return step.charging and step.charged > step.supplied


def options(conn, device_id, limit, now):
    """What can be changed about this battery: {"module_wh", "limit_w", "most_w"}, each None if it is not known or not possible."""
    def value(key):
        return history.latest_value(conn, device_id, key, now)

    capacity, most = value("capacity_wh"), history.most_output(conn, device_id, now)
    limited = bool(limit and most and most >= HIGHER * limit)
    return {"module_wh": capacity / max(value("packs_online") or 1, 1) if capacity else None,
            # Both move by a few watts. Each other one would mean adding up every day again.
            "limit_w": round(limit / 50) * 50 if limited else None, "most_w": round(most / 50) * 50 if limited else None}


def read_day(conn, device_id, start, end, now, periods, cheap, limit, most):
    """Everything about one day that replay() needs, or None if this battery was not there, or was not the same, all day.

    limit: of the battery as it is, and most: the higher one, each in watts or None if not known.
    """
    limit, most = limit or NO_LIMIT, most or limit or NO_LIMIT
    capacity = history.latest_value(conn, device_id, "capacity_wh", now)
    if not capacity or history.devices(conn, start, end) != [device_id] or any(
            abs((value or 0) - capacity) > SAME_CAPACITY * capacity for _, value in history._values(conn, device_id, "capacity_wh", start, end)):
        return None

    def value(key, default):
        found = history.latest_value(conn, device_id, key, end)
        return default if found is None else found

    low, high, reserve = value("soc_min_pct", 0), value("soc_max_pct", 100), value("backup_reserve_pct", 0)

    def energy(power):
        return f"sum({power} * seconds) / 3600.0"

    steps = [Step(*row) for row in conn.execute(f"""{history._split([device_id], cheap, False)}
        SELECT {history._place([until for _, until, _ in periods])}, (ts - :start) / {STEP}, sum(seconds),
               {energy("used")}, {energy(f"min(used, {float(limit)})")}, {energy(f"min(used, {float(most)})")},
               {energy(f"CASE WHEN battery_w < -{history.IDLE_W} AND used < {float(limit)} THEN bought ELSE 0 END")},
               {energy("max(battery_w, 0)")}, sum(CASE WHEN battery_w > {history.IDLE_W} THEN seconds ELSE 0 END),
               {energy("max(-battery_w, 0)")}, sum(CASE WHEN battery_w < -{history.IDLE_W} THEN seconds ELSE 0 END),
               {energy("bought")}, min(ts), soc_pct
        FROM held WHERE used + bought + battery_w + soc_pct IS NOT NULL GROUP BY 2, 1 ORDER BY 2, 1""",
        {"start": start, "end": end, "now": max(now, start)})]
    # At which limit it was. Only if the grid had to help for several readings in a row, as in output_limit(): a battery is always
    # late by some seconds, and a hob switches on and off all the time.
    usual, other = conn.execute(f"""{history._split([device_id], cheap, False)}
        SELECT sum(CASE WHEN held_back AND most_w >= {-HIGHER * limit} AND least_w <= {-0.9 * limit} THEN seconds ELSE 0 END),
               sum(CASE WHEN battery_w < {-HIGHER * limit} OR held_back AND most_w > {-0.9 * limit} THEN seconds ELSE 0 END)
        FROM (SELECT *, readings = {history.LIMIT_ROW} AND helped > {history.LIMIT_GRID_W} AND least_w < -{history.IDLE_W}
                     AND soc_pct > {max(low, reserve if reserve < high else 0) + history.LIMIT_CHARGE_PCT} AS held_back
              FROM (SELECT seconds, battery_w, soc_pct, count(*) OVER latest AS readings, min(battery_w) OVER latest AS most_w,
                           max(battery_w) OVER latest AS least_w, min(grid_w) OVER latest AS helped FROM held
                    WINDOW latest AS (ORDER BY ts ROWS {history.LIMIT_ROW - 1} PRECEDING)))""",
        {"start": start, "end": end, "now": max(now, start)}).fetchone()
    below = sum(step.supplying for step in steps if step.soc < reserve - 1)
    prices = [price and price.per_kwh for _, _, price in periods]
    return Day(steps, prices, [any(a <= since < b for a, b in cheap) for since, _, _ in periods],
               low, high, reserve, below >= history.RESERVE_BROKEN,
               (usual or 0) >= AT_LIMIT, limit < NO_LIMIT and (other or 0) >= AT_LIMIT)


def _losses(days, capacity):
    """(how much of what is charged is stored, the watts that it needs itself while it supplies), or None if that is not known.

    From all days together: what went in and out, against how far the charge went up and down.
    """
    charged = stored = supplied = used = hours = 0
    for day in days:
        for step, after in zip(day.steps, day.steps[1:]):
            change = (after.soc - step.soc) / 100 * capacity
            if _charges(step):
                charged, stored = charged + step.charged, stored + change
            elif step.supplying:
                supplied, used, hours = supplied + step.supplied, used - change, hours + step.supplying / 3600
    if min(charged, supplied) < CALIBRATE_KWH * 1000 or stored <= 0:
        return None
    return min(stored / charged, 1), max((used - PER_WATT * supplied) / hours, 0)


def _through(day, battery, level, power, floor, top, kept, loss):
    """One day with this battery: (what was bought at each price in Wh, the charge at its end, the power of charging)."""
    bought, full = [0] * len(day.prices), False
    for step in day.steps:
        cheap = day.cheap[step.period]
        if not cheap:
            full = False
        if _charges(step) or cheap and not step.supplying:
            if step.soc >= day.high - TOP_PCT:
                full = full or cheap
            elif step.charging >= 0.9 * step.seconds:
                power = step.charged * 3600 / step.charging
            # When the recorded battery was full, a larger one goes on. Before that it does what the recorded one did, which
            # can have begun late, or have been switched off.
            wanted = power * step.seconds / 3600 if full and power else step.charged
            taken = min(wanted, max(top - level, 0) / kept)
            level += taken * kept
            bought[step.period] += step.need + taken
            continue
        # A battery follows the home a few seconds late, so the grid supplies a little of what the battery could have
        wanted = max(getattr(step, battery.limit) - step.late, 0)
        needed = PER_WATT * wanted + loss * step.seconds / 3600
        part = min(1, max(level - floor, 0) / needed) if wanted > 0 else 0
        level -= part * needed
        bought[step.period] += step.need - part * wanted
    return bought, level, power


def replay(days, capacity, changes):
    """Go through these days again. days: [(anything that names it, Day or None)], in order. changes: {name: Battery}.

    Returns (reason, [{"day", "error", and each name}]). Each name is how much less that day would have cost, with "_cheap" behind it
    the part of that at the cheapest price, which is less than nothing if more is charged. error is how
    much more the replay of the battery as it is paid at the higher prices than was really paid. A day that is None is left out, and
    what comes after it begins again with the recorded charge. reason is why nothing can be said, or None.
    """
    # Days from before the limit was changed say nothing about the battery as it is now. But if it was at this limit before, a day at
    # another one was an exception, for example because it was cold, and only that day is left out.
    usual = next((i for i, (_, day) in enumerate(days) if day and day.usual), len(days))
    changed = max((i for i, (_, day) in enumerate(days[:usual]) if day and day.other), default=-1)
    days = [(name, day if i > changed and day and day.steps and not day.other else None) for i, (name, day) in enumerate(days)]
    if any(day for _, day in days) and not any(day and any(day.cheap) for _, day in days):
        return "flat", []
    days = [(name, day if day and any(day.cheap) else None) for name, day in days]  # a flat price before the one there is now
    known = [day for _, day in days if day]
    losses = _losses(known, capacity)
    if losses is None:
        return "few", []
    kept, loss = losses
    charged = sum(step.charged for day in known for step in day.steps)
    if sum(step.charged for day in known for step in day.steps if day.cheap[step.period]) < CHARGE_SHARE * charged:
        return "times", []
    ignored = {day.reserve for day in known if day.broken}  # a reserve that was not kept on one day is switched off
    batteries = {"as it is": Battery(capacity, "below"), **changes}
    levels, powers, result = None, {}, []
    for name, day in days:
        if not day:
            levels = None
            continue
        lowest = max(day.low, 0 if day.reserve in ignored else day.reserve)
        start = day.steps[0].soc / 100 * capacity
        if levels is None:  # the rest of a larger battery is empty then
            levels = {key: start + (battery.capacity - capacity) * lowest / 100 for key, battery in batteries.items()}
            powers = dict.fromkeys(batteries)
        real = sum(step.bought * day.prices[step.period] for step in day.steps if not day.cheap[step.period]) / 1000
        cheapest = max(min(day.prices), 0) / kept
        costs = {}
        for key, battery in batteries.items():
            before = levels[key]
            bought, levels[key], powers[key] = _through(
                day, battery, before, powers[key], lowest / 100 * battery.capacity, day.high / 100 * battery.capacity, kept, loss)
            other = sum(wh * price for wh, price, cheap in zip(bought, day.prices, day.cheap) if not cheap) / 1000
            low = (sum(wh * price for wh, price, cheap in zip(bought, day.prices, day.cheap) if cheap) - (levels[key] - before) * cheapest) / 1000
            costs[key] = other + low, low
            if key == "as it is":
                error = other - real
        whole, low = costs["as it is"]
        result.append({"day": name, "error": error, **{key: whole - costs[key][0] for key in changes},
                       **{f"{key}_cheap": low - costs[key][1] for key in changes}})
    return None, result


def charging_power(days):
    """The usual power of charging in watts, or None."""
    found = sorted(step.charged * 3600 / step.charging for day in days if day for step in day.steps
                   if step.charging >= 0.9 * step.seconds and step.soc < day.high - TOP_PCT)
    return found[len(found) // 2] if found else None
