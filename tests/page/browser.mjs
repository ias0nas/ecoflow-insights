// Opens every page in a real browser and uses what is on it.
// node browser.mjs CHROME URL. Prints what is wrong, one line each. test_page.py has the made-up recording and Google.
import { openChrome, visible, wait } from "./chrome.mjs";

const [, , chrome, url] = process.argv;
const wrong = [];
let where = "";
const check = (ok, text) => { if (!ok) wrong.push(`${where}: ${text}`); };
const browser = await openChrome(chrome, (text) => check(false, text));
const { run } = browser;
const until = async (code, text) => check(await browser.until(code), text);
async function click(query) {
  check(await run(`!document.querySelector(${JSON.stringify(query)}).disabled`), `${query} cannot be used`);
  await run(`document.querySelector(${JSON.stringify(query)}).click()`);
  await wait(250);
  check(await run("document.documentElement.scrollWidth <= innerWidth"), `wider than the window after ${query}`);
}
async function open(path, ready) {
  await browser.send("Page.navigate", { url: url + path });
  await until(`document.readyState === "complete" && ${visible(ready)}`, `${ready} did not appear`);
  await wait(300);
  check(await run("document.documentElement.scrollWidth <= innerWidth"), "wider than the window");
  check(await run("document.fonts.check('1em Oxanium', 'a')"), "the font is missing");
}
async function explanations(width) {
  for (const id of await run("[...document.querySelectorAll('[data-about]')].filter((b) => b.checkVisibility()).map((b) => b.dataset.about)")) {
    await click(`[data-about="${id}"]`);
    const { open: shown, hidden } = await run(`(({ open, scrollHeight, clientHeight }) => ({ open, hidden: scrollHeight - clientHeight }))(document.getElementById("${id}"))`);
    check(shown, `${id} does not open`);
    if (width > 1000) check(hidden <= 1, `${id} has to be scrolled by ${hidden}`);
    await click(`#${id} .close`);
  }
}

// Every field once, and prices that change: what is saved has to be what was filled in
async function newPrices() {
  const fill = (query, value) => run(`{ const i = document.querySelector(${JSON.stringify(query)}); i.value = ${JSON.stringify(value)}; for (const kind of ["input", "change"]) i.dispatchEvent(new Event(kind, { bubbles: true })); }`);
  const saved = () => run("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => d.tariff)");
  await click("#import .add");
  for (const [name, value] of [["label", "Peak"], ["from", "16:00"], ["to", "19:00"], ["price", "50"]]) await fill(`#import .period:last-child [name=${name}]`, value);
  for (const day of ["sat", "sun"]) await click(`#import .period:last-child .days [value=${day}]`);
  await click("#import .period:last-child [name=seasonal]");
  for (const [name, value] of [["from_month", "10"], ["from_day", "15"], ["to_month", "03"], ["to_day", "31"]]) await fill(`#import .period:last-child [name=${name}]`, value);
  for (const [name, value] of [["valid_from", "2020-02-01"], ["standing", "61.5"], ["name", "Winter saver"]]) await fill(`#import .tariff [name=${name}]`, value);
  await click("#save");
  await until("document.getElementById('saved').textContent === 'Saved'", "new hours are not saved");
  const wanted = { key: "t", name: "Winter saver", direction: "import", valid_from: "2020-02-01", standing_charge_per_day: 0.615, rate: [
    { label: "Night", price_per_kwh: 0.07, from: "00:00", to: "05:30" },
    { label: "Peak", price_per_kwh: 0.5, from: "16:00", to: "19:00", days: ["mon", "tue", "wed", "thu", "fri"], season_from: "10-15", season_to: "03-31" },
    { label: "Day", price_per_kwh: 0.16 }] };
  const sorted = (value) => JSON.stringify(value, (_, v) => (v && typeof v === "object" && !Array.isArray(v) ? Object.fromEntries(Object.entries(v).sort()) : v));
  const [first] = await saved();
  check(sorted(first) === sorted(wanted), `something else was saved: ${sorted(first)}`);
  await click("#changed");
  await fill("#import .tariff [name=valid_from]", "2026-03-01");
  await fill("#import .tariff [name=base]", "40");
  await click("#save");
  await until("document.getElementById('saved').textContent === 'Saved'", "changed prices are not saved");
  const [old, now] = await saved();
  check(old.valid_to === "2026-02-28" && now.valid_from === "2026-03-01" && !now.valid_to, `the old prices end on ${old.valid_to}, the new ones start on ${now.valid_from}`);
  check(old.rate.at(-1).price_per_kwh === 0.16 && now.rate.at(-1).price_per_kwh === 0.4, "a price ended up with the wrong dates");
}

// Someone who says no gets nothing
async function cancelling() {
  where = "backups with a connection";
  await run("fetch('/test/connect')");
  await open("/backups.html", "#list tbody tr");
  const requests = () => run("fetch('/test/requests').then((r) => r.json())");
  const before = (await requests()).length;
  for (const button of ["#disconnect", "#list tbody button"]) {
    await click(button);
    check(await run("document.getElementById('confirm').open"), `${button} does not ask first`);
    await click('#confirm [value=""]');
    await wait(500);
  }
  check(await run("fetch('/api/backup').then((r) => r.json()).then(({ connected, job, told }) => connected && !job && !told)"), "Cancel did something");
  check((await requests()).length === before, "Cancel asked Google for something");
  await click("#list tbody tr:last-child button"); // the older of the two
  await click("#confirm [value=yes]");
  await until("fetch('/api/backup').then((r) => r.json()).then(({ job, told }) => !job && told?.ok)", "Restore does not finish");
  const fetched = [...new Set((await requests()).slice(before).filter((path) => /files\/./.test(path)))];
  check(fetched.length === 1 && fetched[0].endsWith("/older"), `another backup was restored: ${fetched}`);
  await until("!document.getElementById('disconnect').disabled", "the page does not notice that it is ready");
  await click("#disconnect");
  await click("#confirm [value=yes]");
  await until(visible("#without"), "Disconnect does nothing");
}

