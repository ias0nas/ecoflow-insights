import { $, dateText, request, setText, shift, showViewOnly, watchStatus } from "./common.js";
import { formatPrice, priceShade, toShown, toStored, units } from "./money.js";
import { coversEverything, DAYS, matches, minutes } from "./tariffs.js";
import { watchVersion } from "./version.js";

const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
const MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"];

const state = { document: null, revision: null, since: null, unit: null, chosen: null, dirty: false, outdated: false, octopus: null, typing: false, offered: false };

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
  if (tariff.key?.startsWith("octopus-")) {
    setText(node.querySelector(".imported"), "These prices came from Octopus, for every half-hour until you disconnected. Enter a price below for the time after that.");
  }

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
    const when = timing({ valid_from: start(node), valid_to: end }, today);
    node.querySelector(".period-of-use").textContent = end ? `${when}, until ${longDay(end)}` : ordered.length > 1 ? when : "";
    node.querySelector(".remove-tariff").hidden = direction === "import" && ordered.length === 1 && !node.original.key; // nothing was saved yet
  });
  if (direction === "import") {
    $("emptied").hidden = ordered.length > 0;
    if (!ordered.length) $("changed").hidden = true;
  }
}

// ---- What a day looks like
// Black or white text, whichever stands out more on this colour.
function readableOn(name) {
  const hex = getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
  const [r, g, b] = [1, 3, 5].map((i) => (parseInt(hex.slice(i, i + 2), 16) / 255) ** 2.2);
  return 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.2 ? "#191919" : "#ffffff";
}

function preview(node) {
  drawDay(node.querySelector(".preview"), readTariff(node), $("currency").value, state.unit);
}

