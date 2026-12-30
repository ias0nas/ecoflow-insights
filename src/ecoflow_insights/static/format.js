// How figures are written
// Whether so much is missing from a recording that the page should say so. A reading can be a few seconds late,
// which is a large share of an hour that has only just begun.
export const lacking = (recorded, elapsed) => recorded < 0.98 * elapsed && elapsed - recorded > 30;

export const SPACE = String.fromCharCode(160); // keeps a number and its unit on the same line
export const number = (value, digits) =>
  value.toLocaleString("en", { minimumFractionDigits: digits, maximumFractionDigits: digits });
export const watts = (w) => (Math.abs(w) < 1000 ? `${number(Math.round(w) || 0, 0)}${SPACE}W` : `${number(w / 1000, 2)}${SPACE}kW`);
export const axisWatts = (w) => (w === 0 ? "0" : Math.abs(w) < 1000 ? `${w} W` : `${number(w / 1000, w % 1000 ? 1 : 0)} kW`);
export const kwh = (value) => `${number(value, value < 10 ? 2 : 1)}${SPACE}kWh`;
export const axisKwh = (value) => (value ? `${value} kWh` : "0");
export const roughly = (value) => (value < 0.1 ? kwh(value) : `about ${number(value, 1)}${SPACE}kWh`);
export const percent = (share) => (share > 0.999 ? "100%" : `${number(Math.min(share * 100, 99.9), 1)}%`);
export const whole = (pct) => (pct == null ? "–" : `${Math.round(pct)}%`);
export const capital = (text) => text[0].toUpperCase() + text.slice(1);

export function duration(seconds) {
  const minutes = Math.max(5, Math.round(seconds / 300) * 5);
  const hours = Math.floor(minutes / 60);
  return [hours && `${hours} h`, minutes % 60 && `${minutes % 60} min`].filter(Boolean).join(" ");
}
