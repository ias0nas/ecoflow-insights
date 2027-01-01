"""What another module or a higher limit would have saved, in a made-up home where the true answer is known."""
import time
from datetime import datetime
from random import Random
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import situations
from fastapi.testclient import TestClient

from ecoflow_insights import history, household, logger, web, whatif

STEP = 15
CAPACITY = 5000
LIMIT = 800
MOST = 2500
ZONE = ZoneInfo("Europe/London")
START = situations.at("2026-11-02T00:00")
NIGHT, DAY = 0.08, 0.3


def use(days, busy=3):
    """What the home needs, every 15 seconds: always something, kettles, and cooking on most days, a lot on every third."""
    random, watts = Random(7), []
    for day in range(days):
        kettles = {random.randrange(6 * 240, 23 * 240) for _ in range(6)}
        cooking = (18 + random.random(), random.choice((0.5, 1)) * (2.5 if day % busy == 0 else 1))
        boiling = 0
        for i in range(86400 // STEP):
            hour = i * STEP / 3600
            boiling = 12 if i in kettles else boiling - 1
            watts.append(150 + 110 * (hour > 16) + 2000 * (boiling > 0) + 1100 * (cooking[0] <= hour < cooking[0] + cooking[1]))
    return watts


def live(watts, capacity, limit, late=(), floor=1, loss=(1.07, 45), lag=0, cold=()):
    """(the readings of a battery in this home, what was bought in money less what is left in it). late: nights without charging until 3:00.

    loss: what leaves the battery for each watt it supplies, and the watts it needs itself.
    lag: how many readings it is late. cold: days on which it only supplies half of the limit.
    """
    grows, always = loss
    level, rows, cost = capacity * floor / 100, [], 0
    first = level
    for i, need in enumerate(watts):
        hour, day = i * STEP % 86400 / 3600, i * STEP // 86400
        hours = STEP / 3600
        if hour >= 23.5 or hour < 5.5:
            ready = not (day in late and hour < 3)
            battery = min(1200, (capacity - level) / 0.88 / hours) if ready else 0
            level += battery * 0.88 * hours
        else:
            wanted = min(min(watts[max(i - lag, 0):i + 1]), limit / 2 if day in cold else limit)
            battery = -wanted if level - capacity * floor / 100 > (grows * wanted + always) * hours else 0
            level += (grows * battery - always) * hours if battery else 0
        rows.append((START + i * STEP, need, need + battery, battery, round(level / capacity * 100)))
        cost += max(need + battery, 0) * hours / 1000 * (NIGHT if hour >= 23.5 or hour < 5.5 else DAY)
    return rows, cost - (level - first) / 1000 * NIGHT / 0.88


def record(conn, rows, reserve=0, price=True):
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, START)
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) VALUES (?, ?, ?, ?, 0, ?, ?)",
                         [(device, *row) for row in rows])
        for key, value in (("capacity_wh", CAPACITY), ("soc_min_pct", 1), ("soc_max_pct", 100), ("backup_reserve_pct", reserve),
                           ("max_output_w", MOST), ("packs_online", 1)):
            situations.store(conn, device, key, [(START, value)])
    if price:
        household.save(conn, {"home": {"timezone": "Europe/London", "currency": "GBP"}, "tariff": [
            {"key": "a", "direction": "import", "valid_from": "2026-10-01", "rate": situations.NIGHT}]})
    return device