function drawDay(box, { rate, valid_from, valid_to }, currency, unit) {
  const usable = rate.filter((r) => Number.isFinite(r.price_per_kwh) && !(r.from === "" || r.to === ""));
  if (!usable.length) return box.replaceChildren();
  const cuts = [...new Set([0, ...usable.flatMap((r) => (r.from ? [minutes(r.from), minutes(r.to)] : []))])].sort((a, b) => a - b);
  const today = isoDay(new Date());
  const date = valid_from > today ? valid_from : valid_to && valid_to < today ? valid_to : today; // a day on which they count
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
  const time = (m) => `${pad(Math.floor(m / 60) % 24)}:${pad(m % 60)}`;
  const rows = [...patterns.values()].map(({ parts, days }) => {
    const strip = make("div", { className: "strip" }, ...parts.map(({ rate, from, to }) => {
      const price = rate ? formatPrice(rate.price_per_kwh, currency, unit) : "No price";
      const block = make("span", { textContent: (to - from) >= 180 ? price : "", title: `${time(from)}–${time(to)} ${rate?.label ?? ""} ${price}` });
      if (rate) [block.style.background, block.style.color] = shade(rate.price_per_kwh);
      else block.className = "missing";
      return block;
    }));
    const text = parts.map(({ rate, from, to }) => `${time(from)} to ${time(to)}, ${rate ? formatPrice(rate.price_per_kwh, currency, unit) : "no price"}`).join("; ");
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
  const sells = $("exports").checked && cards("export").length > 0;
  // Whoever only sells need not fill in what they pay
  const blankCard = (node) => !node.original.key && ![...node.querySelectorAll("input:not([type=date], [type=checkbox])")].some((input) => input.value.trim());
  const left = (node) => {
    if (!sells || node.original.direction !== "import" || !blankCard(node)) return true;
    field(node, "base").setCustomValidity(""); // drawing it had asked for a price
    return false;
  };
  const tariff = ["import", "export"].flatMap((d) => (d === "export" && !$("exports").checked ? [] : cards(d).filter(left).map(readTariff)));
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
  $("octopus-start").disabled = $("octopus-end").disabled = dirty; // it changes the same prices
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
  const inputs = [...document.querySelectorAll("#form .money input")];
  const values = state.unit?.symbol ? inputs.map(typed) : []; // no currency yet: keep what was typed
  state.unit = unit;
  values.forEach((value, i) => { if (value != null && !Number.isNaN(value)) fill(inputs[i], value); });
  showUnits();
  for (const button of $("unit").children) button.setAttribute("aria-pressed", String(button.value === unit.id));
  document.querySelectorAll("#form .tariff").forEach(preview);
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
  options($("currency"), [["", "Choose…"], ...currencies], data?.home.currency ?? (state.offered ? "GBP" : ""));
  const zone = data?.home.timezone ?? Intl.DateTimeFormat().resolvedOptions().timeZone;
  options($("timezone"), [...new Set([zone, ...Intl.supportedValuesOf("timeZone")])].sort().map((z) => [z, z.replaceAll("_", " ")]), zone);

  state.unit = null;
  document.querySelectorAll("#form .tariffs").forEach((list) => list.replaceChildren());
  setCurrency($("currency").value);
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
}

// ---- Prices that are only to look at: they come from Octopus, or this is another device
function whenText({ from, to, days, season_from: first, season_to: last }) {
  const date = (monthDay) => dateText(`2028-${monthDay}`, { day: "numeric", month: "long" });
  const until = to?.replace("24:00", "00:00");
  return [from && (from === "00:00" && until === "00:00" ? "all day" : `${from}–${until}`), days && days.map((day) => DAY_NAMES[DAYS.indexOf(day)]).join(", "),
    first && `${date(first)} until ${date(last)}`].filter(Boolean).join(", ");
}

const timing = ({ valid_from: from, valid_to: until }, today = isoDay(new Date())) => (from > today ? "Future prices" : until && until < today ? "Earlier prices" : "Current prices");

function shownTariff(tariff, currency) {
  const { name, key, direction, valid_from: from, valid_to: until, rate, dynamic, standing_charge_per_day: standing } = tariff;
  const levels = [...new Set(rate.map((r) => r.price_per_kwh))].sort((a, b) => a - b);
  const figure = (label, when, price, per, color) => {
    const term = make("dt", { textContent: label });
    if (color) { term.dataset.key = ""; term.style.setProperty("--key", `var(--${color})`); }
    return make("div", {}, term, make("dd", {}, make("b", { textContent: formatPrice(price, currency) }), ` ${per}`), make("dd", { className: "note", textContent: when }));
  };
  const day = make("div", { className: "preview" });
  if (rate.length && !dynamic) drawDay(day, tariff, currency, units(currency)[0]);
  return make("article", { className: "tariff" },
    make("h3", { textContent: name && name !== key ? name : "Your prices" }),
    make("p", { className: "note", textContent: `${timing(tariff)}, from ${longDay(from)}${until ? ` until ${longDay(until)}` : ""}` }),
    ...(dynamic ? [make("p", { className: "note", textContent: "These prices change all the time, so they are not listed here. The dashboard uses the right one for every moment."
      + (rate.length ? " The prices below only fill any gaps." : "") })] : []),
    make("dl", { className: "figures" },
      ...rate.map((r) => figure(r.label, whenText(r) || (rate.length > 1 ? "at all other times" : "at any time"), r.price_per_kwh, "per kWh", priceShade(levels.indexOf(r.price_per_kwh), levels.length))),
      ...(direction === "import" && standing ? [figure("Standing charge", "", standing, "per day")] : [])),
    day);
}

function show() {
  const { home, tariff: all } = state.document ?? { tariff: [] };
  const made = [["import", "What you pay"], ["export", "Selling to the grid"]].flatMap(([direction, title]) => {
    const list = all.filter((t) => t.direction === direction).sort((a, b) => (a.valid_from < b.valid_from ? 1 : -1));
    if (!list.length) return [];
    const cardsFor = (part) => part.map((t) => shownTariff(t, home.currency));
    const [current, future, earlier] = ["Current", "Future", "Earlier"].map((when) => list.filter((t) => timing(t).startsWith(when)));
    const none = current.length ? [] : [make("p", { className: "note", textContent: "There are no prices for today." })];
    // Folded away, or an old tariff next to the current one looks like a mistake
    const old = earlier.length ? [make("details", {}, make("summary", { textContent: earlier.length > 1 ? `${earlier.length} earlier tariffs` : "1 earlier tariff" }), ...cardsFor(earlier))] : [];
    return [make("section", { className: "card" }, make("div", { className: "title" }, make("h2", { textContent: title })), ...none, ...cardsFor(current), ...cardsFor(future.reverse()), ...old)];
  });
  $("shown").replaceChildren(...(made.length ? made : [make("p", { className: "card", textContent: "No prices have been filled in yet." })]));
}

// One of three: a choice if there is nothing yet, the form, or prices to look at
function showPage() {
  const { connected, view_only: elsewhere } = state.octopus;
  const { home, tariff } = state.document ?? {};
  // Octopus is only in Great Britain
  state.offered = !elsewhere && (home?.currency ? home.currency === "GBP" : Intl.DateTimeFormat().resolvedOptions().timeZone === "Europe/London");
  const page = connected || elsewhere ? "shown" : state.offered && !tariff?.length && !state.typing ? "choose" : "form";
  if (page === "form") render();
  else setDirty(false);
  if (page === "shown") show();
  for (const id of ["choose", "shown", "form"]) $(id).hidden = id !== page;
  showOctopus();
  // It is one of the choices, and whoever fills in the form for the first time has just made that choice
  const first = page === "choose" || page === "form" && state.offered && !tariff?.length;
  if (first) $("octopus").hidden = true;
  $("back").hidden = page === "choose" || !first;
  if (page === "choose") choice();
}

// What the chosen way means, and how it goes on. Nothing is said before there is a choice.
function choice() {
  const { value = "" } = $("choose").elements.how;
  $("choose-next").toggleAttribute("data-open", Boolean(value));
  $("choose-next").inert = !value;
  for (const text of $("choose-next").querySelectorAll("[data-how]")) text.hidden = value ? text.dataset.how !== value : text.dataset.how !== "octopus";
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
  const [{ document: data, revision, recording_since, view_only: elsewhere }, octopus] = await Promise.all([request("/api/setup"), request("/api/octopus")]);
  Object.assign(state, { document: data, revision, since: recording_since, outdated: false, octopus });
  showPage();
  showViewOnly(elsewhere);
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
    ($("form").hidden ? $("choose").elements.how[0] : state.dirty ? $("save") : $("pay")).focus({ preventScroll: true });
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
      if (!saved.document.tariff.length) state.typing = false; // as if there had never been any
    } catch (error) {
      state.outdated ||= error.status === 409; // saved somewhere else in the meantime
      throw error;
    }
    showPage();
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

// ---- Prices from Octopus, for those who are with them
const extraText = (extra) => (extra == null ? "" : ` ${extra || "No"} extra cheap half-hour${extra === 1 ? "" : "s"} so far.`);
function showOctopus() {
  const { connected, account, tariff, extra, checked_at: checked, error, view_only: elsewhere } = state.octopus;
  const again = connected && error?.reconnect;
  const day = checked && isoDay(new Date(checked * 1000));
  const when = !day ? "" : day === isoDay(new Date()) ? `today at ${new Date(checked * 1000).toTimeString().slice(0, 5)}` : `on ${longDay(day)}`;
  setText($("octopus-says"), !connected ? "If they are your supplier, your prices can fill themselves in."
    : `${[tariff ?? "No electricity from them at the moment", account].filter(Boolean).join(", account ")}. Last looked up ${when}.${extraText(extra)}${error ? ` ${error.text}${again ? "" : " It tries again every hour."}` : ""}`);
  $("octopus").toggleAttribute("data-bad", Boolean(error));
  $("octopus-end").hidden = !connected || Boolean(elsewhere);
  $("octopus-start").hidden = connected && !again || Boolean(elsewhere);
  setText($("octopus-start"), again ? "Connect again" : "Connect Octopus");
  $("octopus-means").hidden = !connected || Boolean(elsewhere);
  $("octopus").hidden = !connected && !state.offered;
}

const post = (path, body = {}) => request(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const dialog = $("octopus-key");
const input = field(dialog, "key");

function step(name) {
  dialog.dataset.step = name;
  for (const part of dialog.querySelectorAll("[data-step]")) part.hidden = part.dataset.step !== name;
  dialog.querySelector(".primary").textContent = name === "key" ? "Continue" : "Use these prices";
  dialog.querySelector(".bad").textContent = "";
}

function showFound({ tariffs, replaced, notes }) {
  const money = (price) => formatPrice(price, "GBP");
  dialog.querySelector("dl").replaceChildren(...tariffs.toReversed().flatMap((t) => [
    make("dt", {}, make("b", { textContent: t.name }), ` ${t.direction === "export" ? "for selling, " : ""}from ${longDay(t.valid_from)}${t.valid_to ? ` until ${longDay(t.valid_to)}` : ""}`),
    make("dd", { textContent: [
      ...(t.dynamic ? ["prices that change all the time"] : t.rate.map((r) => `${r.label} ${money(r.price_per_kwh)}${r.from ? ` (${r.from}–${r.to})` : ""}`)),
      ...(t.direction === "import" ? [`standing charge ${money(t.standing_charge_per_day)} a day`] : [])].join(", ") }),
  ]));
  const first = tariffs.map((t) => t.valid_from).sort()[0];
  setText($("octopus-replaces"), [...(replaced.length ? [`They replace the prices that are there now for the time from ${longDay(first)}: ${replaced.join(", ")}.`] : []),
    ...(state.dirty ? ["What you typed and did not save is dropped."] : []), ...notes].join(" "));
}

let opening = 0; // an answer that comes after the dialog was closed is not for the next time
function askForKey() {
  opening++;
  input.value = "";
  step("key");
  dialog.querySelector("form").removeAttribute("aria-busy");
  for (const button of dialog.querySelectorAll("button")) button.disabled = false;
  dialog.showModal();
  input.focus();
}
$("octopus-start").addEventListener("click", askForKey);
$("choose").addEventListener("change", choice);
$("choose").addEventListener("submit", (event) => {
  event.preventDefault();
  if ($("choose").elements.how.value === "octopus") return askForKey();
  state.typing = true;
  // What was typed before going back is still there
  if (state.dirty) for (const [id, hidden] of [["choose", true], ["form", false]]) $(id).hidden = hidden;
  else showPage();
  $("back").hidden = false;
  $("pay").focus();
});
$("back").addEventListener("click", () => {
  state.typing = false;
  for (const [id, hidden] of [["choose", false], ["form", true]]) $(id).hidden = hidden;
  choice();
  $("choose").elements.how.value ||= "form";
  $("choose").querySelector(":checked").focus();
});
dialog.querySelector("[value='']").addEventListener("click", () => dialog.close());
dialog.addEventListener("close", () => { input.value = ""; }); // it is not kept in the page
dialog.querySelector("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.target;
  const key = input.value.trim();
  const asked = opening;
  const buttons = dialog.querySelectorAll("button");
  form.setAttribute("aria-busy", "true");
  for (const button of buttons) button.disabled = true;
  dialog.querySelector(".bad").textContent = "";
  try {
    if (dialog.dataset.step === "key") {
      const found = await post("/api/octopus/look", { key });
      if (!dialog.open || asked !== opening) return;
      showFound(found);
      step("found");
    } else {
      await post("/api/octopus/connect", { key });
      dialog.close();
      load().then(() => $("shown").focus({ preventScroll: true }), explain); // the button that was used is gone
    }
  } catch (error) {
    if (asked === opening) dialog.querySelector(".bad").textContent = error.message;
  } finally {
    if (asked === opening) ready();
  }
  function ready() {
    form.removeAttribute("aria-busy");
    for (const button of buttons) button.disabled = false;
    if (dialog.open) (dialog.dataset.step === "found" ? dialog.querySelector(".primary") : input).focus();
  }
});
$("octopus-end").addEventListener("click", () => {
  $("confirm").returnValue = "";
  $("confirm").showModal();
});
$("confirm").addEventListener("close", async () => {
  if ($("confirm").returnValue !== "yes") return;
  try {
    await post("/api/octopus/disconnect");
    await load();
    ($("form").hidden ? $("choose").elements.how[0] : $("pay")).focus({ preventScroll: true });
  } catch (error) {
    explain(error);
  }
});

load().catch(explain);

watchStatus();
watchVersion();
