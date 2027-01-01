"""The example of past prices that comes with the app, written by tools/past_prices.py."""
import json
from datetime import date
from importlib import resources


def test_the_example_can_be_drawn():
    found = json.loads((resources.files("ecoflow_insights") / "static/past-prices.json").read_text("utf-8"))
    days = [date.fromisoformat(since) for since, _, _ in found["prices"]]
    assert days == sorted(set(days)) and days[-1] <= date.fromisoformat(found["asked"])
    assert len(days) > 20
    for since, day, night in (found["prices"][0], found["prices"][-1]):
        assert day and night, since
    for since, day, night in found["prices"]:
        assert (day is None) == (night is None), since
        assert day is None or 0 < night < day < 100, since
