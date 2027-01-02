import { ChargeChart, ChargeDaysChart, DaysChart, FlowChart, Ring, SourceChart } from "./charts.js";
import { Clock } from "./clock.js";
import { $, dateText, openExplanations, request, setText, shift, showStatus } from "./common.js";
import { bars, batteryShare, emptyADay, emptyOn, howLong, SHORT, together } from "./days.js";
import { fit, legend, setKey, tiles } from "./figures.js";
import { costFlow, energyFlow } from "./flow.js";
import { axisKwh, axisWatts, kwh, lacking, number, percent, roughly, SPACE, watts, whole } from "./format.js";
import { makeHint } from "./hint.js";
import { BOUGHT, flows, heading, IDLE, parts, problems, SOME, Steady } from "./live.js";
import { currencySymbol, formatPrice, pricing, savedParts, savedShare } from "./money.js";
import { ahead, estimate, expected, outlook } from "./outlook.js";
import { clock, dateSince, dayOf, daysFrom, period, useTimezone } from "./time.js";
import { watchVersion } from "./version.js";

const REFRESH_NOW = 5000;
const REFRESH_DAY = 60000;

// day and data: what is shown for one day. several: the same for more days. show: energy or money. view: charts, flow or table.
// shown: see outlook.js
const state = { now: null, day: null, data: null, several: null, show: "energy", view: "charts", shown: {} };
const steady = new Steady();

function table(node, head, rows) {
  if (!rows.length) rows = [["Nothing was recorded"]];
  fit(node, rows.length + 1, () => document.createElement("tr")).forEach((tr, r) => {
    const cells = r ? rows[r - 1] : head;
    const make = () => {
      const first = !tr.childElementCount;
      const cell = document.createElement(r && !first ? "td" : "th");
      if (cell.tagName === "TH") cell.scope = r ? "row" : "col";
      return cell;
    };
    fit(tr, cells.length, make).forEach((cell, c) => setText(cell, cells[c]));
  });
}

function showOutlook() {
  const { forecast } = state.now;
  estimate(state.now, state.shown);
  const { label, value, rate = "", typical: usually, price = "", note = "" } = outlook(state.now, state.shown);
  setText($("until-label"), label);
  setText($("until"), value);
  $("until").toggleAttribute("data-long", value.length > 5);
  setText($("until-rate"), rate);
  setText($("until-price"), price || "");
  setText($("until-typical"), usually || "");
  setText($("until-note"), note);
  const ignored = forecast?.reserve_ignored_pct;
  $("about-reserve").hidden = !ignored;
  setText($("about-reserve").querySelector("p"), `The time the battery runs out assumes that your ${ignored}% backup reserve is off, because the battery recently went below it.`);
}

function showClock() {
  const { now, arcs, rows } = ahead(state.now, state.shown);
  const turn = (ts) => {
    const [hours, minutes] = clock(ts).split(":").map(Number);
    return (hours * 60 + minutes) / 1440;
  };
  charts.clock.show({
    now: turn(now), label: "The next 24 hours, as listed beside it",
    arcs: arcs.map(({ from, to, color, text }) => ({ from: turn(from), to: turn(to), length: (to - from) / 86400, color, text })),
  });
  fit($("clock-legend"), rows.length, () => {
    const row = document.createElement("li");
    row.append(document.createElement("span"), " ", document.createElement("span"), " ", document.createElement("span"));
    return row;
  }).forEach((row, i) => {
    const { name, color, length, times } = rows[i];
    [name, length, times].forEach((text, part) => setText(row.children[part], text));
    setKey(row.children[0], color);
  });
}

