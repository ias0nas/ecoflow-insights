import { PastPricesChart, PaybackChart } from "./charts.js";
import { $, dateText, openExplanations, request, setText, showViewOnly, watchStatus } from "./common.js";
import { tiles } from "./figures.js";
import { capital, number, watts, whole } from "./format.js";
import { currencySymbol, formatMoney, moneyDigits, pricing } from "./money.js";
import { ADDITIONS, amount, course, dueText, ENOUGH, gained, later, LONGEST, monthText, owned, OWN, payoff, span, totalCost, trend, undecided, WHOLE_YEAR, yearsAlone } from "./payoff.js";
import { dayOf, daysFrom, useTimezone } from "./time.js";
import { watchVersion } from "./version.js";

const REFRESH = 600000;
const RETRY = 20000;
const state = { document: null, revision: null, elsewhere: null, first: null, today: null, points: [], money: null, days: [], lines: [], options: null, tried: null };
const longDay = (day) => dateText(day, { day: "numeric", month: "long", year: "numeric" });
const PAGES = ["no-prices", "nothing", "cost", "since", "result"];
const asking = () => !$("cost").hidden || !$("since").hidden;
const show = (page) => { for (const id of PAGES) $(id).hidden = id !== page; };
const own = () => state.document.asset.find(({ key }) => key === OWN);
const others = () => owned(state.document.asset).filter(({ key }) => key !== OWN);
const count = (many, name) => `${number(many, 0)} ${name}${many === 1 ? "" : "s"}`;
// An amount without decimals if it is a whole one, as most prices of a battery are
const plain = (value) => formatMoney(value, state.document.home.currency, value % 1 ? moneyDigits(state.document.home.currency) : 0);

// Whether the lowest price of the next day is there at three in the morning
const atNight = ({ cheap_times: times = [], timezone }) => times.some(([from, to]) => {
  for (let ts = from; ts < to; ts += 1800) if (new Date(ts * 1000).toLocaleString("en-GB", { hour: "2-digit", hourCycle: "h23", timeZone: timezone ?? undefined }) === "03") return true;
  return false;
});

function fail(error) {
  setText($("problem"), error ? (error.offline ? `${error.message} Please try again.` : error.message) : "");
  $("problem").hidden = !error;
}

// again: by itself, and then a question that was opened in the meantime stays
async function load(again) {
  const [{ document: data, revision, view_only: elsewhere }, now] = await Promise.all([request("/api/setup"), request("/api/now")]);
  if (again && asking()) return;
  useTimezone(now.timezone);
  Object.assign(state, { document: data, revision, elsewhere, today: now.today, cheapAtNight: atNight(now), first: now.first_sample ? dayOf(now.first_sample) : now.today });
  showViewOnly(elsewhere);
  if (!data?.tariff.some(({ direction }) => direction === "import")) return show("no-prices");
  state.money = pricing(data.home);
  if (totalCost(data.asset) > 0) return outcome();
  if (elsewhere) return show("nothing");
  ask();
}

// ---- The questions
function ask() {
  const item = own();
  const rest = others().filter(({ cost }) => cost);
  $("cost").querySelector(".money i").textContent = currencySymbol(state.document.home.currency);
  $("amount").value = item ? String(item.cost) : "";
  $("day").value = item?.acquired_on ?? state.first;
  $("day").max = state.today;
  $("remove").hidden = !item;
  $("cost").querySelector(".cancel").hidden = !(totalCost(state.document.asset) > 0);
  $("others").hidden = !rest.length;
  setText($("others"), rest.length ? `Your setup file has ${plain(rest.reduce((sum, { cost }) => sum + cost, 0))} for: ${rest.map(({ name }) => name).join(", ")}. That is added to it.` : "");
  setText($("recorded"), `Your recording began on ${longDay(state.first)}. If you had the battery before that, choose the earlier day. The time without a recording is then estimated.`);
  show("cost");
  $("amount").focus();
}

$("amount").addEventListener("input", () => $("amount").setCustomValidity(""));
$("cost").noValidate = true; // it is checked after the text was read
$("cost").addEventListener("submit", (event) => {
  event.preventDefault();
  $("amount").setCustomValidity(amount($("amount").value) > 0 ? "" : "Enter what it cost as a number, such as 1000.");
  if (!$("cost").reportValidity()) return;
  show("since");
  $("day").focus();
});
$("back").addEventListener("click", () => { show("cost"); $("amount").focus(); });
$("cost").querySelector(".cancel").addEventListener("click", () => { fail(); show("result"); $("change").focus(); });
$("change").addEventListener("click", ask);
$("since").addEventListener("submit", (event) => {
  event.preventDefault();
  save({ key: OWN, name: "Battery, in total", kind: "battery", status: "owned", cost: amount($("amount").value), acquired_on: $("day").value });
});
$("remove").addEventListener("click", () => save(null));

