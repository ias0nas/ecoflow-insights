// When the battery has paid for itself: what it cost against what it saved
import { dateText, shift } from "./common.js";
import { lacking } from "./format.js";
import { daysFrom } from "./time.js";

export const ENOUGH = 14; // complete days. With fewer, what is said about the future is only a first guess
const FEW_DAYS = 0.25; // how much wider the range is with no days at all. It gets smaller with each one, up to ENOUGH. A guess too.
const YEAR = 365.25;
export const WHOLE_YEAR = 330; // complete days in the last 365, for every season to be in the average
const SEASONS = 0.25; // how much more or less a whole year could save per day than the part of it that was recorded. A guess, for a
// battery that fills at night and empties every day. With solar, summer and winter differ far more than that.
const LONGEST = 15; // years
const PATIENCE = 30; // days of recording, after which too few complete ones are no longer because it only just began

export const OWN = "payback"; // the key of what is filled in on the page. A setup file can have more, each with its own key.
// Solar panels are not counted, because what they save is not either
export const totalCost = (assets) => owned(assets).reduce((sum, item) => sum + item.cost, 0);
export const owned = (assets) => assets.filter(({ status, kind }) => status === "owned" && kind !== "solar");

// An amount as people type it, with or without a currency, or NaN. "1,000" and "1.000" are a thousand, but "999,50" and
// "999.50" are not.
export function amount(text) {
  const plain = text.replace(/^[\p{L}\p{Sc}\s]+\.?|[\p{L}\p{Sc}\s.]+$/gu, "").replace(/[\s'’]/g, "");
  if (/^\d{1,3}([.,])\d{3}(\1\d{3})*$/.test(plain)) return Number(plain.replace(/[.,]/g, ""));
  const [, whole, part = ""] = /^(\d{1,3}(?:[.,]\d{3})+|\d+)(?:[.,](\d{1,2}))?$/.exec(plain) ?? [];
  return whole ? Number(`${whole.replace(/[.,]/g, "")}.${part || 0}`) : NaN;
}

const half = (years) => `${Math.floor(years) || ""}${years % 1 ? "½" : ""}`;
// "2 to 3 years", from two numbers of years
export function span(low, high) {
  if (low >= LONGEST) return `Over ${LONGEST} years`;
  if (high <= 1.5) return `${Math.max(1, Math.floor(low * 12))} to ${Math.max(2, Math.ceil(high * 12))} months`;
  return `${half(Math.max(0.5, Math.floor(low * 2) / 2))} to ${half(Math.ceil(high * 2) / 2)} years`;
}

// days: all of the recording, as they come from the service. first: the first of them.
export function payoff({ days, assets, first, today }) {
  const cost = totalCost(assets);
  const since = owned(assets).map((item) => item.acquired_on).filter(Boolean).sort()[0] ?? first;
  const counted = days.filter(({ day }) => day >= since);
  const measured = counted.reduce((sum, { saved }) => sum + saved, 0);
  // The recording began somewhere in its first day, and today is not over
  const complete = counted.filter((day) => day.day > first && day.day < today && !lacking(day.recorded_seconds, day.elapsed_seconds)
    && day.unpriced_kwh + day.saved_unpriced_kwh <= 0.005);
  const recent = complete.filter(({ day }) => day >= shift(today, -365));
  const average = recent.length ? recent.reduce((sum, { saved }) => sum + saved, 0) / recent.length : null;
  const missing = Math.max(0, ENOUGH - recent.length);
  const before = since < first ? daysFrom(since, first) - 1 : 0; // days without a recording
  const estimated = before * Math.max(average ?? 0, 0);
  const left = cost - measured - estimated;
  const result = { cost, since, measured, average, missing, before, estimated, counted: recent.length, recorded: daysFrom(since > first ? since : first, today) };
  const exact = recent.length >= WHOLE_YEAR;
  const seasonal = !exact && counted.some((day) => day.has_solar);
  // Two weeks say too little about years before them to call it a fact, and with solar nothing at all
  const certain = measured >= cost || (!seasonal && measured >= cost / 2 && estimated < cost);
  if (left <= 0 && certain) {
    let sum = estimated;
    const day = estimated < cost ? counted.find(({ saved }) => (sum += saved) >= cost)?.day ?? today : null; // null: somewhere before the recording
    return { ...result, state: "paid", day, more: day ? -left : measured - cost };
  }
  if (average == null) return { ...result, state: result.recorded > PATIENCE ? "gaps" : "early" };
  if (seasonal) return { ...result, state: "seasons" };
  if (left <= 0) return { ...result, state: "likely" };
  if (average <= 0) return { ...result, state: "never" };
  const years = left / average / YEAR;
  const doubt = SEASONS + (FEW_DAYS * missing) / ENOUGH;
  const [low, high] = exact ? [years, years] : [years / (1 + doubt), years / (1 - doubt)];
  return { ...result, state: exact && years < LONGEST ? "month" : "range", years, low, high, day: years < 1000 ? shift(today, Math.round(years * YEAR)) : null };
}

// What the chart shows. Every point has either what was saved by then, or what is expected.
export function course({ days, first, today }, found) {
  const points = [];
  if (found.estimated) {
    if (found.before > 1) points.push({ day: found.since, estimated: 0 });
    points.push({ day: shift(first, -1), estimated: found.estimated });
  }
  let sum = found.estimated;
  for (const { day, saved } of days) {
    if (day < found.since) continue;
    sum += saved;
    points.push({ day, saved: sum });
  }
  if (!["range", "month"].includes(found.state)) return points;
  const until = Math.min(found.high, LONGEST) * YEAR;
  const steps = 60;
  const at = (after, years) => (after >= Math.round(years * YEAR) ? found.cost : sum + ((found.cost - sum) * after) / (years * YEAR));
  points.at(-1).expected = points.at(-1).low = points.at(-1).high = sum;
  // With the days on which each line reaches the cost, or it would seem to bend there
  const moments = [...Array.from({ length: steps }, (_, i) => (until * (i + 1)) / steps), found.years * YEAR, found.low * YEAR].filter((after) => after <= until);
  for (const after of [...new Set(moments.map(Math.round))].filter(Boolean).sort((a, b) => a - b)) {
    points.push({ day: shift(today, Math.round(after)), expected: at(after, found.years), low: at(after, found.high), high: at(after, found.low) });
  }
  return points;
}

export const monthText = (day) => dateText(day, { month: "long", year: "numeric" });
// When it is paid back: a month, or only the year if that is far away
export const dueText = ({ day, years }) => (years > 5 ? day.slice(0, 4) : monthText(day));