function showNow() {
  const { logger, device, has_solar, cheap_rate } = state.now;
  const sample = state.now.sample && { ...state.now.sample, solar_w: has_solar ? state.now.sample.solar_w : 0 }; // without panels, a stray reading
  const live = logger.state === "recording";
  showStatus(logger.state);
  const wrong = problems(state.now);
  $("problem").hidden = live && !wrong;
  setText($("problem"), wrong);

  $("now").hidden = $("history").hidden = !sample;
  if (!sample) return;
  const charge = sample.soc_pct;
  setText($("charge"), charge == null ? "–" : `${charge}%`);
  charts.charge.show([{ color: "battery", value: charge ?? 0 }, { color: "track", value: 100 - (charge ?? 0) }].filter(({ value }) => value > 0));
  setText($("stored"), device.capacity_wh && charge != null
    ? `About ${number((charge / 100) * device.capacity_wh / 1000, 1)} of ${number(device.capacity_wh / 1000, 1)} kWh` : "");
  showOutlook();
  showClock();

  const { grid_w: grid } = sample;
  const { text, use } = live ? steady.next(sample, cheap_rate) : { text: "Showing the last reading", use: "" };
  setText($("headline"), text);
  if (!live) steady.forget();
  if ($("live-mains").dataset.use !== use) $("live-mains").dataset.use = use;

  const show = (value) => (value == null ? "–" : watts(Math.abs(value)));
  const charging = sample.battery_w > IDLE;
  const gridColor = !live ? "ink-2" : cheap_rate ? "cheap-area" : "mains"; // the price at an old reading is not known here
  const split = flows(sample, gridColor);
  const sum = split.reduce((total, { value }) => total + value, 0);
  charts.live.show(split.length ? split.map(({ name, color, value }) => ({ color, value, text: `${name}: ${Math.round((value / sum) * 100)}%` }))
    : [{ color: "grid", value: 1 }]);
  // The middle of the ring is the total. While charging that includes the battery, so home use is then listed below.
  setText($("live-total-label"), charging ? "Home and battery" : "Home use");
  setText($("live-total"), sample.home_w == null ? "–" : watts(sample.home_w + (charging ? sample.battery_w : 0)));
  $("live-use").hidden = !charging;
  setText($("live-home"), sample.home_w == null ? "–" : watts(sample.home_w));
  setKey($("live-use").firstElementChild, split.some(({ key }) => key === "solar_to_home") ? "" : gridColor);
  setText($("live-battery-label"), sample.battery_w > 0 ? "Into the battery" : "From the battery");
  setKey($("live-battery-label"), sample.battery_w > 0 && grid > 30 ? "charging-area" : "battery-area");
  setText($("live-battery"), show(sample.battery_w));
  setText($("live-solar"), show(sample.solar_w));
  setKey($("live-sun").firstElementChild, "solar");
  $("live-sun").hidden = !has_solar;
  $("live").toggleAttribute("data-solar", has_solar);
  // A few watts always go back and forth, so that alone is not selling
  const selling = live ? use === "export" : grid < -30;
  const flow = grid == null ? null : Math.max(selling ? -grid : grid, 0);
  setText($("live-grid-label"), selling ? "To the grid" : "From the grid");
  setKey($("live-grid-label"), { battery: "", export: "ink-2" }[use] ?? (selling ? "ink-2" : gridColor)); // while charging it is for both
  setText($("live-grid"), show(flow));
  const price = selling ? state.now.export_price : state.now.price;
  $("no-price").hidden = Boolean(state.now.price) || selling;
  setText($("price"), price ? `${selling ? "You get " : ""}${formatPrice(price.per_kwh, price.currency)} per kWh${live && !selling ? " now" : ""}`
    + (selling || price.label === "dynamic" ? "" : ` (${price.label})`) : "");
}

function showCharge() {
  const { forecast } = state.now;
  const rest = expected(state);
  state.finish = rest.finish?.text;
  $("expected").hidden = !rest.expected.length;
  charts.soc.show({ ...state.slots, ...rest, reserve: rest.expected.length && forecast.state === "discharging" && forecast.reserve ? forecast.floor_pct : null });
}

const firstDay = () => dayOf(state.now.first_sample);
const howMany = (span) => span || Math.max(1, daysFrom(firstDay(), state.now.today));

