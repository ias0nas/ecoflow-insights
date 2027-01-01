import assert from "node:assert/strict";
import test from "node:test";
import { Hint, suggestion, unseen } from "../../src/ecoflow_insights/static/hint.js";

const ALL = ["energy", "money"].flatMap((show) => ["charts", "flow", "table"].map((view) => `${show} ${view}`));

test("every combination of the buttons counts", () => {
  assert.deepEqual(unseen([], true).map(([name]) => name).sort(), [...ALL].sort());
  assert.equal(unseen([], false).length, 3); // without prices there is no cost
  assert.match(suggestion(["energy charts"], true).lines[1], /cost with the flow/);
  assert.equal(suggestion(ALL.filter((name) => name !== "energy table"), true).name, "energy table");
  assert.doesNotMatch(suggestion(["energy charts"], false).lines.join(), /cost/);
  assert.equal(suggestion(ALL, true), null);
  assert.equal(suggestion(["energy charts", "energy flow", "energy table"], false), null);
});

// As much of a browser as it needs. stored: what the browser remembers, or null if it does not allow that.
function browser(stored = {}) {
  const place = { left: 0, right: 300, bottom: 30, top: 0, width: 300 };
  const part = () => ({ textContent: "", getBoundingClientRect: () => place, querySelectorAll: () => [], addEventListener(_, act) { this.act = act; }, focus() {} });
  const lines = [part(), part()], button = part();
  globalThis.ResizeObserver = class { observe() {} };
  globalThis.document = { activeElement: null };
  globalThis.addEventListener = (kind, act) => { globalThis.otherTab = act; };
  const refuse = () => { throw new Error("not allowed"); };
  globalThis.localStorage = stored ? { getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; } } : { getItem: refuse, setItem: refuse };
  const box = { hidden: true };
  const node = { ...part(), firstElementChild: box, offsetWidth: 200, parentElement: part(), contains: () => false, style: { setProperty() {} },
    querySelector: () => button, querySelectorAll: () => lines };
  const open = () => { box.hidden = true; return new Hint(node, [part(), part()]); }; // the page is opened again
  return { node: box, lines, button, open, stored };
}
const WEEK = { money: true, cost: true, days: 7 };

test("the hint comes after a week, and never again once it was closed", () => {
  const { node, lines, button, open } = browser();
  open().update("energy charts", { ...WEEK, days: 6 });
  assert.equal(node.hidden, true);
  const hint = open();
  hint.update("energy charts", WEEK);
  assert.equal(node.hidden, false);
  assert.match(lines[0].textContent, /combine/);
  hint.update("energy charts", WEEK); // the page refreshes by itself
  assert.equal(node.hidden, false);
  button.act();
  assert.equal(node.hidden, true);
  for (const name of ["energy charts", "energy flow"]) { open().update(name, WEEK); assert.equal(node.hidden, true); }
});

test("it stays until what it suggests was seen, which can take two clicks", () => {
  const { node, open } = browser();
  const hint = open();
  hint.update("energy charts", WEEK);
  for (const name of ["money charts", "energy flow"]) { hint.update(name, WEEK); assert.equal(node.hidden, false); }
  hint.update("money flow", WEEK);
  assert.equal(node.hidden, true);
  open().update("energy charts", WEEK);
  assert.equal(node.hidden, true);
});

test("whoever has seen everything, or cannot be remembered, gets none", () => {
  const { node, open } = browser();
  const early = open();
  for (const name of ALL) early.update(name, { ...WEEK, days: 2 });
  open().update("energy charts", WEEK);
  assert.equal(node.hidden, true);
  for (const stored of [null, { views: "no json" }]) {
    const other = browser(stored);
    other.open().update("energy charts", WEEK);
    assert.equal(other.node.hidden, true);
  }
});

test("the flow of the cost is not forgotten in a time without prices", () => {
  const { node, lines, open } = browser();
  const hint = open();
  const unpriced = { ...WEEK, cost: false };
  hint.update("energy charts", WEEK);
  for (const name of ["energy charts", "energy flow"]) { hint.update(name, unpriced); assert.equal(node.hidden, true); } // not now
  hint.update("energy flow", WEEK);
  assert.equal(node.hidden, false);
  assert.match(lines[1].textContent, /cost with the flow/);
  hint.update("money flow", WEEK);
  assert.equal(node.hidden, true);
  const other = browser();
  const late = other.open(); // opened in such a time
  for (const name of ["energy charts", "energy flow"]) late.update(name, unpriced);
  late.update("energy charts", WEEK);
  assert.equal(other.node.hidden, false);
});

test("what another version wrote does no harm", () => {
  for (const views of ['{"seen":null}', '{"seen":"energy flow"}', "null", "5", "[]", "{}"]) {
    const { node, open } = browser({ views });
    open().update("energy charts", WEEK);
    assert.equal(node.hidden, false);
  }
});

test("closed in another tab, it closes here too", () => {
  const { node, open, stored } = browser();
  open().update("energy charts", WEEK);
  stored.views = JSON.stringify({ seen: [], done: true });
  globalThis.otherTab({ key: "views" });
  assert.equal(node.hidden, true);
});
