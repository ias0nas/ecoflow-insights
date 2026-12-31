import assert from "node:assert/strict";
import test from "node:test";
import { request } from "../../src/ecoflow_insights/static/common.js";
import { duration, kwh, lacking, percent, roughly, SPACE, watts } from "../../src/ecoflow_insights/static/format.js";
import { currencySymbol, formatMoney, formatPrice, priceShade, pricing, toShown, toStored, units, savedParts, savedShare } from "../../src/ecoflow_insights/static/money.js";
import { clock, dateSince, dayName, dayOf, period, rounded, useTimezone } from "../../src/ecoflow_insights/static/time.js";

const plain = (text) => text.replaceAll(SPACE, " ");
const at = (text) => Date.parse(text) / 1000;

test("power and energy", () => {
  assert.deepEqual([0, -0.4, 787, -787, 1885].map(watts).map(plain), ["0 W", "0 W", "787 W", "-787 W", "1.89 kW"]);
  assert.deepEqual([0.034, 9.99, 12.34].map(kwh).map(plain), ["0.03 kWh", "9.99 kWh", "12.3 kWh"]);
  assert.deepEqual([0.04, 0.66].map(roughly).map(plain), ["0.04 kWh", "about 0.7 kWh"]);
});

test("nearly everything is not everything", () => {
  assert.deepEqual([1, 0.9985, 0.5, 0].map(percent), ["100%", "99.9%", "50.0%", "0.0%"]);
});

test("a gap is only mentioned if it matters", () => {
  assert.equal(lacking(86000, 86400), false);
  assert.equal(lacking(80000, 86400), true);
  assert.equal(lacking(10, 35), false); // just after midnight
});

test("lengths of time are never exact to the minute", () => {
  assert.deepEqual([0, 420, 3600, 5700].map(duration), ["5 min", "5 min", "1 h", "1 h 35 min"]);
});

test("moments follow the timezone of the home, not of the browser", () => {
  const ts = at("2026-12-29T23:30:00Z");
  useTimezone("Europe/Athens");
  assert.deepEqual([clock(ts), dayOf(ts)], ["01:30", "2026-12-30"]);
  useTimezone("Europe/London");
  assert.deepEqual([clock(ts), dayOf(ts)], ["23:30", "2026-12-29"]);
  assert.equal(dayName(ts, ts - 3600), "");
  assert.equal(dayName(ts + 3600, ts), "tomorrow ");
  assert.equal(dayName(ts + 2 * 86400, ts), "on Thursday ");
});

test("a day of 25 hours is one day", () => {
  useTimezone("Europe/London");
  assert.equal(dayName(at("2026-10-25T23:30:00Z"), at("2026-10-24T22:30:00Z")), "tomorrow ");
});

test("an estimate stays until it has clearly moved", () => {
  const now = 1_798_500_000;
  const first = rounded(now + 5000, now);
  assert.equal(first % 300, 0);
  assert.equal(rounded(first + 200, now, first), first);
  assert.equal(rounded(first + 300, now, first), first + 300);
  assert.equal(rounded(now + 20000, now) % 600, 0); // further away it is less exact
});

test("periods only name what differs", () => {
  assert.equal(period("2026-03-03", "2026-03-09"), "3 – 9 Mar");
  assert.equal(period("2026-02-28", "2026-03-06"), "28 Feb – 6 Mar");
  assert.equal(period("2026-12-28", "2027-01-03"), "28 Dec 2026 – 3 Jan 2027");
  assert.equal(period("2026-03-03", "2026-03-03"), "3 Mar");
  assert.deepEqual([dateSince("2026-12-20", "2026-12-29"), dateSince("2026-12-20", "2027-01-01")], ["20 Dec", "20 Dec 2026"]);
});

test("prices in pence, cents or neither", () => {
  assert.equal(formatPrice(0.0712, "GBP"), "7.12p");
  assert.equal(formatPrice(-0.02, "GBP"), "-2p");
  assert.equal(formatPrice(0.25, "EUR"), "€0.25");
  assert.equal(formatPrice(-0.25, "EUR"), "-€0.25");
  assert.equal(units("JPY").length, 1);
  assert.equal(currencySymbol("GBP"), "£");
});

test("a price survives being shown and typed again", () => {
  for (const currency of ["GBP", "EUR", "JPY"]) {
    for (const unit of units(currency)) {
      for (const price of [0.0712, 0.28345, 0.1, -0.05, 31.5]) assert.equal(toStored(toShown(price, unit), unit), price);
    }
  }
});

test("a cost that is partly unknown says so", () => {
  assert.equal(pricing({ currency: null }), null);
  const money = pricing({ currency: "GBP" });
  assert.equal(money.total({ cost: 1.38, standing_charge: 0.54, unpriced_kwh: 0 }), "£1.92");
  assert.equal(money.total({ cost: 1.38, standing_charge: null, unpriced_kwh: 2 }), "£1.38+");
  assert.equal(money.total({ cost: 0, standing_charge: 0, unpriced_kwh: 2 }), "–");
  assert.equal(money.rate(null), "–");
  assert.equal(formatMoney(-1.5, "GBP"), "-£1.50");
});