// From another device everything can be seen, and nothing can be changed or looks as if it could
async function visiting() {
  await run("fetch('/test/visitor')");
  for (const width of [1600, 390]) {
    await browser.show(width, 900, "light");
    where = `dashboard on another device at ${width}`;
    await open("/", "#totals dd");
    await click('[data-view="table"]');
    for (const [path, ready] of [["/prices.html", "#form"], ["/backups.html", "#plan label"]]) {
      where = `${path} on another device at ${width}`;
      await open(path, ready);
      const told = await run("document.getElementById('view-only').innerText");
      check(/^You can look at everything here\. To change something, open http:\/\/localhost:\d+ on attic\.$/.test(told), `it says ${told}`);
      const left = await run(`[...document.querySelectorAll("main :is(button, input, select)")].filter((n) => !n.disabled && n.checkVisibility() && !n.dataset.about && !n.closest("#unit")).map((n) => n.name || n.id || n.textContent)`);
      check(!left.length, `this can still be used: ${left}`);
    }
  }
}

try {
  for (const [width, height, scheme] of [[1600, 1000, "dark"], [1000, 900, "light"], [390, 840, "light"]]) {
    await browser.show(width, height, scheme);

    where = `dashboard at ${width}`;
    await open("/", "#totals dd");
    const text = (query) => run(`document.querySelector(${JSON.stringify(query)}).textContent`);
    check(await text("#status") === "Recording", `the status is ${await text("#status")}`);
    check(!(await run(visible("#problem"))), `it says ${await text("#problem")}`);
    check(/^\d+%$/.test(await text("#charge")), "there is no charge");
    check(/^Bought from the grid/.test(await text("#totals")), "there are no totals");
    check(await run("document.querySelectorAll('#sources canvas, #sources svg').length > 0"), "the chart is not drawn");
    for (const view of ["flow", "table", "charts"]) {
      await click(`[data-view="${view}"]`);
      check(await run(`document.querySelector('[data-view="${view}"]').getAttribute("aria-pressed") === "true"`), `${view} is not chosen`);
    }
    await click('[data-show="money"]');
    check(/^Cost so far£/.test(await text("#totals")), "there is no cost");
    for (const span of [7, 30, 90, 0, 1]) {
      await click(`[data-span="${span}"]`);
      await until("!document.getElementById('history').classList.contains('loading')", `${span} days do not load`);
    }
    await click("#history .previous");
    await until("document.querySelector('.when').textContent === 'Yesterday'", "yesterday does not open");
    await click("#history .previous");
    await click("#history .next");
    await until("document.querySelector('.when').textContent === 'Yesterday'", "the arrow does not go to a later day");
    await click("#history .today");
    await until("document.querySelector('.when').textContent === 'Today'", "today does not open");
    await click('[data-show="energy"]');
    await explanations(width);

    // Two refreshes: the new readings are shown, and nothing moves by itself
    if (width === 1600) {
      const before = await text("#live-total");
      await run("window.moved = 0; new PerformanceObserver((list) => { for (const { value, hadRecentInput } of list.getEntries()) if (!hadRecentInput) window.moved += value; }).observe({ type: 'layout-shift' })");
      await wait(10500);
      check(await text("#live-total") !== before, "new readings are not shown");
      check((await run("window.moved")) < 0.001, `something moved by itself: ${await run("window.moved")}`);
    }

    const small = () => run("document.documentElement.hasAttribute('data-small-menu')");
    if (width === 1600) await click("#resize-menu");

    where = `prices at ${width}`;
    await open("/prices.html", "#form");
    if (width === 1600) {
      check(await small(), "a small menu is not remembered on the next page");
      await click("#resize-menu");
      check(!(await small()), "the menu does not become wide again");
    }
    check(await run("document.getElementById('save').disabled"), "there is something to save before anything changed");
    await run("{ const i = document.querySelector('[name=base]'); i.value = '31.5'; i.dispatchEvent(new Event('input', { bubbles: true })); }");
    await click("#undo");
    check(await run("document.querySelector('[name=base]').value !== '31.5'"), "a change is not undone");
    await run(`{ const i = document.querySelector('[name=base]'); i.value = '${width / 100}'; i.dispatchEvent(new Event('input', { bubbles: true })); }`);
    await click("#save");
    await until("document.getElementById('saved').textContent === 'Saved'", "a change is not saved");
    check(await run("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => d.tariff.at(-1).rate.at(-1).price_per_kwh)") === width / 10000, "another price was saved");
    if (width === 1600) await newPrices();

    where = `backups at ${width}`;
    await open("/backups.html", "#plan label");
    check(await text("#without .hero") === "Not connected", "it seems to be connected");
    check(await run("document.querySelectorAll('#plan label').length") === 3, "there are not three plans");
    await click('#plan input[value="maximum"]');
    await until("fetch('/api/backup').then((r) => r.json()).then(({ plan }) => plan === 'maximum')", "the plan is not saved");
    await click('#plan input[value="balanced"]');
    await explanations(width);
  }
  await cancelling();
  await visiting();
} catch (error) {
  wrong.push(`${where}: ${error.message}`);
} finally {
  await browser.close();
}
console.log(wrong.join("\n"));
process.exit(wrong.length ? 1 : 0);