// Puts this in the place of what has the same key. item: null to remove it
function store(key, item) {
  const send = ({ document: data, revision }) => request("/api/setup", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ document: { ...data, asset: [...data.asset.filter((other) => other.key !== key), ...(item ? [item] : [])] }, revision }),
  });
  // If something else was changed in the meantime, such as a price, that stays and only this is added
  return send(state).catch(async (error) => {
    if (error.status !== 409) throw error;
    return send(await request("/api/setup"));
  });
}

async function save(item) {
  fail();
  for (const form of [$("cost"), $("since")]) form.inert = true;
  try {
    await store(OWN, item);
    await load();
    if (!$("result").hidden) $("result-title").focus({ preventScroll: true }); // the button that was used is gone
  } catch (error) {
    fail(error);
  } finally {
    for (const form of [$("cost"), $("since")]) form.inert = false;
  }
}

// ---- The outcome
const SEASONS = "after a full seasons cycle (aka one year) prediction becomes more accurate";
// The figure for when it is paid back, what comes after it, and what that is based on
function when(found) {
  const { state: outcome, counted, missing, before, recorded } = found;
  const guess = { name: `a first guess from ${count(counted, "day")}, probably inaccurate`, color: "warning" };
  if (outcome === "paid") return ["Paid back", found.day ? `around ${monthText(found.day)}` : "already", [`and ${state.money.format(found.more)} saved ${found.day ? "since then" : "on top of that"}`]];
  if (outcome === "likely") return ["Probably", "paid back already", [`going by an estimate for ${count(before, "day")} before the recording`, missing && guess]];
  if (outcome === "early") return ["Too early", "to say when it is paid back", ["after the first complete day there is a first guess"]];
  if (outcome === "gaps") return ["Not known", "when it is paid back", ["no day was recorded completely yet", "with the computer on and a known price all day"]];
  if (outcome === "seasons" && recorded > 365) return ["Not known", "when it is paid back", [`with solar this takes ${WHOLE_YEAR} complete days in a year`, `there are ${counted} so far`]];
  if (outcome === "seasons") return ["After a full year", "you see when it is paid back", ["with solar, the seasons differ too much", "to say it any sooner"]];
  if (outcome === "never" && missing) return ["Too early", "to say when it is paid back", ["so far it saves nothing on an average day"]];
  if (outcome === "never") return ["Not at this rate", "will it be paid back", ["because it saves nothing on an average day"]];
  if (outcome === "month") return [dueText(found), "when it is paid back", ["going by your last 12 months"]];
  return [span(found.low, found.high), "until it is paid back", [missing ? guess : "if it goes on like this", recorded < 365 && SEASONS]];
}

// With one decimal while it is small, or nothing would seem to happen for weeks
function share({ measured, cost }) {
  const pct = Math.min(1, Math.max(0, measured / cost)) * 100;
  return pct && pct < 10 ? `${number(pct, 1)}%` : whole(Math.floor(pct)); // 100% is only for all of it
}

async function outcome() {
  show("result");
  $("adding").hidden = !$("found").hidden;
  const { document: data, first, today } = state;
  const [{ days }, options, tried] = await Promise.all([request(`/api/days?count=${daysFrom(first, today)}&end=${today}`), request("/api/whatif").catch(() => NOTHING),
    ticked().length ? request(recorded()).catch(() => null) : null]); // or what is ticked would go away for a moment each time
  if (state.document !== data) return; // something else was saved in the meantime
  Object.assign(state, { days, options, tried });
  offer();
  keepRoom();
  draw();
  $("adding").hidden = true;
  $("found").hidden = false;
  keepHeights();
  drawChart();
  if (added().waiting) tick(); // it was ticked after this began
}