// A card that can show one day or several, with buttons to go back and forth. It shows `span` days up to and
// including `end`, or all of them if span is 0. Those two are what was last asked for. `shown` has the same for the
// figures on the screen, which can be older: everything that is drawn goes by that.
class Period {
  constructor(card, { path, draw, redraw, charts }) {
    Object.assign(this, { card, path, draw, redraw, charts, end: null, span: 1, shown: null });
    for (const name of ["previous", "when", "next", "today"]) this[name] = card.querySelector(`.${name}`);
    this.spans = [...card.querySelectorAll("[data-span]")];
    this.previous.addEventListener("click", () => this.open(shift(this.end, -this.span)));
    this.next.addEventListener("click", () => {
      const day = shift(this.end, this.span);
      this.open(day < state.now.today ? day : state.now.today);
    });
    this.today.addEventListener("click", () => this.open(state.now.today));
    for (const button of this.spans) button.addEventListener("click", () => this.open(this.end, Number(button.dataset.span)));
  }

  get current() {
    return this.shown?.end === state.now.today;
  }

  open(end, span = this.span) {
    Object.assign(this, { end: span ? end : state.now.today, span });
    for (const name of this.charts) charts[name].leave();
    this.card.classList.add("loading");
    return this.load();
  }

  openBar({ before, last, length }) {
    if (!before && length) this.open(last, length); // an hour cannot be opened
  }

  async load() {
    const { end, span } = this;
    const wanted = () => this.end === end && this.span === span; // or something else was chosen in the meantime
    try {
      const data = await request(this.path(end, span));
      if (!wanted()) return;
      this.shown = { end, span };
      this.draw(data);
    } catch (error) {
      if (!wanted()) return;
      Object.assign(this, this.shown); // back to what is still there
      fail(error);
    } finally {
      const { shown } = this;
      const waiting = shown && (shown.end !== this.end || shown.span !== this.span); // for a newer request
      if (!waiting) this.card.classList.remove("loading");
    }
  }

  // first: the first of the days shown
  showHeading(first) {
    const { current, shown: { end, span } } = this;
    const started = first < firstDay() ? firstDay() : first;
    const day = dateText(end, { weekday: "long", day: "numeric", month: "long" });
    setText(this.when, !span ? `Since ${dateSince(started, state.now.today)}`
      : span === 1 ? (current ? "Today" : end === shift(state.now.today, -1) ? "Yesterday" : day)
        : current && [7, 30, 90].includes(span) ? `Last ${span} days` : period(first, end));
    this.when.dataset.tip = span === 1 ? day : period(first, end);
    const focused = [this.previous, this.next, this.today].find((button) => button === document.activeElement);
    this.next.disabled = this.today.hidden = current;
    this.previous.disabled = !span || first <= firstDay();
    for (const button of this.spans) button.setAttribute("aria-pressed", String(Number(button.dataset.span) === span));
    // The button that was used may be gone, and the keyboard should not have to start from the top of the page
    if (focused?.disabled || focused?.hidden) (this.spans.find((button) => Number(button.dataset.span) === span) ?? this.spans[0]).focus();
  }
}

// One day has other charts than several
function showCharts(one) {
  for (const id of ["sources", "soc"]) $(id).hidden = !one;
  for (const id of ["sources-days", "soc-days"]) $(id).hidden = one;
}

// Null if the page shows energy or there are no prices
const inMoney = (data) => (state.show === "money" ? pricing(data) : null);

