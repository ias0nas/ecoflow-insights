from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from ecoflow_insights import db, history, household, logger
from ecoflow_insights.web import create_app

NOON = 1768478400  # 15 January 2026, 12:00 UTC
CAPACITY = 5000
CHEAP_NIGHTS = [{"label": "night", "price_per_kwh": 0.1, "from": "23:30", "to": "05:30"},
                {"label": "day", "price_per_kwh": 0.3}]


@pytest.fixture
def device(conn):
    return logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, 0)


def store(conn, device, key, *readings):
    with conn:
        conn.execute("INSERT OR IGNORE INTO metric (key, unit, kind) VALUES (?, '', 'gauge')", (key,))
        metric = conn.execute("SELECT id FROM metric WHERE key = ?", (key,)).fetchone()[0]
        conn.executemany("INSERT OR REPLACE INTO measurement VALUES (?, ?, ?, ?)",
                         [(device, metric, ts, value) for ts, value in readings])


def samples(conn, device, start, end, home=0, grid=0, solar=0, battery=0, soc=50, step=5):
    with conn:
        conn.executemany("INSERT OR REPLACE INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, "
                         "soc_pct) VALUES (?, ?, ?, ?, ?, ?, ?)",
                         [(device, ts, home, grid, solar, battery, soc) for ts in range(start, end + 1, step)])


def battery(conn, device, low=10, high=100, reserve=0):
    store(conn, device, "capacity_wh", (0, CAPACITY))
    store(conn, device, "soc_min_pct", (0, low))
    store(conn, device, "soc_max_pct", (0, high))
    store(conn, device, "backup_reserve_pct", (0, reserve))


def run(conn, device, start, end, watts, counted, soc=50):
    """The battery at a steady power, while its counter says something else because of losses."""
    samples(conn, device, start, end, home=max(-watts, 0), grid=max(watts, 0), battery=watts, soc=soc)
    store(conn, device, "battery_charge_kwh" if watts > 0 else "battery_discharge_kwh",
          *((ts, 20 + (ts - NOON) * counted / 3600000) for ts in range(start, end + 1, 60)))


def panels(conn, device):
    """Two hours of solar power the day before."""
    start = NOON - 86400
    samples(conn, device, start, start + 7200, solar=1000)
    store(conn, device, "solar_kwh", *((start + s, 40 + s / 3600) for s in range(0, 7201, 60)))


def tariff(conn, rates=CHEAP_NIGHTS, **more):
    household.save(conn, {"home": {"timezone": "UTC", "currency": "EUR"}, "tariff": [
        {"key": "t", "direction": "import", "valid_from": "2020-01-01", "rate": rates, **more}]})
    return household.PriceBook(conn)


def test_running_out_counts_losses(conn, device):
    battery(conn, device)
    run(conn, device, NOON - 3600, NOON, -150, 200)
    result = history.forecast(conn, device, NOON)
    assert result["state"] == "discharging" and result["rate_from"] == "counter" and result["minutes"] == 30
    assert result["rate_w"] == 200
    assert result["at"] == pytest.approx(NOON + 0.4 * CAPACITY / 200 * 3600, abs=60)  # down to the 10% minimum


def test_only_the_time_since_discharging_began_counts(conn, device):
    battery(conn, device)
    samples(conn, device, NOON - 3600, NOON - 905, battery=0)
    store(conn, device, "battery_discharge_kwh", (NOON - 3600, 19))
    run(conn, device, NOON - 900, NOON, -150, 200)
    result = history.forecast(conn, device, NOON)
    assert result["rate_w"] == 200 and result["minutes"] == 15


@pytest.mark.parametrize("jump", [-3, 3])
def test_counter_jumps_are_left_out(conn, device, jump):
    battery(conn, device)
    run(conn, device, NOON - 1800, NOON, -150, 200)
    with conn:  # it goes wrong for ten minutes, then comes back
        conn.execute("UPDATE measurement SET value = value + ? WHERE ts BETWEEN ? AND ? AND metric_id = "
                     "(SELECT id FROM metric WHERE key = 'battery_discharge_kwh')", (jump, NOON - 1200, NOON - 600))
    assert history.forecast(conn, device, NOON)["rate_w"] == 200


def test_without_enough_counter_readings_recent_losses_are_added(conn, device):
    battery(conn, device)
    run(conn, device, NOON - 6 * 3600, NOON - 7200, -100, 160, soc=60)
    samples(conn, device, NOON - 7195, NOON - 305, battery=0)
    samples(conn, device, NOON - 300, NOON, battery=-200)
    result = history.forecast(conn, device, NOON)
    assert result["rate_from"] == "power" and result["rate_w"] == pytest.approx(260, abs=2)


def test_nothing_is_said_without_enough_data(conn, device):
    assert history.forecast(conn, device, NOON) is None
    battery(conn, device)
    samples(conn, device, NOON - 300, NOON, battery=-200)
    result = history.forecast(conn, device, NOON)
    assert result["state"] == "discharging" and result["at"] is None
    assert history.forecast(conn, device, NOON + 120) is None  # the readings are old by then


def test_the_reserve_counts_as_on_until_the_battery_goes_below_it(conn, device):
    battery(conn, device, reserve=30)
    run(conn, device, NOON - 3600, NOON, -150, 200)
    result = history.forecast(conn, device, NOON)
    assert result["floor_pct"] == 30 and result["reserve"]
    assert result["at"] == pytest.approx(NOON + 0.2 * CAPACITY / 200 * 3600, abs=60)
    assert result["at_without_reserve"] == pytest.approx(NOON + 0.4 * CAPACITY / 200 * 3600, abs=60)

    samples(conn, device, NOON - 90000, NOON - 89000, battery=-100, soc=20)
    assert history.forecast(conn, device, NOON)["floor_pct"] == 10

    store(conn, device, "backup_reserve_pct", (0, 5), (NOON - 50000, 30))  # set since then, so that says nothing
    assert history.forecast(conn, device, NOON)["floor_pct"] == 30


@pytest.mark.parametrize("soc, in_force", [(3, False), (32, True)])
def test_a_nearly_empty_battery_shows_the_reserve_is_off(conn, device, soc, in_force):
    battery(conn, device, low=1, reserve=40)
    samples(conn, device, NOON - 40000, NOON - 39000, battery=4, soc=soc)  # waiting to charge
    run(conn, device, NOON - 3600, NOON, -150, 200, soc=80)
    result = history.forecast(conn, device, NOON)
    assert result["reserve"] is in_force and result["floor_pct"] == (40 if in_force else 1)


def test_a_reserve_that_is_ignored_is_mentioned(conn, device):
    battery(conn, device, low=1, reserve=40)
    run(conn, device, NOON - 3600, NOON, -150, 200, soc=80)
    assert history.forecast(conn, device, NOON)["reserve_ignored_pct"] is None
    run(conn, device, NOON - 3600, NOON, -150, 200, soc=30)
    result = history.forecast(conn, device, NOON)
    assert result["reserve_ignored_pct"] == 40 and result["floor_pct"] == 1


EVENING = NOON + 5 * 3600
QUIET, BUSY = 200, 600


def home_use(ts):
    """A made-up home: 200 W, but 600 W from 17:00 to 23:00."""
    return BUSY if 17 <= ts % 86400 / 3600 < 23 else QUIET


