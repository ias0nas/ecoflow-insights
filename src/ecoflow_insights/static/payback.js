import { PaybackChart } from "./charts.js";
import { $, dateText, openExplanations, request, setText, showViewOnly, watchStatus } from "./common.js";
import { tiles } from "./figures.js";
import { number, whole } from "./format.js";
import { currencySymbol, formatMoney, moneyDigits, pricing } from "./money.js";
import { amount, course, dueText, monthText, owned, OWN, payoff, span, totalCost, WHOLE_YEAR } from "./payoff.js";
import { dayOf, daysFrom, useTimezone } from "./time.js";

const REFRESH = 600000;
const RETRY = 20000;
const state = { document: null, revision: null, elsewhere: null, first: null, today: null, points: [], money: null };
const longDay = (day) => dateText(day, { day: "numeric", month: "long", year: "numeric" });
const PAGES = ["no-prices", "nothing", "cost", "since", "result"];
const asking = () => !$("cost").hidden || !$("since").hidden;
const show = (page) => { for (const id of PAGES) $(id).hidden = id !== page; };
const own = () => state.document.asset.find(({ key }) => key === OWN);
const others = () => owned(state.document.asset).filter(({ key }) => key !== OWN);
const count = (many, name) => `${number(many, 0)} ${name}${many === 1 ? "" : "s"}`;
// An amount without decimals if it is a whole one, as most prices of a battery are
const plain = (value) => formatMoney(value, state.document.home.currency, value % 1 ? moneyDigits(state.document.home.currency) : 0);

function fail(error) {
  setText($("problem"), error ? (error.offline ? `${error.message} Please try again.` : error.message) : "");
  $("problem").hidden = !error;
}

// again: by itself, and then a question that was opened in the meantime stays
async function load(again) {
  const [{ document: data, revision, view_only: elsewhere }, now] = await Promise.all([request("/api/setup"), request("/api/now")]);
  if (again && asking()) return;
  useTimezone(now.timezone);
  Object.assign(state, { document: data, revision, elsewhere, today: now.today, first: now.first_sample ? dayOf(now.first_sample) : now.today });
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

async function save(item) {
  fail();
  for (const form of [$("cost"), $("since")]) form.inert = true;
  const send = ({ document: data, revision }) => request("/api/setup", {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ document: { ...data, asset: [...data.asset.filter(({ key }) => key !== OWN), ...(item ? [item] : [])] }, revision }),
  });
  try {
    // If something else was changed in the meantime, such as a price, that stays and only this is added
    await send(state).catch(async (error) => {
      if (error.status !== 409) throw error;
      await send(await request("/api/setup"));
    });
    await load();
    if (!$("result").hidden) $("result-title").focus({ preventScroll: true }); // the button that was used is gone
  } catch (error) {
    fail(error);
  } finally {
    for (const form of [$("cost"), $("since")]) form.inert = false;
  }
}

// ---- The outcome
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
  return [span(found.low, found.high), "until it is paid back", [missing ? guess : "if it goes on like this", recorded < 365 && "after a full seasons cycle (aka one year) prediction becomes more accurate"]];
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
  const { days } = await request(`/api/days?count=${daysFrom(first, today)}&end=${today}`);
  if (state.document !== data) return; // something else was saved in the meantime
  const found = payoff({ days, assets: data.asset, first, today });
  const { money } = state;
  const [value, label, parts] = when(found);
  const names = (list) => list.filter(Boolean).map((part) => (part.name ? part : { name: part }));
  tiles($("figures"), [
    ["saved so far", money.format(found.measured), names([`${share(found)} of the ${plain(found.cost)} it cost`,
      found.estimated >= 1 && `and about ${plain(Math.round(found.estimated))} in ${count(found.before, "day")} before the recording`])],
    [label, value, names(parts)],
    ["saved on an average day", found.average == null ? "–" : money.format(found.average), names([found.counted && `over ${count(found.counted, "complete day")}`])],
  ]);
  const part = (amount) => `${Math.min(100, Math.max(0, (amount / found.cost) * 100))}%`;
  document.querySelector(".bar .measured").style.width = part(found.measured);
  document.querySelector(".bar .estimated").style.width = part(found.estimated);
  $("adding").hidden = true;
  $("found").hidden = false;
  state.points = course({ days, first, today }, found);
  $("over-time").hidden = ["early", "gaps"].includes(found.state) || state.points.length < 2;
  $("earlier").hidden = !found.estimated;
  $("expected").hidden = !["range", "month"].includes(found.state);
  $("range").hidden = found.state !== "range";
  setText($("expected"), found.missing ? "Expected, a first guess" : "Expected");
  if (!$("over-time").hidden) chart.show({ points: state.points, cost: found.cost, name: `What it cost, ${plain(found.cost)}`, axis: money.axis });
}

function describe(index) {
  const { day, saved, estimated, expected, low, high } = state.points[index];
  const about = (value) => `about ${plain(Math.round(value))}`;
  if (saved != null) return { title: longDay(day), rows: [{ color: "battery", value: state.money.format(saved), text: "saved by then" }] };
  if (estimated != null) return { title: longDay(day), rows: [{ color: "battery", value: about(estimated), text: "saved by then, estimated" }] };
  return { title: monthText(day), rows: [{ color: "battery", value: about(expected), text: "saved by then, if it goes on like this" }],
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