// days: those the figures are about. data: the answer they came in.
function showTotals(days, data) {
  const { now } = state;
  const { flows, ...sum } = together(days);
  const money = inMoney(data);
  // The recording began somewhere in its first day, which is no reason to call the days after it incomplete
  const { recorded_seconds, elapsed_seconds } = days.length > 1 ? together(days.filter(({ day }) => day > firstDay())) : sum;
  const home = [
    { name: "for your home", key: "grid_to_home", color: "mains" },
    ...(data.cheap_rate ? [{ name: "home, cheap rate", key: "cheap_to_home", color: "cheap-area" }] : []),
    { name: "for the battery", key: "grid_to_battery", color: "charging-area" },
  ];
  if (money) {
    const known = flows.grid_import - sum.unpriced_kwh;
    const full = days.filter((day) => day.day > firstDay() && day.day < now.today && !lacking(day.recorded_seconds, day.elapsed_seconds) && day.unpriced_kwh <= 0.005);
    tiles($("totals"), [
      [power.current ? "cost so far" : "cost", money.total(sum), [
        ...(sum.standing_charge ? [{ name: `${money.format(sum.standing_charge)} standing charge`, color: "fixed" }] : []),
        ...home.map(({ name, key, color }) => ({ name: `${money.format(sum.costs[key])} ${name}`, color })),
        ...(sum.unpriced_kwh > 0.005 ? [{ name: `${kwh(sum.unpriced_kwh)}, price not known`, color: "axis" }] : [])]],
      [power.current ? "saved so far" : "saved", money.saved(sum), money.saved(sum) === "–" ? [] : savedParts({ ...sum, recorded_seconds, elapsed_seconds }, data, money).map((name) => ({ name }))],
      ...(known > 0.005 ? [["per kWh on average", money.rate(sum.cost / known)]] : []),
      ...(days.length > 1 && full.length ? [["on an average day", money.format(money.price(together(full)) / full.length)]] : []),
    ]);
    return;
  }
  const share = batteryShare({ ...sum, flows, recorded_seconds, elapsed_seconds }, data);
  const average = days.length > 1;
  const empty = average ? emptyADay(days, { today: now.today, first: firstDay(), cheap: data.cheap_rate }) : emptyOn(days[0], data.cheap_rate);
  const emptied = ["battery empty" + (average ? " a day" : ""), empty.seconds == null ? "–" : empty.seconds ? howLong(empty.seconds) : `0${SPACE}min`,
    [empty.why ?? (empty.partly ? "or longer, as some time is missing" : data.cheap_rate && "outside the cheap rate")].filter(Boolean).map((name) => ({ name }))];
  const of = data.has_solar ? `use left after solar${data.cheap_rate ? " and cheap rate" : ""}` : `home use${data.cheap_rate ? " outside the cheap rate" : ""}`;
  tiles($("totals"), [
    ["bought from the grid", kwh(flows.grid_import), home.map(({ name, key, color }) => ({ name: `${kwh(flows[key])} ${name}`, color }))],
    ["used at home", kwh(flows.home)],
    ["put into the battery", kwh(flows.battery_charge)],
    ["supplied by the battery", kwh(flows.battery_supply), share ? [{ name: `${share} of ${of}` }] : []],
    emptied,
    ...(data.has_solar ? [["produced by solar", kwh(flows.solar)]] : []),
    // A little always slips out when something switches off. That adds up over the days, but is not worth a figure.
    ...(data.has_solar || flows.grid_export >= Math.max(0.05, 0.02 * flows.grid_import) ? [["sent to the grid", kwh(flows.grid_export)]] : []),
  ]);
}

// The same time without its course: from where to where. days are in order.
function showFlow(days, data) {
  const sum = together(days);
  const money = inMoney(data);
  const options = { running: data.running_w, cheap: data.cheap_rate, solar: data.has_solar, format: money?.format ?? kwh, roughly, total: money?.total(sum) };
  $("about-running").hidden = !data.running_w;
  setText($("about-running").lastElementChild, `about ${Math.round(data.running_w / 5) * 5}${SPACE}W`);
  setText($("flow-title"), money ? "What the cost is made of" : "Where your electricity came from and went");
  const flow = money ? costFlow(sum, options) : energyFlow({ ...sum, stored: data.stored_kwh, partly: lacking(sum.recorded_seconds, sum.elapsed_seconds) }, options);
  setText($("flow-note"), !money ? "" : [flow.earned > 0.005 && `Without ${money.format(flow.earned)} you were paid for using power`,
    sum.unpriced_kwh > 0.005 && `Without ${kwh(sum.unpriced_kwh)} whose price is not known`].filter(Boolean).join(". "));
  charts.flow.show({
    ...flow,
    empty: sum.recorded_seconds ? "There is nothing to show yet" : "Nothing was recorded in this time",
  });
}