@pytest.fixture
def ask(conn, tmp_path, monkeypatch):
    def answer(days, count=None, keep=()):  # keep: for asking the same service again
        now = START + days * 86400 + 60
        monkeypatch.setattr(web, "time", SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")} | {"time": lambda: now}))
        monkeypatch.setattr(history, "today", lambda zone: datetime.fromtimestamp(now, ZONE).date())
        client = keep[0] if keep else TestClient(web.create_app(tmp_path / "test.db"), base_url="http://localhost", client=("127.0.0.1", 50000))
        answer.client = client
        return client.get("/api/whatif", params={"count": days if count is None else count}).json()
    return answer


def average(found, name):
    return sum(day[name] for day in found["days"]) / len(found["days"])


@pytest.mark.parametrize("late", [(), (2, 5, 8, 11)], ids=["on time", "sometimes late"])
def test_the_gain_is_close_to_the_true_one(conn, ask, late):
    days = 14
    watts = use(days)
    rows, real = live(watts, CAPACITY, LIMIT, late)
    record(conn, rows)
    found = ask(days)
    assert (found["module_wh"], found["limit_w"], found["most_w"], found["reason"]) == (CAPACITY, LIMIT, MOST, None)
    assert found["charge_w"] == pytest.approx(1200, abs=5)
    assert len(found["days"]) == days
    for name, capacity, limit in (("module", 2 * CAPACITY, LIMIT), ("limit", CAPACITY, MOST), ("both", 2 * CAPACITY, MOST)):
        true = (real - live(watts, capacity, limit, late)[1]) / days
        assert average(found, name) == pytest.approx(true, abs=max(0.1 * true, 0.01)), name
    assert abs(average(found, "error")) < 0.01
    assert average(found, "both") > average(found, "module") > 0.05
    for name in ("module", "both"):  # more is charged at night, and less is bought by day
        assert average(found, f"{name}_cheap") < 0 < average(found, name) < average(found, name) - average(found, f"{name}_cheap")
        bought_less = (average(found, name) - average(found, f"{name}_cheap")) / DAY
        charged_more = -average(found, f"{name}_cheap") / NIGHT
        assert 1.2 < charged_more / bought_less < 1.6  # what is lost on the way, and by supplying for longer


@pytest.mark.parametrize("loss", [(1, 55), (1.04, 50), (1.1, 45)])
def test_other_losses_do_not_make_a_higher_limit_look_much_better(conn, ask, loss):
    """Nothing above the limit was ever measured. Too little is the better mistake."""
    watts = use(14)
    rows, real = live(watts, CAPACITY, LIMIT, loss=loss)
    record(conn, rows)
    found = ask(14)
    for name, capacity, limit in (("module", 2 * CAPACITY, LIMIT), ("limit", CAPACITY, MOST), ("both", 2 * CAPACITY, MOST)):
        true = (real - live(watts, capacity, limit, loss=loss)[1]) / 14
        assert 0.75 * true - 0.015 <= average(found, name) <= 1.1 * true + 0.01, name


def test_a_hob_that_switches_on_and_off_is_not_another_limit(conn, ask):
    watts = use(14)
    for day in range(0, 14, 2):  # 45 minutes before dinner, and the battery is late each time
        for i in range(day * 5760 + 17 * 240, day * 5760 + 17 * 240 + 180):
            watts[i] += 1800 * (i % 4 < 2)
    record(conn, live(watts, CAPACITY, LIMIT, lag=1)[0])
    found = ask(14)
    assert len(found["days"]) == 14 and abs(average(found, "error")) < 0.02


def test_a_cold_day_only_takes_away_itself(conn, ask):
    record(conn, live(use(14), CAPACITY, LIMIT, cold=(9,))[0])
    assert [day["day"] for day in ask(14)["days"]] == [f"2026-11-{2 + i:02}" for i in range(14) if i != 9]


def test_a_battery_that_does_not_tell_its_most(conn, ask):
    record(conn, live(use(14), CAPACITY, LIMIT)[0])
    with conn:
        conn.execute("DELETE FROM measurement WHERE metric_id = (SELECT id FROM metric WHERE key = 'max_output_w')")
    found = ask(14)
    assert found["limit_w"] is None and len(found["days"]) == 14 and abs(average(found, "error")) < 0.01


def test_days_before_the_limit_was_raised_do_not_count(conn, ask):
    watts = use(20)
    device = record(conn, live(watts[:8 * 5760], CAPACITY, LIMIT)[0])
    later = live(watts, CAPACITY, MOST)[0][8 * 5760:]
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) VALUES (?, ?, ?, ?, 0, ?, ?)",
                         [(device, *row) for row in later])
    found = ask(20)
    assert found["limit_w"] is None and found["days"][0]["day"] >= "2026-11-09"  # cooking on the 8th took long enough to tell
    assert len(found["days"]) >= 12 and abs(average(found, "error")) < 0.01


def test_days_with_gaps_are_left_out(conn, ask):
    rows, _ = live(use(14), CAPACITY, LIMIT)
    gap = range(START + 5 * 86400 + 30000, START + 5 * 86400 + 40000)
    record(conn, [row for row in rows if row[0] not in gap])
    found = ask(14)
    assert [day["day"] for day in found["days"]] == [f"2026-11-{2 + i:02}" for i in range(14) if i != 5]
    assert abs(average(found, "error")) < 0.01


@pytest.mark.parametrize("kept", [True, False])
def test_a_reserve_counts_if_it_is_kept(conn, ask, kept):
    """A larger battery keeps the same share of its charge."""
    watts = use(14)
    rows, real = live(watts, CAPACITY, LIMIT, floor=40 if kept else 1)
    record(conn, rows, reserve=40)
    found = ask(14)
    true = (real - live(watts, 2 * CAPACITY, LIMIT, floor=40 if kept else 1)[1]) / 14
    assert average(found, "module") == pytest.approx(true, abs=0.1 * true + 0.01)
    assert abs(average(found, "error")) < 0.01


def test_only_days_with_the_battery_as_it_is_now(conn, ask):
    device = record(conn, live(use(14), CAPACITY, LIMIT)[0])
    with conn:
        conn.execute("UPDATE measurement SET value = 2500 WHERE metric_id = (SELECT id FROM metric WHERE key = 'capacity_wh')")
        situations.store(conn, device, "capacity_wh", [(START + 4 * 86400 + 50000, CAPACITY)])
    assert [day["day"] for day in ask(14)["days"]][0] == "2026-11-07"