test("only the cheapest price is blue", () => {
  for (const count of [2, 3, 4, 5, 9]) {
    const shades = Array.from({ length: count }, (_, rank) => priceShade(rank, count));
    assert.equal(shades[0], "charging");
    assert.ok(!shades.slice(1).includes("charging"));
  }
  assert.equal(priceShade(0, 1), "mains"); // one price is not a cheap one
});

test("the reason of a refusal reaches the page", async () => {
  const answer = async (make) => {
    globalThis.fetch = make;
    return request("/").then((body) => body, ({ message, status, offline }) => ({ message, status, offline }));
  };
  assert.deepEqual(await answer(async () => Response.json({ a: 1 })), { a: 1 });
  assert.deepEqual(await answer(async () => Response.json({ detail: "The prices overlap." }, { status: 422 })), { message: "The prices overlap.", status: 422, offline: undefined });
  assert.equal((await answer(async () => new Response("<p>", { status: 500 }))).message, "Something went wrong.");
  assert.equal((await answer(async () => { throw new TypeError("no network"); })).offline, true);
  assert.equal((await answer(async () => new Response("{\"half", { status: 200 }))).offline, true);
});

test("what the battery saved adds up with the cost", () => {
  const money = pricing({ currency: "GBP" });
  const parts = (sum, data = {}) => savedParts({ cost: 1, standing_charge: 0.5, unpriced_kwh: 0, saved_unpriced_kwh: 0, gaps: false, recorded_seconds: 86400, elapsed_seconds: 86400, ...sum }, data, money);
  assert.deepEqual(parts({ saved: 0.9, saved_kept: 0.004 }), ["38% of £2.40 without the battery"]);
  assert.deepEqual(parts({ saved: 0.9, saved_kept: 0.1 }), ["39% of £2.30 without the battery", "including £0.10 still in the battery"]);
  assert.deepEqual(parts({ saved: 0.9, saved_kept: -0.1 }), ["36% of £2.50 without the battery", "less £0.10 for power stored before"]);
  assert.deepEqual(parts({ saved: 0.9, saved_kept: 0.1 }, { sells: true }), ["counting what you sell", "including £0.10 still in the battery"]);
  // Only what the charge at the start and the end explains is in the battery
  const half = { gaps: true };
  assert.deepEqual(parts({ saved: 2, saved_kept: -7.06, ...half }, { stored_value: 0.2 }), ["19% of £10.56 without the battery", "less £7.06 for charging not recorded"]);
  assert.deepEqual(parts({ saved: 2, saved_kept: -1, ...half }, { stored_value: -0.3 }), ["44% of £4.50 without the battery", "less £0.30 for power stored before", "less £0.70 for charging not recorded"]);
  assert.deepEqual(parts({ saved: 6, saved_kept: 5.28, ...half }, { stored_value: 0.4 }), ["£2.22 without the battery", "including £0.40 still in the battery", "plus £4.88 for use not recorded"]);
  assert.deepEqual(parts({ saved: 2, saved_kept: 6.35, saved_unpriced_kwh: 9 }, { stored_value: 0.35 }).slice(1), ["including £0.35 still in the battery", "plus £6.00 for use without a recording or price"]);
  assert.deepEqual(parts({ saved: 2, saved_kept: 0.1, ...half }, { stored_value: null }), ["59% of £3.40 without the battery", "plus £0.10 for use not recorded"]);
});

test("what the battery did without a price is not left out silently", () => {
  const { saved } = pricing({ currency: "GBP" });
  assert.equal(saved({ saved: -0.012, saved_unpriced_kwh: 0 }), "-£0.01");
  assert.equal(saved({ saved: 0.28, saved_unpriced_kwh: 2 }), "£0.28+");
  assert.equal(saved({ saved: 0, saved_unpriced_kwh: 2 }), "–");
  assert.equal(saved({ saved: 0, saved_unpriced_kwh: 0 }), "£0.00");
});

test("a share is only given of a cost that is known", () => {
  const share = (sum, data = {}) => savedShare({ cost: 1, standing_charge: 0.5, unpriced_kwh: 0, saved: 0.64, saved_kept: 0.05, saved_unpriced_kwh: 0, recorded_seconds: 86400, elapsed_seconds: 86400, ...sum }, data, pricing({ currency: "GBP" }));
  assert.equal(share({ cost: 0.5 }), "40%"); // 0.64 of 1.59
  for (const sum of [{ unpriced_kwh: 1 }, { saved_unpriced_kwh: 1 }, { saved: 0 }, { saved: 0.005 }, { cost: 0, standing_charge: 0.4, saved: 0.004, saved_kept: 0 }, { saved: -0.1 }, { cost: -3 }, { recorded_seconds: 43200 }]) assert.equal(share(sum), "");
  assert.equal(share({}, { sells: true }), "");
});