def record_days(conn, device, days, until, empty_from=24, solar=lambda ts: 0):
    """Days of made-up readings. The battery supplies the home, with 50 W of losses, but is empty from some hour."""
    kwh, rows, counter = 0, [], []
    for ts in range(until - days * 86400, until + 1, 15):
        use, sun = home_use(ts), solar(ts)
        need = max(use - sun, 0)
        supply = need if ts % 86400 / 3600 < empty_from or ts > until - 3600 else 0
        rows.append((device, ts, use, use - sun - supply, sun, -supply, 50))
        kwh += (supply + 50) * 15 / 3600000 if supply else 0
        if ts % 60 == 0:
            counter.append((ts, kwh))
    with conn:
        conn.executemany("INSERT OR REPLACE INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, "
                         "soc_pct) VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
    store(conn, device, "battery_discharge_kwh", *counter)


def outlook(conn, device, now, book=None):
    return history.forecast(conn, device, now, book, history.typical_day(conn, device, now, "UTC"))


@pytest.mark.parametrize("empty_from", [24, 19])
def test_a_typical_day_includes_the_busy_evening(conn, device, empty_from):
    battery(conn, device)
    record_days(conn, device, 3, NOON, empty_from)
    result = outlook(conn, device, NOON)
    # 2000 Wh are left. Until 17:00 that takes 5 x 250 Wh, then 650 W are needed
    assert result["typical"]["at"] == pytest.approx(EVENING + 750 / 650 * 3600, abs=60)
    assert result["at"] == pytest.approx(NOON + 8 * 3600, abs=60)  # at the current rate
    assert result["typical"]["days"] == 3 and not result["typical"]["yesterday"]


def test_one_day_is_enough_and_says_so(conn, device):
    battery(conn, device)
    record_days(conn, device, 1, NOON)
    assert outlook(conn, device, NOON)["typical"]["yesterday"]


def test_one_missing_half_hour_is_taken_from_those_around_it(conn, device):
    battery(conn, device)
    record_days(conn, device, 2, NOON)
    def forget(start, end):
        with conn:
            conn.execute("DELETE FROM system_sample WHERE ts % 86400 >= ? * 3600 AND ts % 86400 < ? * 3600", (start, end))
    forget(20, 24)
    usual = outlook(conn, device, NOON)["typical"]  # not needed: it is empty by then
    forget(14, 14.5)
    assert outlook(conn, device, NOON)["typical"] == usual
    forget(17, 17.5)  # 400 W, between the quiet half-hour and the busy one
    assert outlook(conn, device, NOON)["typical"]["at"] == pytest.approx(EVENING + 1800 + (750 - 225) / 650 * 3600, abs=60)
    forget(14.5, 15)
    assert "typical" not in outlook(conn, device, NOON)  # two in a row would be a guess


def test_a_typical_day_stops_at_the_next_cheaper_price(conn, device):
    battery(conn, device, low=1)
    now = NOON + 7200
    record_days(conn, device, 1, now)
    samples(conn, device, now - 60, now, home=QUIET, battery=-QUIET, soc=100)
    result = outlook(conn, device, now, tariff(conn))["typical"]
    assert result["at"] == result["price"]["cheaper_from"] == NOON + 11.5 * 3600
    assert result["price"]["when"] == "lasts"


def test_solar_is_taken_off_what_the_home_needs(conn, device):
    battery(conn, device)
    record_days(conn, device, 2, NOON, solar=lambda ts: 150 if 10 <= ts % 86400 / 3600 < 16 else 0)
    store(conn, device, "solar_kwh", *((NOON - 86400 + s, s * 150 / 3600000) for s in range(0, 14400, 60)))
    # Until 16:00 only 50 W are needed, plus losses
    left = 2000 - 4 * 100 - 250
    assert outlook(conn, device, NOON)["typical"]["at"] == pytest.approx(EVENING + left / 650 * 3600, abs=120)


def at_the_limit(conn, device, start, watts, minutes=10, soc=60, grid=900):
    samples(conn, device, start, start + minutes * 60, home=watts + grid, grid=grid, battery=-watts, soc=soc)


def test_the_output_limit_is_seen_when_the_grid_has_to_help(conn, device):
    battery(conn, device)
    store(conn, device, "max_output_w", (0, 2500))
    assert history.output_limit(conn, device, NOON) == 2500  # nothing recorded yet
    samples(conn, device, NOON - 9000, NOON - 8000, home=400, battery=-400)  # less was needed
    samples(conn, device, NOON - 7000, NOON - 6990, home=3000, grid=2700, battery=-300)  # still speeding up
    at_the_limit(conn, device, NOON - 6000, 300, soc=15)  # nearly empty
    assert history.output_limit(conn, device, NOON) == 2500
    at_the_limit(conn, device, NOON - 5000, 700)
    assert history.output_limit(conn, device, NOON) == 700


def test_a_raised_output_limit_is_noticed(conn, device):
    battery(conn, device)
    at_the_limit(conn, device, NOON - 86400, 700, minutes=120)
    samples(conn, device, NOON - 7200, NOON - 6600, home=1500, battery=-1500)  # no help needed
    assert history.output_limit(conn, device, NOON) == 1500
    at_the_limit(conn, device, NOON - 6000, 2400, minutes=25)
    assert history.output_limit(conn, device, NOON) == 2400


def test_short_peaks_above_the_limit_come_from_the_grid(conn, device):
    battery(conn, device)
    record_days(conn, device, 1, NOON)
    for minute in range(0, 300, 10):  # 3 kW for a quarter of the time
        start = NOON - 86400 + minute * 60
        samples(conn, device, start, start + 135, home=3000, grid=2400, battery=-600, step=15)
    typical = history.typical_day(conn, device, NOON, "UTC")
    assert typical["limit_w"] == pytest.approx(600)  # the evening needed that much without help
    assert typical["use"][(13, 0)].popitem()[1] == pytest.approx(0.75 * QUIET + 0.25 * 600)


def test_charging_slows_down_near_the_end(conn, device):
    battery(conn, device)
    run(conn, device, NOON - 3600, NOON, 1200, 1000)
    seconds = history.forecast(conn, device, NOON)["at"] - NOON
    assert seconds > 0.5 * CAPACITY / 1000 * 3600
    assert seconds == pytest.approx(0.45 * CAPACITY / 1000 * 3600 + 5 * history.TAPER_SECONDS, abs=60)


@pytest.mark.parametrize("soc, reserve, state", [(100, 0, "full"), (10, 0, "empty"), (30, 30, "reserve"), (60, 30, "idle")])
def test_a_waiting_battery_gets_no_time(conn, device, soc, reserve, state):
    battery(conn, device, reserve=reserve)
    samples(conn, device, NOON - 600, NOON, battery=4, soc=soc)
    result = history.forecast(conn, device, NOON)
    assert result["state"] == state and result["at"] is None


@pytest.mark.parametrize("counted, when", [(200, "before"), (150, "lasts")])
def test_running_out_is_compared_with_the_next_cheaper_price(conn, device, counted, when):
    battery(conn, device)
    run(conn, device, NOON - 3600, NOON, -100, counted)
    price = history.forecast(conn, device, NOON, tariff(conn))["price"]
    assert price["when"] == when and price["cheapest"]
    assert price["cheaper_from"] == NOON + 11.5 * 3600
    if when == "before":
        assert price["seconds"] == pytest.approx(1.5 * 3600, abs=60)


@pytest.mark.parametrize("soc, reserve", [(10, 0), (30, 30)])
def test_an_empty_battery_still_knows_when_it_gets_cheaper(conn, device, soc, reserve):
    battery(conn, device, reserve=reserve)
    samples(conn, device, NOON - 600, NOON, battery=4, soc=soc)
    price = history.forecast(conn, device, NOON, tariff(conn))["price"]
    assert price["when"] == "before" and price["cheaper_from"] == NOON + 11.5 * 3600
    midnight = NOON - 12 * 3600
    samples(conn, device, midnight - 600, midnight, battery=4, soc=soc)
    assert history.forecast(conn, device, midnight, tariff(conn))["price"]["when"] == "already_cheap"
    one_price = [{"label": "standard", "price_per_kwh": 0.2}]
    assert history.forecast(conn, device, NOON, tariff(conn, one_price))["price"] is None
    assert history.forecast(conn, device, NOON)["price"] is None


def test_running_out_while_the_price_is_low(conn, device):
    battery(conn, device)
    midnight = NOON - 12 * 3600
    run(conn, device, midnight - 3600, midnight, -700, 750)
    assert history.forecast(conn, device, midnight, tariff(conn))["price"]["when"] == "already_cheap"
    one_price = [{"label": "standard", "price_per_kwh": 0.2}]
    assert history.forecast(conn, device, midnight, tariff(conn, one_price))["price"] is None


@pytest.mark.parametrize("hour, cheaper", [(12, 23.5), (17, 20), (21, 23.5), (0, 23.5)])
def test_the_end_of_a_later_peak_is_not_a_cheaper_price(conn, hour, cheaper):
    book = tariff(conn, [*CHEAP_NIGHTS[:1], {"label": "peak", "price_per_kwh": 0.5, "from": "16:00", "to": "20:00"}, CHEAP_NIGHTS[1]])
    midnight = NOON - 12 * 3600
    start, _, lowest = history._next_cheaper(book, midnight + hour * 3600)
    assert start == midnight + cheaper * 3600 and lowest is (cheaper == 23.5)


def test_price_changes_are_found_to_the_second(conn):
    book = tariff(conn, [{"label": "night", "price_per_kwh": 0.1, "from": "00:07", "to": "05:30"},
                         {"label": "day", "price_per_kwh": 0.3}])
    start = NOON - 12 * 3600
    found = [(a - start, b - start, p.label) for a, b, p in history.price_periods(book, start, start + 86400)]
    assert found == [(0, 420, "day"), (420, 19800, "night"), (19800, 86400, "day")]


FLOWS = [  # home, grid, solar, battery -> battery to home, solar to home, grid to home, cheap to home, grid to battery
    ((400, 1600, 0, 1200), (0, 0, 400, 0, 1200)),   # charging from the grid
    ((300, 0, 0, -300), (300, 0, 0, 0, 0)),         # on battery
    ((1500, 700, 0, -800), (800, 0, 700, 0, 0)),    # more than the battery can supply
    ((300, -700, 1500, 500), (0, 300, 0, 0, 0)),    # solar for everything
    ((600, 400, 500, 300), (0, 500, 100, 0, 300)),  # solar and grid
    ((300, 5, 0, -290), (290, 0, 5, 0, 0)),         # home use that disagrees a little
    ((551, 1755, 0, 4), (0, 0, 1751, 0, 4)),        # home use that is late, just after something was switched on
    ((2013, 200, 0, -4), (4, 0, 200, 0, 0)),        # and just after it was switched off
]


@pytest.mark.parametrize("readings, parts", FLOWS)
def test_where_power_came_from(conn, device, readings, parts):
    panels(conn, device)
    samples(conn, device, NOON, NOON, *readings)
    point = history.day(conn, NOON, NOON + 3600, NOON + 60)["points"][0]
    assert tuple(point[part] for part in history.SPLIT) == parts


def test_charging_is_known_in_a_minute_with_both(conn, device):
    samples(conn, device, NOON, NOON + 25, home=400, grid=0, battery=-600)
    samples(conn, device, NOON + 30, NOON + 55, home=400, grid=1000, battery=600)
    point = history.day(conn, NOON, NOON + 60, NOON + 60)["points"][0]
    assert (point["battery_w"], point["charging_w"], point["grid_to_battery"]) == (0, 300, 300)


@pytest.mark.parametrize("cheap", [False, True])
def test_the_parts_add_up_to_home_use_and_grid_import(conn, device, cheap):
    panels(conn, device)
    for i, (readings, _) in enumerate(FLOWS * 3):
        samples(conn, device, NOON + i * 200, NOON + i * 200 + 140, *readings)
    periods = [(NOON, NOON + 1700, PRICES[0]), (NOON + 1700, NOON + 7200, PRICES[1])] if cheap else ()
    result = history.day(conn, NOON, NOON + 7200, NOON + 7200, periods)
    kwh = result["flows"]
    assert (kwh["cheap_to_home"] > 0) is result["cheap_rate"] is cheap
    assert kwh["grid_to_home"] + kwh["cheap_to_home"] + kwh["grid_to_battery"] == pytest.approx(kwh["grid_import"])
    for part, home in [(kwh, kwh["home"])] + [(p, p["home_w"]) for p in result["points"]]:
        assert sum(part[name] for name in history.SPLIT if name != "grid_to_battery") == pytest.approx(home)


def saved(result, price=None):
    figures = history.savings(result["battery"], price)
    return pytest.approx(figures["saved"]), pytest.approx(figures["saved_kept"])


@pytest.mark.parametrize("readings, amount", [
    ((400, 1600, 0, 1200), -0.36),   # charging from the grid, at 0.30
    ((300, 0, 0, -300), 0.09),
    ((300, -200, 0, -500), 0.11),    # it supplies more than the home needs, which is sold at 0.10
    ((300, -700, 1500, 500), -0.05), # solar that could have been sold
    ((600, 400, 500, 300), -0.09),
    ((600, 0, 200, -400), 0.12),     # solar and battery
    ((None, 0, 0, -300), 0.09),
    ((300, None, 0, -300), 0), ((300, 300, 0, None), 0),  # nothing can be said about these
])
def test_what_the_battery_saves(conn, device, readings, amount):
    samples(conn, device, NOON, NOON + 3595, *readings)
    span = NOON, NOON + 3600
    buying, selling = [(*span, household.Price(0.3, "day", "t"))], [(*span, household.Price(0.1, "sold", "s"))]
    result = history.totals(conn, *span, NOON + 3600, buying, selling=selling)
    assert saved(result)[0] == amount and result["sells"]
    if readings[1] is None or readings[1] >= 0 and not readings[2]:  # nothing is sold, so there it does not matter
        assert saved(history.totals(conn, *span, NOON + 3600, buying))[0] == amount


def test_each_part_of_the_day_has_its_own_prices(conn, device):
    samples(conn, device, NOON, NOON + 7195, home=1000, grid=-1000, battery=-2000)
    hour = [(NOON + s, NOON + s + 3600) for s in (0, 3600)]
    buying = [(*hour[0], household.Price(-0.1, "a", "t")), (*hour[1], household.Price(0.3, "b", "t"))]
    selling = [(NOON, NOON + 1800, None), (NOON + 1800, NOON + 7200, household.Price(0.2, "c", "s"))]
    result = history.totals(conn, NOON, NOON + 7200, NOON + 7200, buying, selling=selling)
    assert saved(result)[0] == -0.1 + 0.3 + 0.5 * 0.2 + 0.2
    buying[1] = (*hour[1], None)  # without a price, nothing in that time counts
    assert saved(history.totals(conn, NOON, NOON + 7200, NOON + 7200, buying, selling=selling))[0] == -0.1 + 0.5 * 0.2


def charge_by_steps(conn, device, start, first, last, seconds=3600, **power):
    """The charge goes up or down by 1% at a time."""
    for i in range(count := abs(last - first) + 1):
        begin, end = (start + seconds * n // count for n in (i, i + 1))
        samples(conn, device, begin, end - 5, soc=first + (i if last > first else -i), **power)


def test_what_is_still_in_the_battery_counts_at_what_it_cost(conn, device):
    battery(conn, device)
    charge_by_steps(conn, device, NOON, 20, 40, home=200, grid=1400, battery=1200)
    result = history.totals(conn, NOON, NOON + 3600, NOON + 3600, [(NOON, NOON + 3600, PRICES[0])])
    price = history.charging_price(result["battery"])
    assert price == pytest.approx(0.1)
    assert saved(result, price) == (-0.12 + 0.1, 0.1)  # 1.2 kWh was paid for, and 1 kWh is in it
    assert saved(result) == (-0.12 + 0.1, 0.1)  # without a price for it, the lowest one counts


@pytest.mark.parametrize("silent", [0, 60, 14400])
def test_charging_that_was_not_recorded_is_not_free(conn, device, silent):
    battery(conn, device)
    charge_by_steps(conn, device, NOON, 20, 30, home=200, grid=1400, battery=1200)
    charge_by_steps(conn, device, NOON + 3600 + silent, 80, 70, home=500, battery=-500)  # another 50% in between
    result = history.totals(conn, NOON, NOON + 86400, NOON + 86400, [(NOON, NOON + 86400, PRICES[0])])
    assert result["battery"]["rise_pct"] == 0


def test_solar_in_the_battery_cost_what_selling_it_would_have_brought(conn, device):
    panels(conn, device)
    samples(conn, device, NOON, NOON + 3595, home=300, grid=-700, solar=2000, battery=1000)
    span = NOON, NOON + 3600
    price = lambda selling: history.charging_price(history.totals(conn, *span, NOON + 3600, [(*span, PRICES[1])], solar=True, selling=selling)["battery"])
    assert price([(*span, household.Price(0.05, "sold", "s"))]) == pytest.approx(0.05)
    assert price(()) == 0
    assert price([(*span, household.Price(-0.05, "sold", "s"))]) == 0  # or keeping it would look like a loss
    assert history.charging_price({"charged_kwh": 0.4, "charging_cost": 1}) is None


PRICES = [household.Price(0.1, "night", "t"), household.Price(0.3, "day", "t"), household.Price(0.1, "weekend", "t")]


def test_home_use_at_the_cheapest_price_is_kept_apart(conn, device):
    samples(conn, device, NOON, NOON + 7195, home=1000, grid=1000)
    periods = [(NOON, NOON + 1800, PRICES[0]), (NOON + 1800, NOON + 5400, PRICES[1]), (NOON + 5400, NOON + 7200, PRICES[2])]
    kwh = history.day(conn, NOON, NOON + 7200, NOON + 7200, periods)["flows"]
    assert kwh["cheap_to_home"] == pytest.approx(1) and kwh["grid_to_home"] == pytest.approx(1)


def test_a_day_without_charging_goes_by_the_last_one_that_had_it(conn, device, tmp_path):
    battery(conn, device)
    tariff(conn)
    now = int(datetime.now(timezone.utc).timestamp())
    midnight = now // 86400 * 86400
    charge_by_steps(conn, device, midnight - 3 * 86400, 20, 40, home=200, grid=1400, battery=1200)  # at night, at 0.10
    charge_by_steps(conn, device, midnight - 86400 + 43200, 40, 20, home=500, battery=-500)
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 1))
    days = client.get("/api/days?count=5").json()["days"]
    assert [day["saved"] for day in days] == pytest.approx([0, -0.02, 0, 0.05, 0], abs=0.002)  # 0.5 kWh at 0.30, and 1 kWh less in it
    assert [day["saved_kept"] for day in days] == pytest.approx([0, 0.1, 0, -0.1, 0], abs=0.002)
    assert [day["stored_value"] for day in days] == pytest.approx([None, 0.1, None, -0.1, None])
    alone = client.get(f"/api/day/{days[3]['day']}").json()
    assert (alone["saved"], alone["saved_kept"], alone["sells"]) == (days[3]["saved"], days[3]["saved_kept"], False)
    assert "battery" not in alone and "battery" not in days[3]


