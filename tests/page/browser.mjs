// Opens every page in a real browser and uses what is on it.
// node browser.mjs CHROME URL. Prints what is wrong, one line each. test_page.py has the made-up recording and Google.
import { openChrome, visible, wait } from "./chrome.mjs";

const [, , chrome, url] = process.argv;
const wrong = [];
let where = "";
const check = (ok, text) => { if (!ok) wrong.push(`${where}: ${text}`); };
const expected = /\b409\b.*\/api\/(octopus\/look|setup|update)|\b503\b.*\/api\/version/; // on purpose: a wrong key, prices that were changed
// somewhere else, an update that is refused, and a service that is away during one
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

// One what-if that cannot be worked out does not take the others along
async function partlyKnown() {
  const answer = { module_wh: 5000, limit_w: 800, most_w: 2500, charge_w: 1200, reason: null, days: [1, 2].map((ago) => ({ day: new Date(Date.now() - ago * 86400000).toISOString().slice(0, 10), error: 0.05, module: 0.5, limit: 0.01, both: 0.02 })) };
  const made = await browser.send("Page.addScriptToEvaluateOnNewDocument", { source: `{ const real = fetch; globalThis.fetch = (path, ...more) => (String(path).startsWith("/api/whatif") ? Promise.resolve(Response.json(${JSON.stringify(answer)})) : real(path, ...more)); }` });
  await open("/payback.html", "#found");
  const legend = (key) => run(`{ const n = document.getElementById("with-${key}"); n.checkVisibility() ? n.textContent : ""; }`);
  const costs = (name, value) => run(`{ const i = document.querySelector("#${name} .money input"); i.focus(); i.value = "${value}"; i.dispatchEvent(new Event("input", { bubbles: true })); i.dispatchEvent(new Event("change", { bubbles: true })); i.blur(); }`);
  for (const [name, value] of [["module", 900], ["limit", 200]]) {
    await costs(name, value);
    await until(`fetch("/api/setup").then((r) => r.json()).then(({ document: d }) => d.asset.some(({ key }) => key === "whatif-${name}"))`, `the cost of ${name} is not kept`);
    if (name === "limit") continue;
    for (const other of ["limit", "module"]) await click(`#${other} [type=checkbox]`); // the one without a cost first
    await until("/^Fill in .* only show one more module\\.$/.test(document.getElementById('outcome').innerText.trim())", "what has no cost takes the other one along");
    for (const other of ["limit", "module"]) await click(`#${other} [type=checkbox]`);
  }
  await click("#limit [type=checkbox]");
  await until("/^What more than 800.W would save is not known, .*closely enough\\.$/.test(document.getElementById('outcome').innerText.trim())", "it does not say what is not known");
  check(!(await legend("limit")) && await run(visible("#range")), "there is a line for what is not known");
  await click("#dearer [type=checkbox]");
  check(/The figures and the chart only show the higher prices\.$/.test(await run("document.getElementById('outcome').innerText.trim()")) && await legend("dearer") === "Prices up 3% a year" && !(await run(visible("#range"))), "higher prices are left out together with what is not known");
  await click("#module [type=checkbox]");
  check(/The figures and the chart only show one more module, with the higher prices\.$/.test(await run("document.getElementById('outcome').innerText.trim()")) && await legend("module") === "One more module" && !(await legend("both")), `another module is left out together with what is not known: ${await run("document.getElementById('outcome').innerText")}`);
  for (const name of ["module", "limit"]) await costs(name, "");
  await until("fetch('/api/setup').then((r) => r.json()).then(({ document: d }) => d.asset.length === 1)", "the costs are still there");
  await browser.send("Page.removeScriptToEvaluateOnNewDocument", made);
  await open("/payback.html", "#found");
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
    if (width === 1600) await partlyKnown();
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

// A newer version, in the menu and its dialog. test_page.py plays the service's part: stage() says how things are.
async function versions() {
  const stage = (answer) => run(`fetch("/test/version", { method: "POST", body: ${JSON.stringify(JSON.stringify(answer))} }).then((r) => r.ok)`);
  const text = (query) => run(`document.querySelector(${JSON.stringify(query)}).innerText.trim()`);
  const dialog = () => text("#about-version");
  const shown = (query) => run(visible(query));
  const quick = () => run("import('/version.js').then(({ WAITS }) => { Object.assign(WAITS, { updating: 100, soon: 200, away: 200, otherwise: 200, patience: 1200 }); window.before = true; })");
  const NEWER = [{ version: "0.4.0", date: "2027-01-19", notes: "Later\n\n- <b id=injected>bold</b>\n- second" }, { version: "0.3.0", date: "2027-01-03", notes: "<img src=x onerror=alert(1)> first" }];
  const quiet = { version: "0.2.0", on: true, installed: true, checked_at: Math.floor(Date.now() / 1000), newer: [], current: null, updating: false, busy: null, result: null, view_only: null };
  const begin = async (path, ready, answer) => {
    await stage({ ...quiet, ...answer });
    await open(path, ready);
    await until("document.getElementById('version').textContent && document.getElementById('status').textContent", "the version is not shown");
    await quick();
    await run("dispatchEvent(new Event('service-back'))"); // so that it goes on with the shorter waits
  };
  const PAGES = [["/", "#totals dd"], ["/prices.html", "#form"], ["/payback.html", "#cost"], ["/backups.html", "#plan label"]];

  // In the menu of every page, and at the end of it where there is no menu beside it. Nothing moves when there is an update.
  // What is being recorded comes last here, as it can on a slow network
  const slow = await browser.send("Page.addScriptToEvaluateOnNewDocument", { source: "{ const real = fetch; globalThis.fetch = async (path, ...more) => { const answer = await real(path, ...more); if (path === '/api/now') await new Promise((resolve) => setTimeout(resolve, 300)); return answer; }; }" });
  for (const [width, height] of [[1600, 900], [1061, 900], [1000, 900], [400, 840]]) {
    await browser.show(width, height, "light");
    for (const [path, ready] of PAGES) {
      where = `the version on ${path} at ${width}`;
      await begin(path, ready, {});
      const wide = width === 1600, room = width > 980;
      const seen = "(({ width, height }) => width > 4 && height > 4)(document.getElementById('version').getBoundingClientRect())";
      check(await run("document.getElementById('version').textContent") === "Version 0.2.0" && await run(seen) === room, "the line in the menu is wrong without an update");
      check(await run("(({ width }) => width > 4)(document.getElementById('status').getBoundingClientRect())") === room, "what is being recorded is not where it should be");
      if (!room) check(await text("#status-end") === "Recording", "the end of the page does not say that it is recording");
      check(await shown("#version-end") === !room && (room || await text("#version-end") === "Version 0.2.0"), "the line at the end of the page is wrong");
      const jumped = await run("new Promise((resolve) => { new PerformanceObserver((list) => resolve(list.getEntries().some(({ sources }) => sources.some(({ node }) => node && document.querySelector('footer').contains(node.nodeType === 1 ? node : node.parentElement))))).observe({ type: 'layout-shift', buffered: true }); setTimeout(() => resolve(false), 300); })");
      check(!jumped, "the line at the end of the page jumps");
      if (!room) {
        const [end, cards, last] = await run("[document.querySelector('#version-end svg').getBoundingClientRect().left, parseFloat(getComputedStyle(document.querySelector('main')).paddingLeft), document.querySelector('main').getBoundingClientRect().bottom - document.getElementById('version-end').getBoundingClientRect().top]");
        check(Math.abs(end - cards) < 1, `the line at the end starts at ${end}, and the cards at ${cards}`);
        check(last <= 0.5, "the line at the end is not at the end");
        await click("#version-end");
        check(await run("document.getElementById('about-version').open") && /once a day/.test(await dialog()), "the line at the end does not open the dialog");
        await click("#about-version .close");
      }
      const places = () => run("JSON.stringify([...document.querySelectorAll('header > :not(#version, #version-hint, .spoken), nav a, main, main > *, #version-end')].map((n) => { const { x, y, width } = n.getBoundingClientRect(); return [n.id || n.tagName, x, y, width].join(' '); }))");
      const before = await places();
      await stage({ newer: NEWER });
      await until("document.getElementById('version').textContent === 'Update available'", "it does not say that there is an update");
      check(await run(seen), "the update cannot be seen");
      check(await places() === before, `something moves when there is an update: ${before} became ${await places()}`);
      check(await run("document.documentElement.scrollWidth <= innerWidth"), "wider than the window with an update");
      const bubble = "document.querySelector('#version-hint .bubble')";
      check(await run(`${bubble}.checkVisibility() && ${bubble}.innerText.startsWith("Version 0.4.0 is here")`), "the new version is not announced");
      check(await run(`{ const r = ${bubble}.getBoundingClientRect(); r.left >= 0 && r.right <= document.documentElement.clientWidth && r.top >= 0 && r.bottom <= innerHeight; }`), "what announces it is not in the window");
      await click("#version-hint .close");
      check(!(await run(`${bubble}.checkVisibility()`)) && await run(seen), "it cannot be closed, or takes the sign in the menu along");
      await stage({ newer: NEWER });
      await wait(400);
      check(!(await run(`${bubble}.checkVisibility()`)), "it comes back after it was closed");
      await run("localStorage.removeItem('new-version')");
      check(await run("Boolean(document.getElementById('version').dataset.tip)") === width <= 1060, "there should only be a tip where the words cannot be seen");
      const name = (await browser.send("Accessibility.getPartialAXTree", { objectId: (await browser.send("Runtime.evaluate", { expression: "document.getElementById('version')" })).result.objectId, fetchRelatives: false })).nodes[0].name?.value;
      check(name === "Update available", `its name is "${name}"`);
      if (width > 1060 && !wide) for (const words of ["Update not finished", "Updating to 10.10.10…"]) {
        const space = await run(`{ const n = document.querySelector("#version span"), before = n.textContent; n.textContent = ${JSON.stringify(words)}; const r = document.createRange(); r.selectNodeContents(n); const space = document.getElementById("status").getBoundingClientRect().left - r.getBoundingClientRect().right; n.textContent = before; space; }`);
        check(space >= 8, `"${words}" is ${space} px from what is being recorded`);
      }
      const dot = await run("{ const n = document.getElementById('version'), r = n.getBoundingClientRect(), s = document.getElementById('status').getBoundingClientRect(), b = getComputedStyle(n, '::before'); [r.left - s.left, r.right, b.borderRadius, b.backgroundColor]; }");
      check(dot[2] === "50%" && dot[3] === "rgb(37, 125, 224)" && dot[1] <= width, `the dot is ${dot}`);
      if (wide) {
        check(dot[0] === 0, "the version does not start where the status does");
        await click("#resize-menu");
        await wait(300);
        const [left, right, header] = await run("{ const r = document.getElementById('version').getBoundingClientRect(); [r.left + 14.5, r.right, document.querySelector('header').getBoundingClientRect().right]; }");
        check(left + 9 < header && right <= header, "the dot is not in the small menu");
        await click("#resize-menu");
      }
    }
  }
  await browser.send("Page.removeScriptToEvaluateOnNewDocument", slow);
  await browser.show(1600, 1000, "dark");

  where = "the version on this computer";
  await begin("/", "#totals dd", { newer: NEWER.slice(1) });
  await until("document.querySelector('#version-hint .bubble').checkVisibility()", "the new version is not announced");
  await click("#version-hint .close");
  await begin("/", "#totals dd", { newer: NEWER.slice(1) });
  await wait(400);
  check(!(await shown("#version-hint .bubble")), "it comes back on the next page");
  await stage({ newer: NEWER });
  await until("document.querySelector('#version-hint .bubble').checkVisibility()", "the version after that is not announced");
  const inSight = () => run("document.querySelector('#version-hint .bubble').checkVisibility({ visibilityProperty: true })");
  await run("document.getElementById('status').dataset.state = 'stopped'");
  check(!(await inSight()), "it covers that nothing is being recorded");
  await run("document.getElementById('status').dataset.state = 'recording'");
  check(await inSight(), "it does not come back when the recording is fine again");
  await click("#version-hint .see");
  check(await run("document.getElementById('about-version').open") && !(await shown("#version-hint .bubble")), "it does not open the dialog");
  await click("#about-version .close");
  await click("#version");
  const all = await dialog();
  check(/^Version 0\.2\.0\n[\s\S]*What is new\n+0\.4\.0\s+19 January 2027[\s\S]*second[\s\S]*0\.3\.0\s+3 January 2027[\s\S]*Recording pauses for a moment\.\s+Update now\s+You can also run this in a terminal:/.test(all), `it says ${all}`);
  check(all.includes("<b id=injected>bold</b>") && all.includes("<img src=x onerror=alert(1)> first") && !(await run("document.querySelector('#injected, #version-news img')")), "notes are not shown as text");
  check(await run("document.querySelectorAll('#version-news li').length") === 2, "lines that start with a dash are not a list");
  check(await run("document.querySelector('#version-command code').textContent") === "~/.ecoflow-insights/app/bin/ecoflow-insights update", "the command is wrong");
  await run("Object.defineProperty(navigator.clipboard, 'writeText', { value: async (text) => { window.copied = text; } })"); // not what someone has copied on this computer
  await click("#version-command button");
  check(await run("window.copied") === "~/.ecoflow-insights/app/bin/ecoflow-insights update" && await text("#version-command button") === "Copied", "the command is not copied");
  for (const on of [false, true]) {
    await click("#version-daily input");
    await until(`fetch("/api/version").then((r) => r.json()).then((now) => now.on === ${on})`, "the tick is not saved");
    await wait(300);
    check(await run("document.querySelector('#version-daily input').checked") === on, "the tick goes back");
  }
  await stage({ busy: "backup" });
  await until("document.querySelector('#version-how .primary').disabled", "it can be updated during a backup");
  check(/A backup is running/.test(await dialog()), "it does not say why it cannot be updated");
  await stage({ busy: null, refuses: "An update is running already." });
  await until("!document.querySelector('#version-how .primary').disabled", "it cannot be updated after a backup");
  await click("#version-how .primary");
  await until("/An update is running already/.test(document.getElementById('about-version').innerText)", "it does not say why it was refused");
  check(await shown("#version-how .primary"), "there is no second try after it was refused");

  // An update: the service goes away, and comes back as the new version before the update is over
  const outline = () => run("{ const { y, height } = document.getElementById('about-version').getBoundingClientRect(); [y, height].join(); }");
  await stage({});
  await click("#about-version .close");
  await click("#version");
  const size = await outline();
  await click("#version-how .primary");
  const progress = /Updating to 0\.4\.0…/;
  check(progress.test(await dialog()) && !(await shown("#version-how .primary")) && progress.test(await text("#version")), "it does not say that it is updating");
  check(await outline() === size, "the dialog moves when an update begins");
  await stage({ away: true });
  await wait(500);
  check(progress.test(await dialog()), "it gives up too early");
  await stage({ version: "0.4.0", newer: [] });
  await wait(500);
  check(progress.test(await dialog()) && await run("window.before"), "it does not wait until the update is over");
  check(/What is new/.test(await dialog()), "the notes go away while it waits for the rest");
  await stage({ updating: false });
  await until("!window.before && document.getElementById('version').textContent === 'Version 0.4.0'", "the page is not loaded again after the update");

  for (const [name, answer, says] of [["an update for the terminal", { result: { version: "0.4.0", code: 75, at: 1 } }, /This update has to be done in the terminal\.\s+Run this in a terminal on this computer:\s+~\/\.eco/],
    ["a failed update", { result: { version: "0.4.0", code: 1, at: 1, text: "There is no internet connection." } }, /The update did not finish\.\s+There is no internet connection\.\s+Update now\s+You can also run this in a terminal:\s+~\/\.eco/],
    ["a service that stays away", { away: true, updating: true }, /The dashboard did not come back\.\s+Run this in a terminal on this computer:\s+~\/\.eco/]]) {
    where = name;
    await begin("/backups.html", "#plan label", { newer: NEWER });
    await click("#version");
    const size = await outline();
    await click("#version-how .primary");
    await stage({ updating: false, ...answer });
    await until(`!/Updating/.test(document.getElementById("version").textContent)`, "it never ends");
    check(says.test(await dialog()), `it says ${await dialog()}`);
    check((await shown("#version-how .primary")) === (name === "a failed update"), "the button should only be there if trying again can help");
    check(await outline() === size, `the dialog moves from ${size} to ${await outline()}`);
    check(await run("window.before"), "the page is loaded again");
  }
  await stage({ version: "0.4.0", newer: [], updating: false }); // it does come back, after all
  await until("!window.before", "a page that gave up does not go on when the service is back");

  where = "another version by itself";
  await begin("/", "#totals dd", {});
  await click("[data-about=about-battery]");
  await stage({ version: "0.3.0" });
  await wait(700);
  check(await run("window.before"), "the dashboard is loaded again while a dialog is open");
  await run("document.querySelector('#about-battery .close').click()");
  await until("!window.before && document.getElementById('version').textContent === 'Version 0.3.0'", "the dashboard is not loaded again");
  await begin("/prices.html", "#form", {});
  await stage({ version: "0.3.0" });
  await until("document.getElementById('version').textContent === 'Version 0.3.0'", "the prices do not notice another version");
  check(await run("window.before"), "the prices are loaded again while someone may be typing");

  where = "an update that runs when the page opens";
  await begin("/prices.html", "#form", { newer: NEWER, updating: true });
  await until("document.getElementById('version').textContent === 'Updating to 0.4.0…'", "it does not say so");

  where = "the version on another device";
  const { identifier } = await browser.send("Page.addScriptToEvaluateOnNewDocument", { source: "Object.defineProperty(Navigator.prototype, 'clipboard', { value: undefined });" }); // as on http://192.168.x.x
  await begin("/", "#totals dd", { newer: NEWER, view_only: "attic" });
  await click("#version");
  check(/To update, run this in a terminal on attic, or with ssh:\s+~\/\.eco/.test(await dialog()), `it says ${await dialog()}`);
  check(!(await shown("#version-how .primary")) && !(await shown("#version-command button")), "there is a button that does nothing");
  check(await run("document.querySelector('#version-daily input').disabled"), "the tick can be changed");
  await browser.send("Page.removeScriptToEvaluateOnNewDocument", { identifier });

  where = "a version started by hand";
  await begin("/", "#totals dd", { installed: false, checked_at: null });
  await click("#version");
  check(/^Version 0\.2\.0\s+×?\s*This one was started by hand, so it does not look for new versions\.$/.test(await dialog()), `it says ${await dialog()}`);
  where = "the newest version";
  await begin("/", "#totals dd", { current: { version: "0.2.0", date: "2027-01-02", notes: "What it brought" } });
  await click("#version");
  check(/This is the newest version\.\s+Last checked today at \d\d:\d\d\.\s+What is new in this version\s+2 January 2027\s+What it brought/.test(await dialog()), `it says ${await dialog()}`);
  await stage(quiet);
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
  await versions();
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
