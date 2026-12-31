import assert from "node:assert/strict";
import test from "node:test";
import { shift } from "../../src/ecoflow_insights/static/common.js";
import { bars, batteryShare, together } from "../../src/ecoflow_insights/static/days.js";
import { costFlow, energyFlow } from "../../src/ecoflow_insights/static/flow.js";

const day = (name, more = {}) => ({ day: name, flows: { home: 9 }, costs: { grid_to_home: 1 }, cost: 1, standing_charge: 0.5, unpriced_kwh: 0, saved: 0.9, saved_kept: 0.1, saved_unpriced_kwh: 0.2,
  recorded_seconds: 86400, elapsed_seconds: 86400, supplying_seconds: 3600, low_pct: 10, high_pct: 100, ...more });
const until = (last, count) => Array.from({ length: count }, (_, i) => day(shift(last, i - count + 1)));

test("days add up, and what is not known is not counted", () => {
  const sum = together([day("2026-12-28"), day("2026-12-29", { standing_charge: null })]);
  assert.deepEqual([sum.flows.home, sum.costs.grid_to_home, sum.standing_charge, sum.recorded_seconds, sum.saved, sum.saved_kept, sum.saved_unpriced_kwh], [18, 2, 0.5, 172800, 1.8, 0.2, 0.4]);
  assert.deepEqual(together([]).flows, {});
  const night = day("2026-12-01", { recorded_seconds: 64800 });
  assert.deepEqual([together(until("2026-12-29", 90)).gaps, together([night, ...until("2026-12-29", 89)]).gaps], [false, true]);
});

test("the battery's share leaves out what was cheap", () => {
  const share = (flows, more = {}, data = { cheap_rate: true }) => batteryShare({ flows: { cheap_to_home: 5, solar_to_home: 3, grid_to_battery: 5, cheap_from_battery: 0, ...flows },
    recorded_seconds: 86400, elapsed_seconds: 86400, unpriced_kwh: 0, saved_unpriced_kwh: 0, ...more }, data);
  const usual = { battery_to_home: 4, grid_to_home: 1 };
  assert.equal(share(usual), "80%");
  assert.equal(share({ ...usual, cheap_from_battery: 3 }), "50%"); // it also supplied in the cheap hours
  assert.equal(share({ battery_to_home: 3, cheap_from_battery: 3, grid_to_home: 0 }), "");
  assert.equal(share({ battery_to_home: 0, grid_to_home: 2 }), "0%");
  assert.equal(share({ battery_to_home: 99.6, grid_to_home: 0.4 }), "over 99%");
  assert.equal(share({ battery_to_home: 4, grid_to_home: 0 }), "100%");
  assert.equal(share(usual, { recorded_seconds: 43200 }), "");
  for (const more of [{ unpriced_kwh: 1 }, { saved_unpriced_kwh: 1 }]) assert.deepEqual([share(usual, more), share(usual, more, { cheap_rate: false })], ["", "80%"]);
});

test("many days become weeks, and years become months", () => {
  const today = "2026-12-29"; // a Tuesday
  const options = { today, first: "2020-01-01" };
  assert.equal(bars(until(today, 92), options).length, 92);
  const course = (count) => bars(until(today, count).map((one) => ({ ...one, course: [5] })), options).at(-1).course;
  assert.deepEqual([course(92), course(93)], [[5], null]);
  const weeks = bars(until(today, 93), options);
  assert.ok(weeks.slice(1, -1).every(({ length }) => length === 7));
  assert.deepEqual([weeks.at(-1).first, weeks.at(-1).last, weeks.at(-1).name], ["2026-12-28", today, "28 – 29 Dec so far"]);
  const months = bars(until(today, 801), options);
  assert.equal(months.at(-2).name, "November 2026");
  for (const list of [weeks, months]) assert.equal(list.reduce((sum, { flows }) => sum + flows.home, 0), 9 * (list === weeks ? 93 : 801)); // none lost
});

test("days before the recording are not called incomplete", () => {
  const list = [day("2026-12-05", { recorded_seconds: 0 }), day("2026-12-06", { recorded_seconds: 2000 }), day("2026-12-07"), day("2026-12-08", { elapsed_seconds: 40000, recorded_seconds: 40000 })];
  const [before, first, , today] = bars(list, { today: "2026-12-08", first: "2026-12-06" });
  assert.deepEqual([before.before, before.incomplete], [true, false]);
  assert.deepEqual([first.before, first.incomplete], [false, true]);
  assert.deepEqual([today.name, today.incomplete], ["Today so far", false]);
});

const kwh = (value) => value.toFixed(2);
const options = { running: 46, cheap: true, solar: false, format: kwh, roughly: kwh };
// A winter day
const winter = { grid_import: 10, grid_export: 0.055, solar: 0, battery_charge: 5.401, battery_supply: 3.9, battery_to_home: 3.85,
  solar_to_home: 0, grid_to_home: 3.2, cheap_to_home: 1.4, grid_to_battery: 5.4, cheap_to_battery: 5.38 };
const inAndOut = ({ links }, key) => ["target", "source"].map((end) => links.filter((link) => link[end] === key).reduce((sum, { value }) => sum + value, 0));

test("what goes into the battery comes out, stays or is lost", () => {
  const flow = energyFlow({ flows: winter, stored: [0.5, 0.5], partly: false, supplying_seconds: 48000 }, options);
  const [into, out] = inAndOut(flow, "battery");
  assert.ok(Math.abs(into - out) < 0.03, `${into} in, ${out} out`); // bands too thin to draw are left out
  assert.deepEqual(flow.nodes.filter(({ side }) => side === "end").map(({ name }) => name), ["Charging and conversion", "Running the battery", "Sent to the grid", "Your home"]);
  assert.ok(Math.abs(inAndOut(flow, "home")[0] - (3.85 + 3.2 + 1.4)) < 1e-9);
});

test("a charge that was not recorded is shown as such", () => {
  const flow = energyFlow({ flows: { ...winter, grid_to_battery: 1, cheap_to_battery: 1, battery_charge: 1 }, stored: [0.5, 0.5], partly: true, supplying_seconds: 48000 }, options);
  assert.ok(flow.nodes.some(({ name }) => name === "Not recorded"));
  const [into, out] = inAndOut(flow, "battery");
  assert.ok(Math.abs(into - out) < 0.03);
});

test("the cost splits without anything left over", () => {
  const costs = { grid_to_home: 1.2, cheap_to_home: 0.1, grid_to_battery: 0.4, cheap_to_battery: 0.39 };
  const flow = costFlow({ costs, standing_charge: 0.5 }, { cheap: true, format: kwh, total: "£2.20" });
  const [, out] = inAndOut(flow, "total");
  assert.ok(Math.abs(out - (1.2 + 0.1 + 0.4 + 0.5)) < 1e-9);
  assert.equal(flow.earned, 0);
  assert.equal(costFlow({ costs: { ...costs, cheap_to_home: -0.2 }, standing_charge: 0 }, { cheap: true, format: kwh, total: "" }).earned, 0.2);
});
