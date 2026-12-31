import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from ecoflow_insights import household
from ecoflow_insights.household import PriceBook, SetupError, import_prices

EXAMPLES = Path(__file__).parent.parent / "examples"
HOME = '[home]\ntimezone = "Europe/Berlin"\ncurrency = "EUR"\n'


def apply_setup(conn, path):
    return household.save(conn, household.read_setup(path))


def setup(conn, tmp_path, text):
    path = tmp_path / "home.toml"
    path.write_text(HOME + text)
    apply_setup(conn, path)
    return PriceBook(conn)


def tariff(rates, key="t", direction="import", extra="valid_from = 2026-01-01"):
    body = "".join(f"[[tariff.rate]]\n{r}\n" for r in rates)
    return f'[[tariff]]\nkey = "{key}"\ndirection = "{direction}"\n{extra}\n{body}'


def ts(text):
    return int(datetime.fromisoformat(text).timestamp())


NIGHT = 'label = "night"\nfrom = "23:00"\nto = "08:00"\nprice_per_kwh = 0.15'
DAY = 'label = "day"\nprice_per_kwh = 0.30'


@pytest.mark.parametrize("name", ["flat", "time-of-use", "dynamic"])
def test_examples_are_valid(conn, name):
    apply_setup(conn, EXAMPLES / f"{name}.toml")


@pytest.mark.parametrize("moment, label", [
    ("2026-06-01T22:59+02:00", "day"),
    ("2026-06-01T23:00+02:00", "night"),
    ("2026-06-02T07:59+02:00", "night"),
    ("2026-06-02T08:00+02:00", "day"),
    ("2026-01-02T07:59+01:00", "night"),  # local time follows daylight saving
    ("2026-01-02T08:00+01:00", "day"),
])
def test_window_across_midnight(conn, tmp_path, moment, label):
    assert setup(conn, tmp_path, tariff([NIGHT, DAY])).at("import", ts(moment)).label == label


def test_meter_that_ignores_daylight_saving(conn, tmp_path):
    book = setup(conn, tmp_path, tariff([NIGHT, DAY], extra='valid_from = 2026-01-01\ntimezone = "Etc/GMT-1"'))
    assert book.at("import", ts("2026-06-02T08:30+02:00")).label == "night"  # 07:30 on the meter


def test_season_and_weekday(conn, tmp_path):
    peak = ('label = "peak"\nfrom = "17:00"\nto = "19:00"\ndays = ["mon"]\n'
            'season_from = "10-01"\nseason_to = "03-31"\nprice_per_kwh = 0.40')
    book = setup(conn, tmp_path, tariff([peak, DAY]))
    assert book.at("import", ts("2026-01-05T18:00+01:00")).label == "peak"   # winter Monday
    assert book.at("import", ts("2026-01-06T18:00+01:00")).label == "day"    # winter Tuesday
    assert book.at("import", ts("2026-07-06T18:00+02:00")).label == "day"    # summer Monday


SHARED = json.loads((Path(__file__).parent / "tariffs.json").read_text("utf-8"))


@pytest.mark.parametrize("case", SHARED, ids=lambda case: case["name"])
def test_the_same_prices_as_on_the_page(conn, case):
    """tests/page/tariffs.test.mjs checks the same file."""
    document = {"home": {"timezone": "Europe/London", "currency": "GBP"},
                "tariff": [{"key": "t", "direction": "import", "valid_from": "2020-01-01", "rate": case["rates"]}]}
    if not case["complete"]:
        with pytest.raises(SetupError, match="no price for"):
            household.save(conn, document)
        return
    household.save(conn, document)
    book = PriceBook(conn)
    for day, time, label in case["prices"]:
        moment = datetime.fromisoformat(f"{day}T{time}").replace(tzinfo=ZoneInfo("Europe/London")).timestamp()
        assert book.at("import", moment).label == label, (day, time)


def test_price_change_keeps_history(conn, tmp_path):
    book = setup(conn, tmp_path,
                 tariff(["price_per_kwh = 0.30"], "old", extra="valid_from = 2025-01-01\nvalid_to = 2025-12-31")
                 + tariff(["price_per_kwh = 0.35"], "new"))
    assert book.at("import", ts("2025-12-31T23:59+01:00")).per_kwh == 0.30
    assert book.at("import", ts("2026-01-01T00:00+01:00")).per_kwh == 0.35
    assert book.at("import", ts("2024-06-01T00:00+02:00")) is None  # unknown is not free
    assert book.at("export", ts("2026-01-01T00:00+01:00")) is None


