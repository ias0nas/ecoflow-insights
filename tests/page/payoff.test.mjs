import assert from "node:assert/strict";
import test from "node:test";
import { shift } from "../../src/ecoflow_insights/static/common.js";
import { amount, course, dueText, gained, later, payoff, span, trend, undecided, yearsAlone } from "../../src/ecoflow_insights/static/payoff.js";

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

test("what is added costs more, and only changes what is still to come", () => {
  const data = { ...recording(100, 1), assets: [battery(1000, { acquired_on: shift(today, -109) })] };
  const now = payoff(data);
  const found = payoff({ ...data, extra: { cost: 500, gain: 0.5, whole: false } });
  assert.deepEqual([found.cost, found.measured, found.estimated, found.average, found.state], [1500, now.measured, now.estimated, now.average, "range"]);
  about(found.years, (1500 - 110) / 1.5 / 365.25);
  about((1500 - 110) / found.low / 365.25, 1.25 + 0.5 * 1.8); // a wider range for what is added
  about((1500 - 110) / found.high / 365.25, 0.75 + 0.5 * 0.2);
  assert.equal(payoff({ ...recording(400, 2), assets: [battery(1000)], extra: { cost: 500, gain: 1, whole: true } }).state, "month");
  assert.equal(payoff({ ...recording(400, 2), assets: [battery(1000)], extra: { cost: 500, gain: 1, whole: false } }).state, "range");
  assert.equal(payoff({ ...recording(100, 2), assets: [battery(150)], extra: { cost: 500, gain: 1 } }).state, "range"); // paid back, until something is added
  assert.equal(payoff({ ...recording(100, -0.1), assets: [battery(150)], extra: { cost: 50, gain: 0.01 } }).state, "never");
  assert.equal(payoff({ ...recording(100, -0.1), assets: [battery(150)], extra: { cost: 50, gain: 0.2 } }).high, Infinity);
  assert.equal(span(4.3, Infinity), "Over 4 years");
});

test("an addition only counts where enough is known about it", () => {
  const { complete } = payoff({ ...recording(40), assets: [battery(1000)] });
  const tried = (count, more = {}) => ({ reason: null, days: Array.from({ length: count }, (_, i) => ({ day: shift(today, -1 - i), error: 0.01, module: 0.2, ...more })) });
  const found = gained(tried(20), complete, "module");
  assert.deepEqual([found.state, found.count, found.whole], ["known", 20, false]);
  about(found.total, 4);
  about(found.gain, 0.2);
  const guess = gained(tried(10), complete, "module"); // with few days it is a first guess, with a wider range
  assert.deepEqual([guess.state, guess.count, guess.missing, found.missing], ["known", 10, 4, 0]);
  const least = (missing) => { const { high } = payoff({ ...recording(100), assets: [battery(1000)], extra: { cost: 0, gain: 0.5, missing } }); return 900 / high / 365.25; };
  about(least(0), 0.75 + 0.5 * 0.2);
  about(least(14), 0.75);
  assert.equal(gained(tried(60), complete, "module").count, 38); // only complete days
  assert.equal(gained(tried(20), complete, "both").state, "early");
  assert.equal(gained({ reason: "times", days: [] }, complete, "module").state, "times");
  assert.deepEqual(gained({ reason: "few", days: [] }, complete, "module"), { state: "early" });
  assert.equal(gained(tried(20, { error: -0.06 }), complete, "module").state, "unsure");
  assert.deepEqual([13, 14].map((count) => gained(tried(count, { error: -0.06 }), complete, "module").state), ["known", "unsure"]); // a first guess may be further off
  assert.equal(gained(tried(5, { error: 0.3 }), complete, "module").state, "unsure"); // but not by more than what it saves
  assert.deepEqual([0.01, 0.06].map((error) => gained(tried(5, { error }), complete, "module").rough), [false, true]);
  assert.equal(gained({ reason: "flat", days: [] }, complete, "module").state, "flat");
  assert.deepEqual([found.clear, gained(tried(20, { error: 0.009, module: 0.004 }), complete, "module").clear], [true, false]); // an amount smaller than the error is none
  assert.deepEqual([gained(tried(20, { error: 0.005, module: -0.001 }), complete, "module")].map(({ state, total }) => [state, total]), [["known", 0]]); // it saves nothing, and that is certain
});

test("what is saved goes up with the prices", () => {
  const data = { ...recording(61, 1), assets: [battery(1887)] };
  const now = payoff(data);
  const found = payoff({ ...data, growth: { day: 0.1, cheap: 0.1 } });
  // Year by year, a day at a time
  let left = now.cost - now.measured, days = 0;
  while (left > 0) { left -= 1.1 ** (days / 365.25); days++; }
  assert.ok(Math.abs(found.years * 365.25 - days) < 2, `${found.years * 365.25} is not ${days}`);
  assert.ok(found.low < now.low && found.high < now.high && found.low < found.years && found.years < found.high);
  assert.deepEqual([found.measured, found.average, found.cost, payoff({ ...data, growth: { day: 0, cheap: 0 } }).years], [now.measured, now.average, now.cost, now.years]);
  assert.ok(Math.abs(payoff({ ...data, growth: { day: 1e-9, cheap: 1e-9 } }).years - now.years) < 1e-6);
  const points = course(data, found, { now }).filter((point) => point.also);
  const half = points.find((point) => point.day >= shift(today, Math.round(found.years * 182.6)));
  assert.ok(half.expected < (now.measured + found.cost) / 2, "it gets steeper"); // less than half in the first half
  assert.ok(points.every((point, i) => !i || point.expected >= points[i - 1].expected) && points.some((point) => point.day === found.day && point.expected === found.cost));
  assert.ok(Math.abs(yearsAlone({ cost: 365.25 * 2, gain: 1 }) - 2) < 1e-9 && yearsAlone({ cost: 365.25 * 2, gain: 1 }, { day: 0.1, cheap: 0.1 }) < 2);
});

