import assert from "node:assert/strict";
import test from "node:test";
import { shift } from "../../src/ecoflow_insights/static/common.js";
import { amount, course, dueText, payoff, span } from "../../src/ecoflow_insights/static/payoff.js";

const today = "2026-12-31";
const day = (back, saved, more = {}) => ({ day: shift(today, -back), saved, unpriced_kwh: 0, saved_unpriced_kwh: 0, recorded_seconds: 86400, elapsed_seconds: 86400, ...more });
// So many days up to today, each with the same saving
const recording = (count, saved = 1) => ({ days: Array.from({ length: count }, (_, i) => day(count - 1 - i, saved)), first: shift(today, 1 - count), today });
const battery = (cost, more = {}) => ({ key: "payback", kind: "battery", status: "owned", cost, ...more });
const about = (value, wanted) => assert.ok(Math.abs(value - wanted) < 1e-9, `${value} is not ${wanted}`);

test("an amount can be typed in any usual way", () => {
  const typed = { 1000: 1000, "1,000": 1000, "1.000": 1000, "1 000": 1000, "1’000": 1000, "1,249.50": 1249.5, "1.249,50": 1249.5, "999,5": 999.5, "999.50": 999.5, "12,345,678": 12345678, "£1000": 1000, "1.000 €": 1000, "kr. 9.500": 9500, "1000 kr.": 1000, "DKK 1,249.50": 1249.5 };
  for (const [text, value] of Object.entries(typed)) assert.equal(amount(text), value, text);
  for (const text of ["", "a lot", "-5", "1,00,0", "1e3", "1.2.3"]) assert.ok(Number.isNaN(amount(text)), text);
});

test("a first guess has a wide range, which gets smaller", () => {
  const with_ = (count, more = {}) => payoff({ ...recording(count), assets: [battery(1000, more)] }); // the first and the last day do not count
  assert.deepEqual([with_(2).state, with_(2).average, with_(3).state, with_(3).counted], ["early", null, "range", 1]);
  const width = (count) => { const { low, high, years } = with_(count); return (years / low - years / high) / 2; };
  about(width(9), 0.25 + 0.25 / 2);
  about(width(16), 0.25);
  about(width(100), 0.25);
  assert.deepEqual([with_(9).missing, with_(16).missing], [7, 0]);
  const { days, ...rest } = recording(5);
  for (const more of [{ recorded_seconds: 40000 }, { unpriced_kwh: 1 }, { saved_unpriced_kwh: 1 }]) assert.equal(payoff({ ...rest, days: days.with(2, day(2, 1, more)), assets: [battery(1000)] }).counted, 2);
});

test("in the first year it is a range, and then a month", () => {
  const part = payoff({ ...recording(100, 2), assets: [battery(1000)] });
  about(part.years, 800 / 2 / 365.25);
  about(800 / part.low / 365.25, 2 * 1.25); // a quarter more saved per day
  about(800 / part.high / 365.25, 2 * 0.75);
  const whole = payoff({ ...recording(400, 2), assets: [battery(1000)] });
  assert.deepEqual([whole.state, whole.day, whole.low === whole.high], ["month", shift(today, 100), true]);
  assert.equal(payoff({ ...recording(400, 0.01), assets: [battery(1000)] }).state, "range"); // a month in 270 years says nothing
});

test("the average goes by the last twelve months", () => {
  const { days, ...rest } = recording(800, 1);
  const found = payoff({ ...rest, days: days.map((one, i) => ({ ...one, saved: i < 400 ? 9 : 1 })), assets: [battery(10000)] });
  assert.equal(found.average, 1);
  assert.equal(found.measured, 400 * 9 + 400);
});

test("days before the recording are estimated, and kept apart", () => {
  const found = payoff({ ...recording(20, 2), assets: [battery(1000, { acquired_on: shift(today, -29) })] });
  assert.deepEqual([found.before, found.estimated, found.measured], [10, 20, 40]);
  assert.equal(payoff({ ...recording(20, -2), assets: [battery(1000, { acquired_on: shift(today, -29) })] }).estimated, 0);
});

