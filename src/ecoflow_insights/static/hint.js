// A hint about the small buttons above the charts, for whoever has not seen everything they can show together. It comes once.
import { $, setText } from "./common.js";

const KEY = "views"; // in this browser: what was seen, and whether the hint is done with
const NARROWEST = 220; // pixels
const WEEK = 7; // days of recording. Before that there is little to see in most of them

// What to show and how, and why it is worth a look. The first one that was not seen yet is suggested, so those that are easily
// missed come first.
const COMBINATIONS = [
  ["money flow", "Try cost with the flow, to see what you paid for."],
  ["energy flow", "Try energy with the flow, to see where it came from and went."],
  ["money charts", "Try cost over time, to see when it was expensive."],
  ["money table", "Try cost with the table, for the exact amounts."],
  ["energy table", "Try energy with the table, for the exact figures."],
  ["energy charts", "Try energy over time, to see when you used it."],
];

// What was not seen yet. money: whether there are prices, and so a cost to show.
export const unseen = (seen, money) => COMBINATIONS.filter(([name]) => (money || !name.startsWith("money")) && !seen.includes(name));

// What to suggest: { name, lines }, or null if there is nothing left
export function suggestion(seen, money) {
  const [next] = unseen(seen, money);
  const all = money ? "You can combine these buttons: energy or cost, and each of them over time, as a flow or as a table."
    : "These buttons show the same over time, as a flow or as a table.";
  return next ? { name: next[0], lines: [all, next[1]] } : null;
}

function read() {
  try {
    const { seen, done } = JSON.parse(localStorage.getItem(KEY)) ?? {};
    return { seen: Array.isArray(seen) ? seen : [], done: done === true }; // another version could have written something else
  } catch {
    return null;
  }
}

// False if the browser does not allow it
function write(known) {
  try {
    localStorage.setItem(KEY, JSON.stringify(known));
    return true;
  } catch {
    return false;
  }
}

export class Hint {
  // beside: the buttons it is about, in a title that it is placed in. open: what it suggests, while it is there.
  constructor(node, beside) {
    Object.assign(this, { node, beside, box: node.firstElementChild, open: null });
    this.button = node.querySelector("button");
    this.button.addEventListener("click", () => this.finish());
    node.addEventListener("keydown", (event) => { if (event.key === "Escape") this.finish(); });
    new ResizeObserver(() => this.place()).observe(node.parentElement);
    addEventListener("storage", ({ key }) => { if (key === KEY && read()?.done) this.close(); }); // closed in another tab
  }

  // name: what is shown now, such as "energy flow". money: whether there are prices. cost: whether there are for the time shown.
  // days: how many were recorded.
  update(name, { money, cost, days }) {
    const known = read();
    if (!known || known.done) return this.close();
    if (!known.seen.includes(name)) known.seen.push(name);
    if (this.open && known.seen.includes(this.open)) known.done = true; // that can take two clicks, and it stays until then
    const next = !known.done && days >= WEEK && suggestion(known.seen, money || this.open?.startsWith("money"));
    // If it cannot be remembered that it was closed, it would come back every time
    if (!write(known) || !next) return this.close();
    next.lines.forEach((line, i) => setText(this.node.querySelectorAll("p")[i], line));
    this.open = next.name;
    this.box.hidden = next.name.startsWith("money") && !cost; // it waits for a time with a cost to show
    this.place();
  }

  finish() {
    write({ seen: read()?.seen ?? [], done: true });
    const focused = this.node.contains(document.activeElement);
    this.close();
    if (focused) this.beside.at(-1).querySelector("button").focus({ preventScroll: true }); // the button that was used is gone
  }

  close() {
    this.open = null;
    this.box.hidden = true;
    this.node.style.left = ""; // or it could be beside the page when the window gets narrower
  }

  // Below the buttons, with its arrow at the middle of them, and not over the buttons for the days
  place() {
    if (this.box.hidden) return;
    const title = this.node.parentElement.getBoundingClientRect();
    const shown = this.beside.filter((group) => !group.hidden).map((group) => group.getBoundingClientRect());
    const middle = (shown[0].left + shown.at(-1).right) / 2 - title.left;
    const top = shown.at(-1).bottom + 12;
    const days = [...this.node.parentElement.querySelectorAll(".dates button")].map((button) => button.getBoundingClientRect()).filter(({ width, bottom }) => width && bottom > top);
    const room = title.right - Math.max(...days.map(({ right }) => right)) - 8;
    const narrow = days.length && room >= NARROWEST;
    this.node.style.maxWidth = narrow ? `${room}px` : "";
    const last = title.width - this.node.offsetWidth; // as far to the right as it can be
    const left = Math.max(narrow ? last : 0, Math.min(middle - this.node.offsetWidth / 2, last));
    this.node.style.left = `${left}px`;
    this.node.style.top = `${top - title.top}px`;
    this.node.style.setProperty("--arrow", `${middle - left}px`);
  }
}

export const makeHint = () => new Hint($("hint"), [$("unit"), $("views")]);