// ---- What if prices go up
const USUAL_RISE = 3; // percent a year. Careful: in the UK it was about 6 from 2000 to 2025, by the consumer price index, and in the US just under 3
const MOST_RISE = 20;
// One for the cheapest price and one for all others. What was typed is kept in this browser. It is only for looking, so the setup does not need it.
const RISES = { day: "price-rise", cheap: "price-rise-cheap" };
const riseField = (kind) => $("dearer").querySelector(`[name="${kind}"]`);
const rising = () => row("dearer").box.checked;
// Only if it is charged at the cheapest price, as with a night rate. If prices change all the time, the lowest one says nothing about charging.
const AT_CHEAPEST = 0.9;
function twoRates() {
  const days = state.days.filter((day) => day.cheap_rate); // there can have been another tariff before
  const sum = (name) => days.reduce((total, { flows }) => total + flows[name], 0);
  return sum("grid_to_battery") > 0 && sum("cheap_to_battery") >= AT_CHEAPEST * sum("grid_to_battery");
}
// Percent a year, or NaN. Without a cheap rate there is only one.
function typedRise(kind) {
  const text = riseField(kind === "cheap" && !twoRates() ? "day" : kind).value.replace("%", "").replace(",", ".").trim();
  const value = text ? Number(text) : NaN;
  return value >= 0 && value <= MOST_RISE ? value : NaN;
}
const typedRises = () => ({ day: typedRise("day"), cheap: typedRise("cheap") });
const risesKnown = () => !Object.values(typedRises()).some(Number.isNaN);
const pct = (value) => `${number(value, value % 1 ? 1 : 0)}%`;
// What the two rates are called: most cheap rates are at night
const rateNames = () => (state.cheapAtNight ? { day: "day", cheap: "night" } : { day: "usual", cheap: "cheap" });
// "Prices up 3% a year", or "Day up 5%, night up 3%"
function dearerName({ day, cheap } = typedRises()) {
  const names = rateNames();
  return day === cheap ? `Prices up ${pct(day)} a year` : `${capital(names.day)} up ${pct(day)}, ${names.cheap} up ${pct(cheap)}`;
}
// What payoff() needs. Each time in full, so that nothing of an earlier tick gets into it.
const basis = (more) => ({ days: state.days, first: state.first, today: state.today, assets: state.document.asset, ...more });

// ---- What could be added
const HINT = "Tick something to compare it with what you have now.";
const NOTHING = { module_wh: null, limit_w: null }; // without an answer about this, the rest of the page still works
const row = (name) => ({ box: $(name).querySelector("[type=checkbox]"), label: $(name).querySelector("label span"), field: $(name).querySelector(".money input"), sign: $(name).querySelector(".money i") });
const addition = (name) => state.document.asset.find(({ key }) => key === ADDITIONS[name].key);
const ticked = () => Object.keys(ADDITIONS).filter((name) => !$(name).hidden && row(name).box.checked);
const recorded = () => `/api/whatif?count=${Math.max(1, daysFrom(state.first, state.today))}`;
const near = (value) => number(value, Math.round(value * 10) % 10 ? 1 : 0); // 5 and 2.5

function offer() {
  const names = rateNames();
  for (const kind of Object.keys(RISES)) {
    riseField(kind).closest(".rate").hidden = kind === "cheap" && !twoRates();
    setText(riseField(kind).closest(".rate").querySelector("small"), twoRates() ? `${names[kind]} rate` : "");
    riseField(kind).setAttribute("aria-label", `By how many percent ${twoRates() ? `the ${names[kind]} rate goes` : "prices go"} up each year`);
  }
  const { module_wh: module, limit_w: limit } = state.options;
  $("module").hidden = !module;
  $("limit").hidden = !limit;
  if (module) setText(row("module").label, `One more ${near(module / 1000)} kWh module`);
  if (limit) setText(row("limit").label, `More than ${watts(Math.round(limit / 50) * 50)} at once`);
  for (const name of Object.keys(ADDITIONS)) {
    const { field, sign } = row(name);
    setText(sign, currencySymbol(state.document.home.currency));
    field.readOnly = Boolean(state.elsewhere);
    field.tabIndex = state.elsewhere ? -1 : 0;
    if (document.activeElement !== field) field.value = addition(name)?.cost ?? ""; // not while someone is typing there
  }
}

// What is ticked: what it would cost and save, or why that cannot be said. If that is only so for a part, the rest still counts.
function added() {
  const names = ticked();
  const all = addedBy(names);
  if (!all.text || all.extra || all.waiting || (rising() && !risesKnown()) || !names.length) return all;
  if (names.length > 1 && names.some((name) => addedBy([name]).waiting)) return { ...all, waiting: true };
  const alone = names.length > 1 ? names.filter((name) => addedBy([name]).extra?.names) : [];
  const rest = alone.length === 1 ? addedBy(alone) : rising() ? dearer({ day: typedRises().day / 100, cheap: typedRises().cheap / 100 }) : {};
  if (!rest.extra) return all;
  return { ...rest, title: "", text: `${all.text} The figures and the chart only show ${alone.length === 1 ? `${inside(called()[alone[0]])}${rising() ? ", with the higher prices" : ""}` : "the higher prices"}.` };
}