test("the day rate and the night rate can go up differently", () => {
  // A day saves 1.4 by day and costs 0.4 for charging at night
  const { days, ...rest } = recording(61, 1);
  const data = { ...rest, days: days.map((one) => ({ ...one, saved_cheap: -0.4 })), assets: [battery(2000)] };
  const years = (day, cheap) => payoff({ ...data, growth: { day, cheap } }).years;
  const step = (day, cheap) => { let left = 2000 - 61, n = 0; while (left > 0) { left -= 1.4 * (1 + day) ** (n / 365.25) - 0.4 * (1 + cheap) ** (n / 365.25); n++; } return n / 365.25; };
  for (const pair of [[0.05, 0.03], [0.03, 0.08], [0.11, 0.09], [0, 0.05]]) assert.ok(Math.abs(years(...pair) - step(...pair)) < 0.02, `${pair}: ${years(...pair)} is not ${step(...pair)}`);
  assert.ok(Math.abs(years(0.03, 0.03) - years(0.03, 0.0300001)) < 0.001, "both ways to work it out agree");
  assert.ok(years(0.05, 0.03) < years(0.03, 0.03) && years(0.03, 0.05) > years(0.03, 0.03));
  // If only the night gets dearer, less is saved each year, and it may never be paid back
  assert.equal(payoff({ ...data, assets: [battery(9000)], growth: { day: 0, cheap: 0.15 } }).state, "never");
  const found = payoff({ ...data, growth: { day: 0.06, cheap: 0.02 } });
  const points = course(data, found);
  assert.ok(found.low < found.years && found.years < found.high && points.some((point) => point.day === found.day && point.expected === 2000));
  const extra = { cost: 500, gain: 0.3, gainCheap: -0.1, missing: 0, whole: false };
  assert.ok(payoff({ ...data, extra, growth: { day: 0.05, cheap: 0 } }).years < payoff({ ...data, extra, growth: { day: 0.05, cheap: 0.05 } }).years);
});

test("more or less each year can change on the way", () => {
  const way = (day, cheap, years = 15) => trend({ average: 1.01, averageCheap: -0.37 }, { day, cheap }, years);
  assert.deepEqual([way(0.05, 0.03), way(0, 0.05), way(0.03, 0.1), way(0.03, 0.1, 2), way(0.06, 0.15), way(0.03, 0.03)], ["more", "less", "then less", "more", "then less", "more"]);
});

test("it is open which is paid back first, until a whole year says so", () => {
  const data = { ...recording(61, 0.95), assets: [battery(1500)] };
  const open = (cost, gain, more = {}) => undecided({ ...data, extra: { cost, gain, missing: 0, whole: false, ...more } });
  assert.deepEqual([open(400, 0.25), open(1300, 0.6), open(900, 0.14), open(400, 0.25, { whole: true })], [true, true, false, false]);
  assert.equal(undecided({ ...data, assets: [battery(20)], extra: { cost: 400, gain: 0.25, missing: 0 } }), false); // what there is now is paid back already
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

test("the chart can compare, and every line ends at its own cost", () => {
  const data = { ...recording(100, 1), assets: [battery(1000)] };
  const now = payoff(data);
  const found = payoff({ ...data, extra: { cost: 1000, gain: 0.5, missing: 0 } });
  const points = course(data, found, { now });
  const ahead = points.filter((point) => point.also);
  about(ahead[0].also.now, 100);
  about(Math.max(...ahead.map((point) => point.also.now ?? 0)), 1000);
  assert.ok(ahead.some((point) => point.day === now.day) && ahead.every((point) => point.day <= now.day || point.also.now == null));
  assert.ok(points.some((point) => point.day === found.day && point.expected === 2000));
  const ends = (...others) => course(data, ...others).at(-1).day;
  assert.equal(ends(found, { now }), shift(today, Math.round(1.5 * found.years * 365.25))); // the range is cut off, and there is room for a text
  const never = payoff({ ...data, extra: { cost: 9000, gain: 0, missing: 0 } });
  assert.equal(ends(never, { now }), shift(today, Math.round(1.5 * now.years * 365.25))); // one that takes too long goes on to the edge
  assert.equal(ends(never, { never }), shift(today, Math.round(15 * 365.25)));
  const from = "2031-07-10";
  assert.deepEqual(["2031-07-15", "2031-08-12", "2031-12-10", "2033-07-10", "2034-01-10", "2031-05-10"].map((to) => later(from, to)), ["", "1 month later", "5 months later", "2 years later", "2½ years later", "2 months sooner"]);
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
