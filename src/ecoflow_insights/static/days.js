// Several days, or the bars they are drawn as, taken together
import { dateText, shift, weekday } from "./common.js";
import { duration, lacking, whole } from "./format.js";
import { daysFrom, period } from "./time.js";

// Energy, cost and so on of several days or bars together
export function together(list) {
  const sum = (value) => list.reduce((total, item) => total + (value(item) ?? 0), 0);
  const each = (part) => Object.fromEntries(Object.keys(list[0]?.[part] ?? {}).map((key) => [key, sum((item) => item[part][key])]));
  return { flows: each("flows"), costs: each("costs"),
    gaps: list.some((item) => lacking(item.recorded_seconds, item.elapsed_seconds)), // a few missing nights would not show in the sum of many days
    ...Object.fromEntries(["cost", "standing_charge", "unpriced_kwh", "saved", "saved_kept", "saved_unpriced_kwh", "recorded_seconds", "elapsed_seconds", "supplying_seconds"].map((key) => [key, sum((item) => item[key])])) };
}

// How much of the home use that could have been expensive came from the battery instead, such as "81%". What was used in the cheap
// hours does not count, and neither does solar. Empty if there was none, if only a part of the time was recorded, or if it is not
// known for all of it whether it was cheap.
export function batteryShare(sum, { cheap_rate: cheap }) {
  const { flows } = sum;
  const supplied = flows.battery_to_home - flows.cheap_from_battery;
  const all = supplied + flows.grid_to_home;
  const unknown = lacking(sum.recorded_seconds, sum.elapsed_seconds) || (cheap && sum.unpriced_kwh + sum.saved_unpriced_kwh > 0.005);
  if (unknown || !(all > 0.005)) return "";
  const share = whole((supplied / all) * 100);
  return share === "100%" && flows.grid_to_home > 0.005 ? "over 99%" : share;
}

export const SHORT = 300; // seconds of being empty that are not worth a figure
const unpriced = (day, cheap) => cheap && day.unpriced_kwh > 0.005; // it is not known then when it was cheap, and that does not count

// How long the battery was empty on one day: { seconds, partly }, or { why } if that is not known. cheap: whether there is a cheap rate.
export function emptyOn(day, cheap) {
  if (!day.recorded_seconds) return { why: "nothing was recorded" };
  if (day.empty_seconds == null) return { why: "the battery’s lowest charge is missing" };
  if (unpriced(day, cheap)) return { why: "a price is missing" };
  const partly = lacking(day.recorded_seconds, day.elapsed_seconds);
  if (partly && day.empty_seconds < SHORT) return { why: "part of the day was not recorded" }; // maybe just the evening
  return { seconds: day.empty_seconds, partly };
}

// The same for an average day: { seconds, days }. Only days that are over and complete count, because the battery is mostly empty in
// the evening, and a day without one would make it look better than it is. first: when the recording began.
export function emptyADay(days, { today, first, cheap }) {
  if (days.every(({ day }) => day >= today)) return { why: "no day is over yet" };
  const complete = days.filter((day) => day.day > first && day.day < today && !lacking(day.recorded_seconds, day.elapsed_seconds));
  if (!complete.length) return { why: "no complete day was recorded" };
  const known = complete.map((day) => emptyOn(day, cheap)).filter(({ why }) => !why);
  if (!known.length) return emptyOn(complete.at(-1), cheap);
  return { seconds: known.reduce((sum, { seconds }) => sum + seconds, 0) / known.length, days: known.length };
}

export const howLong = (seconds) => (seconds >= SHORT ? duration(seconds) : seconds > 0 ? "under 5 min" : "never");

// Days as they are drawn: one bar each, or one for each week or month when there are many. first: when the recording began. cheap: see emptyOn().
export function bars(days, { today, first, cheap }) {
  const by = days.length <= 92 ? null : days.length <= 800 ? "week" : "month";
  const groups = new Map();
  for (const day of days) {
    const monday = () => shift(day.day, -((weekday(day.day) + 6) % 7));
    const key = !by ? day.day : by === "week" ? monday() : day.day.slice(0, 7);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(day);
  }
  const mean = (values) => { const known = values.filter((v) => v != null); return known.length ? known.reduce((a, b) => a + b) / known.length : null; };
  const result = [...groups.values()].map((all) => {
    const last = all.at(-1).day;
    const list = all.filter(({ day }) => day >= first); // nothing is missing from days before the recording
    const sum = together(list);
    const start = (list[0] ?? all[0]).day;
    return {
      ...sum, first: start, last, length: daysFrom(start, last), before: !list.length, incomplete: lacking(sum.recorded_seconds, sum.elapsed_seconds),
      share: sum.elapsed_seconds ? sum.recorded_seconds / sum.elapsed_seconds : 1,
      low: mean(list.map((day) => day.low_pct)), high: mean(list.map((day) => day.high_pct)),
      course: by ? null : list[0]?.course,
      empty: !list.length ? {} : by ? emptyADay(list, { today, first, cheap }) : emptyOn(list[0], cheap),
      label: by === "month" ? dateText(last, { month: "short", year: "numeric" })
        : dateText(by ? start : last, days.length > 7 ? { day: "numeric", month: "short" } : { weekday: "short", day: "numeric" }),
      short: by || last === today ? null : dateText(last, { weekday: "short", day: "numeric", month: "short", ...(last.slice(0, 4) !== today.slice(0, 4) && { year: "numeric" }) }),
      name: by ? `${by === "month" ? dateText(last, { month: "long", year: "numeric" }) : period(start, last)}${last === today ? " so far" : ""}`
        : last === today ? "Today so far" : dateText(last, { weekday: "long", day: "numeric", month: "long" }),
    };
  });
  for (const bar of result) bar.short ??= bar.name;
  return result;
}
