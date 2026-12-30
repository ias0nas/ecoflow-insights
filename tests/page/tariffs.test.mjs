import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { coversEverything, matches, minutes } from "../../src/ecoflow_insights/static/tariffs.js";

// tests/test_household.py checks the same file
for (const { name, rates, complete, prices = [] } of JSON.parse(readFileSync(new URL("../tariffs.json", import.meta.url), "utf-8"))) {
  test(name, () => {
    assert.equal(coversEverything(rates), complete);
    for (const [day, time, label] of prices) {
      const weekday = (new Date(day).getUTCDay() + 6) % 7;
      assert.equal(rates.find((rate) => matches(rate, day.slice(5), weekday, minutes(time))).label, label, `${day} ${time}`);
    }
  });
}

test("hours that are not filled in yet are not called a gap", () => {
  assert.equal(coversEverything([{ from: "", to: "07:00" }]), true);
  assert.equal(coversEverything([]), false);
});
