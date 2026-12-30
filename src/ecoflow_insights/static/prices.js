import { $, dateText, request, shift, showViewOnly, watchStatus } from "./common.js";
import { formatPrice, priceShade, toShown, toStored, units } from "./money.js";
import { coversEverything, DAYS, matches, minutes } from "./tariffs.js";

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

const state = { document: null, revision: null, since: null, unit: null, chosen: null, dirty: false, outdated: false };

const pad = (n) => String(n).padStart(2, "0");
const isoDay = (date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
const longDay = (day) => dateText(day, { day: "numeric", month: "long", year: "numeric" });
const make = (tag, properties = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
};
const options = (select, pairs, value) => {
  select.replaceChildren(...pairs.map(([v, text]) => new Option(text, v)));
  select.value = value;
};
const field = (root, name) => root.querySelector(`[name="${name}"]`);

// ---- Prices as typed. A price nobody edits is sent back exactly as it was loaded.
function fill(input, price) {
  input.value = price == null || Number.isNaN(price) ? "" : toShown(price, state.unit);
  input.loaded = { text: input.value, price };
}

// Returns null when empty and NaN when it is not a number.
function typed(input) {
  if (input.value && input.value === input.loaded?.text) return input.loaded.price;
  const text = input.value.trim().replace(",", ".");
  if (!text) return null;
  return /^-?\d*\.?\d+$|^-?\d+\.$/.test(text) ? toStored(Number(text), state.unit) : NaN;
}

function checkPrice(input, required, noun = "price") {
  const value = typed(input);
  input.setCustomValidity(Number.isNaN(value) ? `Enter the ${noun} as a number, such as ${state.unit.factor === 1 ? "0.25" : "25"}.`
    : value == null && required ? `Enter a ${noun}.` : "");
  return value;
}

// ---- One set of hours with its own price
function addPeriod(tariff, rate = null) {
  const node = $("period").content.firstElementChild.cloneNode(true);
  const days = rate?.days ?? DAYS;
  node.querySelector(".days").append(...DAYS.map((day, i) => {
    const box = make("input", { type: "checkbox", value: day, checked: days.includes(day) });
    return make("label", {}, box, make("span", { textContent: DAY_NAMES[i] }));
  }));
  for (const end of ["from", "to"]) {
    options(field(node, `${end}_month`), MONTHS.map((name, i) => [pad(i + 1), name]), "01");
    fitDays(node, end);
    field(node, `${end}_month`).addEventListener("change", () => fitDays(node, end));
  }
  if (rate) {
    field(node, "label").value = rate.label;
    field(node, "from").value = rate.from ?? "00:00";
    field(node, "to").value = (rate.to ?? "00:00").replace("24:00", "00:00");
    fill(field(node, "price"), rate.price_per_kwh);
    node.allDay = !rate.from || (rate.from === "00:00" && rate.to === "24:00");
    if (rate.season_from) {
      field(node, "seasonal").checked = true;
      for (const end of ["from", "to"]) {
        const [month, day] = rate[`season_${end}`].split("-");
        field(node, `${end}_month`).value = month;
        fitDays(node, end);
        field(node, `${end}_day`).value = day;
      }
    }
  }
  node.querySelector(".season").hidden = !field(node, "seasonal").checked;
  node.querySelector(".remove").addEventListener("click", () => { node.remove(); changed(tariff); });
  tariff.querySelector(".periods").append(node);
  showUnits();
  return node;
}

// Offer only the days the month has. February keeps the 29th, for leap years.
function fitDays(node, end) {
  const select = field(node, `${end}_day`);
  const length = new Date(2028, Number(field(node, `${end}_month`).value), 0).getDate();
  const day = Math.min(Number(select.value) || 1, length);
  options(select, Array.from({ length }, (_, i) => [pad(i + 1), i + 1]), pad(day));
}

function readPeriod(node) {
  const from = field(node, "from"), to = field(node, "to");
  const days = [...node.querySelectorAll(".days input")];
  const chosen = days.filter((d) => d.checked).map((d) => d.value);
  const seasonal = field(node, "seasonal").checked;
  const allDay = from.value === "00:00" && to.value === "00:00";
  to.setCustomValidity(from.value && from.value === to.value && !(allDay && (node.allDay || chosen.length < 7 || seasonal))
    ? "The start and end must be different." : "");
  days[0].setCustomValidity(chosen.length ? "" : "Choose at least one day.");
  const price = checkPrice(field(node, "price"), true);
  return {
    label: field(node, "label").value.trim(),
    price_per_kwh: price,
    ...(allDay ? {} : { from: from.value, to: to.value }),
    ...(chosen.length < 7 ? { days: chosen } : {}),
    ...(seasonal ? {
      season_from: `${field(node, "from_month").value}-${field(node, "from_day").value}`,
      season_to: `${field(node, "to_month").value}-${field(node, "to_day").value}`,
    } : {}),
  };
}

// ---- One tariff
function addTariff(tariff) {
  const node = $("tariff").content.firstElementChild.cloneNode(true);
  node.original = tariff;
  field(node, "valid_from").value = tariff.valid_from ?? "";
  field(node, "name").value = tariff.name && tariff.name !== tariff.key ? tariff.name : "";
  node.querySelector(".standing").hidden = tariff.direction === "export";
  fill(field(node, "standing"), tariff.standing_charge_per_day || null);
  node.querySelector(".imported").hidden = !tariff.dynamic;

  const rates = [...(tariff.rate ?? [])];
  const last = rates.at(-1);
  node.base = last && !last.from && !last.days && !last.season_from ? rates.pop() : null;
  fill(field(node, "base"), node.base?.price_per_kwh);
  rates.forEach((rate) => addPeriod(node, rate));

  node.querySelector(".add").addEventListener("click", () => {
    field(addPeriod(node), "label").focus();
    changed(node);
  });
  node.querySelector(".remove-tariff").addEventListener("click", () => {
    node.remove();
    arrange(tariff.direction);
    changed();
  });
  node.addEventListener("input", (event) => {
    if (event.target.name === "seasonal") {
      event.target.closest(".when").querySelector(".season").hidden = !event.target.checked;
    }
    if (event.target.name === "valid_from") arrange(tariff.direction, false);
    changed(node);
  });
  $(tariff.direction).querySelector(".tariffs").append(node);
  return node;
}

function readTariff(node) {
  const { key, direction, timezone, dynamic } = node.original;
  const from = field(node, "valid_from").value;
  const name = field(node, "name").value.trim();
  const base = checkPrice(field(node, "base"), false);
  const standing = checkPrice(field(node, "standing"), false, "standing charge");
  const rate = [...node.querySelectorAll(".period")].map(readPeriod);
  if (base != null) rate.push({ label: node.base?.label ?? "standard", price_per_kwh: base });
  if (!field(node, "base").validationMessage && !dynamic && !coversEverything(rate)) {
    field(node, "base").setCustomValidity(rate.length ? "Enter the price for the hours not covered above." : "Enter a price.");
  }
  return {
    key, name: name || key, direction, valid_from: from,
    ...(node.end ? { valid_to: node.end } : {}),
    ...(timezone ? { timezone } : {}),
    standing_charge_per_day: standing ?? 0,
    ...(dynamic ? { dynamic } : {}),
    rate,
  };
}

const cards = (direction) => [...$(direction).querySelectorAll(".tariff")];
const start = (node) => field(node, "valid_from").value;

// Newest first. Each tariff ends the day before the next one starts, or on its own end date if sooner.
function arrange(direction, move = true) {
  const ordered = cards(direction).sort((a, b) => (start(a) < start(b) ? 1 : -1));
  if (move) $(direction).querySelector(".tariffs").append(...ordered);
  ordered.forEach((node, i) => {
    // Worked out afresh each time from what was loaded, so trying something out leaves no trace.
    const next = ordered[i - 1];
    const before = next && start(next) ? shift(start(next), -1) : null;
    const own = node.followed ? null : node.original.valid_to ?? null;
    const end = before && own ? (before < own ? before : own) : before ?? own;
    node.end = end;
    const clash = next && start(node) && start(next) === start(node);
    field(node, "valid_from").setCustomValidity("");
    if (clash) {
      field(next.original.key ? node : next, "valid_from")
        .setCustomValidity("Other prices start on this day too. Edit those instead, or choose another date.");
    }
    const today = isoDay(new Date());
    const when = start(node) > today ? "Future prices" : end && end < today ? "Earlier prices" : "Current prices";
    node.querySelector(".period-of-use").textContent = end ? `${when}, until ${longDay(end)}` : ordered.length > 1 ? when : "";
    node.querySelector(".remove-tariff").hidden = direction === "import" && ordered.length === 1;
  });
}

// ---- What a day looks like
// Black or white text, whichever stands out more on this colour.
function readableOn(name) {
  const hex = getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
  const [r, g, b] = [1, 3, 5].map((i) => (parseInt(hex.slice(i, i + 2), 16) / 255) ** 2.2);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.2 ? "#191919" : "#ffffff";
}

function preview(node) {
  const box = node.querySelector(".preview");
  const { rate, valid_from } = readTariff(node);
  const usable = rate.filter((r) => Number.isFinite(r.price_per_kwh) && !(r.from === "" || r.to === ""));
  if (!usable.length) return box.replaceChildren();
  const cuts = [...new Set([0, ...usable.flatMap((r) => (r.from ? [minutes(r.from), minutes(r.to)] : []))])].sort((a, b) => a - b);
  const today = isoDay(new Date());
  const date = valid_from > today ? valid_from : today;
  const levels = [...new Set(usable.map((r) => r.price_per_kwh))].sort((a, b) => a - b);
  const shade = (price) => {
    const name = priceShade(levels.indexOf(price), levels.length);
    return [`var(--${name})`, readableOn(name)];
  };
  const patterns = new Map();
  DAY_NAMES.forEach((name, day) => {
    const parts = [];
    cuts.forEach((from, i) => {
      const rate = usable.find((r) => matches(r, date.slice(5), day, from));
      const to = cuts[i + 1] ?? 1440;
      if (parts.at(-1)?.rate === rate) parts.at(-1).to = to;
      else parts.push({ rate, from, to });
    });
    const id = JSON.stringify(parts.map((p) => [usable.indexOf(p.rate), p.from, p.to]));
    patterns.set(id, { parts, days: [...(patterns.get(id)?.days ?? []), name] });
  });
  const currency = $("currency").value;
  const time = (m) => `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`;
  const rows = [...patterns.values()].map(({ parts, days }) => {
    const strip = make("div", { className: "strip" }, ...parts.map(({ rate, from, to }) => {
      const price = rate ? formatPrice(rate.price_per_kwh, currency, state.unit) : "No price";
      const block = make("span", { textContent: (to - from) >= 180 ? price : "", title: `${time(from)}–${time(to)} ${rate?.label ?? ""} ${price}` });
      if (rate) [block.style.background, block.style.color] = shade(rate.price_per_kwh);
      else block.className = "missing";
      return block;
    }));
    const text = parts.map(({ rate, from, to }) => `${time(from)} to ${time(to)}, ${rate ? formatPrice(rate.price_per_kwh, currency, state.unit) : "no price"}`).join("; ");
    strip.style.gridTemplateColumns = parts.map(({ from, to }) => `minmax(0, ${to - from}fr)`).join(" ");
    strip.setAttribute("role", "img");
    strip.setAttribute("aria-label", text);
    return make("div", { className: "row" }, make("span", { textContent: days.length === 7 ? "Every day" : days.join(", ") }), strip);
  });
  const scale = make("div", { className: "row scale" }, make("span"), make("div", {}, ...["00:00", "06:00", "12:00", "18:00", "00:00"].map((t) => make("span", { textContent: t }))));
  const seasonal = usable.some((r) => r.season_from);
  box.replaceChildren(make("h3", { textContent: seasonal ? `How this looks on ${longDay(date)}` : "How this looks" }), ...rows, scale);
}

// ---- The whole form
function read() {
  const tariff = ["import", "export"].flatMap((d) => (d === "export" && !$("exports").checked ? [] : cards(d).map(readTariff)));
  const taken = new Set();
  for (const t of tariff) {
    const generated = !t.key;
    let key = t.key ?? `${t.direction}-${t.valid_from}`;
    for (let n = 2; taken.has(key) || (generated && tariff.some((o) => o.key === key)); n++) key = `${t.direction}-${t.valid_from}-${n}`;
    taken.add(key);
    if (generated) Object.assign(t, { key, name: t.name || key });
  }
  return {
    home: { name: state.document?.home.name ?? "Home", timezone: $("timezone").value, currency: $("currency").value },
    tariff, asset: state.document?.asset ?? [],
  };
}

function setDirty(dirty, message = "") {
  state.dirty = dirty;
  $("save").disabled = $("undo").disabled = !dirty;
  $("saved").textContent = message;
}

function changed(node) {
  setDirty(true, "Not saved yet");
  if (node) preview(node);
}

function showUnits() {
  document.querySelectorAll(".money i").forEach((i) => {
    const day = i.closest("label").classList.contains("standing");
    i.textContent = day ? `${state.unit.symbol} per day` : state.unit.name;
  });
}

// Only changes how prices are shown and typed, so there is nothing to save. The real price stays: 7p becomes £0.07.
function setUnit(unit) {
  const inputs = [...document.querySelectorAll("main .money input")];
  const values = state.unit?.symbol ? inputs.map(typed) : []; // no currency yet: keep what was typed
  state.unit = unit;
  values.forEach((value, i) => { if (value != null && !Number.isNaN(value)) fill(inputs[i], value); });
  showUnits();
  for (const button of $("unit").children) button.setAttribute("aria-pressed", String(button.value === unit.id));
  document.querySelectorAll("main .tariff").forEach(preview);
}

function setCurrency(currency) {
  $("currency").options[0].disabled = Boolean(currency); // "Choose…" is only for the first time
  const choices = units(currency);
  $("unit").hidden = choices.length === 1;
  $("unit").replaceChildren(...choices.map((unit) => {
    const button = make("button", { type: "button", className: "text", value: unit.id, textContent: unit.symbol, title: unit.name });
    button.setAttribute("aria-label", unit.name);
    button.addEventListener("click", () => { state.chosen = unit.id; setUnit(unit); });
    return button;
  }));
  setUnit(choices.find((u) => u.id === state.chosen) ?? choices[0]);
}

function blank(direction) {
  const since = state.since ? isoDay(new Date(state.since * 1000)) : isoDay(new Date());
  return { direction, valid_from: since, rate: [] };
}

function render() {
  const data = state.document;
  const names = new Intl.DisplayNames("en", { type: "currency" });
  const currencies = Intl.supportedValuesOf("currency").map((c) => [c, `${names.of(c)} (${c})`]).sort((a, b) => a[1].localeCompare(b[1]));
  options($("currency"), [["", "Choose…"], ...currencies], data?.home.currency ?? "");
  const zone = data?.home.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  options($("timezone"), [...new Set([zone, ...Intl.supportedValuesOf("timeZone")])].sort().map((z) => [z, z.replaceAll("_", " ")]), zone);

  state.unit = null;
  document.querySelectorAll("main .tariffs").forEach((list) => list.replaceChildren());
  setCurrency(data?.home.currency);
  const tariffs = data?.tariff.length ? data.tariff : [blank("import")];
  const nodes = tariffs.map((t) => addTariff(structuredClone(t)));
  for (const direction of ["import", "export"]) {
    if (!cards(direction).length && direction === "import") nodes.push(addTariff(blank("import")));
    const ordered = cards(direction).sort((a, b) => (start(a) < start(b) ? -1 : 1));
    ordered.forEach((node, i) => { node.followed = Boolean(ordered[i + 1]) && node.original.valid_to === shift(start(ordered[i + 1]), -1); });
    arrange(direction);
  }
  $("exports").checked = cards("export").length > 0;
  showExports();
  $("changed").hidden = !data?.tariff.length;
  showUnits();
  nodes.forEach(preview);
  setDirty(false);
  $("form").hidden = false;
}

// Disabled fields are not checked, so a half-filled hidden section cannot block saving.
function showExports() {
  const list = $("export").querySelector(".tariffs");
  list.hidden = list.disabled = !$("exports").checked;
}

function fail(message) {
  $("problem").textContent = message;
  $("problem").hidden = !message;
  if (message) $("problem").scrollIntoView({ block: "center" });
}

const explain = (error) => fail(error.offline ? `${error.message} Please try again.` : error.message);

async function load() {
  const { document: data, revision, recording_since, view_only: elsewhere } = await request("/api/setup");
  Object.assign(state, { document: data, revision, since: recording_since, outdated: false });
  render();
  showViewOnly(elsewhere);
  if (elsewhere) for (const field of $("form").querySelectorAll("input, select")) field.disabled = true;
}

// What is typed while the answer is on its way would be lost, so nothing can be. The button that was used is
// disabled afterwards, so the keyboard continues from the top of the prices, or from Save if that did not work.
async function busy(task, message) {
  fail("");
  $("form").inert = true;
  try {
    await task();
    setDirty(false, message);
  } catch (error) {
    explain(error);
  } finally {
    $("form").inert = false;
    (state.dirty ? $("save") : $("pay")).focus({ preventScroll: true });
  }
}

$("form").addEventListener("submit", (event) => {
  event.preventDefault();
  const data = read();
  if (!$("form").reportValidity()) return;
  busy(async () => {
    try {
      const saved = await request("/api/setup", {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ document: data, revision: state.revision }),
      });
      Object.assign(state, { document: saved.document, revision: saved.revision });
    } catch (error) {
      state.outdated ||= error.status === 409; // saved somewhere else in the meantime
      throw error;
    }
    render();
  }, "Saved");
});
$("form").noValidate = true; // validity is checked after our own rules have run
$("currency").addEventListener("change", () => { setCurrency($("currency").value); changed(); });
$("timezone").addEventListener("change", () => changed());
$("undo").addEventListener("click", () => busy(async () => (state.outdated ? load() : render()), "Changes undone"));
$("exports").addEventListener("change", () => {
  showExports();
  if ($("exports").checked && !cards("export").length) {
    const node = addTariff(blank("export"));
    showUnits();
    arrange("export");
    field(node, "base").focus();
  }
  changed();
});
$("changed").addEventListener("click", () => {
  const current = cards("import")[0];
  const copy = structuredClone(readTariff(current));
  delete copy.key;
  delete copy.valid_to;
  delete copy.dynamic; // imported prices belong to the old tariff
  copy.name = field(current, "name").value;
  copy.valid_from = isoDay(new Date());
  const node = addTariff(copy);
  showUnits();
  arrange("import");
  changed(node);
  field(node, "valid_from").focus();
});
addEventListener("beforeunload", (event) => { if (state.dirty) event.preventDefault(); });

load().catch(explain);

watchStatus();