def test_the_course_of_the_charge(conn, device, tmp_path):
    midnight = int(datetime.now(timezone.utc).timestamp()) // 86400 * 86400
    start = midnight - 86400
    samples(conn, device, start, start + 899, soc=20.4)
    samples(conn, device, start + 1800, start + 1800, soc=None)  # one that is missing, and then one that is not
    samples(conn, device, start + 1805, start + 1805, soc=31)
    with conn:
        conn.execute("INSERT INTO device (serial, model, host, port, first_seen, last_seen) VALUES ('new', 'x', 'x', 1, 0, 0)")
    samples(conn, 2, start + 85500, start + 85500, soc=77)  # another battery took over
    course = history.charge_course(conn, start, midnight, midnight)
    assert (len(course), course[:4], course[-1], course.count(None)) == (96, [20, None, 31, None], 77, 93)
    assert history.charge_course(conn, start, midnight, start + 1000)[2] is None  # not known yet at that moment
    household.save(conn, {"home": {"timezone": "UTC", "currency": "EUR"}})
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 1))
    assert client.get("/api/days?count=2").json()["days"][0]["course"] == course
    assert client.get("/api/days?count=93").json()["days"][-2]["course"] is None


def test_a_computer_that_sleeps_at_night_does_not_make_charging_free(conn, device, tmp_path):
    battery(conn, device)
    tariff(conn)
    midnight = int(datetime.now(timezone.utc).timestamp()) // 86400 * 86400
    for back in range(1, 11):  # it is full again every morning, and nobody saw it charge
        charge_by_steps(conn, device, midnight - back * 86400 + 28800, 90, 50, 4 * 3600, home=500, battery=-500)
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 1))
    result = client.get("/api/days?count=11").json()
    assert [day["saved"] for day in result["days"][:-1]] == pytest.approx([0.6 - 0.2] * 10, abs=0.002)
    assert result["stored_value"] == pytest.approx(-0.2)  # all that the page may call stored before


