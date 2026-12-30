// What the battery, the grid and the home are doing at this moment
import { clock } from "./time.js";

export const IDLE = 10; // the battery uses a few watts while waiting
export const SOME = 30; // the grid always supplies or takes a few watts

// Where power came from, in the order it is stacked. Solar is only shown if there is any.
// Orange is grid power the battery was meant to replace. Blue is grid power that is wanted: stored for
// later, or used while the price is at the day's lowest.
export const PARTS = [
  { key: "solar_to_home", name: "Solar", color: "solar" },
  { key: "battery_to_home", name: "Battery", color: "battery-area" },
  { key: "grid_to_home", name: "Grid to your home", color: "mains" },
  { key: "cheap_to_home", name: "Grid to your home, cheap rate", color: "cheap-area" },
  { key: "grid_to_battery", name: "Grid into the battery", color: "charging-area" },
];
export const BOUGHT = ["grid_to_home", "cheap_to_home", "grid_to_battery"];
// Shorter names, for the tables. Without colours, the two kinds of grid power need names that show they belong together.
export const heading = (key, cheap) => ({ solar_to_home: "Solar to home", battery_to_home: "Battery to home", cheap_to_home: "Grid to home, cheap",
  grid_to_home: cheap ? "Grid to home, other" : "Grid to home", grid_to_battery: "Grid to battery" })[key] ?? "Home use";

// Which of them to show. Of several days that is what powered the home, as what went into the battery comes out again
// later. Of a cost it is what was bought.
export const parts = ({ cheap_rate: cheap }, { money, several, solar } = {}) => PARTS.filter(({ key }) => (key !== "solar_to_home" || solar)
  && (key !== "cheap_to_home" || cheap) && (key !== "grid_to_battery" || money || !several) && (!money || !["solar_to_home", "battery_to_home"].includes(key)));

export function headline({ home_w, grid_w, solar_w, battery_w }) {
  if ([home_w, grid_w, battery_w].includes(null)) return "Some readings are missing right now";
  const sun = solar_w > SOME;
  if (battery_w > IDLE) {
    if (grid_w <= SOME) return "Charging the battery from solar";
    return solar_w - home_w > SOME ? "Charging the battery from solar and the grid" : "Charging the battery from the grid";
  }
  const sources = [battery_w < -IDLE && "battery", sun && "solar", grid_w > SOME && "grid"].filter(Boolean);
  const names = {
    "battery": "The battery is", "solar": "Solar is", "battery solar": "The battery and solar are", "battery grid": "The battery and grid are",
    "solar grid": "Solar and the grid are", "battery solar grid": "The battery, solar and grid are",
  };
  return `${names[sources.join(" ")] ?? "The grid is"} powering your home`;
}

// The power in use right now, split as in the chart of the day: the home uses solar first, then the grid,
// then the battery. Here solar that is being stored counts too.
export function flows({ home_w: home, grid_w: grid, solar_w, battery_w: battery }, gridColor) {
  if ([home, grid, battery].includes(null)) return [];
  const sun = solar_w > SOME ? solar_w : 0;
  const bought = grid > SOME ? grid : 0;
  const used = Math.max(home, 0);
  const solar = Math.min(sun, used);
  const mains = Math.min(bought, used - solar);
  const stored = battery > IDLE ? bought - mains : 0;
  const sunStored = battery > IDLE ? Math.min(sun - solar, Math.max(battery - stored, 0)) : 0;
  const values = {
    solar_to_home: solar + sunStored, battery_to_home: battery < -IDLE ? used - solar - mains : 0,
    grid_to_home: mains, grid_to_battery: stored,
  };
  return PARTS.map(({ key, name, color }) => ({ key, name, color: key === "grid_to_home" ? gridColor : color, value: values[key] ?? 0 }))
    .filter(({ value }) => value > 0);
}

// The sentence and the grid's highlight only change once two readings in a row agree. The readings of
// home, grid and battery are not taken at exactly the same moment, so a single one can mislead.
export class Steady {
  said = null; // what the page says
  seen = null; // what the last reading would say

  next(sample, cheap) {
    const { grid_w: grid, battery_w: battery } = sample;
    const use = grid < -SOME ? "export" : grid <= SOME ? "" : battery > IDLE ? "battery" : cheap ? "cheap" : "home";
    const next = { text: headline(sample), use, ts: sample.ts };
    if (!this.said || (next.text === this.seen?.text && next.use === this.seen.use && next.ts !== this.seen.ts)) this.said = next;
    if (next.ts !== this.seen?.ts) this.seen = next;
    return this.said;
  }

  forget() {
    this.said = null;
  }
}

function backupNotice({ kind, since, connected, text }) {
  const last = since && clock(since, { day: "numeric", month: "long" });
  if (kind === "forgotten") return "The settings of your backups could not be read, so no backups are made. Please connect Google Drive again under Backups.";
  if (kind === "damaged") return `Some of your older readings are damaged. New ones are still being saved.${connected && last ? ` Your last good backup is from ${last}.` : ""} See Backups.`;
  return `${last ? `There has been no new backup in your Google Drive since ${last}.` : "No backup has reached your Google Drive yet."}${text ? ` ${text}` : ""} See Backups.`;
}

// Everything that is wrong, or an empty text
export function problems({ logger, damaged, backup, sample }) {
  return [damaged && `Your recordings were damaged on ${clock(damaged.ts, { day: "numeric", month: "long" })}, so recording went on in a new file. The old one is kept as ${damaged.file}.${damaged.setup_lost ? " Your electricity prices could not be read from it, so please fill them in again." : ""}`,
    backup && backupNotice(backup), logger.message,
    logger.state !== "recording" && sample && `Last reading: ${clock(sample.ts, { weekday: "short", hour: "2-digit", minute: "2-digit" })}.`]
    .filter(Boolean).join(" ");
}