function addedBy(names) {
  const one = names.length === 1 ? inside(called()[names[0]]) : "this";
  if (!names.length && !rising()) return {};
  if (rising() && !risesKnown()) return { text: `Fill in by how many percent prices go up each year, from 0 to ${MOST_RISE}.` };
  const rises = typedRises();
  const growth = rising() ? { day: rises.day / 100, cheap: rises.cheap / 100 } : undefined;
  if (!names.length) return dearer(growth);
  if (names.some((name) => !(addition(name)?.cost > 0))) {
    return { text: state.elsewhere ? "What it would cost has not been filled in yet." : "Fill in what it would cost, to see what that changes." };
  }
  const now = payoff(basis());
  if (now.state === "seasons") return { text: `What ${one} would save is not known, because there were solar panels in a part of your recording.` };
  if (!state.tried) return { text: "Going through your recording…", waiting: true };
  const cost = names.reduce((sum, name) => sum + addition(name).cost, 0);
  const found = gained(state.tried, now.complete, names.length > 1 ? "both" : names[0]);
  if (found.state === "early") return { text: "There is a first guess of this after the next complete day." };
  if (found.state === "times") return { text: `What ${one} would save is not known, because your battery is not mainly charged when electricity is cheapest.` };
  if (found.state === "flat") return { text: "With the same price all day, there is no cheaper time to charge a larger battery." };
  if (found.state === "unsure") return { text: `What ${one} would save is not known, because what your battery did cannot be worked out closely enough.` };
  const extra = { names, cost, ...found, growth };
  const never = growth && payoff(basis({ extra, growth })).state === "never" && payoff(basis({ extra })).state !== "never";
  const more = found.total < state.money.unit / 2 ? "nothing more" : found.clear ? `${found.rough ? "about " : ""}${state.money.format(found.total)} more` : "hardly anything more";
  const open = names.some((name) => {
    const alone = names.length > 1 ? gained(state.tried, now.complete, name) : found;
    return alone.state === "known" && undecided(basis({ growth, extra: { ...alone, cost: addition(name).cost } }));
  }) || undecided(basis({ growth, extra }));
  return { extra, ...sentences({ ...extra, never, more, open, power: names.includes("module") && state.tried.charge_w }) };
}

// Only other prices, and nothing added
function dearer(growth) {
  const now = payoff(basis());
  if (now.state === "seasons") return { text: "What this would change is not known, because with solar panels this takes a full year." };
  if (["paid", "likely"].includes(now.state)) return { text: "Your battery is paid back already, so this changes nothing here." };
  if (now.state === "never") return { text: "Your battery saves nothing on an average day, so this changes nothing here." };
  if (!["range", "month"].includes(now.state)) return { text: "There is a first guess of this after the next complete day." };
  return { extra: { cost: 0, gain: 0, count: now.counted, missing: now.missing, whole: now.counted >= WHOLE_YEAR, growth }, ...ifDearer(typedRises(), now.missing, payoff(basis({ growth })).years ?? Infinity) };
}
const TREND = { more: "you save more each year", less: "you save less each year", "then less": "you save a little more at first, and less later", "then more": "you save a little less at first, and more later" };
// years: until it is paid back, or Infinity if it never is
function ifDearer({ day, cheap }, missing, years = LONGEST) {
  const names = rateNames();
  const way = trend(payoff(basis()), { day: day / 100, cheap: cheap / 100 }, Math.min(years, LONGEST));
  const title = day === cheap ? `If prices go up by ${pct(day)} a year, what you save goes up with them.`
    : `With the ${names.day} rate up ${pct(day)} and the ${names.cheap} rate up ${pct(cheap)} a year, ${TREND[way]}.`;
  return { title, text: years === Infinity ? NEVER : `${missing ? "One busy day can change that a lot. " : ""}This goes by the electricity you use now, from today on.` };
}
const NEVER = "It is not paid back then, because after some years charging costs more than it saves.";

function sentences({ never, rise = growthText(), cost, count: days, more, missing, whole, gain, open, power, growth, gainCheap }) {
  const title = `On your ${days === 1 ? "only complete day" : count(days, "complete day")}, this would have saved ${more}, for ${plain(cost)} extra.`;
  const charging = power ? ` Charging stays at ${near(power / 1000)} kW.` : "";
  if (never) return { title, text: `${rise.trim()} ${NEVER}` };
  if (!whole) {
    const guess = missing ? "One busy day can change that a lot. " : "";
    return { title, text: `${guess}Seasons differ a lot, so ${open ? "which is paid back first is not certain yet, and " : ""}when the extra alone is paid back is shown after a full year.${charging}${rise}` };
  }
  const years = yearsAlone({ cost, gain, gainCheap }, growth);
  return { title, text: `${more !== "nothing more" && more !== "hardly anything more" && years <= 15 ? `The extra alone is then paid back in about ${years < 1 ? count(Math.ceil(years * 12), "month") : count(Math.round(years * 2) / 2, "year")}.` : "The extra alone is then not paid back within 15 years."}${charging}${rise}` };
}