// The buttons for energy and cost, and the explanations that depend on them or on the prices
function showUnit(data) {
  const { currency } = data;
  const money = Boolean(inMoney(data));
  $("unit").hidden = !currency;
  for (const button of $("unit").children) button.setAttribute("aria-pressed", String((button.dataset.show === "money") === money));
  if (currency) {
    const cost = $("unit").lastElementChild;
    setText(cost, currencySymbol(currency));
    cost.setAttribute("aria-label", `${cost.textContent}, cost`); // what it says first, for people who speak it
  }
  const shown = { mode: (node) => (node.dataset.mode === "money") === money, in: (node) => (node.dataset.in === "flow") === (state.view === "flow"), varies: () => data.cheap_rate, sun: () => data.has_solar, exports: () => state.now.export_price };
  for (const node of document.querySelectorAll("dialog :is([data-mode], [data-in], [data-varies], [data-sun], [data-exports])")) {
    node.hidden = !Object.keys(node.dataset).every((name) => shown[name](node));
  }
  hint.update(`${money ? "money" : "energy"} ${state.view}`, { money: Boolean(currency || state.now.price), cost: Boolean(currency), days: daysFrom(firstDay(), state.now.today) - 1 });
  setText($("about-start"), `Recording started on ${dateText(firstDay(), { day: "numeric", month: "long", year: "numeric" })}.`);
}

function showDay() {
  const { data, day, now } = state;
  const isToday = day === now.today;
  const money = inMoney(data);
  power.showHeading(day);
  showCharts(true);
  showUnit(data);
  setText($("sources-title"), money ? "What you were paying per hour" : "Where your electricity came from");
  setText($("soc-title"), "Battery charge");
  showTotals([data], data);
  showFlow([data], data);
  const share = data.elapsed_seconds ? data.recorded_seconds / data.elapsed_seconds : 0;
  const missing = lacking(data.recorded_seconds, data.elapsed_seconds);
  setText($("coverage"), `Recorded ${percent(share)} of ${isToday ? "today so far" : "this day"}.`
    + (missing ? " These totals leave out the missing time." : ""));

  const hours = [];
  for (let ts = data.start; ts <= data.end; ts += 3600) {
    const text = clock(ts);
    hours.push({ ts, text, hour: Number(text.slice(0, 2)) });
  }
  const slots = Array(Math.ceil((data.end - data.start) / data.bucket)).fill(null);
  for (const p of data.points) {
    const middle = p.ts + data.bucket / 2;
    const price = data.prices.find(([from, to]) => from <= middle && middle < to)?.[2];
    slots[(p.ts - data.start) / data.bucket] = { ...p, price };
  }
  // What a part costs per hour at the power it has at this moment. Unknown is not zero.
  const rate = (p, key) => (p.price == null || p[key] == null ? null : (p[key] / 1000) * p.price);
  const split = parts(data, { money, solar: data.has_solar }).map((part) => ({ ...part, value: (p) => (money ? rate(p, part.key) : p[part.key]) }));
  const all = (p) => split.reduce((sum, { value }) => (value(p) == null ? null : sum == null ? null : sum + value(p)), 0);
  state.slots = { start: data.start, end: data.end, bucket: data.bucket, slots, hours, split, rate, all };
  legend($("legend"), split);
  // While the battery waits it uses a few watts, which would draw a thin blue edge around everything else. This does not go
  // by battery_w, because in a minute with both, charging and supplying cancel each other out.
  const drawn = split.map((part) => (part.key !== "grid_to_battery" ? part
    : { ...part, value: (p) => part.value(p) && (p.charging_w > IDLE ? part.value(p) : 0) }));
  charts.sources.show({ ...state.slots, split: drawn, ...(money ? { axis: money.axisRate, unit: money.unit } : { axis: axisWatts, unit: 200 }) });
  showCharge();

  const groups = new Map();
  for (const p of slots.filter(Boolean)) {
    const hour = data.start + Math.floor((p.ts - data.start) / 3600) * 3600;
    if (!groups.has(hour)) groups.set(hour, []);
    groups.get(hour).push(p);
  }
  const known = (points, value) => points.filter((p) => value(p) != null);
  const mean = (points, value, format) => {
    const values = known(points, value).map(value);
    return values.length ? format(values.reduce((a, b) => a + b) / values.length) : "–";
  };
  // What was really paid in that time, which is less than an hour's worth if some of it is missing or still to come
  const paid = (points, value) => {
    const values = known(points, value);
    const partly = values.length < points.filter((p) => BOUGHT.some((key) => p[key] > 0)).length; // there is no price for the rest
    return values.length ? money.format(values.reduce((sum, p) => sum + (value(p) * p.seconds) / 3600, 0)) + (partly ? "+" : "") : "–";
  };
  const columns = [
    money ? ["Total", all] : ["Home use", (p) => p.home_w],
    ...split.map(({ key, value }) => [heading(key, data.cheap_rate), value]),
  ];
  table($("table"), [money ? "Hour" : "Hourly average", ...columns.map(([name]) => name), "Charge"],
    [...groups].map(([hour, points]) => [clock(hour), ...columns.map(([, value]) => (money ? paid(points, value) : mean(points, value, watts))),
      mean(points, (p) => p.soc_pct, whole)]));
}

