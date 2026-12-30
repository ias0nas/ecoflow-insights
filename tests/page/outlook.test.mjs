import assert from "node:assert/strict";
import test from "node:test";
import { ahead, estimate, expected, outlook } from "../../src/ecoflow_insights/static/outlook.js";
import { useTimezone } from "../../src/ecoflow_insights/static/time.js";

useTimezone("Europe/London");
const at = (text) => Date.parse(`2026-12-${text}:00Z`) / 1000;
const NOW = at("29T18:32"), CHEAP = [at("29T23:30"), at("30T05:30")];
const night = (when, cheaper_from = CHEAP[0]) => ({ when, cheaper_from, cheapest: true });
const page = (forecast, cheap_times = [CHEAP]) => ({
  sample: { ts: NOW }, cheap_times,
  forecast: forecast && { state: "discharging", soc_pct: 32, target_pct: 1, floor_pct: 1, reserve: false, minutes: 30, price: night("before"), typical: null, ...forecast },
});
const say = (now, shown = {}) => {
  estimate(now, shown);
  return outlook(now, shown);
};

test("it runs out before the cheap rate", () => {
  const now = page({ at: at("29T20:46") });
  assert.deepEqual(say(now), { label: "Runs out around", value: "20:50", rate: "Going by the last 30 minutes", note: "" });
});

test("it lasts until the cheap rate", () => {
  const said = say(page({ at: at("30T01:10"), price: night("lasts") }));
  assert.deepEqual([said.label, said.value, said.rate], ["Lasts until", "23:30", "when your cheap rate starts"]);
  assert.equal(said.note, "Going by the last 30 minutes, it runs out around 01:10 tomorrow.");
});

test("a typical day can disagree", () => {
  const typical = { at: at("29T21:00"), days: 1, yesterday: true, price: night("before") };
  assert.equal(say(page({ at: at("30T01:10"), price: night("lasts"), typical })).typical, "But if today goes like yesterday, it runs out around 21:00.");
  assert.equal(say(page({ at: at("29T20:46"), typical: { ...typical, at: at("29T20:56") } })).typical, undefined); // nearly the same
  assert.match(say(page({ at: at("29T19:46"), typical: { ...typical, days: 5, yesterday: false } })).typical, /^Going by your last 5 days, it runs out around 21:00/);
});

test("states without a time", () => {
  const values = ["full", "idle", "empty", "reserve"].map((state) => say(page({ state, at: null })).value);
  assert.deepEqual(values, ["Full", "Not in use", "Empty", "At its reserve"]);
  assert.equal(say(page(null)).value, "Not known");
  assert.equal(say(page({ at: null })).value, "Not known yet");
});

test("very soon and very late are not given as a time", () => {
  assert.equal(say(page({ at: NOW + 60 })).value, "Any minute now");
  assert.equal(say(page({ at: NOW + 5 * 86400, price: null }, [])).value, "In over 3 days");
});

test("charging", () => {
  const said = say(page({ state: "charging", at: at("30T04:21"), target_pct: 100, price: null }));
  assert.deepEqual([said.label, said.value], ["Full tomorrow around", "04:20"]);
});

test("a reserve that may be off", () => {
  const said = say(page({ at: at("29T19:30"), reserve: true, floor_pct: 20, at_without_reserve: at("29T21:00") }));
  assert.equal(said.note, "Stops at your 20% backup reserve. If that is switched off in the EcoFlow app, it runs out around 21:00.");
});

test("the time does not flicker between two neighbours", () => {
  const shown = {};
  const values = [0, 100, -100, 150].map((off) => say(page({ at: at("29T19:45") + off }), shown).value);
  assert.deepEqual(new Set(values), new Set(["19:45"]));
});

test("the clock shows the battery, the gap and the cheap rate without holes", () => {
  const now = page({ at: at("29T20:46") }), shown = {};
  estimate(now, shown);
  const { arcs, rows } = ahead(now, shown);
  assert.deepEqual(arcs.map(({ name }) => name), ["Battery", "Empty", "Cheap rate"]);
  arcs.slice(1).forEach((arc, i) => assert.equal(arc.from, arcs[i].to));
  assert.deepEqual(rows.map(({ length, times }) => [length, times]), [["2 h 20 min", "until 20:50"], ["2 h 40 min", "20:50–23:30"], ["6 h", "23:30–05:30"]]);
  assert.equal(arcs[2].text, "Cheap rate: 23:30 to 05:30 tomorrow");
});

test("without a cheap rate there is nothing to wait for", () => {
  const now = page({ at: at("29T20:46"), price: null }, []), shown = {};
  estimate(now, shown);
  assert.deepEqual(ahead(now, shown).arcs.map(({ name }) => name), ["Battery"]);
  assert.deepEqual(ahead(page(null, []), {}, NOW).arcs, []);
});

test("the charge is drawn on to where it ends", () => {
  const start = at("29T00:00"), end = at("30T00:00");
  const now = { ...page({ at: at("29T20:46") }), today: "2026-12-29" };
  const data = { start, end, bucket: 3600, points: [{ ts: at("29T18:00"), soc_pct: 33 }] };
  const shown = {};
  estimate(now, shown);
  const { expected: line, finish } = expected({ data, day: "2026-12-29", now, shown });
  assert.equal(line[18], 33);
  assert.ok(line[19] < 32 && line[20] < line[19] && line[21] === undefined);
  assert.deepEqual([finish.text, finish.percent], ["20:50", 1]);
  assert.deepEqual(expected({ data, day: "2026-12-28", now, shown }), { expected: [], finish: null }); // another day has no future
});