def test_what_the_battery_did_without_a_price_is_told(conn, device):
    samples(conn, device, NOON, NOON + 7195, home=1000, battery=-1000)
    periods = [(NOON, NOON + 3600, PRICES[1]), (NOON + 3600, NOON + 7200, None)]
    result = history.totals(conn, NOON, NOON + 7200, NOON + 7200, periods)
    figures = history.savings(result["battery"], None)
    assert result["unpriced_kwh"] == 0  # nothing was bought
    assert (figures["saved"], figures["saved_unpriced_kwh"]) == (pytest.approx(0.3), pytest.approx(1))


def test_what_the_battery_supplies_in_cheap_hours_is_known(conn, device):
    samples(conn, device, NOON, NOON + 7195, home=1000, battery=-1000)
    periods = [(NOON, NOON + 1800, PRICES[0]), (NOON + 1800, NOON + 7200, PRICES[1])]
    result = history.totals(conn, NOON, NOON + 7200, NOON + 7200, periods, history.cheap_times(periods))
    assert (result["flows"]["battery_to_home"], result["flows"]["cheap_from_battery"]) == (pytest.approx(2), pytest.approx(0.5))


@pytest.mark.parametrize("prices", [(None, None), (PRICES[1], PRICES[1]), (PRICES[0], PRICES[2]), (None, PRICES[0])])
def test_there_is_no_cheap_part_unless_the_price_changes(prices):
    assert history.cheap_times([(0, 10, prices[0]), (10, 20, prices[1])]) == []


def test_panels_are_found_from_recent_solar_energy(conn, device):
    panels(conn, device)
    assert history.has_solar(conn, NOON, NOON, NOON)
    assert not history.has_solar(conn, NOON - 86400, NOON - 86400, NOON - 86400)  # before any of it
    later = NOON + (history.SOLAR_DAYS + 1) * 86400
    assert not history.has_solar(conn, later, later, later)


@pytest.mark.parametrize("known", [None, {}])
def test_panels_only_count_for_the_time_around_them(conn, device, known):
    panels(conn, device)  # taken away again after a day, or only put up then
    year = 365 * 86400
    def solar(days, length=1):
        start = NOON + days * 86400
        return history.has_solar(conn, start, start + length * 86400, NOON + year, known)
    assert [solar(days) for days in (-300, -40, -20, -1, 0, 20, 40, 300)] == [False, False, True, True, True, True, False, False]
    assert solar(-300, 600) and solar(-1) and not solar(40)  # also when it is remembered