def test_an_empty_battery_can_still_get_a_higher_limit(conn, ask):
    """It says that it can supply 0 or 1 W while it is empty, and while it is charged."""
    device = record(conn, live(use(3), CAPACITY, LIMIT)[0])
    with conn:
        situations.store(conn, device, "max_output_w", [(START + 2 * 86400, 2644), (START + 3 * 86400 - 7200, 1), (START + 3 * 86400 - 60, 0)])
    found = ask(3, count=0)
    assert (found["limit_w"], found["most_w"]) == (LIMIT, 2650)
    with conn:  # one odd reading, and a battery that holds a little less than it did
        situations.store(conn, device, "max_output_w", [(START + 2 * 86400 + 60, 65535)])
        situations.store(conn, device, "capacity_wh", [(START + 2 * 86400 + 60, CAPACITY - 40)])
    found = ask(3)
    assert found["most_w"] == 2650 and len(found["days"]) == 3
    with conn:  # nothing but readings of an empty battery
        conn.execute("UPDATE measurement SET value = 1 WHERE metric_id = (SELECT id FROM metric WHERE key = 'max_output_w')")
    assert ask(3, count=0)["limit_w"] is None


def test_another_module_is_noticed_while_the_service_runs(conn, ask):
    device = record(conn, live(use(4), CAPACITY, LIMIT)[0])
    assert len(ask(4)["days"]) == 4
    with conn:
        situations.store(conn, device, "capacity_wh", [(START + 4 * 86400, 2 * CAPACITY)])
    found = ask(4, keep=[ask.client])
    assert (found["module_wh"], found["days"], found["reason"]) == (2 * CAPACITY, [], "few")  # those days had the smaller battery


def test_what_cannot_be_added_is_not_offered(conn, ask):
    device = record(conn, live(use(3), CAPACITY, LIMIT)[0])
    assert ask(3, count=0) == {"module_wh": CAPACITY, "limit_w": LIMIT, "most_w": MOST, "charge_w": None, "reason": None, "days": []}
    with conn:
        conn.execute("UPDATE measurement SET value = 850 WHERE metric_id = (SELECT id FROM metric WHERE key = 'max_output_w')")
    found = ask(3)
    assert found["limit_w"] is None and set(found["days"][0]) == {"day", "error", "module", "module_cheap"}
    with conn:
        conn.execute("UPDATE measurement SET value = 3 WHERE metric_id = (SELECT id FROM metric WHERE key = 'packs_online')")
    assert ask(3)["module_wh"] == pytest.approx(CAPACITY / 3)
    with conn:  # with solar panels, nothing yet
        conn.execute("UPDATE system_sample SET solar_w = 1000 WHERE ts >= ? AND ts < ?", (START + 86400, START + 86400 + 7200))
        situations.store(conn, device, "solar_kwh", [(START + 86400 + s, s / 3600) for s in range(0, 7201, 300)])
    assert ask(3) == {"module_wh": None, "limit_w": None, "most_w": None, "charge_w": None, "reason": None, "days": []}


def test_it_says_why_nothing_is_known(conn, ask):
    nothing = ask(2)
    assert nothing["module_wh"] is None and nothing["days"] == []  # no battery, no prices
    rows = live(use(6), CAPACITY, LIMIT)[0]
    record(conn, rows, price=False)
    assert ask(6)["module_wh"] is None
    household.save(conn, {"home": {"timezone": "Europe/London", "currency": "GBP"}, "tariff": [{
        "key": "a", "direction": "import", "valid_from": "2026-10-01",
        "rate": [{"label": "Noon", "price_per_kwh": 0.05, "from": "12:00", "to": "13:00"}, {"label": "Day", "price_per_kwh": 0.3}]}]})
    assert ask(6)["reason"] == "times"  # it charges at night, and not when it is cheapest
    for since, rate in (("2026-10-01", [{"label": "Day", "price_per_kwh": 0.3}]), ("2026-11-04", situations.NIGHT)):  # one price, and then two
        document = household.document(conn)
        document["tariff"] = [{"key": "a", "direction": "import", "valid_from": "2026-10-01", "rate": [{"label": "Day", "price_per_kwh": 0.3}],
                               **({"valid_to": "2026-11-03"} if since > "2026-10-01" else {})}]
        if since > "2026-10-01":
            document["tariff"].append({"key": "b", "direction": "import", "valid_from": since, "rate": rate})
        household.save(conn, document)
        found = ask(6)
        assert (found["reason"], [day["day"] for day in found["days"]][:1]) == (("flat", []) if since == "2026-10-01" else (None, [since]))
    assert whatif.replay([("a", None)], CAPACITY, {})[0] == "few"
