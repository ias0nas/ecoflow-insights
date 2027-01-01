// Opens every page in a real browser and uses what is on it.
// node browser.mjs CHROME URL. Prints what is wrong, one line each. test_page.py has the made-up recording and Google.
import { openChrome, visible, wait } from "./chrome.mjs";

const [, , chrome, url] = process.argv;
const wrong = [];
let where = "";
const check = (ok, text) => { if (!ok) wrong.push(`${where}: ${text}`); };
const expected = /\b409\b.*\/api\/(octopus\/look|setup)/; // on purpose: a wrong key, and prices that were changed somewhere else
const browser = await openChrome(chrome, (text) => check(expected.test(text), text));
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

// Prices that fill themselves in: with a wrong key, with the right one, and without it again
async function fromOctopus() {
  where = "prices from Octopus";
  await open("/prices.html", "#octopus-start");
  const type = (key) => run(`document.querySelector("#octopus-key [name=key]").value = ${JSON.stringify(key)}`);
  const names = () => run("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => d.tariff.map((t) => t.name).join())");
  const before = await names();
  await click("#octopus-start");
  await type("something else");
  await click("#octopus-key .primary");
  await until("/does not look like a key/.test(document.querySelector('#octopus-key .bad').textContent)", "a wrong key is not refused");
  await type("sk_test_abcdefgh");
  await click("#octopus-key .primary");
  await until(visible("#octopus-key [data-step=found]"), "the prices are not shown first");
  check(await run("document.activeElement === document.querySelector('#octopus-key .primary')"), "the keyboard does not go on with the prices that were found");
  const found = await run("document.querySelector('#octopus-key dl').innerText.replaceAll(String.fromCharCode(160), ' ')");
  check(/Intelligent Octopus Go from \d+ \w+ \d{4}\s+Night 8p \(23:30–05:30\), Day 30p, standing charge 50p a day/.test(found), `it found ${found}`);
  check(await names() === before, "the prices were changed before anyone agreed");
  await click("#octopus-key .primary");
  await until("!document.getElementById('octopus-key').open && document.getElementById('shown').checkVisibility()", "the prices are not used");
  check(!(await run("document.querySelector('#octopus-key [name=key]').value")), "the key is still in the page");
  check(/^Intelligent Octopus Go, account A-1234ABCD\. Last looked up today at \d\d:\d\d\. No extra cheap half-hours so far\.$/.test(await run("document.getElementById('octopus-says').textContent")), "it does not say so");
  await onlyToLookAt();
  check(await run("[...document.querySelectorAll('main button')].filter((n) => n.checkVisibility()).map((n) => n.id).join()") === "octopus-end", "there is more to press than Disconnect");
  const shown = await run("document.querySelector('#shown .tariff').innerText.replaceAll(String.fromCharCode(160), ' ')");
  check(/^Intelligent Octopus Go\s+Current prices, from [\s\S]*Night\s+8p per kWh\s+23:30–05:30\s+Day\s+30p per kWh\s+at all other times\s+Standing charge\s+50p per day/.test(shown), `it shows ${shown}`);
  check(/^\d+ earlier tariffs?$/.test(await run("document.querySelector('#shown summary').textContent")) && !(await run("document.querySelector('#shown details').open")), "earlier prices are not folded away");
  await click("#octopus-end");
  await click('#confirm [value=""]');
  check(await run("fetch('/api/octopus').then((r) => r.json()).then(({ connected }) => connected)"), "Cancel did something");
  await click("#octopus-end");
  await click("#confirm [value=yes]");
  await until(visible("#form"), "Disconnect does nothing");
  await until("document.activeElement.id === 'pay'", "the keyboard is lost after disconnecting");
  check(/Intelligent/.test(await names()) && await run("document.querySelectorAll('#import .tariff input:enabled').length > 5"), "the prices are gone, or cannot be changed now");
  await run("{ const i = document.querySelector('#import [name=name]'); i.value = 'Changed'; i.dispatchEvent(new Event('input', { bubbles: true })); }");
  check(await run("document.getElementById('octopus-start').disabled"), "it can be connected while something is not saved");
  await click("#save");
  await until("document.getElementById('saved').textContent === 'Saved'", "the prices cannot be saved");
  check(/Changed/.test(await names()), `it saved ${await names()}`);
}

