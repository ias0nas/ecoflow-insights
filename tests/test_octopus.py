"""Prices from Octopus Energy, with a stand-in for them."""
import json
import time
from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import fake_octopus
import pytest
from fake_octopus import KEY, nights, rate
from fastapi.testclient import TestClient

from ecoflow_insights import db, household, logger, octopus, web

LONDON = ZoneInfo("Europe/London")
GO = "GO-VAR-22-10-14"
INTELLIGENT = "IOG-MADE-UP-26-09-01"
BETWEEN = "A super low rate between 23:30 - 05:30 every night, plus it smart-charges your car."


def at(text):
    return int(datetime.fromisoformat(text).replace(tzinfo=LONDON).timestamp())


NOW = at("2026-12-16T12:00")


@pytest.fixture
def clock(monkeypatch):
    """The time as Octopus and the page see it, which a test can move."""
    clock = SimpleNamespace(now=NOW)
    frozen = SimpleNamespace(**{k: getattr(time, k) for k in dir(time) if not k.startswith("_")} | {"time": lambda: clock.now})
    monkeypatch.setattr(octopus, "time", frozen)
    monkeypatch.setattr(web, "time", frozen)
    monkeypatch.setattr(octopus, "datetime", type("Then", (datetime,), {"now": classmethod(lambda cls, tz=None: datetime.fromtimestamp(clock.now, tz))}))
    return clock


