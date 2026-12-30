// Several days, or the bars they are drawn as, taken together
import { dateText, shift, weekday } from "./common.js";
import { lacking } from "./format.js";
import { daysFrom, period } from "./time.js";

// Energy, cost and so on of several days or bars together
export function together(list) {
  const sum = (value) => list.reduce((total, item) => total + (value(item) ?? 0), 0);
  const each = (part) => Object.fromEntries(Object.keys(list[0]?.[part] ?? {}).map((key) => [key, sum((item) => item[part][key])]));
  return { flows: each("flows"), costs: each("costs"),
    ...Object.fromEntries(["cost", "standing_charge", "unpriced_kwh", "recorded_seconds", "elapsed_seconds", "supplying_seconds"].map((key) => [key, sum((item) => item[key])])) };
}

// Days as they are drawn: one bar each, or one for each week or month when there are many. first: when the recording began.
export function bars(days, { today, first }) {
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
