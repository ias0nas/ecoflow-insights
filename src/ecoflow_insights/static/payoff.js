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
export const LONGEST = 15; // years
const BESIDE = 1.5; // how much further than the last line the chart goes, if there are several
const EXTRA = 0.8; // as SEASONS, for what is added to the battery. That mostly helps on days with much use, which are not spread over the year. A guess.
const TRUST = 0.25; // an error larger than this share of what an addition saves says nothing about it. While it is a first guess, and called that, the whole of it
const SMALL = 0.01; // but an error this small against what the battery saves is no problem, or saving nothing could not be said
const PATIENCE = 30; // days of recording, after which too few complete ones are no longer because it only just began

export const OWN = "payback"; // the key of what is filled in on the page. A setup file can have more, each with its own key.
// What an average day saves at today's prices has two parts: { day, cheap }. cheap is the one at the cheapest price. That is mostly what
// charging costs, so less than nothing. Each goes up with its own price: growth is how much those go up each year, such as 0.03.
const NO_GROWTH = { day: 0, cheap: 0 };
const grown = (years, growth) => (growth ? Math.expm1(years * Math.log1p(growth)) / Math.log1p(growth) : years); // in years at today's prices
const savedIn = (parts, growth, years) => YEAR * (parts.day * grown(years, growth.day) + parts.cheap * grown(years, growth.cheap));
const FAR = 1000; // years

// How many years until this much is saved, or Infinity
function yearsUntil(left, parts, growth) {
  const perDay = parts.day + parts.cheap;
  if (growth.day === growth.cheap) {
    if (perDay <= 0) return Infinity;
    const years = left / perDay / YEAR;
    return growth.day ? Math.log1p(years * Math.log1p(growth.day)) / Math.log1p(growth.day) : years;
  }
  // If charging gets dearer faster than the rest, less is saved each year, and it can end before all is paid back
  for (let end = 0, step = 0.1; end < FAR; end += step) {
    if (end > 30) step = 1;
    if (!(savedIn(parts, growth, end + step) >= left)) continue;
    let [low, high] = [end, end + step];
    for (let i = 0; i < 30; i++) {
      const middle = (low + high) / 2;
      if (savedIn(parts, growth, middle) < left) low = middle;
      else high = middle;
    }
    return high;
  }
  return Infinity;
}
// Whether a year saves more than the one before: "more", "less", or what changes on the way: "then less", "then more". The cheap part
// can go up faster and still catch up only later. over: how many years it is about.
export function trend({ average, averageCheap }, growth, over) {
  const change = (years) => ["day", "cheap"].reduce((sum, kind) => sum + (kind === "day" ? average - averageCheap : averageCheap)
    * Math.log1p(growth[kind]) * (1 + growth[kind]) ** years, 0);
  const [first, last] = [change(0) >= 0, change(over) >= 0];
  return first === last ? (first ? "more" : "less") : first ? "then less" : "then more";
}
const split = (whole, cheap = 0) => ({ day: whole - cheap, cheap });
export const yearsAlone = ({ cost, gain, gainCheap }, growth = NO_GROWTH) => yearsUntil(cost, split(gain, gainCheap), growth);

// What could be added, each with its own key for what it would cost
export const ADDITIONS = { module: { key: "whatif-module", name: "One more module", kind: "expansion" }, limit: { key: "whatif-limit", name: "A higher output limit", kind: "installation" } };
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
  if (high === Infinity) return `Over ${half(Math.max(0.5, Math.floor(low * 2) / 2))} years`;
  if (high <= 1.5) return `${Math.max(1, Math.floor(low * 12))} to ${Math.max(2, Math.ceil(high * 12))} months`;
  return `${half(Math.max(0.5, Math.floor(low * 2) / 2))} to ${half(Math.ceil(high * 2) / 2)} years`;
}

// What an addition would have saved on the complete days. tried: the answer of the service. name: "module", "limit" or "both".
export function gained(tried, complete, name) {
  const saved = new Map(complete.map((day) => [day.day, day.saved]));
  const days = tried.days.filter((day) => saved.has(day.day) && day[name] != null);
  const sum = (value) => days.reduce((total, day) => total + value(day), 0);
  if (["times", "flat"].includes(tried.reason)) return { state: tried.reason };
  if (!days.length) return { state: "early" };
  const total = Math.max(0, sum((day) => day[name]));
  const error = Math.abs(sum((day) => day.error));
  const trust = days.length < ENOUGH ? 1 : TRUST;
  if (error > Math.max(trust * total, SMALL * sum((day) => saved.get(day.day)))) return { state: "unsure" };
  return { state: "known", count: days.length, total, clear: total > error, rough: error > TRUST * total, missing: Math.max(0, ENOUGH - days.length), gain: total / days.length,
    gainCheap: total ? sum((day) => day[`${name}_cheap`] ?? 0) / days.length : 0, whole: days.length >= WHOLE_YEAR };
}

const doubtOf = (extra) => EXTRA + ((1 - EXTRA) * (extra?.missing ?? 0)) / ENOUGH; // without any days, nothing of the gain is certain