// The same card for several days: what powered the home each day, and how far the battery went down and up
function showSeveral() {
  const { several, now } = state;
  const { days } = several;
  const first = days[0].day;
  const money = inMoney(several);
  const list = bars(days, { today: now.today, first: firstDay(), cheap: several.cheap_rate }).map((bar) => ({ ...bar, size: money ? money.price(bar) : bar.flows.home ?? 0 }));
  const each = list.some(({ length }) => length > 1);
  power.showHeading(first);
  showCharts(false);
  showUnit(several);
  setText($("sources-title"), money ? "What electricity cost" : "What powered your home");
  const since = days.filter(({ day }) => day >= firstDay());
  showTotals(since, several);
  showFlow(since, several);
  const { recorded_seconds: recorded, elapsed_seconds: elapsed } = together(since);
  const share = elapsed ? recorded / elapsed : 0;
  setText($("coverage"), `Recorded ${percent(share)} of this time${first < firstDay() ? `, counting from ${dateSince(firstDay(), now.today)}` : ""}.`
    + (lacking(recorded, elapsed) ? " These totals leave out the missing time." : "") + (each ? ` ${PARTIAL}` : ""));
  $("expected").hidden = true;

  const split = [
    ...(money && since.some((day) => day.standing_charge) ? [{ name: "Standing charge", head: "Standing charge", color: "fixed", value: (bar) => bar.standing_charge }] : []),
    ...parts(several, { money, several: true, solar: several.has_solar }).map(({ key, name, color }) => ({ name, head: heading(key, several.cheap_rate), color,
      value: (bar) => (money ? bar.costs : bar.flows)[key] ?? 0, energy: (bar) => bar.flows[key] })),
  ];
  state.bars = { list, split };
  legend($("legend"), split);
  charts.sourceDays.show({ days: list, stacks: split, axis: money?.axis ?? axisKwh, unit: money?.unit,
    total: (bar) => (bar.before || !bar.recorded_seconds ? "" : money ? money.total(bar) : number(bar.size, 1)) });
  charts.socDays.show({ days: list, stacks: [], axis: axisKwh, total: () => "", never: neverEmpty(list, each && emptyADay(since, { today: now.today, first: firstDay(), cheap: several.cheap_rate })) });
  const amount = (bar, value) => (money ? money.format(value) : kwh(value));
  const columns = [
    ...(money ? [["Total", money.total]] : [["Home use", (bar) => kwh(bar.size)]]),
    ...split.map(({ head, value }) => [head, (bar) => amount(bar, value(bar))]),
    ...(money ? [
      ...(since.some((day) => day.unpriced_kwh > 0.005) ? [["Price not known", (bar) => kwh(bar.unpriced_kwh)]] : []),
      ["Bought", (bar) => kwh(bar.flows.grid_import)], ["Saved by battery", money.saved],
    ] : [
      ["Into battery", (bar) => kwh(bar.flows.battery_charge)], ["Out of battery", (bar) => kwh(bar.flows.battery_supply)],
      ["Lowest charge", (bar) => whole(bar.low)], ["Highest charge", (bar) => whole(bar.high)],
      [each ? "Empty a day" : "Empty", ({ empty }) => (empty.seconds == null ? "–" : (empty.partly && empty.seconds ? "at least " : "") + howLong(empty.seconds))],
    ]),
  ];
  table($("table"), [each ? "Days" : "Day", ...columns.map(([name]) => name), "Recorded"],
    list.filter((bar) => !bar.before).reverse().map((bar) => [bar.short, ...columns.map(([, value]) => value(bar)), percent(bar.share)]));
}