// Ticking must not move anything, so there is always room for the longest text that can come: below the ticks, and above the chart
function keepRoom() {
  const offered = Object.keys(ADDITIONS).filter((name) => !$(name).hidden);
  const { complete, counted, state: outcome, estimated } = payoff(basis());
  const cost = Math.max(1000, offered.reduce((sum, name) => sum + (addition(name)?.cost ?? 0), 0));
  const like = { rise: allWith({ day: 12.5, cheap: twoRates() ? 12.4 : 12.5 }), cost, count: Math.max(counted, 2), more: `${counted < ENOUGH ? "about " : ""}${state.money.format(complete.length > 60 ? 188.88 : 18.88)} more`, missing: counted < ENOUGH, whole: counted >= WHOLE_YEAR, gain: cost / 12.5 / 365.25, open: true, power: offered.includes("module") && 1200 };
  const most = { day: 12.5, cheap: twoRates() ? 12.4 : 12.5 };
  const texts = [sentences(like), sentences({ ...like, gain: 0 }), ifDearer(most, counted < ENOUGH), ifDearer(most, false, Infinity)]; // after a full year it can say two things about what is added
  reserve($("outcome"), texts.map(({ title, text }) => {
    const node = document.createElement("p");
    node.append(Object.assign(document.createElement("strong"), { textContent: title }), ` ${text}`);
    return node;
  }));

  const names = called();
  const start = [["line", "Saved so far"], estimated && ["line", "Estimated, before the recording"]];
  const paid = ["paid", "likely"].includes(outcome);
  const legends = [
    [...start, ["dashed", "Expected"], ["range", "Possible range"]],
    [...start, ["dashed", `${names.now}${paid ? ": already paid back" : outcome === "never" ? ": not at this rate" : ""}`], ...offered.map((name) => ["dashed", `${names[name]}${paid ? ": already paid back" : ""}`]), offered.length > 1 && ["dashed", names.both]],
    [...start, ["dashed", names.now], ["dashed", `${dearerName(most)}: not at this rate`], ["range", "Possible range"]],
    ...(paid ? offered.map((name) => [...start, ["dashed", `${names.now}: already paid back`], ["dashed", names[name]], ["range", `Possible range, ${inside(names[name])}`]]) : []),
  ];
  reserve($("expected").parentNode, legends.map((entries) => {
    const legend = Object.assign(document.createElement("span"), { className: "legend" });
    legend.append(...entries.filter(Boolean).map(([kind, textContent]) => {
      const entry = Object.assign(document.createElement("span"), { className: kind, textContent });
      entry.toggleAttribute("data-key", kind === "range");
      return entry;
    }));
    return legend;
  }));
}

// Puts these behind the node, unseen. The place they share is as large as the largest of them.
function reserve(node, others) {
  for (const old of [...node.parentNode.children]) if (old !== node) old.remove();
  for (const other of others) other.setAttribute("aria-hidden", "true");
  node.after(...others);
}
const allWith = (rises = typedRises()) => ` All with ${inside(dearerName(rises))}${rises.day === rises.cheap ? "" : " a year"}.`;
const growthText = () => (rising() && risesKnown() ? allWith() : "");
const firstGuess = (days) => `a first guess from ${count(days, "day")}`;

// Ticking is only for looking: nothing of it is kept, so the page always begins with what is really there
async function tick() {
  draw();
  drawChart();
  if (!added().waiting) return;
  try {
    state.tried = await request(recorded());
    fail();
    draw();
    drawChart();
  } catch (error) {
    for (const name of ticked()) row(name).box.checked = false;
    draw();
    drawChart();
    fail(error);
  }
}

for (const [name, { key, ...about }] of Object.entries(ADDITIONS)) {
  const { box, field } = row(name);
  box.addEventListener("change", () => {
    tick();
    if (box.checked && !addition(name) && !state.elsewhere) field.focus();
  });
  field.addEventListener("input", () => field.setCustomValidity(""));
  field.addEventListener("keydown", (event) => { if (event.key === "Enter") field.blur(); });
  field.addEventListener("change", async () => {
    const cost = amount(field.value);
    const empty = !field.value.trim();
    field.setCustomValidity(empty || cost > 0 ? "" : "Enter what it would cost as a number, such as 900.");
    if (!field.reportValidity()) return;
    try {
      const { document: data, revision } = await store(key, empty ? null : { key, ...about, status: "planned", cost });
      Object.assign(state, { document: data, revision });
      fail();
      keepRoom();
      keepHeights();
      tick();
    } catch (error) {
      fail(error);
    }
  });
}