def test_dynamic_prices_win_and_survive_setup(conn, tmp_path):
    text = tariff([DAY], "dyn", extra="valid_from = 2026-01-01\ndynamic = true")
    setup(conn, tmp_path, text)
    prices = tmp_path / "prices.csv"
    prices.write_text("start,end,price_per_kwh\n2026-01-01T10:00+01:00,2026-01-01T11:00+01:00,-0.05\n")
    import_prices(conn, "dyn", prices)
    book = setup(conn, tmp_path, text)
    assert book.at("import", ts("2026-01-01T10:59+01:00")).per_kwh == -0.05
    assert book.at("import", ts("2026-01-01T11:00+01:00")).per_kwh == 0.30
    with pytest.raises(SetupError, match="imported prices"):
        setup(conn, tmp_path, "")


@pytest.mark.parametrize("text, message", [
    (tariff([NIGHT]), "no price for mon 01-01 at 08:00"),
    (tariff([DAY], "a") + tariff([DAY], "b"), "overlap"),
    (tariff([]), "at least one rate"),
    (tariff(['price_per_kwh = "0.30"']), "expected a number"),
    (tariff(["price = 0.30"]), "unknown setting price"),
    (tariff(['from = "25:00"\nto = "08:00"\nprice_per_kwh = 1', DAY]), "time like"),
])
def test_mistakes_are_explained_and_change_nothing(conn, tmp_path, text, message):
    with pytest.raises(SetupError, match=message):
        setup(conn, tmp_path, text)
    assert conn.execute("SELECT count(*) FROM tariff").fetchone()[0] == 0


@pytest.mark.parametrize("name", ["flat", "time-of-use", "dynamic"])
def test_export_is_a_perfect_copy(conn, tmp_path, name):
    apply_setup(conn, EXAMPLES / f"{name}.toml")
    before = household.document(conn)
    path = tmp_path / "export.toml"
    path.write_text(household.to_toml(before), "utf-8")
    apply_setup(conn, path)
    assert household.document(conn) == before


def test_text_survives_export(conn, tmp_path):
    data = {"home": {"name": 'Café "Ω" \\ 1', "timezone": "UTC", "currency": "EUR"}, "tariff": [], "asset": []}
    household.save(conn, data)
    path = tmp_path / "export.toml"
    path.write_text(household.to_toml(household.document(conn)), "utf-8")
    assert household.read_setup(path)["home"] == data["home"]


def test_removals_are_listed_first(conn):
    apply_setup(conn, EXAMPLES / "time-of-use.toml")
    flat = household.read_setup(EXAMPLES / "flat.toml")
    assert household.removals(conn, flat) == [
        "tariff Night saver (import-2026)", "tariff export-2026 (export-2026)",
        "asset STREAM 5000 (battery)", "asset Expansion battery (expansion-1)"]


@pytest.mark.parametrize("change", [
    {"home": "x"}, {"tariff": "x"}, {"tariff": ["x"]}, {"tariff": [{"key": 5}]},
    {"home": {"timezone": "UTC", "currency": "euro"}}, {"home": {"timezone": 5, "currency": "EUR"}},
    {"tariff": [{"key": "a", "direction": "import", "valid_from": "2026-01-01", "rate": [{"price_per_kwh": float("nan")}]}]},
    {"tariff": [{"key": "a", "direction": "import", "valid_from": "2026-01-01", "rate": [{"price_per_kwh": 1, "days": "mon"}]}]},
])
def test_malformed_input_is_a_setup_error(change):
    with pytest.raises(SetupError):
        household.parse({"home": {"timezone": "UTC", "currency": "EUR"}} | change)


def test_imported_prices_stay_what_they_are_after_loading_the_file_again(conn, tmp_path):
    """A file that does not say dynamic makes the tariff an ordinary one again, but its imported prices are still its own."""
    data = {"home": {"timezone": "UTC", "currency": "EUR"}, "tariff": [{"key": "mine", "direction": "import", "valid_from": "2026-01-01", "rate": [
        {"label": "night", "price_per_kwh": 0.1, "from": "00:00", "to": "06:00"}, {"label": "day", "price_per_kwh": 0.3}]}]}
    household.save(conn, data)
    file = tmp_path / "prices.csv"
    file.write_text("start,end,price_per_kwh\n2026-12-15T12:00+00:00,2026-12-15T13:00+00:00,0.55\n")
    import_prices(conn, "mine", file)
    household.save(conn, data)
    found = PriceBook(conn).at("import", int(datetime(2026, 12, 15, 12, tzinfo=ZoneInfo("UTC")).timestamp()))
    assert (found.per_kwh, found.label) == (0.55, household.DYNAMIC)
    with pytest.raises(SetupError, match="imported prices"):
        household.save(conn, {**data, "tariff": []})


def test_dynamic_is_remembered_before_prices_arrive(conn, tmp_path):
    setup(conn, tmp_path, tariff([DAY], extra="valid_from = 2026-01-01\ndynamic = true"))
    assert household.document(conn)["tariff"][0]["dynamic"] is True


def test_absurd_numbers_are_a_setup_error():
    for price in (10 ** 400, float("inf"), -1e12):
        with pytest.raises(SetupError, match="expected a number"):
            household._number(price, "x")