def test_solar_energy_of_today_is_not_remembered(conn, device):
    known = {}
    assert not history.has_solar(conn, NOON, NOON, NOON, known)
    panels(conn, device)
    assert history.has_solar(conn, NOON, NOON, NOON, known)


def test_stray_solar_energy_is_left_out_of_the_totals(conn, device):
    samples(conn, device, NOON, NOON + 3600, home=300, grid=300, solar=1.5)
    period = [(NOON, NOON + 3600, None)]
    assert history.totals(conn, NOON, NOON + 3600, NOON + 3600, period)["flows"]["solar"] == 0
    assert history.totals(conn, NOON, NOON + 3600, NOON + 3600, period, solar=True)["flows"]["solar"] == pytest.approx(0.0015)


@pytest.fixture
def new_battery(conn, device):
    return logger.register_device(conn, "ES21TEST00000002", "STREAM 5000", "127.0.0.2", 502, NOON + 3600)


def test_a_day_on_which_the_battery_was_replaced(conn, device, new_battery):
    store(conn, device, "capacity_wh", (NOON - 86400, 5000))
    store(conn, new_battery, "capacity_wh", (NOON + 3600, 10000))
    samples(conn, device, NOON, NOON + 1795, home=600, battery=-600, soc=80)
    samples(conn, device, NOON + 1800, NOON + 1800, home=600, battery=-600, soc=70)
    samples(conn, new_battery, NOON + 3600, NOON + 5395, home=400, grid=1400, battery=1000, soc=30)
    samples(conn, new_battery, NOON + 5400, NOON + 5400, home=400, grid=1400, battery=1000, soc=35)
    now = NOON + 7200
    result = history.day(conn, NOON, NOON + 86400, now)
    assert result["flows"]["battery_supply"] == pytest.approx(0.3, abs=0.01) and result["flows"]["battery_charge"] == pytest.approx(0.5, abs=0.01)
    assert result["flows"]["home"] == pytest.approx(0.5, abs=0.01) and result["recorded_seconds"] == pytest.approx(3600, abs=60)
    assert {p["soc_pct"] for p in result["points"]} >= {80, 30} and (result["low_pct"], result["high_pct"]) == (30, 80)
    assert result["stored_kwh"] == pytest.approx([4 + 3, 3.5 + 3.5])  # what each held, so nothing seems lost or won by the change
    assert history.devices(conn, NOON, NOON + 1800) == [device] and history.devices(conn, NOON, now) == [device, new_battery]
    assert history.current_device(conn, now)["id"] == new_battery and history.current_device(conn, NOON + 60)["id"] == device


def test_a_reading_from_the_future_does_not_count_yet(conn, device):
    samples(conn, device, NOON, NOON + 3600, home=1000, grid=1000)
    before = history.day(conn, NOON, NOON + 86400, NOON + 3600)
    samples(conn, device, NOON + 20000, NOON + 20000, home=1000, grid=1000, soc=99)  # the clock was ahead
    assert history.day(conn, NOON, NOON + 86400, NOON + 3600) == before
    assert before["flows"]["home"] == pytest.approx(1, abs=0.01) and before["recorded_seconds"] == 3600


def charge(conn, *periods):
    """What was stored, over each of these periods on its own and then over all, put together from its parts."""
    parts = [history.stretches(conn, start, end, FAR) for start, end in periods]
    together = history.stored(sum(parts, []))
    assert together == pytest.approx(history.stored(history.stretches(conn, periods[0][0], periods[-1][1], FAR)))
    return [*map(history.stored, parts), together]


FAR = NOON + 400 * 86400


def test_another_module_is_not_a_charge(conn, device):
    store(conn, device, "capacity_wh", (NOON - 60, 5000), (NOON + 1800, 5000), (NOON + 3660, 10000), (NOON + 7200, 10000))
    samples(conn, device, NOON, NOON + 3600, soc=50)
    samples(conn, device, NOON + 3605, NOON + 7200, soc=40)  # it shows a minute before the capacity does
    assert charge(conn, (NOON, NOON + 7300))[0] == pytest.approx([2.5 + 4, 2.5 + 4])
    assert charge(conn, (NOON, NOON + 1800), (NOON + 1800, NOON + 7300))[-1] == pytest.approx([6.5, 6.5])


@pytest.mark.parametrize("gap", [300, 40000, 86400])  # also when the capacity is only read on the next day
def test_another_module_that_breaks_the_connection(conn, device, gap):
    noticed = NOON + 3630 + gap
    store(conn, device, "capacity_wh", (NOON - 60, 5000), (NOON + 1800, 5000), (noticed, 10000))
    samples(conn, device, NOON, NOON + 3600, soc=80)
    samples(conn, device, NOON + 3605, NOON + 3630, soc=55)
    samples(conn, device, noticed, noticed + 1800, soc=55)
    day = [(NOON, NOON + 43200), (NOON + 43200, NOON + 129600 + 43200)]
    assert charge(conn, *day)[-1] == pytest.approx([4 + 5.5, 4 + 5.5])


@pytest.mark.parametrize("day", [7200, 86400])  # all on one day, or each on its own
def test_a_battery_that_was_away_for_a_while(conn, device, new_battery, day):
    for battery in device, new_battery:
        store(conn, battery, "capacity_wh", (0, 5000))
    samples(conn, device, NOON, NOON + 1800, soc=20)
    samples(conn, new_battery, NOON + day, NOON + day + 1800, soc=50)
    samples(conn, device, NOON + 2 * day, NOON + 2 * day + 1800, soc=80)
    assert charge(conn, *((NOON + n * day, NOON + (n + 1) * day) for n in range(3)))[-1] == pytest.approx([7.5, 7.5])


def test_what_was_charged_while_not_recording_counts(conn, device):
    store(conn, device, "capacity_wh", (0, 5000))
    samples(conn, device, NOON, NOON + 1800, soc=20)
    samples(conn, device, NOON + 9000, NOON + 10800, soc=80)
    assert charge(conn, (NOON, NOON + 1800), (NOON + 1800, NOON + 10800))[-1] == pytest.approx([1, 4])


def test_batteries_that_take_turns_all_the_time_each_count_once(conn, device, new_battery):
    for battery, shift in (device, 0), (new_battery, 2):
        store(conn, battery, "capacity_wh", (0, 5000))
        samples(conn, battery, NOON + shift, NOON + shift + 1800, soc=20)
        samples(conn, battery, NOON + shift + 1805, NOON + shift + 3600, soc=60)
    assert charge(conn, (NOON, NOON + 1800), (NOON + 1800, NOON + 4000))[-1] == pytest.approx([2, 6])


def test_a_capacity_that_comes_much_later(conn, device, new_battery):
    samples(conn, device, NOON, NOON + 3600, soc=50)
    early = history.stretches(conn, NOON, NOON + 4000, NOON + 4000)
    assert history.stored(early) == [None, None]
    store(conn, device, "capacity_wh", (NOON + 7200, 5000))
    samples(conn, device, NOON + 7200, NOON + 9000, soc=50)
    assert charge(conn, (NOON, NOON + 4000), (NOON + 4000, NOON + 9100)) == [pytest.approx([2.5, 2.5])] * 3
    assert history.stored(early + history.stretches(conn, NOON + 4000, NOON + 9100, FAR)) == pytest.approx([2.5, 2.5])  # remembered


def test_the_typical_day_is_that_of_the_home(conn, device, new_battery):
    samples(conn, device, NOON - 86400, NOON, home=400, battery=-400, step=30)
    alone = history.typical_day(conn, device, NOON, "UTC")["use"]
    samples(conn, new_battery, NOON, NOON + 3600, home=400, battery=-400, step=30)
    after = history.typical_day(conn, new_battery, NOON + 3600, "UTC")["use"]
    assert len(alone) == 48 and set(after) == set(alone) and all(400 in days.values() for days in after.values())