row("dearer").box.addEventListener("change", tick);
for (const [kind, key] of Object.entries(RISES)) {
  const field = riseField(kind);
  try {
    field.value = localStorage.getItem(key) ?? USUAL_RISE;
  } catch {
    field.value = USUAL_RISE;
  }
  field.addEventListener("input", () => field.setCustomValidity(""));
  field.addEventListener("keydown", (event) => { if (event.key === "Enter") field.blur(); });
  field.addEventListener("change", () => {
    if (!field.value.trim()) field.value = USUAL_RISE;
    field.setCustomValidity(Number.isNaN(typedRise(kind)) ? `Enter a number from 0 to ${MOST_RISE}.` : "");
    if (field.reportValidity()) {
      try {
        localStorage.setItem(key, typedRise(kind));
      } catch {} // it is just not remembered then
    }
    tick();
  });
}

// ---- An example of past prices, which comes with the app. See tools/past_prices.py.
let past = null;
const pence = (value) => `${number(value, 2)}p`;
const perYear = ([from, before], [to, after]) => pct(Math.round(((after / before) ** (YEAR_MS / (Date.parse(to) - Date.parse(from))) - 1) * 100));
const YEAR_MS = 365.25 * 86400000;
const pastChart = new PastPricesChart($("past-chart"), { describe(index) {
  const [day, high, low] = past.points[index];
  if (high == null) return null;
  return { title: monthText(day), rows: [{ color: "mains", value: pence(high), text: "by day" }, { color: "charging", value: pence(low), text: "at night" }, { value: pence(high - low), text: "difference" }] };
} });
document.querySelector("[data-about=past-prices]").addEventListener("click", async () => {
  if (past) return;
  try {
    const { asked, prices } = await request("past-prices.json");
    const points = [...prices];
    if (asked > points.at(-1)[0]) points.push([asked, ...prices.at(-1).slice(1)]);
    past = { points };
    const known = prices.filter(([, high]) => high != null);
    const [first, last] = [known[0], known.at(-1)];
    const rate = (i) => [[first[0], first[i]], [last[0], last[i]]];
    setText($("past-day"), `${pence(first[1])} to ${pence(last[1])} (${perYear(...rate(1))} a year)`);
    setText($("past-night"), `${pence(first[2])} to ${pence(last[2])} (${perYear(...rate(2))} a year)`);
    setText($("past-difference"), `${pence(first[1] - first[2])} to ${pence(last[1] - last[2])} (${number((last[1] - last[2]) / (first[1] - first[2]), 1)} times)`);
    setText($("past-time"), `From ${monthText(first[0])} to ${monthText(last[0])}`);
    const before = known.at(-2); // what was there until the last change
    setText($("past-before"), `Much depends on the years you look at, and these include the energy crisis. Until ${monthText(last[0])} it was about ${perYear([first[0], first[1]], [last[0], before[1]])} a year by day and ${perYear([first[0], first[2]], [last[0], before[2]])} at night. From 2000 to 2025, electricity in the UK went up by about 6% a year.`);
    pastChart.show(past);
  } catch (error) {
    setText($("past-before"), error.message);
  }
});

function draw() {
  const { extra, title = "", text = HINT } = added();
  setText($("outcome").querySelector("strong"), title);
  setText($("outcome").querySelector("span"), text);
  const found = payoff(basis({ extra, growth: extra?.growth }));
  tiles($("figures"), figures(found, extra));
  const part = (amount) => `${Math.min(100, Math.max(0, (amount / found.cost) * 100))}%`;
  document.querySelector(".bar .measured").style.width = part(found.measured);
  document.querySelector(".bar .estimated").style.width = part(found.estimated);
  state.found = found;
  state.chosen = extra;
}

function figures(found, extra) {
  const { money } = state;
  const [value, label, parts] = extra ? whatIf(found, totalCost(state.document.asset), extra) : when(found);
  const names = (list) => list.filter(Boolean).map((part) => (part.name ? part : { name: part }));
  return [
    ["saved so far", money.format(found.measured), names([`${share(found)} of the ${plain(found.cost)} it ${extra?.cost ? "would cost" : "cost"}`,
      found.estimated >= 1 && `and about ${plain(Math.round(found.estimated))} in ${count(found.before, "day")} before the recording`])],
    [label, value, names(parts)],
    ["saved on an average day", found.average == null ? "–" : money.format(found.average + (extra?.gain ?? 0)),
      names(extra && !extra.cost ? ["at today’s prices", `over ${count(extra.count, "complete day")}`] : extra ? [`with what is ticked, instead of ${money.format(found.average)}`, extra.missing && `going by ${count(extra.count, "day")}`] : [found.counted && `over ${count(found.counted, "complete day")}`])],
  ];
}

