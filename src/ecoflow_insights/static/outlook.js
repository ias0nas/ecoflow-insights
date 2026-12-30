// When the battery will be empty or full, in words and on the clock. `shown` keeps the times that are on the page: one that
// has hardly moved is not changed, and everything on the page has to agree.
import { capital, duration } from "./format.js";
import { clock, dayName, rounded } from "./time.js";

// To be done first, for every new reading
export function estimate({ forecast, sample }, shown) {
  shown.time = forecast?.at ? rounded(forecast.at, sample.ts, shown.time) : null;
  const typical = forecast?.typical;
  const { when, cheapest, cheaper_from: from } = typical?.price ?? {};
  // The server looks no further than the next cheaper price, so past a smaller drop the end is not known
  shown.usual = !typical || (when === "lasts" && !cheapest) ? null : when === "lasts" ? from : rounded(typical.at, sample.ts, shown.usual);
}

// What to say about when the battery will be empty or full
// Prices are compared with the times as shown, so that the texts always agree with each other.
export function outlook({ forecast, sample }, shown) {
  if (!forecast) return { label: "Runs out", value: "Not known", rate: "This needs up-to-date readings." };
  const { state: doing, at, floor_pct, reserve, reserve_ignored_pct: ignored, typical } = forecast;
  if (doing === "full") return { label: "Right now", value: "Full", rate: "It is not being used at the moment." };
  if (doing === "idle") return { label: "Right now", value: "Not in use", rate: "It is neither charging nor powering your home." };
  const charging = doing === "charging";
  const verb = charging ? "Full" : "Runs out";
  const now = sample.ts;
  const { time, usual } = shown;
  const price = forecast.price ?? typical?.price;
  const rate = price?.cheapest ? "cheap rate" : "cheaper rate";
  const starts = price && `your ${rate} starts ${dayName(price.cheaper_from, now)}at ${clock(price.cheaper_from)}`;
  const drawn = price?.cheapest && price.cheaper_from - now < 86400; // the lines next to the clock already say it
  if (doing === "empty" || doing === "reserve") {
    const wait = price?.when === "before" && !drawn && `${duration(price.cheaper_from - now)} before ${starts}`;
    return doing === "empty" ? { label: "Right now", value: "Empty", rate: "Nothing left to give until it charges", price: wait }
      : { label: "Right now", value: "At its reserve", rate: `It is keeping its ${floor_pct}% backup reserve.`, price: wait };
  }
  const lasts = (ts) => Boolean(price?.cheapest && ts >= price.cheaper_from); // a smaller drop is no reason to stop counting
  const when = (ts) => (ts - now < 300 ? "any minute now" : ts - now > 3 * 86400 ? "in over 3 days"
    : `around ${clock(ts)}${dayName(ts, now) && ` ${dayName(ts, now).trim()}`}`);
  const going = typical?.yesterday ? "if today goes like yesterday" : typical?.days === 1 ? "going by one earlier day" : `going by your last ${typical?.days} days`;
  const recent = forecast.minutes === 1 ? "the last minute" : `the last ${forecast.minutes} minutes`;
  // Going below the reserve shows that it is off, so only say so while the charge is still above it
  const off = !charging && ignored && forecast.soc_pct > ignored;
  const basis = `Going by ${recent}${off ? ", reserve off" : ""}`;
  const usually = usual && `${capital(going)}, it ${lasts(usual) ? `lasts until ${starts}` : `runs out ${when(usual)}`}.`;
  const notes = [];
  const result = {};
  if (!at) {
    Object.assign(result, { label: verb, value: "Not known yet", rate: "There are not enough recent readings to tell.", typical: usually });
  } else if (lasts(time)) {
    // Not that it will charge then: nothing here knows whether it is set to
    Object.assign(result, { label: `Lasts until ${dayName(price.cheaper_from, now) && `${dayName(price.cheaper_from, now)}at`}`.trim(),
      value: clock(price.cheaper_from), rate: `when your ${rate} starts` });
    if (usual && !lasts(usual)) result.typical = `But ${going}, it runs out ${when(usual)}.`;
    // Short if there are two, so that the card keeps its height
    notes.push(result.typical ? `Going by ${recent}, ${when(time)}.` : `Going by ${recent}${off ? " with the reserve off" : ""}, it runs out ${when(time)}.`);
  } else {
    if (at - now > 3 * 86400) Object.assign(result, { label: verb, value: "In over 3 days", rate: basis });
    else if (at - now < 300) Object.assign(result, { label: verb, value: "Any minute now" });
    else Object.assign(result, { label: `${verb} ${dayName(time, now)}around`, value: clock(time), rate: basis });
    if (usual && Math.abs(typical.at - at) >= 1800) result.typical = usually;
    if (price?.when === "before" && !drawn && !(result.typical && lasts(usual))) result.price = `${duration(price.cheaper_from - time)} before ${starts}`;
  }
  if (!charging && at && reserve) {
    shown.later = rounded(forecast.at_without_reserve, now, shown.later);
    notes.push(`Stops at your ${floor_pct}% backup reserve. If that is switched off in the EcoFlow app, it runs out ${when(shown.later)}.`);
  }
  result.note = notes.join(" ");
  return result;
}