// What the chart of the empty hours says if there is nothing to draw. average: that of all days, if the bars are averages too.
function neverEmpty(list, average) {
  const shown = list.filter(({ before }) => !before);
  const past = shown.filter(({ last, recorded_seconds: recorded }) => last < state.now.today && recorded);
  // Today so far is not enough to say "never" if nothing is known about the days before it
  const known = shown.filter(({ empty, last }) => empty.seconds != null && (average || last < state.now.today || empty.seconds >= SHORT || !past.length || past.some((bar) => bar.empty.seconds != null)));
  const most = Math.max(0, ...known.map(({ empty }) => empty.seconds));
  if (most >= SHORT) return "";
  if (!known.length) return `Not known, because ${(average || (past.at(-1) ?? shown.at(-1))?.empty)?.why ?? "nothing was recorded"}`;
  if (most) return "Hardly ever empty: under 5 minutes a day";
  if (!average) return shown.some(({ incomplete, empty }) => incomplete || empty.why) ? "Never empty, as far as it is known" : "The battery was never empty";
  return `Never empty on ${average.days === 1 ? "the only complete day" : `${average.days} complete days`}`;
}

const PARTIAL = "The first and last bars can cover less time than the others.";

function describeBar(rows) {
  return (index) => {
    const bar = state.bars.list[index];
    if (bar.before) return { title: bar.name, rows: [], notes: ["Before recording started"] };
    if (!bar.recorded_seconds) return { title: bar.name, rows: [], notes: ["Nothing was recorded"] };
    return { title: bar.name, rows: rows(bar), notes: bar.incomplete ? [`Only ${percent(bar.share)} was recorded`] : [] };
  };
}
// Both energy and cost are there, whichever the chart shows
const describeDays = describeBar((bar) => {
  const { split } = state.bars;
  const cost = pricing(state.several);
  const money = inMoney(state.several);
  const rows = split.map(({ color, value, energy, name }) => ({ color, value: money ? money.format(value(bar)) : kwh(value(bar)),
    text: name.toLowerCase() + (money && energy ? `, ${kwh(energy(bar))}` : "") }));
  if (!money) return [{ value: kwh(bar.size), text: "home use" }, ...rows, ...(cost ? [{ value: cost.total(bar), text: "cost" }] : [])];
  return [{ value: money.total(bar), text: "in total" }, ...rows,
    ...(bar.unpriced_kwh > 0.005 ? [{ color: "axis", value: kwh(bar.unpriced_kwh), text: "price not known" }] : []),
    { value: money.saved(bar), text: ["saved by the battery", savedShare(bar, state.several, money)].filter(Boolean).join(", ") }];
});
const describeLevels = describeBar((bar) => {
  const { empty, high, low, length } = bar;
  const average = empty.days != null;
  return [
    { color: "critical", value: empty.seconds == null ? "–" : howLong(empty.seconds),
      text: empty.why ? `empty (${empty.why})` : `empty${average && empty.seconds ? " a day" : ""}${empty.partly && empty.seconds ? ", or longer" : ""}${average && empty.days < length ? `, from ${empty.days} complete ${empty.days === 1 ? "day" : "days"}` : ""}` },
    { color: "battery-area", value: whole(high), text: "highest" }, { color: "battery-area", value: whole(low), text: "lowest" }];
});

function describeSources(index) {
  const { slots, split, all, rate } = state.slots;
  const p = slots[index];
  if (!p) return null;
  const show = (value) => (value == null ? "–" : watts(value));
  const cost = pricing(state.data);
  const money = inMoney(state.data);
  if (money) {
    return { title: span(index), rows: [{ value: money.rate(all(p)), text: "per hour at this rate" },
      ...split.map(({ key, color, name, value }) => ({ color, value: money.rate(value(p)), text: `${name.toLowerCase()}, ${show(p[key])}` }))] };
  }
  const bought = BOUGHT.map((key) => rate(p, key));
  return {
    title: span(index),
    rows: [{ value: show(p.home_w), text: "home use" }, ...split.map(({ key, color, name }) => ({ color, value: show(p[key]), text: name.toLowerCase() })),
      ...(cost ? [{ value: cost.rate(bought.includes(null) ? null : bought.reduce((a, b) => a + b)), text: "per hour for the grid power" }] : [])],
  };
}