const WIDEST = "10½ to 18½ years";
// The same for the figures: how high each can get with any of the ticks, measured before anything is painted
function keepHeights() {
  if (!state.options || !$("found").checkVisibility()) return;
  const now = payoff(basis());
  const offered = Object.keys(ADDITIONS).filter((name) => !$(name).hidden);
  const extras = now.average == null || now.state === "seasons" ? [] : [...offered.map((name) => [name]), offered].filter((names) => names.length).map((names) => ({
    cost: names.reduce((sum, name) => sum + (addition(name)?.cost ?? 500), 0), gain: now.average > 0 ? 0.1 * now.average : 0.01 - 2 * now.average, // or it would never be paid back, which is said with fewer words
    count: now.counted, missing: Math.max(0, ENOUGH - now.counted), whole: now.counted >= WHOLE_YEAR }));
  if (["range", "month"].includes(now.state)) extras.push({ cost: 0, gain: 0, count: now.counted, missing: now.missing, whole: now.counted >= WHOLE_YEAR });
  const nodes = [...$("figures").children];
  const heights = nodes.map(() => 0);
  for (const node of nodes) node.style.minHeight = "";
  for (const extra of [undefined, ...extras]) {
    const rows = figures(payoff(basis({ extra, growth: extra?.growth })), extra);
    if (extra) rows[1][1] = WIDEST; // what is typed as the cost decides how long it is
    tiles($("figures"), rows);
    nodes.forEach((node, i) => { heights[i] = Math.max(heights[i], node.getBoundingClientRect().height); });
  }
  tiles($("figures"), figures(state.found, state.chosen));
  nodes.forEach((node, i) => { node.style.minHeight = `${heights[i]}px`; });
}
let wide = 0;
new ResizeObserver(([{ contentRect }]) => {
  if (contentRect.width === wide) return; // only its height changed
  wide = contentRect.width;
  keepHeights();
}).observe($("figures"));

// The same as when(), with something added to the battery
function whatIf(found, without, { count: days, missing }) {
  const already = found.measured + found.estimated >= without && "a what-if, what you have now is paid back already";
  const note = { name: missing ? `a what-if from ${count(days, "day")}, probably inaccurate` : already || "a what-if, with what is ticked below", color: "warning" };
  if (["paid", "likely"].includes(found.state)) return [found.state === "paid" ? "Paid back" : "Probably", found.state === "paid" ? "already, with the extra cost" : "paid back already, with the extra cost", [note]];
  if (found.state === "never") return ["Not at this rate", "will it be paid back", [note]];
  if (found.state === "month") return [dueText(found), "when it is paid back", [note]];
  return [span(found.low, found.high), "until it is paid back", [note, found.recorded < 365 && SEASONS]];
}

// What the chart compares: the battery as it is, each thing that is ticked, and all of it together. The last one is what the page tells.
// What has no line has a note instead, which says why.
const LINES = { now: "battery", dearer: "dearer", module: "charging", limit: "mains", both: "both" };
const called = () => ({ now: "As it is now", module: "One more module", limit: `More than ${watts(Math.round(state.options.limit_w / 50) * 50)}`, both: "Both", dearer: risesKnown() ? dearerName() : "" });
function compared() {
  const { names = [], growth } = state.chosen;
  if (!names.length) return described([["now", payoff(basis())], ["dearer", state.found]]);
  const before = payoff(basis({ growth }));
  const all = [["now", before]];
  for (const name of names.length > 1 ? names : []) {
    const alone = gained(state.tried, before.complete, name);
    all.push([name, alone.state === "known" ? payoff(basis({ growth, extra: { cost: addition(name).cost, ...alone } })) : null]);
  }
  all.push([names.length > 1 ? "both" : names[0], state.found]);
  const told = described(all);
  // If nothing is paid back with these prices, there is still what there is now, at the prices of today
  return growth && told.every(({ note }) => note) ? described([["now", payoff(basis())], all.at(-1)]) : told;
}

function described(all) {
  return all.map(([key, found]) => {
    const note = !found ? "not known" : ["paid", "likely"].includes(found.state) ? "already paid back" : ["range", "month"].includes(found.state) ? "" : "not at this rate";
    return { key, found, note, name: called()[key], color: LINES[key] };
  });
}

const shortRise = ({ day, cheap } = typedRises()) => (day === cheap ? `+${pct(day)} a year` : `+${pct(day)}, +${pct(cheap)}`);

