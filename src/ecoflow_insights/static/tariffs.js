// Which price counts when. household.py has the same rules, and tests/tariffs.json checks both.
import { shift } from "./common.js";

export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"];
export const minutes = (time) => Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));

// monthDay: such as 12-31. day: 0 is Monday. minute: of the day.
export function matches(rate, monthDay, day, minute) {
  const within = (v, a, b) => (a <= b ? a <= v && v <= b : v >= a || v <= b);
  if (rate.days && !rate.days.includes(DAYS[day])) return false;
  if (rate.season_from && !within(monthDay, rate.season_from, rate.season_to)) return false;
  if (!rate.from || rate.from === rate.to) return true;
  const from = minutes(rate.from), to = minutes(rate.to);
  return from < to ? from <= minute && minute < to : minute >= from || minute < to;
}

// Prices can only change at these times and dates, so checking them covers the whole year.
export function coversEverything(rates) {
  if (!rates.length) return false;
  if (rates.some((r) => r.from === "" || r.to === "")) return true; // reported at that field instead
  const cuts = [0, ...rates.flatMap((r) => (r.from ? [minutes(r.from), minutes(r.to)] : []))];
  const dates = ["01-01", ...rates.flatMap((r) => (r.season_from ? [r.season_from, shift(`2028-${r.season_to}`, 1).slice(5)] : []))];
  return dates.every((date) => DAYS.every((_, day) => cuts.every((minute) => rates.some((r) => matches(r, date, day, minute)))));
}