function describeCharge(index) {
  const p = state.slots.slots[index];
  if (p) return { title: span(index), rows: [{ color: "battery", value: p.soc_pct == null ? "–" : `${Math.round(p.soc_pct)}%`, text: "charge" }] };
  const value = charts.soc.data.expected[index];
  return value == null ? null : { title: span(index), rows: [{ color: "battery", value: `${Math.round(value)}%`, text: "expected" }] };
}

function span(index) {
  const { start, bucket } = state.slots;
  return `${clock(start + index * bucket)}–${clock(start + (index + 1) * bucket)}`;
}

function fail(error) {
  showStatus("offline");
  $("problem").hidden = false;
  $("problem").textContent = error.offline ? `${error.message} Retrying.` : error.message;
}

async function refresh() {
  try {
    const before = state.now?.today;
    state.now = await request("/api/now");
    useTimezone(state.now.timezone);
    showNow();
    if (state.now.sample) {
      const nextDay = before !== state.now.today;
      // Today moves on at midnight, and other days change too: "Yesterday" is not yesterday any more.
      // If there is nothing to show yet, this tries again.
      if (!power.shown || (nextDay && power.end === before)) await power.open(state.now.today);
      else if (nextDay) await power.load();
      if (state.day === state.now.today && expected(state).finish?.text !== state.finish) showCharge(); // keep it in step with the text above
    }
  } catch (error) {
    fail(error);
  }
  setTimeout(refresh, REFRESH_NOW);
}

const charts = {
  charge: new Ring($("charge-ring")),
  live: new Ring($("live-ring")),
  clock: new Clock($("clock")),
  sources: new SourceChart($("sources"), { describe: describeSources }),
  soc: new ChargeChart($("soc"), { describe: describeCharge }),
  sourceDays: new DaysChart($("sources-days"), { describe: describeDays, onOpen: (i) => power.openBar(state.bars.list[i]) }),
  flow: new FlowChart($("flow"), { describe: (i) => charts.flow.data.nodes[i]?.about }),
  socDays: new ChargeDaysChart($("soc-days"), { describe: describeLevels,
    onShape: (line) => {
      setText($("soc-title"), line ? "Battery charge" : `Hours a day the battery was empty${state.several.cheap_rate ? ", outside the cheap rate" : ""}`);
      $("soc-days").setAttribute("aria-label", `${line ? "Battery charge over several days" : "Hours a day the battery was empty"}. Use the left and right arrow keys to read each bar or day, and Enter to open it. The table view has the same figures.`);
    },
    onOpen: (i) => power.openBar(state.bars.list[i]) }),
};
const hint = makeHint();
const power = new Period($("history"), {
  charts: ["sources", "soc", "sourceDays", "socDays", "flow"],
  path: (end, span) => (span === 1 ? `/api/day/${end}` : `/api/days?count=${howMany(span)}&end=${end}`),
  draw(data) {
    const { end, span } = this.shown;
    Object.assign(state, span === 1 ? { day: end, data } : { day: null, several: data });
    this.redraw();
  },
  redraw: () => (state.day ? showDay : showSeveral)(),
});
for (const button of $("views").children) {
  button.addEventListener("click", () => {
    const { view } = button.dataset;
    for (const other of $("views").children) other.setAttribute("aria-pressed", String(other === button));
    $("charts").toggleAttribute("data-instead", view !== "charts");
    for (const node of document.querySelectorAll("[data-for]")) node.hidden = node.dataset.for !== view;
    state.view = view;
    if (power.shown) power.redraw(); // the explanations are about this view
  });
}
openExplanations();
for (const button of $("unit").children) {
  button.addEventListener("click", () => {
    state.show = button.dataset.show;
    if (power.shown) power.redraw();
  });
}
setInterval(() => {
  if (power.current) power.load();
}, REFRESH_DAY);
// With the font there, the charts are drawn right the first time
document.fonts.load("1em Oxanium", "a").catch(() => {}).then(refresh);
watchVersion({ dashboard: true });