// The next 24 hours on the clock: how long the battery lasts, the time without it until the cheap rate, and
// the cheap rate. A smaller drop, such as the end of a peak, does not count here. Without a cheap rate in
// these hours there is nothing to wait for, so only the battery's part is shown.
// rows is the key to the clock, with the figures: one line for each colour, about the first time it comes up.
export function ahead({ forecast, sample, cheap_times: cheap }, shown, clockNow = Date.now() / 1000) {
  const now = forecast ? sample.ts : clockNow;
  const end = now + 86400;
  const doing = forecast?.state;
  const charging = doing === "charging";
  const next = (ts) => cheap.find(([, to]) => to > ts)?.[0]; // in the past if it is cheap at that moment
  const arcs = [];
  const add = (from, to, color, name) => {
    if (Math.min(to, end) - from >= 60) arcs.push({ from, to: Math.min(to, end), color, name });
  };
  let covered = now;
  if (forecast) {
    if (shown.time && (charging || doing === "discharging")) {
      covered = Math.min(shown.time, charging ? Infinity : cheap.find(([from]) => from > now)?.[0] ?? Infinity);
      add(now, covered, charging ? "charging-area" : "battery-area", charging ? "Charging" : "Battery");
    }
    const empty = doing === "empty" || doing === "reserve" ? now : doing === "discharging" ? shown.time : null;
    if (empty && next(empty) > empty) add(empty, next(empty), "critical", forecast.reserve ? "At reserve" : "Empty");
  }
  for (const [from, to] of cheap) add(Math.max(from, covered), to, "cheap-area", "Cheap rate");
  const time = (ts) => `${clock(ts)}${dayName(ts, now) && ` ${dayName(ts, now).trim()}`}`;
  const first = [...new Map(arcs.toReversed().map((arc) => [arc.name, arc])).values()].toReversed();
  return {
    now, arcs: arcs.map((arc) => ({ ...arc, text: `${arc.name}: ${arc.from === now ? "now" : time(arc.from)} to ${time(arc.to)}` })),
    rows: first.map((arc) => {
      // The whole of a cheap period, also when the clock has something else on part of it
      const [from, to] = arc.color === "cheap-area" ? cheap.find((period) => period[1] >= arc.to) : [arc.from, arc.to];
      const beyond = to > end - 60; // how far is not known here
      return { name: arc.name, color: arc.color, length: !beyond ? duration(to - Math.max(from, now)) : from <= now ? "over 24 h" : "",
        times: beyond ? (from <= now ? "" : `from ${clock(from)}`) : from <= now ? `until ${clock(to)}` : `${clock(from)}–${clock(to)}` };
    }),
  };
}

// Where the charge is heading, for the slots of today that have not happened yet
export function expected({ data, day, now, shown }) {
  const { forecast, sample } = now;
  if (day !== now.today || !forecast?.at || !data.points.length) return { expected: [], finish: null };
  const { at, target_pct: target, soc_pct: soc } = forecast;
  const last = (data.points.at(-1).ts - data.start) / data.bucket;
  const values = [];
  values[last] = data.points.at(-1).soc_pct ?? soc;
  for (let i = last + 1; data.start + i * data.bucket < Math.min(at, data.end); i++) {
    const ts = data.start + (i + 0.5) * data.bucket;
    values[i] = soc + (target - soc) * Math.min(1, Math.max(0, (ts - sample.ts) / (at - sample.ts)));
  }
  const finish = at < data.end ? { ts: at, percent: target, text: clock(shown.time), late: at > data.end - 7200 } : null;
  return { expected: values, finish };
}