def test_readings_that_are_saved_much_later(conn, device, days, yesterday):
    _, start = yesterday
    samples(conn, device, start, start + 3600, home=1000, grid=1000)
    assert days()[-2]["flows"]["home"] == pytest.approx(1, abs=0.01)
    samples(conn, device, start + 3605, start + 7200, home=1000, grid=1000)  # the disk was full
    assert days()[-2]["flows"]["home"] == pytest.approx(2, abs=0.01)


def test_a_restore_during_a_request(conn, device, monkeypatch):
    path = conn.execute("PRAGMA database_list").fetchone()["file"]
    app = create_app(path)
    client = TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000))
    monkeypatch.setattr("ecoflow_insights.web.time.time", lambda: NOON + 40 * 86400)
    day = datetime.fromtimestamp(NOON - 86400, timezone.utc).date()
    real = history._solar_kwh
    def restored(*args):
        found = real(*args)
        monkeypatch.setattr(history, "_solar_kwh", real)
        with closing(db.connect(path)) as other:  # it runs beside the request
            panels(other, device)
        app.state.backups.changed()
        return found
    samples(conn, device, NOON - 86400, NOON - 86400)
    monkeypatch.setattr(history, "_solar_kwh", restored)
    assert client.get(f"/api/day/{day}").status_code == 200
    assert client.get(f"/api/day/{day}").json()["has_solar"] is True


def test_two_batteries_at_the_same_time_are_not_counted_twice(conn, device, new_battery):
    samples(conn, device, NOON, NOON + 3600, home=1000, grid=1000)  # recorded by two computers, one of which was restored here
    samples(conn, new_battery, NOON + 2, NOON + 3602, home=1000, grid=1000)
    assert history.day(conn, NOON, NOON + 7200, NOON + 7200)["flows"]["home"] == pytest.approx(1, abs=0.01)


def test_a_replaced_battery_does_not_hide_what_came_before(conn, tmp_path, device, new_battery, monkeypatch):
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    old = NOON - 60 * 86400
    battery(conn, device)
    panels(conn, device)
    with conn:
        conn.execute("UPDATE measurement SET ts = ts - ? WHERE ts > 0", (59 * 86400,))
        conn.execute("UPDATE system_sample SET ts = ts - ?", (59 * 86400,))
    for now in supply(conn, device, [100] * 4, lambda watts: 50):
        pass
    with conn:  # half an hour after the panels stopped
        conn.execute("UPDATE measurement SET ts = ts - ? WHERE ts >= ?", (60 * 86400 - 9000, NOON))
        conn.execute("UPDATE system_sample SET ts = ts - ? WHERE ts >= ?", (60 * 86400 - 9000, NOON))
    store(conn, new_battery, "capacity_wh", (NOON - 600, 8000))
    samples(conn, new_battery, NOON - 600, NOON, home=400, grid=400, soc=25)
    monkeypatch.setattr("ecoflow_insights.web.time.time", lambda: NOON + 2)
    monkeypatch.setattr("ecoflow_insights.history.today", lambda zone: datetime(2026, 1, 15).date())
    now = client.get("/api/now").json()
    assert now["first_sample"] == old and now["sample"]["soc_pct"] == 25 and now["device"]["capacity_wh"] == 8000
    assert now["has_solar"] is False
    day = datetime.fromtimestamp(old, timezone.utc).date()
    then = client.get(f"/api/day/{day}").json()
    assert then["has_solar"] and then["flows"]["solar"] == pytest.approx(2, abs=0.01) and then["running_w"] == pytest.approx(50, abs=2)
    everything = client.get("/api/days?count=61").json()
    first, last = everything["days"][0], everything["days"][-1]
    assert first["day"] == day.isoformat() and first["flows"] == pytest.approx(then["flows"])
    assert everything["has_solar"] and first["has_solar"] and not last["has_solar"] and last["flows"]["home"] > 0
    assert everything["stored_kwh"] == pytest.approx([2.5 + 2, 2.5 + 2])
    assert client.get("/api/days?count=7").json()["has_solar"] is False


def test_stray_solar_energy_never_adds_up_to_panels(conn, device):
    store(conn, device, "solar_kwh", *((NOON - hour * 3600, 9 - hour * 0.002 / 24) for hour in range(400 * 24)))
    assert not history.has_solar(conn, NOON, NOON, NOON)


@pytest.mark.parametrize("jump", [-3, 0.6, 3])
@pytest.mark.parametrize("gap", [60, 3600])
def test_a_counter_jump_is_not_solar_energy(conn, device, jump, gap):
    samples(conn, device, NOON - 10800, NOON, solar=1.5)
    store(conn, device, "solar_kwh", (NOON - 7200 - gap, 5), (NOON - 7200, 5 + jump), (NOON - gap, 5 + jump), (NOON, 5))
    assert not history.has_solar(conn, NOON, NOON, NOON)


def test_a_counter_jump_while_not_recording_is_not_solar_energy(conn, device):
    store(conn, device, "solar_kwh", (NOON - 7200, 5), (NOON, 8))
    assert not history.has_solar(conn, NOON, NOON, NOON)


@pytest.mark.parametrize("readings, home", [
    ((500, 200, 300, 0), 500),     # the first sun on new panels
    ((400, 0, 5000, -400), 400),   # a stray reading
    ((None, 100, 300, -200), 300), # nothing better to go by
])
def test_home_use_before_it_is_certain_that_there_are_panels(conn, device, readings, home):
    samples(conn, device, NOON, NOON, *readings)
    result = history.day(conn, NOON, NOON + 3600, NOON + 60)
    assert result["points"][0]["home_w"] == home and result["points"][0]["solar_to_home"] == 0


def test_stray_solar_readings_are_not_a_source(conn, device):
    samples(conn, device, NOON, NOON, home=300, grid=0, solar=1.5, battery=-300)
    point = history.day(conn, NOON, NOON + 3600, NOON + 60)["points"][0]
    assert point["solar_to_home"] == 0 and point["battery_to_home"] == 300


def test_unknown_readings_have_no_source(conn, device):
    samples(conn, device, NOON, NOON, home=300, grid=None, battery=None)
    point = history.day(conn, NOON, NOON + 3600, NOON + 60)["points"][0]
    assert all(point[part] is None for part in history.SPLIT)


@pytest.fixture
def days(conn, tmp_path):
    with conn:
        conn.execute("INSERT INTO home VALUES (1, 'Home', 'UTC', 'EUR')")
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    return lambda count=7: client.get(f"/api/days?count={count}").json()["days"]


@pytest.fixture
def yesterday():
    day = datetime.now(timezone.utc).date() - timedelta(days=1)
    return day, history.day_bounds(day, "UTC")[0]


def test_daily_import_and_its_cost(conn, device, days, yesterday):
    tariff(conn)
    day, start = yesterday
    samples(conn, device, start, start + 86395, home=1000, grid=1000)
    entry = days()[-2]
    assert entry["day"] == day.isoformat()
    assert entry["flows"]["grid_import"] == pytest.approx(24) and entry["recorded_seconds"] == entry["elapsed_seconds"] == 86400
    assert entry["costs"] == pytest.approx({"cheap_to_home": 6 * 0.1, "grid_to_home": 18 * 0.3, "grid_to_battery": 0,
                                           "cheap_to_battery": 0})
    assert entry["cost"] == pytest.approx(6 * 0.1 + 18 * 0.3) and entry["unpriced_kwh"] == 0
    assert days()[-2] == entry  # the second time it is remembered, not added up again