// days: all of the recording, as they come from the service. first: the first of them.
// extra: what would be added today, { cost, gain, whole, missing }, with the gain of an average day. What was saved so far stays as it is.
// growth: of the prices, { day, cheap }.
export function payoff({ days, assets, first, today, extra, growth = NO_GROWTH }) {
  const cost = totalCost(assets) + (extra?.cost ?? 0);
  const since = owned(assets).map((item) => item.acquired_on).filter(Boolean).sort()[0] ?? first;
  const counted = days.filter(({ day }) => day >= since);
  const measured = counted.reduce((sum, { saved }) => sum + saved, 0);
  // The recording began somewhere in its first day, and today is not over
  const complete = counted.filter((day) => day.day > first && day.day < today && !lacking(day.recorded_seconds, day.elapsed_seconds)
    && day.unpriced_kwh + day.saved_unpriced_kwh <= 0.005);
  const recent = complete.filter(({ day }) => day >= shift(today, -365));
  const average = recent.length ? recent.reduce((sum, { saved }) => sum + saved, 0) / recent.length : null;
  const now = split(average ?? 0, recent.length ? recent.reduce((sum, { saved_cheap: cheap }) => sum + (cheap ?? 0), 0) / recent.length : 0);
  const missing = Math.max(0, ENOUGH - recent.length);
  const before = since < first ? daysFrom(since, first) - 1 : 0; // days without a recording
  const estimated = before * Math.max(average ?? 0, 0);
  const left = cost - measured - estimated;
  const result = { cost, since, growth, measured, average, averageCheap: now.cheap, missing, before, estimated, complete: recent, counted: recent.length, recorded: daysFrom(since > first ? since : first, today) };
  const exact = recent.length >= WHOLE_YEAR && (!extra || extra.whole);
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
  const gain = extra?.gain ?? 0;
  if (average + gain <= 0) return { ...result, state: "never" };
  const more = split(gain, extra?.gainCheap);
  const mix = (ofNow, ofMore) => ({ day: now.day * ofNow + more.day * ofMore, cheap: now.cheap * ofNow + more.cheap * ofMore });
  const years = yearsUntil(left, mix(1, 1), growth);
  if (years === Infinity) return { ...result, state: "never" };
  const doubt = SEASONS + (FEW_DAYS * missing) / ENOUGH;
  const path = (sign) => (exact ? mix(1, 1) : mix(1 + sign * Math.sign(average) * doubt, 1 + sign * doubtOf(extra)));
  const paths = { expected: mix(1, 1), most: path(1), least: path(-1) };
  const [low, high] = exact ? [years, years] : [paths.most, paths.least].map((parts) => yearsUntil(left, parts, growth));
  return { ...result, state: exact && years < LONGEST ? "month" : "range", years, low, high, paths, day: years < 1000 ? shift(today, Math.round(years * YEAR)) : null };
}

// What the chart shows. Every point has either what was saved by then, or what is expected. others: {name: what payoff() found}, to
// compare with, or null if the chart is only about this. What they expect is in "also", until they are paid back.
export function course({ days, first, today }, found, others = null) {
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
  const along = Object.entries(others ?? {});
  // Next to others, a wide range would leave little room for the differences. It is cut off then, and the figure above still says it all.
  // Each line that ends in the chart has room for a text behind it. One that takes much longer than the others goes on to the edge.
  const beside = [found, ...along.map(([, other]) => other)].map(({ years }) => years).sort((a, b) => a - b)
    .reduce((view, years) => (years <= Math.max(view, LONGEST) ? BESIDE * years : view), 0);
  const until = (others ? beside || LONGEST : Math.min(found.high, LONGEST)) * YEAR;
  const steps = 60;
  const at = (after, years, parts, { cost, growth } = found) => (after >= Math.round(years * YEAR) ? cost : Math.min(cost, sum + savedIn(parts, growth, after / YEAR)));
  const also = (after) => Object.fromEntries(along.filter(([, { years }]) => after <= Math.round(years * YEAR)).map(([name, other]) => [name, at(after, other.years, other.paths.expected, other)]));
  Object.assign(points.at(-1), { expected: sum, low: sum, high: sum, also: also(0) });
  // With the days on which each line reaches the cost, or it would seem to bend there
  const moments = [...Array.from({ length: steps }, (_, i) => (until * (i + 1)) / steps), found.years * YEAR, found.low * YEAR, ...along.map(([, { years }]) => years * YEAR)].filter((after) => after <= until);
  for (const after of [...new Set(moments.map(Math.round))].filter(Boolean).sort((a, b) => a - b)) {
    points.push({ day: shift(today, after), expected: at(after, found.years, found.paths.expected), low: at(after, found.high, found.paths.least), high: at(after, found.low, found.paths.most), also: also(after) });
  }
  return points;
}

// Whether it is still open which is paid back first: the battery as it is, or with the addition. The gain over a whole year can be
// far smaller or larger than on the days so far.
export function undecided({ extra, ...data }) {
  const before = payoff(data);
  if (extra.whole || !["range", "month"].includes(before.state)) return false;
  const years = [-1, 1].map((sign) => payoff({ ...data, extra: { ...extra, gain: extra.gain * (1 + sign * doubtOf(extra)), gainCheap: (extra.gainCheap ?? 0) * (1 + sign * doubtOf(extra)) } }).years ?? Infinity);
  return Math.min(...years) < before.years && Math.max(...years) > before.years;
}

// "5 months later" or "2½ years sooner", from one day to another. Empty if it is about the same.
export function later(from, to) {
  const months = Math.round(Math.abs(daysFrom(from, to) - 1) / (YEAR / 12));
  const how = Math.sign(Date.parse(to) - Date.parse(from)) > 0 ? "later" : "sooner";
  if (!months) return "";
  return `${months < 24 ? `${months} month${months === 1 ? "" : "s"}` : `${half(Math.round(months / 6) / 2)} years`} ${how}`;
}
export const monthText = (day) => dateText(day, { month: "long", year: "numeric" });
// When it is paid back: a month, or only the year if that is far away
export const dueText = ({ day, years }) => (years > 5 ? day.slice(0, 4) : monthText(day));