// When each line is paid back, and how much later or sooner than without anything added. Each text in several lengths, for narrow screens.
function tellWhen(lines) {
  const now = lines.find(({ key, late }) => key === "now" && !late);
  const short = { now: "Now", dearer: shortRise(), module: "Module", limit: lines.find(({ key }) => key === "limit")?.name.replace("More than", "Over"), both: "Both" };
  for (const line of lines) {
    line.names = [line.name, short[line.key]];
    if (line.late) {
      line.when = [`over ${LONGEST} years`];
      continue;
    }
    const { day } = line.found;
    const apart = now && line !== now ? later(now.found.day, day) : "";
    const brief = dateText(day, { month: "short", year: "numeric" });
    line.when = [`Paid back around ${monthText(day)}${apart && `, ${apart}`}`, `${brief}${apart && `, ${apart}`}`, brief];
  }
}

function drawChart() {
  const { chosen: extra, money } = state;
  const all = extra ? compared() : [];
  const lines = all.filter(({ note }) => !note);
  const comparing = lines.length > 0;
  // What the chart is about: what is ticked, or what there is now if that is never paid back
  const found = comparing ? lines.at(-1).found : state.found;
  state.lines = lines;
  state.points = course(state, found, comparing ? Object.fromEntries(lines.slice(0, -1).map((line) => [line.key, line.found])) : null);
  const last = state.points.at(-1);
  lines.forEach((line, i) => {
    const late = !line.found.day || line.found.day > last.day; // it goes on to the edge of the chart, which is at 15 years or more then
    line.late = late;
    line.end = late ? { day: last.day, value: i === lines.length - 1 ? last.expected : last.also[line.key] } : { day: line.found.day, value: line.found.cost };
  });
  tellWhen(lines);
  $("over-time").hidden = ["early", "gaps"].includes(found.state) || state.points.length < 2;
  $("earlier").hidden = !found.estimated;
  $("expected").hidden = !["range", "month"].includes(found.state);
  $("range").hidden = found.state !== "range" || lines.length > 1; // one range would draw the eye away from the lines, and several lie on top of each other
  const named = ({ name, note }) => (note ? `${name}: ${note}` : name);
  setText($("expected"), comparing ? named(all[0]) : extra ? "Expected, what-if" : "Expected");
  for (const key of ["module", "limit", "both", "dearer"]) {
    const one = comparing && all.find((other) => other.key === key);
    $(`with-${key}`).hidden = !one;
    if (one) setText($(`with-${key}`), named(one));
  }
  // The same with and without a tick, so that it moves nothing
  $("guess").hidden = !found.missing || !found.counted;
  setText($("guess"), `(${firstGuess(found.counted)})`);
  setText($("range"), comparing && !all.at(-1).note ? `Possible range, ${inside(lines.at(-1).name)}` : "Possible range");
  $("range").style.setProperty("--of", `var(--${comparing ? lines.at(-1).color : "battery"})`);
  if (!$("over-time").hidden) chart.show({ points: state.points, cost: found.cost, name: `What it ${found.cost > totalCost(state.document.asset) ? "would cost" : "cost"}, ${plain(found.cost)}`, axis: money.axis, lines });
}
const inside = (name) => `${name[0].toLowerCase()}${name.slice(1)}`; // within a sentence

function describe(index) {
  const { day, saved, estimated, expected, low, high, also } = state.points[index];
  const about = (value) => `about ${plain(Math.round(value))}`;
  if (saved != null) return { title: longDay(day), rows: [{ color: "battery", value: state.money.format(saved), text: "saved by then" }] };
  if (estimated != null) return { title: longDay(day), rows: [{ color: "battery", value: about(estimated), text: "saved by then, estimated" }] };
  if (state.lines.length) {
    const rows = state.lines.map(({ key, name, color, found }, i) => {
      const value = i === state.lines.length - 1 ? expected : also[key];
      const paid = value == null || value >= found.cost;
      return { color, value: paid ? "paid back" : about(value), text: paid ? inside(name) : `${inside(name)}, of ${plain(found.cost)}` };
    });
    return { title: monthText(day), rows };
  }
  return { title: monthText(day), rows: [{ color: "battery", value: about(expected), text: `saved by then, ${state.chosen ? "with what is ticked" : "if it goes on like this"}` }],
    notes: Math.round(low) < Math.round(high) ? [`Between ${plain(Math.round(low))} and ${plain(Math.round(high))}`] : [] };
}
const chart = new PaybackChart($("chart"), { describe });

openExplanations();
async function refresh(again) {
  let next = REFRESH;
  try {
    if (!asking()) await load(again);
    if (!asking()) fail();
  } catch (error) {
    fail(error);
    $("adding").hidden = true;
    next = RETRY;
  }
  setTimeout(refresh, next, true);
}
document.fonts.load("1em Oxanium", "a").catch(() => {}).then(() => refresh(false));
watchStatus();
watchVersion();
