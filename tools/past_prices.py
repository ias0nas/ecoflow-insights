"""Writes src/ecoflow_insights/static/past-prices.json, for the example of past prices on the payback page.

Run it by hand now and then: python tools/past_prices.py. The app itself never asks for these, so it also works without the internet.

They are from the public price lists of Octopus Energy, for its standard tariff with a day and a night rate ("Economy 7"), in London,
paid by direct debit, with tax. At each time it is what a new customer paid.
"""
import json
import re
import urllib.request
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

API = "https://api.octopus.energy/v1/products/"
REGION = "_C"
START = date(2017, 1, 11)  # the first day there is a price for
# What the list has from these days until the next price is not what people paid
LEFT_OUT = {"2022-04-02": "the day rate is far below the night rate", "2023-04-01": "before the discount that the government paid"}
FILE = Path(__file__).parent.parent / "src/ecoflow_insights/static/past-prices.json"


def ask(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=30) as answer:
        return json.load(answer)


def pages(url):
    while url:
        page = ask(url)
        yield from page["results"]
        url = page["next"]


def local_day(moment):
    """The list has moments in UTC, and in summer a day in London begins an hour before one there."""
    return datetime.fromisoformat(moment.replace("Z", "+00:00")).astimezone(ZoneInfo("Europe/London")).date().isoformat()


def products():
    """[(first day for new customers, code)] of the standard tariff, whatever it was called."""
    found = {}
    halves = range(START.year * 24, (date.today().year + 1) * 24)  # some were only there for two weeks
    for day in (max(START, date(half // 24, half % 24 // 2 + 1, 1 + half % 2 * 14)) for half in halves):
        if day > date.today():
            break
        for product in pages(f"{API}?available_at={day}T12:00Z&page_size=100"):
            if re.fullmatch(r"VAR-\d\d-\d\d-\d\d", product["code"]) and not product["is_business"]:
                found[product["code"]] = local_day(product["available_from"])
    return sorted((since, code) for code, since in found.items())


def rates(product, kind):
    """{first day: price} of the day or the night rate of a product."""
    offers = ask(f"{API}{product}/").get("dual_register_electricity_tariffs", {}).get(REGION)
    if not offers:
        return {}
    tariff = (offers.get("direct_debit_monthly") or next(iter(offers.values())))["code"]
    return {local_day(row["valid_from"]): round(row["value_inc_vat"], 2)
            for row in pages(f"{API}{product}/electricity-tariffs/{tariff}/{kind}-unit-rates/?page_size=1500")
            if row.get("payment_method") in (None, "DIRECT_DEBIT")}


def main():
    steps = {}
    for start, product in products():
        day, night = rates(product, "day"), rates(product, "night")
        if not day or not night:
            print("left out, without a day and a night rate:", product)
            continue
        start = max(start, min(day), min(night))
        steps = {since: prices for since, prices in steps.items() if since < start}
        for since in sorted({start} | {moment for moment in day.keys() | night.keys() if moment > start}):
            steps[since] = [max((d, p) for d, p in kind.items() if d <= since)[1] for kind in (day, night)]
    if missing := LEFT_OUT.keys() - steps.keys():
        raise SystemExit(f"Nothing begins on {', '.join(sorted(missing))}. Look at the prices again, and change LEFT_OUT.")
    result = []
    for since in sorted(steps):
        prices = [None, None] if since in LEFT_OUT else steps[since]
        if not result or result[-1][1:] != prices:
            result.append([since, *prices])
    FILE.write_text(json.dumps({"asked": date.today().isoformat(), "prices": result}) + "\n", "utf-8")
    for row in result:
        print(*row)


if __name__ == "__main__":
    main()