def test_an_unknown_price_is_not_zero(conn, device, days, yesterday):
    day, start = yesterday
    samples(conn, device, start, start + 3595, home=1000, grid=1000)
    for ended in (None, day - timedelta(days=1)):  # no tariff at all, then one that ended the day before
        if ended:
            tariff(conn, valid_to=ended.isoformat())
        entry = days()[-2]
        assert entry["flows"]["grid_import"] == entry["unpriced_kwh"] == pytest.approx(1, abs=0.01)
        assert entry["cost"] == 0 and not any(entry["costs"].values())


def test_days_with_missing_recording_say_so(conn, device, days, yesterday):
    _, start = yesterday
    samples(conn, device, start, start + 3595, grid=1000)
    assert [d["recorded_seconds"] for d in days(3)] == [0, 3600 + history.MAX_HOLD - 5, 0]


def test_new_prices_apply_to_past_days_at_once(conn, device, days, yesterday):
    samples(conn, device, yesterday[1], yesterday[1] + 3595, grid=1000)
    tariff(conn)
    before = days()[-2]["cost"]
    tariff(conn, [{"label": "all day", "price_per_kwh": 1}])
    after = days()[-2]
    assert after["cost"] == pytest.approx(before * 10)


@pytest.mark.parametrize("count", [0, 3701, "many"])
def test_only_sensible_ranges(conn, tmp_path, count):
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    assert client.get(f"/api/days?count={count}").status_code == 422


def test_the_page_gets_the_split_and_the_prices(conn, device, days, yesterday):
    client = TestClient(create_app(conn.execute("PRAGMA database_list").fetchone()["file"]), base_url="http://localhost", client=("127.0.0.1", 50000))
    household.save(conn, {"home": {"timezone": "UTC", "currency": "EUR"}, "tariff": [
        {"key": "in", "direction": "import", "valid_from": "2020-01-01", "rate": CHEAP_NIGHTS},
        {"key": "out", "direction": "export", "valid_from": "2020-01-01", "rate": [{"label": "sold", "price_per_kwh": 0.05}]}]})
    day, start = yesterday
    samples(conn, device, start, start + 86395, home=1000, grid=1000)
    result = client.get(f"/api/day/{day}").json()
    assert result["cheap_rate"] and result["flows"]["cheap_to_home"] == pytest.approx(6)
    assert result["flows"]["grid_to_home"] == pytest.approx(18)
    assert result["currency"] == client.get("/api/days").json()["currency"] == "EUR"
    assert result["prices"] == [[start, start + 5.5 * 3600, 0.1], [start + 5.5 * 3600, start + 23.5 * 3600, 0.3],
                                [start + 23.5 * 3600, start + 86400, 0.1]]
    now = client.get("/api/now").json()
    assert now["export_price"] == {"per_kwh": 0.05, "label": "sold", "currency": "EUR"}
    assert now["cheap_rate"] is (now["price"]["label"] == "night")


def test_the_page_gets_the_cheapest_times_ahead(conn, tmp_path, monkeypatch):
    client = TestClient(create_app(conn.execute("PRAGMA database_list").fetchone()["file"]), base_url="http://localhost", client=("127.0.0.1", 50000))
    at = lambda now: monkeypatch.setattr("ecoflow_insights.web.time.time", lambda: now) or client.get("/api/now").json()["cheap_times"]
    assert at(NOON) == []  # no prices
    tariff(conn, [{"label": "standard", "price_per_kwh": 0.2}])
    assert at(NOON) == []  # never cheaper
    tariff(conn)
    assert at(NOON) == [[NOON + 11.5 * 3600, NOON + 17.5 * 3600]]
    midnight = NOON - 12 * 3600
    assert at(midnight) == [[midnight, midnight + 5.5 * 3600], [midnight + 23.5 * 3600, midnight + 86400]]


def test_the_cheapest_times_start_at_the_reading_like_the_forecast(conn, device, monkeypatch):
    client = TestClient(create_app(conn.execute("PRAGMA database_list").fetchone()["file"]), base_url="http://localhost", client=("127.0.0.1", 50000))
    battery(conn, device)
    tariff(conn)
    night = NOON - 10 * 3600
    run(conn, device, night - 3600, night, 1200, 1300)
    monkeypatch.setattr("ecoflow_insights.web.time.time", lambda: night + 3)
    now = client.get("/api/now").json()
    assert now["forecast"]["state"] == "charging" and now["cheap_times"][0] == [night, night + 3.5 * 3600]


def test_a_day_has_the_same_totals_alone_and_among_others(conn, tmp_path, device, yesterday):
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    panels(conn, device)
    tariff(conn)
    day, start = yesterday
    samples(conn, device, start, start + 6 * 3600, home=400, grid=1500, battery=1100, soc=60)
    samples(conn, device, start + 7 * 3600, start + 15 * 3600, home=700, grid=100, solar=200, battery=-400, soc=35)
    alone = client.get(f"/api/day/{day}").json()
    result = client.get("/api/days?count=2").json()
    among = result["days"][0]
    assert among["day"] == day.isoformat() and result["cheap_rate"] is alone["cheap_rate"] is True
    for part in ("flows", "costs", "cost", "unpriced_kwh", "recorded_seconds", "low_pct", "high_pct", "stored_kwh", "standing_charge"):
        assert among[part] == pytest.approx(alone[part]), part
    paid = sum((p["cheap_to_home"] * 0.1 + p["grid_to_home"] * 0.3 + p["grid_to_battery"] * (0.1 if p["ts"] < start + 5.5 * 3600 else 0.3))
               * p["seconds"] / 3600000 for p in alone["points"])  # the page adds up the hours like this
    assert paid == pytest.approx(alone["cost"], rel=0.001)
    assert among["cost"] == pytest.approx(sum(among["costs"][part] for part in history.BOUGHT)) and among["costs"]["grid_to_battery"] > 0
    assert among["flows"]["cheap_to_home"] > 0 and among["flows"]["grid_to_battery"] > 0
    assert (among["low_pct"], among["high_pct"]) == (35, 60)
    parts = ("solar_to_home", "battery_to_home", "grid_to_home", "cheap_to_home")
    assert sum(among["flows"][part] for part in parts) == pytest.approx(among["flows"]["home"])


def test_what_was_stored_and_what_it_was_bought_for(conn, device, days, yesterday):
    tariff(conn)
    _, start = yesterday
    store(conn, device, "capacity_wh", (start - 60, 5000), (start + 80000, 10000))  # a second battery in the evening
    samples(conn, device, start + 4 * 3600, start + 7 * 3600 - 5, home=0, grid=1000, battery=1000, soc=20)
    samples(conn, device, start + 7 * 3600, start + 7 * 3600, soc=None)
    samples(conn, device, start + 81000, start + 81000, soc=70)
    entry = days()[-2]
    assert entry["stored_kwh"] == pytest.approx([1 + 7, 1 + 7])  # what the second one came with was not charged here
    assert entry["flows"]["cheap_to_battery"] == pytest.approx(1.5) and entry["flows"]["grid_to_battery"] == pytest.approx(3, abs=0.01)
    assert entry["costs"]["cheap_to_battery"] == pytest.approx(0.15)
    assert days()[-3]["stored_kwh"] == [None, None]


def supply(conn, device, outputs, loss):
    """Half-hours at these outputs, one after the other. Yields the end of each."""
    now, total = NOON, 20
    for watts in outputs:
        samples(conn, device, now, now + history.WINDOW, home=watts, battery=-watts)
        rise = (watts + loss(watts)) / 3600000
        store(conn, device, "battery_discharge_kwh", *((now + s, total + s * rise) for s in range(0, history.WINDOW + 1, 60)))
        now, total = now + history.WINDOW, total + history.WINDOW * rise
        yield now