@pytest.fixture
def supplier(monkeypatch, clock):
    server = fake_octopus.start()
    monkeypatch.setattr(octopus, "URL", server.url)
    server.sell(INTELLIGENT, "Intelligent Octopus Go", BETWEEN, standard_unit_rates=[], day_unit_rates=[rate(30, "2026-10-01T00:00:00Z")],
                night_unit_rates=[rate(8, "2026-10-01T00:00:00Z")], standing_charges=[rate(50, "2026-10-01T00:00:00Z")])
    server.sell(GO, "Octopus Go", standard_unit_rates=nights("2026-11-20", 28, 9, 32), standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def path(conn, tmp_path):
    """A recording that began on 10 December."""
    device = logger.register_device(conn, "ES21TEST00000001", "STREAM 5000", "127.0.0.1", 502, NOW)
    with conn:
        conn.execute("INSERT INTO system_sample (device_id, ts, home_w) VALUES (?, ?, 300)", (device, at("2026-12-10T09:00")))
    return tmp_path / "test.db"


def manual(conn, currency="GBP", *more, **changes):
    household.save(conn, {"home": {"timezone": "Europe/London", "currency": currency}, "tariff": [
        {"key": "mine", "name": "My own", "direction": "import", "valid_from": "2026-09-01", "rate": [{"label": "all", "price_per_kwh": 0.4}], **changes}, *more]})


def began(conn, day):
    """A recording that began earlier."""
    with conn:
        conn.execute("UPDATE system_sample SET ts = ?", (at(f"{day}T09:00"),))


def told(conn, direction="import"):
    return [t for t in household.document(conn)["tariff"] if t["direction"] == direction]


def price(conn, text, direction="import"):
    found = household.PriceBook(conn).at(direction, at(text))
    return found and found.per_kwh


def test_a_day_and_a_night_price(conn, path, supplier):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", "2027-10-21T00:00:00+01:00"))
    octopus.Octopus(path).connect(f" {KEY}\n")
    assert told(conn) == [{"key": "octopus-import-2026-10-21", "name": "Intelligent Octopus Go", "direction": "import",
                           "valid_from": "2026-10-21", "valid_to": "2027-10-20", "timezone": "Europe/London", "standing_charge_per_day": 0.5,
                           "rate": [{"label": "Night", "price_per_kwh": 0.08, "from": "23:30", "to": "05:30"}, {"label": "Day", "price_per_kwh": 0.3}]}]
    assert [price(conn, f"2026-12-16T{t}") for t in ("05:29", "05:30", "23:29", "23:30")] == [0.08, 0.3, 0.3, 0.08]
    assert household.document(conn)["home"] == {"name": "Home", "timezone": "Europe/London", "currency": "GBP"}


def test_the_key_stays_in_its_own_file(conn, path, supplier):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    octopus.Octopus(path).connect(KEY)
    file = path.with_name("test-octopus.json")
    assert json.loads(file.read_text())["key"] == KEY and file.stat().st_mode & 0o777 == 0o600
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    everything = b"".join(p.read_bytes() for p in path.parent.iterdir() if p.is_file() and p != file)
    assert KEY.encode() not in everything
    assert b"Secret Street" not in everything + file.read_bytes()  # what else Octopus says about the home is not kept
    assert octopus.Octopus(path).connected  # after a restart


def test_hours_in_every_day_become_one_tariff_until_the_price_changes(conn, path, supplier):
    began(conn, "2026-11-20")
    supplier.sell(GO, "Octopus Go", standard_unit_rates=nights("2026-11-20", 15, 9, 32) + nights("2026-12-05", 13, 10, 33),
                  standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    supplier.agree((GO, "2026-11-20T00:00:00Z", None))
    octopus.Octopus(path).connect(KEY)
    # The first half-hour is not known here, so that day cannot be used
    assert [(t["valid_from"], t.get("valid_to"), len(t["rate"])) for t in told(conn)] == [("2026-11-21", "2026-12-04", 2), ("2026-12-05", None, 2)]
    assert price(conn, "2026-12-01T01:00") == 0.09 and price(conn, "2026-12-08T01:00") == 0.1 and price(conn, "2027-02-01T12:00") == 0.33


def test_prices_that_change_all_the_time(conn, path, supplier, clock):
    slots = [rate(10 + n % 37, f"2026-12-{day:02}T{hour:02}:{half}:00Z", f"2026-12-{day:02}T{hour:02}:30:00Z" if half == "00" else
                  f"2026-12-{day + (hour == 23):02}T{(hour + 1) % 24:02}:00:00Z") for n, (day, hour, half) in
             enumerate((d, h, m) for d in range(1, 17) for h in range(24) for m in ("00", "30"))]
    supplier.sell("AGILE-24-10-01", "Agile Octopus", standard_unit_rates=slots, standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    supplier.agree(("AGILE-24-10-01", "2026-12-01T00:00:00Z", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    (only,) = told(conn)
    assert only["dynamic"] and only["rate"] == [] and only["valid_from"] == "2026-12-01"
    n = (15 - 1) * 48 + 2 * 7 + 1
    assert price(conn, "2026-12-15T07:45") == pytest.approx((10 + n % 37) / 100)
    assert price(conn, "2026-12-17T01:00") is None  # not known yet, which is not the same as free
    assert not connection.due(clock.now + 1800)
    assert connection.due(at("2026-12-16T19:30"))  # the last known price is about to end
    clock.now = at("2026-12-16T19:30")
    supplier.products["AGILE-24-10-01"][2]["standard-unit-rates"].append(rate(20, "2026-12-17T00:00:00Z", "2026-12-18T00:00:00Z"))
    connection.check()
    assert price(conn, "2026-12-17T01:00") == 0.2 and not connection.due(clock.now + 7200)


def test_a_price_a_day(conn, path, supplier):
    days = [rate(20 + n, f"2026-12-{14 + n}T00:00:00Z", f"2026-12-{15 + n}T00:00:00Z") for n in range(3)]
    supplier.sell("SILVER-26-12-01", "Octopus Tracker", more={"is_tracker": True}, standard_unit_rates=days, standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    supplier.agree(("SILVER-26-12-01", "2026-12-14T00:00:00Z", None))
    octopus.Octopus(path).connect(KEY)
    assert told(conn)[0]["dynamic"] and [price(conn, f"2026-12-{d}T12:00") for d in (14, 15, 16)] == [0.2, 0.21, 0.22]


def test_many_prices_come_in_pages(conn, path, supplier):
    supplier.sell(GO, "Octopus Go", standard_unit_rates=nights("2024-01-01", 1090, 9, 32), standing_charges=[rate(45, "2023-01-01T00:00:00Z")])
    supplier.agree((GO, "2023-06-01T00:00:00Z", None))
    with conn:
        conn.execute("UPDATE system_sample SET ts = ?", (at("2024-04-01T12:00"),))
    octopus.Octopus(path).connect(KEY)
    assert max(int(query["page"]) for _, query in supplier.log if query and "page" in query) == 2


def test_a_change_of_tariff_and_one_that_starts_next_month(conn, path, supplier):
    supplier.sell("NEXT-27", "Next Year", standard_unit_rates=[rate(25, "2027-01-01T00:00:00Z")], standing_charges=[rate(40, "2027-01-01T00:00:00Z")])
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", "2026-12-12T00:00:00Z"), (GO, "2026-12-12T00:00:00Z", "2027-01-01T00:00:00Z"),
                   ("NEXT-27", "2027-01-01T00:00:00Z", None))
    octopus.Octopus(path).connect(KEY)
    assert [(t["name"], t["valid_from"], t.get("valid_to")) for t in told(conn)] == [
        ("Intelligent Octopus Go", "2026-10-21", "2026-12-11"), ("Octopus Go", "2026-12-12", "2026-12-31"), ("Next Year", "2027-01-01", None)]


def test_what_was_entered_before_stays_and_the_rest_is_replaced(conn, path, supplier):
    later = {"key": "later", "name": "Later", "direction": "import", "valid_from": "2026-11-01", "rate": [{"label": "all", "price_per_kwh": 0.5}]}
    sold = {"key": "sold", "name": "Sold", "direction": "export", "valid_from": "2026-01-01", "rate": [{"label": "all", "price_per_kwh": 0.1}]}
    manual(conn, "GBP", later, sold, valid_to="2026-10-31")
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    before = household.document(conn)
    assert connection.look(KEY)["replaced"] == ["My own", "Later"]
    assert household.document(conn) == before and not connection.connected  # looking changes nothing
    connection.connect(KEY)
    assert [(t["key"], t.get("valid_to")) for t in told(conn)] == [("mine", "2026-10-20"), ("octopus-import-2026-10-21", None)]
    assert told(conn, "export") == [{**sold, "standing_charge_per_day": 0}]  # they buy nothing from this home
    assert connection.look(KEY)["replaced"] == []


def test_prices_from_a_file_can_be_replaced(conn, path, supplier):
    manual(conn, valid_from="2026-12-01", dynamic=True)
    household.store_prices(conn, "mine", [(at("2026-12-15T00:00"), at("2026-12-16T00:00"), 0.7)])
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    octopus.Octopus(path).connect(KEY)
    assert len(told(conn)) == 1 and price(conn, "2026-12-15T12:00") == 0.3


def test_what_is_sold(conn, path, supplier):
    supplier.sell("OUTGOING", "Outgoing Octopus", standard_unit_rates=[rate(12, "2026-01-01T00:00:00Z")])
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    supplier.agree(("OUTGOING", "2026-11-01T00:00:00Z", None), export=True)
    octopus.Octopus(path).connect(KEY)
    assert [t["key"] for t in told(conn, "export")] == ["octopus-export-2026-11-01"] and price(conn, "2026-12-15T12:00", "export") == 0.12


def test_only_the_price_for_direct_debit_counts(conn, path, supplier):
    supplier.sell("VAR", "Flexible Octopus", standard_unit_rates=[rate(28, "2026-01-01T00:00:00Z", payment="NON_DIRECT_DEBIT"),
                  rate(26, "2026-01-01T00:00:00Z", payment="DIRECT_DEBIT")], standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    supplier.agree(("VAR", "2026-10-01T00:00:00+01:00", None))
    octopus.Octopus(path).connect(KEY)
    assert told(conn)[0]["rate"] == [{"label": "Standard", "price_per_kwh": 0.26}]


def test_the_home_before_this_one_does_not_count(conn, path, supplier):
    supplier.agree((GO, "2020-01-01T00:00:00Z", None), moved_out="2026-10-01T00:00:00Z")
    supplier.homes.append({"moved_out_at": None, "electricity_meter_points": []})
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    octopus.Octopus(path).connect(KEY)
    assert [t["name"] for t in told(conn)] == ["Intelligent Octopus Go"]


def refused(path, key=KEY):
    with pytest.raises(octopus.Problem) as problem:
        octopus.Octopus(path).connect(key)
    assert not octopus.Octopus(path).connected
    return str(problem.value)


def test_what_cannot_be_used_is_said(conn, path, supplier):
    assert "no electricity from Octopus" in refused(path)
    supplier.agree((GO, "2025-01-01T00:00:00Z", None))
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    assert "more than one electricity meter" in refused(path)
    supplier.homes.clear()
    supplier.sell("VAR", "Flexible Octopus", day_unit_rates=[rate(30, "2026-01-01T00:00:00Z")], night_unit_rates=[rate(15, "2026-01-01T00:00:00Z")])
    supplier.agree(("VAR", "2026-10-01T00:00:00+01:00", None))
    assert "does not say when it begins" in refused(path)
    supplier.homes.clear()
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    manual(conn, "EUR")
    assert "in EUR" in refused(path)
    assert household.document(conn)["tariff"][0]["key"] == "mine"


def test_a_key_that_is_wrong(conn, path, supplier):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    for other in ("", "my password", "sk_live_", "GOCSPX-abcdefghijk"):
        assert "does not look like a key" in refused(path, other)
    assert not supplier.log  # something else that was copied goes nowhere
    assert "does not accept this key" in refused(path, "sk_test_somethingelse")


def test_once_a_day_and_again_after_an_hour_if_it_failed(conn, path, supplier, clock):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    assert not connection.due(NOW)
    connection.connect(KEY)
    before = household.revision(household.document(conn))
    assert not connection.due(NOW + 80000) and connection.due(NOW + 86400)
    assert connection.due(NOW - 9000)  # the clock was ahead when it was saved
    clock.now = NOW + 86400
    for supplier.failing, says in (0, "could not be reached"), (500, "busy"), (400, "not expected"):
        connection.check()
        assert says in connection.status()["error"]["text"] and not connection.status()["error"]["reconnect"]
        assert not connection.due(clock.now + 3000) and connection.due(clock.now + 3600)
    assert price(conn, "2026-12-17T12:00") == 0.3  # what is known stays
    supplier.failing = None
    connection.check()
    assert connection.status()["error"] is None and connection.status()["checked_at"] == clock.now
    assert household.revision(household.document(conn)) == before  # nothing changed, so nobody who has the form open is disturbed
    supplier.products[INTELLIGENT][2]["day-unit-rates"][:] = [rate(30, "2026-10-01T00:00:00Z", "2026-12-17T00:00:00Z"), rate(33, "2026-12-17T00:00:00Z")]
    connection.check()
    assert price(conn, "2026-12-16T12:00") == 0.3 and price(conn, "2026-12-17T12:00") == 0.33


def test_a_key_that_was_withdrawn(conn, path, supplier, clock):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    supplier.key = "sk_test_newnewnew"
    clock.now += 86400
    connection.check()
    assert connection.status()["error"]["reconnect"] and not connection.due(clock.now + 10 * 86400)
    connection.connect(supplier.key)
    assert connection.status()["error"] is None


def test_an_answer_nobody_thought_of(conn, path, supplier, clock, monkeypatch, capsys):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    monkeypatch.setattr(octopus, "_send", lambda *args, **options: {"data": {}})
    connection.check()
    assert "not expected" in connection.status()["error"]["text"] and "KeyError" in capsys.readouterr().err


def test_disconnecting_keeps_the_prices(conn, path, supplier):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    connection.disconnect()
    assert not path.with_name("test-octopus.json").exists() and not connection.connected and not connection.due(NOW + 10 * 86400)
    assert price(conn, "2026-12-16T12:00") == 0.3


def test_after_leaving_octopus_the_price_ends(conn, path, supplier, clock):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    supplier.homes[0]["electricity_meter_points"][0]["agreements"][0]["valid_to"] = "2026-12-14T00:00:00Z"
    clock.now += 86400
    connection.check()
    assert price(conn, "2026-12-13T12:00") == 0.3 and price(conn, "2026-12-14T12:00") is None
    assert connection.status()["error"] is None and connection.status()["tariff"] is None
    assert "no electricity from Octopus" in str(pytest.raises(octopus.Problem, connection.look, KEY).value)  # that is for a new connection


def test_after_moving_out_the_price_ends(conn, path, supplier, clock):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    supplier.homes[0]["moved_out_at"] = "2026-12-15T00:00:00Z"
    connection.check()
    assert price(conn, "2026-12-14T12:00") == 0.3 and price(conn, "2026-12-15T12:00") is None


@pytest.mark.parametrize("part", ["/accounts/", "/graphql/", "standing-charges"])
def test_the_key_does_not_follow_to_another_address(conn, path, supplier, monkeypatch, part):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    came = []
    class Elsewhere(BaseHTTPRequestHandler):
        def do_GET(self):
            came.append(dict(self.headers))
            self.send_response(200)
            self.end_headers()
        do_POST = do_GET
        log_message = lambda self, *args: None

    other = HTTPServer(("127.0.0.1", 0), Elsewhere)
    threading.Thread(target=other.serve_forever, daemon=True).start()
    def leads_away(real):
        def answer(self):
            if part not in self.path:
                return real(self)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(302)
            self.send_header("Location", f"http://127.0.0.1:{other.server_port}/")
            self.send_header("Content-Length", "0")
            self.end_headers()
        return answer
    for method in "do_GET", "do_POST":
        monkeypatch.setattr(fake_octopus.Handler, method, leads_away(getattr(fake_octopus.Handler, method)))
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    try:
        assert octopus.STRANGE[:-1] in refused(path) or part == "standing-charges"
    finally:
        other.shutdown()
        other.server_close()
    assert not came


@pytest.mark.parametrize("charges", [[], None])
def test_a_standing_charge_that_is_missing_is_not_zero(conn, path, supplier, charges):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    kinds = supplier.products[INTELLIGENT][2]
    if charges is None:
        del kinds["standing-charges"]
    else:
        kinds["standing-charges"] = charges
    connection.check()
    assert "no standing charge" in connection.status()["error"]["text"] and told(conn)[0]["standing_charge_per_day"] == 0.5


def test_a_day_of_its_own(conn, path, supplier):
    """From the real prices of Flux: the new price only begins at 19:00."""
    began(conn, "2026-12-01")
    old = [(f"2026-12-{d:02}", 24, 34) for d in range(1, 8)]
    slots = [slot for day, low, high in old for slot in (rate(low, f"{day}T00:00:00Z", f"{day}T16:00:00Z"), rate(high, f"{day}T16:00:00Z", f"{day}T19:00:00Z"),
                                                         rate(low if day != "2026-12-07" else 26, f"{day}T19:00:00Z", f"{day[:8]}{int(day[8:]) + 1:02}T00:00:00Z"))]
    slots += [slot for d in range(8, 18) for slot in (rate(26, f"2026-12-{d:02}T00:00:00Z", f"2026-12-{d:02}T16:00:00Z"), rate(36, f"2026-12-{d:02}T16:00:00Z", f"2026-12-{d:02}T19:00:00Z"),
                                                      rate(26, f"2026-12-{d:02}T19:00:00Z", f"2026-12-{d + 1:02}T00:00:00Z"))]
    supplier.sell("FLUX", "Octopus Flux Import", standard_unit_rates=slots, standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    supplier.agree(("FLUX", "2026-12-01T00:00:00Z", None))
    octopus.Octopus(path).connect(KEY)
    assert [price(conn, f"2026-12-07T{t}") for t in ("12:00", "17:00", "20:00")] == [0.24, 0.34, 0.26]
    assert [price(conn, f"2026-12-{t}") for t in ("06T20:00", "08T12:00", "08T17:00")] == [0.24, 0.26, 0.36]


def test_what_was_corrected_by_hand_is_named(conn, path, supplier):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    connection.disconnect()
    assert connection.look(KEY)["replaced"] == []
    data = household.document(conn)
    data["tariff"][0]["rate"][-1]["price_per_kwh"] = 0.31
    household.save(conn, data)
    assert connection.look(KEY)["replaced"] == ["Intelligent Octopus Go"]


def test_a_restore_does_not_reach_further_back(conn, path, supplier):
    manual(conn, valid_from="2026-01-01")
    supplier.sell("VAR", "Flexible Octopus", standard_unit_rates=[rate(26, "2020-01-01T00:00:00Z")], standing_charges=[rate(45, "2020-01-01T00:00:00Z")])
    supplier.agree(("VAR", "2020-01-01T00:00:00Z", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    before = [(t["key"], t["valid_from"]) for t in told(conn)]
    assert before == [("mine", "2026-01-01"), ("octopus-import-2026-09-01", "2026-09-01")]
    with conn:
        conn.execute("INSERT INTO system_sample (device_id, ts, home_w) SELECT id, ?, 300 FROM device", (at("2026-03-01T09:00"),))
    connection.check()
    assert [(t["key"], t["valid_from"]) for t in told(conn)] == before and connection.status()["error"] is None


def test_the_prices_of_the_next_supplier_stay(conn, path, supplier):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", "2027-01-10T00:00:00Z"))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    following = {"key": "next", "name": "Next", "direction": "import", "valid_from": "2027-01-10", "rate": [{"label": "all", "price_per_kwh": 0.2}]}
    data = household.document(conn)
    household.save(conn, {**data, "tariff": [*data["tariff"], following]})
    connection.check()
    assert price(conn, "2027-01-09T12:00") == 0.3 and price(conn, "2027-01-10T12:00") == 0.2


def test_the_next_supplier_begins_when_octopus_ends(conn, path, supplier):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", "2027-01-10T00:00:00Z"))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    following = {"key": "next", "name": "Next", "direction": "import", "valid_from": "2027-01-10", "rate": [{"label": "all", "price_per_kwh": 0.2}]}
    data = household.document(conn)
    data["tariff"][0]["valid_to"] = "2027-01-08"  # as someone would have to, to make room for one that begins a day early
    household.save(conn, {**data, "tariff": [*data["tariff"], {**following, "valid_from": "2027-01-09"}]})
    for _ in range(2):
        connection.check()
        assert connection.status()["error"] is None
        assert price(conn, "2027-01-09T12:00") == 0.3 and price(conn, "2027-01-10T12:00") == price(conn, "2027-06-01T12:00") == 0.2


def test_a_tariff_from_before_the_recording_is_left_out(conn, path, supplier):
    supplier.agree((GO, "2025-10-01T00:00:00+01:00", "2026-11-25T00:00:00Z"), (INTELLIGENT, "2026-11-25T00:00:00Z", None))
    connection = octopus.Octopus(path)
    assert [t["name"] for t in connection.look(KEY)["tariffs"]] == ["Intelligent Octopus Go"]
    connection.connect(KEY)
    only = told(conn)
    assert [t["valid_from"] for t in only] == ["2026-11-25"]
    # An earlier version stored it, and it goes away by itself. What someone typed in for that time does not.
    data = household.document(conn)
    old = {**only[0], "valid_from": "2026-10-10", "valid_to": "2026-11-24"}
    household.save(conn, {**data, "tariff": [{**old, "key": "octopus-import-2026-10-10"}, {**old, "key": "typed", "valid_from": "2026-01-01", "valid_to": "2026-10-09"}, *only]})
    connection.check()
    assert [t["key"] for t in told(conn)] == ["typed", "octopus-import-2026-11-25"] and connection.status()["error"] is None


def test_only_selling_ends(conn, path, supplier):
    supplier.sell("OUTGOING", "Outgoing Octopus", standard_unit_rates=[rate(12, "2026-01-01T00:00:00Z")])
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    supplier.agree(("OUTGOING", "2026-11-01T00:00:00Z", None), export=True)
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    supplier.homes[0]["electricity_meter_points"][1]["agreements"][0]["valid_to"] = "2026-12-14T00:00:00Z"
    connection.check()
    assert price(conn, "2026-12-13T12:00", "export") == 0.12 and price(conn, "2026-12-14T12:00", "export") is None
    assert price(conn, "2026-12-14T12:00") == 0.3


def test_a_standing_charge_that_is_only_known_for_later(conn, path, supplier):
    began(conn, "2026-10-25")
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    supplier.products[INTELLIGENT][2]["standing-charges"] = [rate(60, "2026-12-01T00:00:00Z")]
    connection.check()
    book = household.PriceBook(conn)
    assert [book.standing_charge(datetime(2026, m, 15).date()) for m in (11, 12)] == [0.5, 0.6] and price(conn, "2026-11-15T12:00") == 0.3


def test_an_agreement_that_changes_during_a_day(conn, path, supplier):
    supplier.agree((GO, "2026-11-25T00:00:00Z", "2026-12-12T14:00:00Z"), (INTELLIGENT, "2026-12-12T14:00:00Z", None))
    octopus.Octopus(path).connect(KEY)
    assert [(t["valid_from"], t.get("valid_to")) for t in told(conn)] == [("2026-11-25", "2026-12-11"), ("2026-12-12", None)]


def test_other_prices_without_direct_debit_are_mentioned(conn, path, supplier):
    supplier.sell("VAR", "Flexible Octopus", standard_unit_rates=[rate(28, "2026-01-01T00:00:00Z", payment="NON_DIRECT_DEBIT"),
                  rate(26, "2026-01-01T00:00:00Z", payment="DIRECT_DEBIT")], standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    supplier.agree(("VAR", "2026-10-01T00:00:00+01:00", None))
    (note,) = octopus.Octopus(path).look(KEY)["notes"]
    assert "direct debit" in note


def test_an_answer_without_end(conn, path, supplier, monkeypatch):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    real, asked = octopus._send, []
    def send(way, query=None, **options):
        if "standing" not in way:
            return real(way, query, **options)
        asked.append(way)
        return {**real(way, {**query, "page": 1}), "next": "more"}
    monkeypatch.setattr(octopus, "_send", send)
    assert refused(path) == octopus.STRANGE and len(asked) <= octopus.MOST_PAGES


@pytest.mark.parametrize("answer", [[], None, "text", {"data": None}, {"data": {"obtainKrakenToken": {}}}])
def test_a_strange_answer_while_connecting(conn, path, supplier, monkeypatch, answer):
    monkeypatch.setattr(octopus, "_send", lambda *args, **options: answer)
    assert refused(path) == octopus.STRANGE


# ---- Extra cheap half-hours
@pytest.fixture
def connected(conn, path, supplier, clock):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    supplier.extra = {at(f"2026-12-{t}"): 8 for t in ("12T14:00", "12T14:30", "09T10:00", "16T10:00")}  # before the recording, two, and today
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    return connection


def test_the_night_price_while_the_car_charges(conn, connected):
    assert [price(conn, f"2026-12-12T{t}") for t in ("13:59", "14:00", "14:59", "15:00", "23:30")] == [0.3, 0.08, 0.08, 0.3, 0.08]
    assert price(conn, "2026-12-09T10:00") == 0.3 and price(conn, "2026-12-16T10:00") == 0.3  # not asked about, and not known yet
    assert connected.status()["extra"] == 2 and connected.status()["error"] is None
    assert len(told(conn)) == 1 and not told(conn)[0].get("dynamic")  # for the user it is still one tariff
    assert household.PriceBook(conn).at("import", at("2026-12-12T14:10")).label == household.EXTRA


def test_what_the_dashboard_makes_of_it(conn, path, connected):
    device = conn.execute("SELECT id FROM device").fetchone()[0]
    start = at("2026-12-12T14:00")
    with conn:
        conn.executemany("INSERT INTO system_sample (device_id, ts, home_w, grid_w, solar_w, battery_w, soc_pct) VALUES (?, ?, 1000, 1000, 0, 0, 50)",
                         [(device, ts) for ts in range(start - 3600, start + 7200, 10)])
    client = TestClient(web.create_app(path), base_url="http://localhost", client=("127.0.0.1", 50000))
    for flows, costs in ((d["flows"], d["costs"]) for d in (client.get("/api/day/2026-12-12").json(), client.get("/api/days?count=2&end=2026-12-12").json()["days"][1])):
        assert flows["cheap_to_home"] == pytest.approx(1, abs=0.01) and flows["grid_to_home"] == pytest.approx(2, abs=0.01)
        assert costs["cheap_to_home"] == pytest.approx(0.08, abs=0.001) and costs["grid_to_home"] == pytest.approx(0.6, abs=0.01)


def test_half_hours_next_to_the_night_are_one_cheap_time():
    book = [(0, 10, household.Price(0.3, "Day", "x")), (10, 20, household.Price(0.08, household.EXTRA, "x")), (20, 30, household.Price(0.08, "Night", "x"))]
    from ecoflow_insights import history
    assert history.cheap_times(book) == [(10, 30)]


def test_the_next_day_and_a_corrected_bill(conn, connected, supplier, clock):
    clock.now += 86400
    del supplier.extra[at("2026-12-12T14:30")]
    connected.check()
    assert connected.status()["extra"] == 2
    assert [price(conn, f"2026-12-{t}") for t in ("12T14:00", "12T14:30", "16T10:00")] == [0.08, 0.3, 0.08]
    clock.now += 20 * 86400
    supplier.log.clear()
    connected.check()
    assert [query for path, query in supplier.log if path == "costs"] == [("2026-12-10", "2026-12-23"), ("2026-12-24", "2027-01-05")]  # ten days again
    clock.now += 86400
    supplier.log.clear()
    supplier.extra.clear()
    connected.check()
    assert [query for path, query in supplier.log if path == "costs"] == [("2026-12-26", "2027-01-06")]
    assert price(conn, "2026-12-16T10:00") == 0.08  # what was settled long ago stays


@pytest.mark.parametrize("off", [-0.9, 0.9])
def test_a_bill_that_is_rounded_in_another_way(conn, path, supplier, off):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    supplier.products[INTELLIGENT][2]["day-unit-rates"][:] = [rate(30 + off, "2026-10-01T00:00:00Z")]
    supplier.products[INTELLIGENT][2]["night-unit-rates"][:] = [rate(8 + off, "2026-10-01T00:00:00Z")]
    supplier.extra = {at("2026-12-12T14:00"): 8}
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    assert connection.status()["extra"] == 1 and price(conn, "2026-12-12T14:00") == price(conn, "2026-12-12T03:00") == pytest.approx((8 + off) / 100)
    assert price(conn, "2026-12-12T12:00") == pytest.approx((30 + off) / 100)


def test_a_long_recording_is_asked_about_in_parts(conn, path, supplier):
    began(conn, "2025-01-01")
    for kind in "day-unit-rates", "night-unit-rates", "standing-charges":
        supplier.products[INTELLIGENT][2][kind][0]["valid_from"] = "2025-01-01T00:00:00Z"
    supplier.agree((INTELLIGENT, "2025-06-01T00:00:00+01:00", None))
    octopus.Octopus(path).connect(KEY)
    asked = [query for path, query in supplier.log if path == "costs"]
    assert asked[0][0] == "2026-05-29" and asked[-1][1] == "2026-12-15" and len(asked) == 15
    assert all(a[1] < b[0] for a, b in zip(asked, asked[1:]))


def test_coming_to_and_leaving_intelligent_go(conn, path, supplier, clock):
    began(conn, "2026-11-26")
    supplier.agree((GO, "2026-11-25T00:00:00Z", "2026-12-05T00:00:00Z"), (INTELLIGENT, "2026-12-05T00:00:00Z", None))
    supplier.extra = {at(f"2026-12-{t}"): 8 for t in ("05T10:00", "12T14:00", "16T10:00")}
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    assert connection.status()["extra"] == 2 and connection.status()["error"] is None
    supplier.sell(GO, "Octopus Go", standard_unit_rates=nights("2026-11-20", 40, 9, 32), standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    agreements = supplier.homes[0]["electricity_meter_points"][0]["agreements"]
    agreements[1]["valid_to"] = "2026-12-17T00:00:00Z"
    agreements.append({**agreements[0], "valid_from": "2026-12-17T00:00:00Z", "valid_to": None})
    clock.now += 86400 + 3600
    connection.check()  # the last day of a tariff that has already ended
    assert connection.status()["extra"] == 3 and price(conn, "2026-12-16T10:00") == 0.08 and connection.status()["error"] is None
    fresh = path.with_name("other.db")
    with db.connect(fresh) as other:
        other.execute("INSERT INTO device VALUES (1, 'x', 'x', 'x', 1, 1, 1)")
        other.execute("INSERT INTO system_sample (device_id, ts, home_w) VALUES (1, ?, 300)", (at("2026-11-26T09:00"),))
    late = octopus.Octopus(fresh)
    late.connect(KEY)
    assert late.status()["extra"] == 3


def test_from_an_older_intelligent_go_to_a_newer_one(conn, path, supplier):
    supplier.products["INTELLI-VAR-22-10-14"] = supplier.products[INTELLIGENT]
    supplier.agree(("INTELLI-VAR-22-10-14", "2026-10-21T00:00:00+01:00", "2026-12-12T00:00:00Z"), (INTELLIGENT, "2026-12-12T00:00:00Z", None))
    supplier.extra = {at("2026-12-13T14:00"): 8}
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    assert [query for path, query in supplier.log if path == "costs"] == [("2026-12-10", "2026-12-11"), ("2026-12-12", "2026-12-15")]
    assert connection.status()["extra"] == 1 and connection.status()["error"] is None and price(conn, "2026-12-13T14:00") == 0.08


def test_a_bill_that_is_not_there_changes_nothing(conn, connected, supplier, clock):
    supplier.missing = {f"2026-12-{day}" for day in range(10, 32)}
    supplier.extra[at("2026-12-20T10:00")] = 8
    for _ in range(13):
        clock.now += 86400
        connected.check()
        assert connected.status()["extra"] == 2 and connected.status()["error"] is None
    supplier.missing = set()
    clock.now += 86400
    connected.check()
    assert connected.status()["extra"] == 4 and price(conn, "2026-12-16T10:00") == price(conn, "2026-12-20T10:00") == 0.08


def test_a_day_that_never_comes_is_given_up(conn, connected, supplier, clock):
    supplier.missing = {"2026-12-17"}
    clock.now += 60 * 86400
    connected.check()
    clock.now += 86400
    supplier.log.clear()
    connected.check()
    assert [query[0] for path, query in supplier.log if path == "costs"] == ["2027-02-03"]


def test_half_hours_that_the_database_lost_are_asked_again(conn, connected, supplier, clock):
    clock.now += 30 * 86400
    connected.check()
    assert connected.status()["extra"] == 3
    with conn:
        conn.execute("DELETE FROM tariff_price")
    clock.now += 86400
    connected.check()
    assert connected.status()["extra"] == 3 and price(conn, "2026-12-12T14:00") == 0.08


def test_a_tariff_without_such_a_list(conn, path, supplier):
    supplier.agree((GO, "2026-11-25T00:00:00Z", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    assert connection.status()["extra"] is None and not [p for p, _ in supplier.log if p == "costs"]  # not even asked
    supplier.homes.clear()
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    supplier.billing = "unsupported"
    connection.check()
    assert connection.status()["extra"] is None and connection.status()["error"] is None


@pytest.mark.parametrize("code", ["KT-CT-7899", "KT-GB-4305"])
def test_if_only_the_extra_half_hours_fail(conn, connected, supplier, clock, code):
    supplier.billing = code
    supplier.products[INTELLIGENT][2]["day-unit-rates"][:] = [rate(30, "2026-10-01T00:00:00Z", "2026-12-17T00:00:00Z"), rate(33, "2026-12-17T00:00:00Z")]
    clock.now += 86400
    connected.check()
    status = connected.status()
    assert "extra cheap half-hours could not be looked up" in status["error"]["text"] and not status["error"]["reconnect"]
    assert status["extra"] == 2 and price(conn, "2026-12-12T14:00") == 0.08 and price(conn, "2026-12-17T12:00") == 0.33
    assert not connected.due(clock.now + 3000) and connected.due(clock.now + 3600)
    supplier.billing = "ok"
    connected.check()
    assert connected.status()["error"] is None and price(conn, "2026-12-16T10:00") == 0.08


def test_the_form_leaves_them_alone(conn, connected):
    household.save(conn, household.document(conn))
    assert price(conn, "2026-12-12T14:00") == 0.08
    connected.disconnect()
    assert price(conn, "2026-12-12T14:00") == 0.08
    household.save(conn, {**household.document(conn), "tariff": []})  # and they do not keep someone from deleting the tariff
    assert conn.execute("SELECT count(*) FROM tariff_price").fetchone()[0] == 0


# ---- Around it
def here(path):
    app = web.create_app(path)
    return app, TestClient(app, base_url="http://localhost", client=("127.0.0.1", 50000), headers={"Origin": "http://localhost"})


def test_prices_cannot_be_changed_somewhere_else_while_connected(conn, path, supplier, tmp_path, monkeypatch):
    from ecoflow_insights import cli
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    app, page = here(path)
    app.state.octopus.connect(KEY)
    app.state.octopus.disconnect()
    form = page.get("/api/setup").json()  # in one tab
    app.state.octopus.connect(KEY)  # and again in another
    changed = json.loads(json.dumps(form["document"]))
    changed["tariff"][0]["rate"][-1]["price_per_kwh"] = 0.99
    answer = page.put("/api/setup", json={"document": changed, "revision": form["revision"]})
    assert answer.status_code == 409 and "disconnect Octopus" in answer.json()["detail"] and price(conn, "2026-12-16T12:00") == 0.3
    file = tmp_path / "home.toml"
    file.write_text(household.to_toml(changed))
    with pytest.raises(SystemExit, match="disconnect Octopus"):
        cli.main(["setup", str(file), "--db", str(path), "--yes"])
    file.write_text('[home]\ntimezone = "Europe/London"\ncurrency = "GBP"\n[[asset]]\nkey = "b"\nkind = "battery"\nstatus = "owned"\ncost = 9\n')
    with pytest.raises(SystemExit, match="disconnect Octopus"):
        cli.main(["setup", str(file), "--db", str(path), "--yes"])
    file.write_text(household.to_toml(household.document(conn)).replace("GBP", "EUR"))
    with pytest.raises(SystemExit, match="disconnect Octopus"):
        cli.main(["setup", str(file), "--db", str(path), "--yes"])
    # What something cost has nothing to do with it
    file.write_text(household.to_toml({**household.document(conn), "asset": [{"key": "b", "kind": "battery", "status": "owned", "cost": 9}]}))
    cli.main(["setup", str(file), "--db", str(path), "--yes"])
    assert household.document(conn)["asset"][0]["cost"] == 9 and price(conn, "2026-12-16T12:00") == 0.3
    app.state.octopus.disconnect()
    now = page.get("/api/setup").json()
    assert page.put("/api/setup", json={"document": {**now["document"], "tariff": changed["tariff"]}, "revision": now["revision"]}).status_code == 200


def test_a_full_disk_leaves_no_key_behind(conn, path, supplier, clock, monkeypatch):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    app, page = here(path)
    real = db.os.fsync
    def full(handle):
        raise OSError(28, "No space left on device", str(path))
    monkeypatch.setattr(db.os, "fsync", full)
    answer = page.post("/api/octopus/connect", json={"key": KEY})
    assert answer.status_code == 409 and answer.json()["detail"] == "This computer could not save it: No space left on device."
    assert page.get("/api/octopus").json()["connected"] is False
    assert not [p for p in path.parent.iterdir() if p.is_file() and KEY.encode() in p.read_bytes()]
    monkeypatch.setattr(db.os, "fsync", real)
    assert page.post("/api/octopus/connect", json={"key": KEY}).status_code == 200
    clock.now += 86400
    monkeypatch.setattr(db.os, "fsync", full)
    connection = app.state.octopus
    connection.check()
    error = connection.status()["error"]["text"]
    assert "No space left" in error and str(path.parent) not in error and not connection.due(clock.now + 120)
    path.with_name("test-octopus.json.new").write_text(KEY)  # after a power cut
    connection.disconnect()
    assert not [p for p in path.parent.iterdir() if p.is_file() and KEY.encode() in p.read_bytes()]


def test_after_agile_it_is_once_a_day_again(conn, path, supplier, clock):
    slots = [rate(10 + n % 37, f"2026-12-{1 + n // 48:02}T{n % 48 // 2:02}:{30 * (n % 2):02}:00Z", f"2026-12-{1 + (n + 1) // 48:02}T{(n + 1) % 48 // 2:02}:{30 * ((n + 1) % 2):02}:00Z") for n in range(48 * 13)]
    supplier.sell("AGILE-24-10-01", "Agile Octopus", standard_unit_rates=slots, standing_charges=[rate(45, "2026-01-01T00:00:00Z")])
    supplier.agree(("AGILE-24-10-01", "2026-12-01T00:00:00Z", "2026-12-12T00:00:00Z"), (INTELLIGENT, "2026-12-12T00:00:00Z", None))
    connection = octopus.Octopus(path)
    connection.connect(KEY)
    assert price(conn, "2026-12-11T12:00") and price(conn, "2026-12-12T12:00") == 0.3
    assert not connection.due(clock.now + 80000) and connection.due(clock.now + 86400)


def test_a_corrected_night_price_counts_for_the_extra_half_hours_too(conn, connected):
    connected.disconnect()
    data = household.document(conn)
    data["tariff"][0]["rate"][0]["price_per_kwh"] = 0.09
    household.save(conn, data)
    assert price(conn, "2026-12-12T14:00") == price(conn, "2026-12-12T03:00") == 0.09 and price(conn, "2026-12-12T12:00") == 0.3


def test_prices_without_a_name_are_called_your_own(conn, path, supplier):
    manual(conn, name="mine")
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    assert octopus.Octopus(path).look(KEY)["replaced"] == ["your own prices"]


def test_the_page(conn, path, supplier, monkeypatch):
    supplier.agree((INTELLIGENT, "2026-10-21T00:00:00+01:00", None))
    app = web.create_app(path)
    def device(address):
        return TestClient(app, base_url="http://localhost" if address == "127.0.0.1" else "http://192.168.1.50", client=(address, 50000))
    here, phone = device("127.0.0.1"), device("192.168.1.20")
    origin = {"Origin": "http://localhost"}
    assert here.get("/api/octopus").json() == {"connected": False, "account": None, "tariff": None, "extra": None, "checked_at": None, "error": None, "view_only": None}
    found = here.post("/api/octopus/look", json={"key": KEY}, headers=origin).json()
    assert found["tariffs"][0]["name"] == "Intelligent Octopus Go" and household.document(conn) is None
    answer = here.post("/api/octopus/look", json={"key": "nonsense"}, headers=origin)
    assert answer.status_code == 409 and "does not look like a key" in answer.json()["detail"]
    for client, extra in (phone, {"Origin": "http://192.168.1.50"}), (here, {}):
        for what in "look", "connect", "disconnect":
            assert client.post(f"/api/octopus/{what}", json={"key": KEY}, headers=extra).status_code == 403
    status = here.post("/api/octopus/connect", json={"key": KEY}, headers=origin)
    assert status.json()["account"] == "A-1234ABCD" and status.json()["tariff"] == "Intelligent Octopus Go" and KEY not in status.text
    assert KEY not in here.get("/api/octopus").text + here.get("/api/setup").text
    assert phone.get("/api/octopus").json()["account"] is None and phone.get("/api/octopus").json()["connected"]
    assert here.post("/api/octopus/disconnect", headers=origin).json()["connected"] is False