const onlyToLookAt = async () => check(await run("!document.getElementById('form').checkVisibility() && ![...document.querySelectorAll('main :is(input, select)')].some((n) => n.checkVisibility())"), "prices look as if they can be changed");

// Without any prices there is a choice first
async function choosing() {
  where = "prices for the first time";
  await open("/prices.html", "#form");
  const saved = () => run("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => d.tariff.length)");
  const before = await saved();
  const removeAll = async () => { while (await run("document.querySelectorAll('#import .tariff').length > 0")) await click("#import .remove-tariff"); };
  await removeAll();
  check(await run(visible("#emptied")) && !(await run(visible("#changed"))), "it does not say what will happen");
  await click("#undo");
  check(await run("document.querySelectorAll('#import .tariff').length") === before && !(await run(visible("#emptied"))), "deleting is not undone");
  await removeAll();
  await click("#save");
  await until(visible("#choose"), "after deleting everything there is no choice");
  check(await saved() === 0, "the prices are still there");
  check(await run("document.activeElement.name") === "how", "the keyboard is lost after deleting everything");
  // An answer that comes after the dialog was closed and opened again
  await run("document.querySelector('#choose [value=octopus]').click(); document.querySelector('#choose .primary').click(); document.querySelector('#octopus-key [name=key]').value = 'sk_test_abcdefgh'; document.querySelector('#octopus-key .primary').click(); document.getElementById('octopus-key').close(); document.querySelector('#choose .primary').click()");
  await wait(1500);
  check(await run("document.getElementById('octopus-key').dataset.step === 'key' && !document.querySelector('#octopus-key .primary').disabled"), "an old answer is shown");
  await click('#octopus-key .actions [value=""]');
  await run("document.getElementById('choose').reset(); document.getElementById('choose').dispatchEvent(new Event('change'))");
  const place = () => run("JSON.stringify([...document.querySelectorAll('#choose legend, #choose label')].map((n) => n.getBoundingClientRect().toJSON()))");
  const texts = () => run("[...document.querySelectorAll('#choose p')].filter((n) => n.checkVisibility() && n.closest('[data-open]')).map((n) => n.dataset.how).join()");
  const at = await place();
  check(!(await run(visible("#form"))) && !(await run(visible("#octopus"))), "there is more than the choice");
  check(!(await run("document.querySelector('#choose :checked')")) && await texts() === "" && await run("document.getElementById('choose-next').inert"), "something is chosen or explained already");
  for (const how of ["octopus", "form"]) {
    await click(`#choose [value=${how}]`);
    await wait(300);
    check(await texts() === how, `with ${how} it explains ${await texts()}`);
    check(await place() === at, "the choices move");
  }
  await click("#choose [value=octopus]");
  await click("#choose .primary");
  check(await run("document.getElementById('octopus-key').open"), "Octopus cannot be chosen");
  await click('#octopus-key .actions [value=""]');
  await click("#choose [value=form]");
  await click("#choose .primary");
  check(await run(visible("#form")) && !(await run(visible("#choose"))) && !(await run(visible("#octopus"))), "the form does not open");
  await run("{ const i = document.querySelector('#import [name=name]'); i.value = 'Typed'; i.dispatchEvent(new Event('input', { bubbles: true })); }");
  await click("#back");
  check(await run(visible("#choose")) && !(await run(visible("#form"))) && await texts() === "form", "there is no way back");
  await click("#choose .primary");
  check(await run("document.querySelector('#import [name=name]').value") === "Typed", "going back loses what was typed");
  await run("{ const i = document.querySelector('#import [name=base]'); i.value = '25'; i.dispatchEvent(new Event('input', { bubbles: true })); }");
  await click("#save");
  await until("document.getElementById('saved').textContent === 'Saved'", "the first prices are not saved");
  check(!(await run(visible("#back"))) && await run(visible("#octopus")), "it still looks like the first time");
  // Someone who only sells
  await click("#exports");
  await run("{ const i = document.querySelector('#export [name=base]'); i.value = '12'; i.dispatchEvent(new Event('input', { bubbles: true })); }");
  await click("#import .remove-tariff");
  for (const price of ["12", "13"]) {
    await run(`{ const i = document.querySelector('#export [name=base]'); i.value = '${price}'; i.dispatchEvent(new Event('input', { bubbles: true })); }`);
    await click("#save");
    await until("document.getElementById('saved').textContent === 'Saved'", "selling prices alone are not saved");
    check(await saved() === 1, "there is more than the selling price");
  }
  await open("/prices.html", "#form");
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

// Prices for now, for later, for before, for the whole day and that change all the time, in the right order and words
async function manyPrices() {
  where = "many prices on another device";
  await run("fetch('/test/many-prices')");
  await open("/prices.html", "#shown");
  const said = await run("[...document.querySelectorAll('#shown .tariff')].map((n) => n.textContent.replaceAll(String.fromCharCode(160), ' '))");
  for (const [n, part] of [[0, /^NowCurrent prices, from .*Weekend.*all day, Sat, Sun.*How this looks/], [1, /^SoonFuture prices, from /], [2, /^LaterFuture prices, from /],
    [3, /^WinterEarlier prices, from 1 March 2024 until 15 January 2025.*How this looks on 15 January 2025/], [4, /^ChangingEarlier prices, .*only fill any gaps\.Usual28p/]]) check(part.test(said[n]), `tariff ${n} says ${said[n]}`);
  check(!/How this looks/.test(said[4]), "one day is drawn for prices that change all the time");
  check(/There are no prices for today/.test(await run("document.querySelectorAll('#shown > section')[1].textContent")), "it does not say that nothing is paid for selling today");
}

// What could be added: only what makes sense, with a cost of its own, and nothing else changes as long as nothing is known
async function adding(asset) {
  const said = () => run("document.getElementById('outcome').innerText.trim()");
  const figures = () => run("document.getElementById('figures').innerText");
  const type = (value) => run(`{ const i = document.querySelector("#module .money input"); i.focus(); i.value = "${value}"; i.dispatchEvent(new Event("input", { bubbles: true })); i.dispatchEvent(new Event("change", { bubbles: true })); i.blur(); }`);
  const before = await figures();
  check(await run(visible("#module")) && !(await run(visible("#limit"))), "it does not offer just another module");
  // From the top of the card, because typing in a field can scroll the page
  const places = () => run("['#module', '#outcome', '#over-time strong', '#chart'].flatMap((q) => { const r = document.querySelector(q).getBoundingClientRect(); return [r.y - document.querySelector('#result').getBoundingClientRect().y, r.height]; })");
  const moved = (now) => now.some((value, i) => Math.abs(value - stays[i]) >= 0.5); // less than that cannot be seen
  const nowhere = /^Tick something/;
  check(!(await run("document.querySelector('#module input').checked")) && nowhere.test(await said()), "something is ticked already");
  const stays = await places();
  await click("#module [type=checkbox]");
  check(/^Fill in what it would cost/.test(await said()), `without a cost it says: ${await said()}`);
  await type("a lot");
  check((await asset()).length === 1, "an addition is saved without a cost");
  await type("900");
  await until("/after the next complete day\\.$/.test(document.getElementById('outcome').innerText.trim())", "it does not say when there is an outcome");
  const [, planned] = await asset();
  check(planned?.cost === 900 && planned.status === "planned" && planned.key === "whatif-module", `this was saved: ${JSON.stringify(planned)}`);
  check(await figures() === before, "the figures change while nothing is known");
  check(!moved(await places()), `ticking moves something: ${stays} became ${await places()}`);
  await type("");
  await until("/^Fill in/.test(document.getElementById('outcome').innerText.trim())", "an addition cannot be taken away");
  check((await asset()).length === 1, "the cost of an addition is still there");
  await click("#module [type=checkbox]");
  // Prices that go up: a percentage for each rate, kept in this browser
  const rise = (name, value) => run(`{ const i = document.querySelector("#dearer [name=${name}]"); i.value = "${value}"; i.dispatchEvent(new Event("input", { bubbles: true })); i.dispatchEvent(new Event("change", { bubbles: true })); }`);
  check(await run("[...document.querySelectorAll('#dearer .rate')].filter((n) => n.checkVisibility()).map((n) => n.querySelector('input').value + n.innerText.trim()).join()") === "3%\nday rate,3%\nnight rate", "it does not suggest a percentage for each rate");
  await click("#dearer [type=checkbox]");
  check(/^If prices go up by 3% a year/.test(await said()) && await run("document.getElementById('with-dearer').checkVisibility() && document.getElementById('with-dearer').textContent") === "Prices up 3% a year", `with prices that go up it says: ${await said()}`);
  check(!moved(await places()), "prices that go up move something");
  await rise("day", "lots");
  check(/^Fill in by how many percent/.test(await said()), "it takes any text as a percentage");
  await rise("day", "4,5");
  check(/day rate up 4\.5% and the night rate up 3% a year, you save more each year/.test(await said()) && await run("localStorage.getItem('price-rise')") === "4.5", `another percentage is not used, or not kept: ${await said()}`);
  await rise("day", "0");
  await rise("cheap", "12");
  check(/day rate up 0% and the night rate up 12% a year, you save less each year/.test(await said()) && !moved(await places()), `two percentages move something, or it says: ${await said()}`);
  await rise("day", "");
  await rise("cheap", "");
  await click("#dearer [type=checkbox]");
  check((await asset()).length === 1, "a percentage is saved as if it cost something");
  await click("[data-about=past-prices]");
  await until("/a year/.test(document.getElementById('past-day').textContent) && document.querySelector('#past-chart canvas')", "there are no past prices");
  await click("#past-prices .close");
  check(nowhere.test(await said()) && await figures() === before && !moved(await places()), "it does not go back to what it was");
}

// What it cost: asked one thing at a time, kept with the prices, and possible to change and to remove
async function payingBack() {
  const fill = (id, value) => run(`{ const i = document.getElementById("${id}"); i.value = "${value}"; i.dispatchEvent(new Event("input", { bubbles: true })); }`);
  const asset = () => run("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => d.asset)");
  const tariffs = () => run("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => JSON.stringify(d.tariff))");
  const change = (tariff) => run(`fetch('/api/setup').then((r) => r.json()).then(({ document: d, revision }) => fetch('/api/setup', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ document: { ...d, tariff: ${tariff} }, revision }) })).then((r) => r.ok)`);
  // A night rate at which the battery is charged. The prices from before come back at the end.
  const before = await tariffs();
  check(await change(JSON.stringify([{ key: "t", name: "Night", direction: "import", valid_from: "2020-01-01", rate: [{ label: "Night", price_per_kwh: 0.07, from: "00:00", to: "05:30" }, { label: "Day", price_per_kwh: 0.35 }] }])), "the prices cannot be changed for this part");
  const prices = await tariffs();
  for (const width of [1600, 390, 320]) {
    await browser.show(width, 900, "dark");
    where = `payback at ${width}`;
    await open("/payback.html", "#cost");
    check(!(await run(visible("#remove"))) && !(await run(visible("#cost .cancel"))), "there is something to remove or cancel before anything was entered");
    await fill("amount", "a lot");
    await click("#cost .primary");
    check(await run(visible("#cost")), "it goes on without a number");
    await fill("amount", "1,249.50");
    await click("#cost .primary");
    check(await run("document.activeElement.id") === "day", "the keyboard does not go on with the day");
    check(/^\d{4}-\d\d-\d\d$/.test(await run("document.getElementById('day').value")), "the first day of the recording is not filled in");
    await click("#back");
    check(await run("document.getElementById('amount').value") === "1,249.50", "what was typed is gone after going back");
    await click("#cost .primary");
    await fill("day", "2025-01-15");
    // Something else changes just before it is saved
    if (width === 1600) await run("fetch('/api/setup').then((r) => r.json()).then(({ document: d, revision }) => { d.home.name = 'Another name'; return fetch('/api/setup', { method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ document: d, revision }) }); }).then(() => true)");
    await click("#since .primary");
    await until(visible("#figures dd"), "the outcome does not appear");
    const [saved, ...more] = await asset();
    check(saved.cost === 1249.5 && saved.acquired_on === "2025-01-15" && !more.length, `something else was saved: ${JSON.stringify([saved, ...more])}`);
    check(width !== 1600 || await run("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => d.home.name)") === "Another name", "a change from somewhere else is undone");
    check(/of the £1,249\.50 it cost/.test(await run("document.getElementById('figures').textContent")), "the cost is not shown");
    await explanations(width);
    await adding(asset);
    await click("#change");
    check(await run("document.getElementById('amount').value") === "1249.5", "the cost cannot be changed");
    await click("#cost .cancel");
    check(await run(visible("#result")), "cancelling does not go back");
    await click("#change");
    await click("#remove");
    await until(visible("#cost"), "it does not ask again after removing");
    check(!(await asset()).length, "it is not removed");
  }
  check(await tariffs() === prices, "the prices changed");
  check(await change(before) && await tariffs() === before, "the prices from before do not come back");
  await browser.show(1600, 1000, "light");
}

// From another device everything can be seen, and nothing can be changed or looks as if it could
async function visiting() {
  await run("fetch('/test/visitor')");
  for (const width of [1600, 390]) {
    await browser.show(width, 900, "light");
    where = `dashboard on another device at ${width}`;
    await open("/", "#totals dd");
    await click('[data-view="table"]');
    if (width === 1600) await manyPrices();
    for (const [path, ready] of [["/prices.html", "#shown"], ["/payback.html", "#nothing"], ["/backups.html", "#plan label"]]) {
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
    check(/^bought from the grid/.test(await text("#totals")), "there are no totals");
    check(await run("document.querySelectorAll('#sources canvas, #sources svg').length > 0"), "the chart is not drawn");
    for (const view of ["flow", "table", "charts"]) {
      await click(`[data-view="${view}"]`);
      check(await run(`document.querySelector('[data-view="${view}"]').getAttribute("aria-pressed") === "true"`), `${view} is not chosen`);
    }
    await click('[data-show="money"]');
    check(/^cost so far£/.test(await text("#totals")), "there is no cost");
    for (const span of [7, 30, 90, 0, 1]) {
      await click(`[data-span="${span}"]`);
      await until("!document.getElementById('history').classList.contains('loading')", `${span} days do not load`);
    }
    await click("#history .previous");
    await until("document.querySelector('.when').textContent === 'Yesterday'", "yesterday does not open");
    const press = (key, shiftKey) => run(`{ const n = document.getElementById("sources"); n.focus(); n.dispatchEvent(new KeyboardEvent("keydown", { key: "${key}", shiftKey: ${shiftKey} })); n.querySelector(".spoken").textContent.split(",")[0]; }`);
    const moments = [await press("ArrowLeft", false), await press("ArrowLeft", true), await press("ArrowRight", false)].join(" ");
    check(moments === "23:59–00:00 22:59–23:00 23:00–23:01", `the arrow keys go to ${moments}`);
    check(/^23:00–23:01/.test(await run("[...document.querySelectorAll('#sources .tooltip')].map((n) => n.checkVisibility({ visibilityProperty: true }) ? n.innerText : '').join('')")), "the keyboard does not open the pop-up");
    if (width === 1600) { // to other layers while the mouse has a pop-up open
      const [x, y] = await run("{ const n = document.getElementById('sources'); n.scrollIntoView({ block: 'center' }); const r = n.getBoundingClientRect(); [r.x + r.width / 2, r.y + r.height / 2]; }");
      for (const show of ["energy", "money"]) {
        await browser.send("Input.dispatchMouseEvent", { type: "mouseMoved", x, y });
        await wait(250);
        await click(`[data-show="${show}"]`);
        await wait(250);
      }
      await browser.send("Input.dispatchMouseEvent", { type: "mouseMoved", x: 1, y: 1 });
    }
    await click('[data-show="energy"]');
    const drawn = "echarts.getInstanceByDom(document.querySelector('#sources .canvas')).getOption().series.find((s) => s.name === 'Grid into the battery').data";
    check(await run(`${drawn}.find(([ts]) => Math.floor(ts / 60000) % 1440 === 840)[1]`) === 150, "charging is not drawn in a minute that also supplied");
    check(await run(`${drawn}.find(([ts]) => Math.floor(ts / 60000) % 1440 === 900)[1]`) === null, "a layer with nothing in it is drawn");
    await run("document.activeElement.blur()");
    await click('[data-show="money"]');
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
  await payingBack();
  await fromOctopus();
  await choosing();
  await cancelling();
  await visiting();
} catch (error) {
  wrong.push(`${where}: ${error.message}`);
} finally {
  await browser.close();
}
console.log(wrong.join("\n"));
process.exit(wrong.length ? 1 : 0);
