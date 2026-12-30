// Moments and days as people read them, in the timezone of the home
import { dateText, shift } from "./common.js";

let zone; // undefined: that of the browser
export const useTimezone = (name) => { zone = name ?? undefined; };

export function clock(ts, options = { hour: "2-digit", minute: "2-digit" }) {
  return new Intl.DateTimeFormat("en-GB", { ...options, timeZone: zone }).format(ts * 1000);
}

export function dayOf(ts) {
  return new Intl.DateTimeFormat("en-CA", { timeZone: zone }).format(ts * 1000);
}

// "", "tomorrow " or "on Friday "
export function dayName(ts, now) {
  if (dayOf(ts) === dayOf(now)) return "";
  return dayOf(ts) === shift(dayOf(now), 1) ? "tomorrow " : `on ${clock(ts, { weekday: "long" })} `;
}

// Estimates are not exact to the minute, so do not look as if they were. The time last shown is kept
// until the estimate has clearly moved, or it would keep switching between two neighbours.
export function rounded(ts, now, shown) {
  const step = ts - now > 7200 ? 600 : 300;
  return shown && Math.abs(ts - shown) < step * 0.8 ? shown : Math.round(ts / step) * step;
}

export const daysFrom = (first, last) => Math.round((Date.parse(last) - Date.parse(first)) / 86400000) + 1;
// "27 Dec", with the year if that is not this year
export const dateSince = (day, today) => dateText(day, { day: "numeric", month: "short", ...(day.slice(0, 4) !== today.slice(0, 4) && { year: "numeric" }) });
// "3 – 9 Mar", or with the parts that differ: "28 Dec 2026 – 3 Jan 2027"
export function period(first, last) {
  const month = { day: "numeric", month: "short", ...(first.slice(0, 4) !== last.slice(0, 4) && { year: "numeric" }) };
  return first === last ? dateText(first, month)
    : `${dateText(first, first.slice(0, 7) === last.slice(0, 7) ? { day: "numeric" } : month)} – ${dateText(last, month)}`;
}
