// Writes down everything the pages say about one situation, for test_page.py to compare with what they should say.
// node texts.mjs CHROME URL NOW: the page thinks that it is NOW, in seconds.
import { openChrome, visible } from "./chrome.mjs";

const [, , chrome, url, now] = process.argv;
const wrong = [];
const browser = await openChrome(chrome, (text) => wrong.push(`COMPLAINT: ${text}`));
const { run, until, send } = browser;
const said = [];
const part = async (title, code) => said.push(`== ${title}`, String(await run(code)).replaceAll(String.fromCharCode(160), " ").replace(/[ \t]+\n/g, "\n").replace(/\n{2,}/g, "\n").trim());
const text = (query) => `document.querySelector(${JSON.stringify(query)}).innerText`;
// Each colour with what it stands for
const colours = (query) => `[...document.querySelectorAll(${JSON.stringify(query)} + " [data-key]")].filter((n) => n.checkVisibility({ visibilityProperty: true })).map((n) => n.textContent.trim() + ": " + n.style.getPropertyValue("--key")).join("\\n")`;
// The figures in each chart: how many, and their sum
const series = `[...document.querySelectorAll("[_echarts_instance_]")].filter((n) => n.checkVisibility({ visibilityProperty: true })).map((n) => {
  const value = (item) => (typeof item === "number" ? item : Array.isArray(item) ? value(item.at(-1)) : item && typeof item === "object" ? value(item.value ?? null) : null);
  const sum = (list) => { const known = list.map(value).filter((v) => v != null); return known.length + " values, " + Number(known.reduce((a, b) => a + b, 0).toPrecision(5)); };
  return (n.closest("[id]").id) + ": " + echarts.getInstanceByDom(n).getOption().series.map((s) => s.type + " " + sum(s.links ?? s.edges ?? s.data ?? [])).join("; ");
}).join("\\n")`;
// What the charts say about single moments, as with the keyboard
const moments = `[...document.querySelectorAll("#sources, #soc, #sources-days, #soc-days, #flow")].filter((n) => n.checkVisibility({ visibilityProperty: true })).map((n) => {
  const found = [];
  n.focus();
  for (let i = 0; i < 5; i++) { n.dispatchEvent(new KeyboardEvent("keydown", { key: "ArrowLeft" })); found.push(n.querySelector(".spoken")?.textContent); }
  n.blur();
  return n.id + ": " + [...new Set(found)].join(" / ");
}).join("\\n")`;
const click = async (query) => {
  await run(`document.querySelector(${JSON.stringify(query)}).click()`);
  if (!(await until("!document.querySelector('.loading')"))) wrong.push(`COMPLAINT: ${query} does not load`);
};
const open = async (path, ready) => {
  await send("Page.navigate", { url: url + path });
  if (!(await until(`document.readyState === "complete" && ${ready}`))) wrong.push(`COMPLAINT: ${path} does not open`);
  // The pop-ups of the charts go away by themselves, but when is not certain
  await run("{ const s = new CSSStyleSheet(); s.replaceSync('.tooltip { display: none !important; }'); document.adoptedStyleSheets = [s]; }");
};

try {
  await browser.show(1600, 1000, "light");
  await send("Emulation.setTimezoneOverride", { timezoneId: "Europe/London" });
  await send("Page.addScriptToEvaluateOnNewDocument", { source: `{ const Real = Date; const NOW = ${now}000;
    globalThis.Date = class extends Real { constructor(...parts) { if (parts.length) super(...parts); else super(NOW); } static now() { return NOW; } }; }` });

  await open("/", visible("#totals dd"));
  await part("status", text("#status"));
  await part("problem", `document.getElementById("problem").hidden ? "" : ${text("#problem")}`);
  await part("right now", text("#now"));
  await part("colours", colours("#now"));
  await part("clock", "[document.querySelector('#clock .hand').getAttribute('d'), ...[...document.querySelectorAll('#clock .arc')].map((n) => n.style.getPropertyValue('--key') + ' ' + n.getAttribute('d'))].join('\\n')");
  const money = await run(visible("#unit"));
  for (const [period, button] of [["today", '[data-span="1"]'], ["the day before", "#history .previous"], ["7 days", '[data-span="7"]'], ["all", '[data-span="0"]']]) {
    await click(button);
    for (const show of money ? ["energy", "money"] : ["energy"]) {
      if (money) await click(`[data-show="${show}"]`);
      for (const view of ["charts", "flow", "table"]) {
        await click(`[data-view="${view}"]`);
        await part(`${period}, ${show}, ${view}`, view === "charts" ? `[${text("#history")}, ${colours("#history")}, ${series}, ${moments}].join("\\n")`
          : view === "flow" ? `[${text("#history figure.instead")}, ${series}, ${moments}].join("\\n")` : text("#table"));
      }
    }
  }

  await open("/prices.html", `["choose", "shown", "form"].some((id) => document.getElementById(id).checkVisibility())`);
  await part("prices", `[...document.querySelectorAll("main :is(h2, .period-of-use, legend, label, .strip, button, #shown :is(h3, p, dt, dd))")].filter((n) => n.checkVisibility({ visibilityProperty: true })).map((n) => {
    const field = n.matches("label") && n.querySelector("input, select");
    if (!field) return n.getAttribute("aria-label") ?? n.innerText;
    return n.innerText.split("\\n")[0] + ": " + (field.type === "checkbox" ? field.checked : field.value);
  }).join("\\n")`);

  await open("/payback.html", `["no-prices", "nothing", "cost", "found"].some((id) => document.getElementById(id).checkVisibility())`);
  await part("payback", `[document.querySelector("main").innerText, ${series}].join("\\n")`);

  await open("/backups.html", visible("#plan label"));
  await part("backups", `[document.getElementById("problem").innerText, ${text("#page")}, "Chosen: " + document.querySelector("#plan :checked").value,
    ...[...document.querySelectorAll(".bar i")].filter((n) => n.checkVisibility({ visibilityProperty: true })).map((n) => n.className + " " + Number(parseFloat(n.style.width).toPrecision(4)) + "%")].join("\\n")`);
} catch (error) {
  wrong.push(`COMPLAINT: ${error.message}`);
} finally {
  await browser.close();
}
console.log([...wrong, ...said].join("\n"));
