import assert from "node:assert/strict";
import test from "node:test";
import { flows, headline, parts, problems, Steady } from "../../src/ecoflow_insights/static/live.js";
import { useTimezone } from "../../src/ecoflow_insights/static/time.js";

const reading = (home_w, grid_w, battery_w, solar_w = 0, ts = 0) => ({ home_w, grid_w, battery_w, solar_w, ts });
const amounts = (sample) => Object.fromEntries(flows(sample, "mains").map(({ key, value }) => [key, value]));

test("the sentence at the top", () => {
  for (const [sample, text] of [
    [reading(500, 0, -500), "The battery is powering your home"],
    [reading(1885, 1098, -787), "The battery and grid are powering your home"],
    [reading(300, 300, 2), "The grid is powering your home"],
    [reading(300, 1500, 1200), "Charging the battery from the grid"],
    [reading(300, 0, 1200, 1500), "Charging the battery from solar"],
    [reading(300, 400, 1200, 1100), "Charging the battery from solar and the grid"],
    [reading(900, 300, -300, 300), "The battery, solar and grid are powering your home"],
    [reading(300, null, -300), "Some readings are missing right now"],
  ]) assert.equal(headline(sample), text);
});

test("what powers the home adds up", () => {
  assert.deepEqual(amounts(reading(1885, 1098, -787)), { battery_to_home: 787, grid_to_home: 1098 });
  assert.deepEqual(amounts(reading(300, 1500, 1200)), { grid_to_home: 300, grid_to_battery: 1200 });
  assert.deepEqual(amounts(reading(300, 400, 1200, 1100)), { solar_to_home: 1100, grid_to_battery: 400 });
  assert.deepEqual(amounts(reading(null, 1, 1)), {});
});

test("one odd reading changes nothing on the page", () => {
  const steady = new Steady();
  assert.equal(steady.next(reading(500, 0, -500, 0, 1)).use, "");
  const odd = reading(500, 400, -500, 0, 2);
  assert.equal(steady.next(odd).use, "");
  assert.equal(steady.next(odd).use, ""); // the same reading again is no second opinion
  assert.equal(steady.next(reading(900, 410, -500, 0, 3)).use, "home");
  steady.forget();
  assert.equal(steady.next(reading(300, 1500, 1200, 0, 4)).use, "battery");
  steady.forget();
  assert.equal(steady.next(reading(300, 300, 0, 0, 5), true).use, "cheap");
});

test("only parts that can be there are shown", () => {
  const keys = (data, options) => parts(data, options).map(({ key }) => key);
  assert.deepEqual(keys({ cheap_rate: true }), ["battery_to_home", "grid_to_home", "cheap_to_home", "grid_to_battery"]);
  assert.deepEqual(keys({ cheap_rate: false }, { solar: true, several: true }), ["solar_to_home", "battery_to_home", "grid_to_home"]);
  assert.deepEqual(keys({ cheap_rate: true }, { money: true, solar: true, several: true }), ["grid_to_home", "cheap_to_home", "grid_to_battery"]);
});

test("problems are explained, and nothing is said if there are none", () => {
  useTimezone("Europe/London");
  const well = { logger: { state: "recording", message: "" }, damaged: null, backup: null, sample: { ts: 1798569126 } };
  assert.equal(problems(well), "");
  assert.equal(problems({ ...well, logger: { state: "stopped", message: "The recorder is not running." } }), "The recorder is not running. Last reading: Tue 18:32.");
  assert.match(problems({ ...well, damaged: { ts: 1798569126, file: "x.db", setup_lost: true } }), /damaged on 29 December.*x\.db.*fill them in again/);
  assert.match(problems({ ...well, backup: { kind: "late", since: 1798569126, text: "Google Drive is busy." } }), /since 29 December\. Google Drive is busy\./);
  assert.match(problems({ ...well, backup: { kind: "late", since: null } }), /No backup has reached/);
  assert.match(problems({ ...well, backup: { kind: "damaged", since: 1798569126, connected: false } }), /older readings are damaged\. New ones are still being saved\. See/);
});