@pytest.mark.parametrize("outputs, expected", [
    ([100, 200, 400, 700] * 3, 50),  # the line through them
    ([600, 620, 640] * 5, 80),       # too much the same for a line
    ([100, 200, 400, 700], 55),      # too few for one
])
def test_what_the_battery_needs_to_run(conn, device, outputs, expected):
    now = list(supply(conn, device, outputs, lambda watts: 50 + 0.05 * watts))[-1]
    found = history.running_power(conn, device, now)
    assert found == pytest.approx(expected, abs=2)
    samples(conn, device, now + 5, now + 1700, home=300, battery=-300)
    assert history.running_power(conn, device, now + 1700) == found  # steady until the next half-hour is over


def test_how_long_the_battery_supplied_power(conn, device):
    for now in supply(conn, device, [100] * 4, lambda watts: 50):
        assert (history.running_power(conn, device, now) is None) is (now < NOON + 4 * history.WINDOW)
    # Only the time it supplies something counts, not when it waits or charges
    samples(conn, device, now + 5, now + 600, home=100, grid=105, battery=5)
    samples(conn, device, now + 605, now + 1200, home=100, grid=1100, battery=1000)
    total = history.totals(conn, NOON, now + 1200, now + 1200, [(NOON, now + 1200, None)])
    assert total["supplying_seconds"] == pytest.approx(4 * history.WINDOW, abs=10)


DUSK = NOON + 6 * 3600


def empty_hours(conn, device, *, soc=10, battery=0, grid=400, solar=0, prices=None, sun=False, hours=3):
    """Hours counted as empty of a day with this evening."""
    samples(conn, device, DUSK, DUSK + hours * 3600, home=grid + solar - battery, grid=grid, solar=solar, battery=battery, soc=soc)
    start, end = NOON - 43200, NOON + 43200
    periods = list(history.price_periods(prices, start, end)) if prices else [(start, end, None)]
    seconds = history.totals(conn, start, end, end + 1, periods, history.cheap_times(periods), sun)["empty_seconds"]
    return None if seconds is None else round(seconds / 3600, 1)


@pytest.mark.parametrize("reading, hours", [
    ({}, 3), ({"soc": 9}, 3), ({"soc": 11}, 0),         # at its lowest charge, below it, or with something left
    ({"battery": -300}, 0), ({"battery": 1200}, 0),     # it still supplies, or it charges
    ({"battery": 8}, 3), ({"grid": 20}, 0),             # a few watts are nothing, for the battery and for the home
    ({"solar": 900, "grid": -500, "sun": True}, 0), ({"solar": 200, "sun": True}, 3)])
def test_when_the_battery_is_empty(conn, device, reading, hours):
    battery(conn, device)
    assert empty_hours(conn, device, **reading) == hours


def test_the_cheap_rate_does_not_count_as_empty(conn, device):
    battery(conn, device)
    assert empty_hours(conn, device, prices=tariff(conn), hours=6) == 5.5  # 18:00 to 23:30
    assert empty_hours(conn, device, prices=tariff(conn, [{"label": "always", "price_per_kwh": 0.3}]), hours=6) == 6


def test_a_reserve_that_is_kept_counts_as_empty(conn, device):
    battery(conn, device, reserve=40)
    assert empty_hours(conn, device, soc=40) == 3
    samples(conn, device, NOON, NOON + 600, home=300, battery=-300, soc=39)  # the charge is only known to 1%
    samples(conn, device, NOON + 3600, NOON + 3620, home=300, battery=-300, soc=30)  # a few odd readings
    assert empty_hours(conn, device, soc=40) == 3
    samples(conn, device, NOON, NOON + 600, home=300, battery=-300, soc=38)
    assert empty_hours(conn, device, soc=40) == 0  # it is not kept, so the battery waited for another reason
    assert empty_hours(conn, device, soc=10) == 3


@pytest.mark.parametrize("before, after, hours", [(20, 10, 1), (10, 20, 2)])
def test_a_lowest_charge_that_changes_counts_from_then_on(conn, device, before, after, hours):
    battery(conn, device)
    store(conn, device, "soc_min_pct", (0, before), (DUSK + 3600, after))
    assert empty_hours(conn, device, soc=15) == hours


def test_an_unknown_lowest_charge_is_not_never_empty(conn, device, new_battery):
    assert empty_hours(conn, device) is None
    battery(conn, device)
    assert empty_hours(conn, device) == 3
    samples(conn, new_battery, NOON - 7200, NOON - 3600, home=300, battery=-300)
    assert empty_hours(conn, device) is None  # one of two is not enough
    store(conn, new_battery, "soc_min_pct", (DUSK, 5))  # read later than the first readings
    assert empty_hours(conn, device) == 3


def test_a_gap_is_not_empty(conn, device):
    battery(conn, device)
    samples(conn, device, NOON, NOON + 600, home=400, grid=400, soc=10)
    assert empty_hours(conn, device) == 3.2


def test_what_was_stored_before_the_capacity_was_known(conn, device, days, yesterday):
    _, start = yesterday
    samples(conn, device, start, start + 600, soc=40)
    assert days()[-2]["stored_kwh"] == [None, None]
    store(conn, device, "capacity_wh", (start + 60, 5000))  # on the first day it can come after the first reading
    assert history.stored(history.stretches(conn, start, start + 86400, start + 86400)) == pytest.approx([2, 2])


def test_days_can_end_earlier_but_not_later_than_today(conn, days, tmp_path, yesterday):
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    get = lambda end: [entry["day"] for entry in client.get(f"/api/days?count=3&end={end}").json()["days"]]
    day = yesterday[0]
    assert get(day) == [(day - timedelta(days=back)).isoformat() for back in (2, 1, 0)]
    assert get(day + timedelta(days=30)) == get(day + timedelta(days=1))
    assert client.get("/api/days?end=1999-01-01").status_code == 404
    assert client.get("/api/days").json()["days"][-1]["low_pct"] is None


def test_a_day_with_only_grid_readings_is_not_complete(conn, tmp_path, device, yesterday):
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    day, start = yesterday
    samples(conn, device, start, start + 3595, home=400, grid=400)
    samples(conn, device, start + 3600, start + 86395, home=None, grid=400, battery=None)
    entry = client.get("/api/days?count=2").json()["days"][0]
    assert entry["recorded_seconds"] == client.get(f"/api/day/{day}").json()["recorded_seconds"] == 3600


def test_a_day_without_any_known_price_has_no_currency(conn, tmp_path, device, yesterday):
    client = TestClient(create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
    day, start = yesterday
    samples(conn, device, start, start + 3595, home=400, grid=400)
    tariff(conn, valid_to=(day - timedelta(days=1)).isoformat(), standing_charge_per_day=0.5)
    alone, among = client.get(f"/api/day/{day}").json(), client.get("/api/days?count=2").json()
    assert alone["currency"] is among["currency"] is alone["standing_charge"] is None and alone["prices"] == []


def test_the_standing_charge_follows_the_tariff_of_that_day(conn, tmp_path):
    rates = [{"label": "all day", "price_per_kwh": 0.2}]
    household.save(conn, {"home": {"timezone": "UTC", "currency": "EUR"}, "tariff": [
        {"key": "old", "direction": "import", "valid_from": "2025-01-01", "valid_to": "2025-06-30", "rate": rates, "standing_charge_per_day": 0.4},
        {"key": "new", "direction": "import", "valid_from": "2025-07-01", "rate": rates, "standing_charge_per_day": 0.6},
        {"key": "out", "direction": "export", "valid_from": "2024-01-01", "rate": rates, "standing_charge_per_day": 9}]})
    book = household.PriceBook(conn)
    charge = lambda day: book.standing_charge(datetime.fromisoformat(day).date())
    assert [charge(day) for day in ("2024-12-31", "2025-06-30", "2025-07-01")] == [None, 0.4, 0.6]