test("a battery can pay for itself, or never", () => {
  const paid = payoff({ ...recording(100, 2), assets: [battery(150)] });
  assert.deepEqual([paid.state, paid.day, paid.more], ["paid", shift(today, -25), 50]);
  assert.equal(payoff({ ...recording(100, 2), assets: [battery(250, { acquired_on: "2020-01-01" })] }).state, "likely"); // before the recording, so by an estimate
  assert.equal(payoff({ ...recording(16, 2), assets: [battery(1000, { acquired_on: "2020-01-01" })] }).state, "likely"); // two weeks decide about years
  const alone = payoff({ ...recording(400), assets: [battery(300, { acquired_on: "2020-01-01" })] }); // what was measured is enough by itself
  assert.deepEqual([alone.state, alone.day, alone.more], ["paid", null, 100]);
  assert.equal(payoff({ ...recording(100, -0.1), assets: [battery(150)] }).state, "never");
});

test("everything that is owned counts, except solar panels", () => {
  const assets = [battery(1000, { acquired_on: "2026-12-20" }), battery(200, { key: "a", kind: "installation", acquired_on: "2026-12-19" }), battery(500, { key: "b", kind: "expansion", status: "planned" }), battery(3000, { key: "c", kind: "solar" })];
  const found = payoff({ ...recording(20), assets });
  assert.deepEqual([found.cost, found.since], [1200, "2026-12-19"]);
});

test("how long it takes, in words", () => {
  const said = [[[0.02, 0.05], "1 to 2 months"], [[0.8, 1.3], "9 to 16 months"], [[1.1, 1.9], "1 to 2 years"], [[1.65, 2.75], "1½ to 3 years"], [[0.95, 1.6], "½ to 2 years"], [[11.2, 18.8], "11 to 19 years"], [[16, 30], "Over 15 years"]];
  for (const [range, text] of said) assert.equal(span(...range), text);
});

test("the chart goes from nothing to what it cost", () => {
  const data = { ...recording(100, 2), assets: [battery(1000, { acquired_on: shift(today, -199) })] };
  const found = payoff(data);
  const points = course(data, found);
  assert.deepEqual(points.slice(0, 2), [{ day: shift(today, -199), estimated: 0 }, { day: shift(data.first, -1), estimated: 200 }]);
  assert.equal(points.find((point) => point.day === today).saved, 400);
  const last = points.at(-1);
  about(last.low, 1000);
  assert.deepEqual([last.high, last.expected], [1000, 1000]);
  assert.ok(points.every((point, i) => !i || points[i - 1].day < point.day), "the days are in order");
  const early = { ...recording(2), assets: [battery(1000)] };
  assert.equal(course(early, payoff(early)).length, 2); // nothing about the future
});

test("with solar nothing is said before there was a whole year", () => {
  const sunny = (count) => { const { days, ...rest } = recording(count, 2); return { ...rest, days: days.map((one) => ({ ...one, has_solar: true })), assets: [battery(1000)] }; };
  assert.deepEqual([payoff(sunny(200)).state, payoff(sunny(340)).state], ["seasons", "month"]);
  assert.equal(payoff({ ...sunny(5), assets: [battery(200, { acquired_on: "2020-01-01" })] }).state, "seasons"); // not "likely" from three winter days
  assert.equal(payoff({ ...sunny(200), assets: [battery(200)] }).state, "paid"); // that is no guess
  const { days, ...rest } = sunny(500);
  const found = payoff({ ...rest, assets: [battery(5000)], days: days.map((one, i) => (i % 10 < 3 ? { ...one, recorded_seconds: 60000 } : one)) });
  assert.deepEqual([found.state, found.recorded], ["seasons", 500]);
});

test("a computer that sleeps at night is told why nothing is known", () => {
  const { days, ...rest } = recording(200);
  const found = payoff({ ...rest, days: days.map((one) => ({ ...one, recorded_seconds: 60000 })), assets: [battery(1000)] });
  assert.deepEqual([found.state, found.counted], ["gaps", 0]);
  const late = payoff({ ...recording(100), assets: [battery(1000, { acquired_on: "2026-12-24" })] }); // it was on, but the battery is new
  assert.deepEqual([late.state, late.recorded, late.counted], ["range", 8, 7]);
});

test("far away it is only a year", () => {
  assert.deepEqual([dueText({ day: "2029-05-10", years: 2.4 }), dueText({ day: "2034-05-10", years: 7.4 })], ["May 2029", "2034"]);
});
