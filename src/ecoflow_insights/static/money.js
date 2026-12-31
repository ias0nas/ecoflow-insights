import { lacking, whole } from "./format.js";

// Prices are stored in whole currency units per kWh. People often know them in pence or cents.
const MINOR = { GBP: "p", EUR: "ct", USD: "¢", AUD: "c", CAD: "¢", NZD: "c", CHF: "Rp", DKK: "øre", NOK: "øre", SEK: "öre", PLN: "gr", CZK: "h" };
const COMMONLY_MINOR = ["GBP", "USD", "AUD", "CAD", "NZD"];

const tidy = (value, digits) => Number(value.toFixed(digits));

export function units(currency) {
  if (!currency) return [{ id: "major", symbol: "", name: "per kWh", factor: 1 }];
  const symbol = new Intl.NumberFormat("en", { style: "currency", currency, currencyDisplay: "narrowSymbol" })
    .formatToParts(0).find((p) => p.type === "currency").value;
  const major = { id: "major", symbol, name: `${symbol} per kWh`, factor: 1 };
  if (!MINOR[currency]) return [major];
  const minor = { id: "minor", symbol: MINOR[currency], name: `${MINOR[currency]} per kWh`, factor: 100 };
  return COMMONLY_MINOR.includes(currency) ? [minor, major] : [major, minor];
}

export const toShown = (price, unit) => tidy(price * unit.factor, unit.factor === 1 ? 8 : 6);
export const toStored = (shown, unit) => tidy(shown / unit.factor, 8);

export function formatPrice(price, currency, unit = units(currency)[0]) {
  const value = toShown(price, unit).toLocaleString("en", { minimumFractionDigits: unit.factor === 1 ? 2 : 0, maximumFractionDigits: 4 });
  if (unit.id === "minor") return `${value}${/^[a-z]/i.test(unit.symbol) && unit.symbol.length > 1 ? " " : ""}${unit.symbol}`;
  return value.startsWith("-") ? `-${unit.symbol}${value.slice(1)}` : `${unit.symbol}${value}`;
}

export const formatMoney = (amount, currency, digits) => amount.toLocaleString("en-GB",
  { style: "currency", currency, currencyDisplay: "narrowSymbol", ...(digits != null && { minimumFractionDigits: digits, maximumFractionDigits: digits }) });

export const currencySymbol = (currency) => units(currency).find(({ id }) => id === "major").symbol;

export const moneyDigits = (currency) => new Intl.NumberFormat("en-GB", { style: "currency", currency }).resolvedOptions().maximumFractionDigits;

// How to write everything about money, or null if there are no prices
export function pricing({ currency }) {
  if (!currency) return null;
  const digits = moneyDigits(currency);
  const format = (amount) => formatMoney(amount, currency);
  const price = ({ cost, standing_charge }) => cost + (standing_charge ?? 0);
  return {
    format, price,
    unit: 10 ** -digits, // the smallest amount there is, such as a penny
    axis: (value) => (value ? formatMoney(value, currency, value % 1 ? digits : 0) : "0"),
    axisRate: (value) => (value ? `${formatMoney(value, currency, value % 1 ? digits : 0)}/h` : "0"),
    // A cost that is not known is not zero, and £2+ says that part of it is missing
    total: (item) => (item.unpriced_kwh <= 0.005 ? format(price(item)) : price(item) ? `${format(price(item))}+` : "–"),
    // The same for what the battery saved. It can have worked at a time without a price in which nothing was bought.
    saved: ({ saved, saved_unpriced_kwh: unknown }) => (unknown <= 0.005 ? format(saved) : saved ? `${format(saved)}+` : "–"),
    rate: (amount) => (amount == null ? "–" : formatPrice(Number(amount.toFixed(3)), currency)), // per kWh, or per hour
  };
}

const withoutBattery = (sum) => ({ ...sum, cost: sum.cost + sum.saved - sum.saved_kept, unpriced_kwh: sum.unpriced_kwh + sum.saved_unpriced_kwh });

// How much of the cost without the battery was saved, such as "40%". Empty if nothing was, or if that cost is not completely known.
// With a part of a day it would depend on which part: the evening alone, when the battery is empty, says little.
export function savedShare(sum, { sells }, money) {
  const without = withoutBattery(sum);
  const share = sum.saved / money.price(without);
  const unknown = sells || without.unpriced_kwh > 0.005 || lacking(sum.recorded_seconds, sum.elapsed_seconds);
  return unknown || sum.saved < money.unit / 2 || !(share >= 0.005 && share <= 1) ? "" : whole(share * 100);
}

// What the cost would have been without the battery, and what else is needed to make the figures add up
export function savedParts(sum, data, money) {
  const { saved_kept: kept } = sum;
  const share = savedShare(sum, data, money);
  // The charge at the start and the end says how much is really in the battery. The rest makes up for what is missing.
  const unpriced = sum.saved_unpriced_kwh > 0.005;
  const missing = unpriced ? "without a recording or price" : "not recorded";
  const most = sum.gaps || unpriced ? data.stored_value ?? 0 : kept;
  const stored = kept < 0 ? Math.max(kept, Math.min(most, 0)) : Math.min(kept, Math.max(most, 0));
  const some = (amount) => amount >= money.unit / 2;
  return [
    data.sells ? "counting what you sell" : `${share && `${share} of `}${money.total(withoutBattery(sum))} without the battery`, // the cost leaves out what selling brings in
    some(stored) && `including ${money.format(stored)} still in the battery`,
    some(-stored) && `less ${money.format(-stored)} for power stored before`,
    some(kept - stored) && `plus ${money.format(kept - stored)} for use ${missing}`,
    some(stored - kept) && `less ${money.format(stored - kept)} for charging ${missing}`,
  ].filter(Boolean);
}

// Colours for prices, by how many different ones there are: blue is wanted, orange is not.
const SHADES = [["mains"], ["charging", "mains"], ["charging", "price-2", "price-4"],
  ["charging", "price-1", "price-3", "price-5"], ["charging", "price-1", "price-2", "price-4", "price-5"]];

// rank 0 is the cheapest of count prices, and the only one that is blue. With many prices, some share an orange.
export function priceShade(rank, count) {
  const names = SHADES[Math.min(count, SHADES.length) - 1];
  if (rank === 0) return names[0];
  return names[Math.max(1, Math.round((rank / (count - 1)) * (names.length - 1)))];
}
