// What the menu says about the version, above the status: whether there is a newer one. And the dialog that gets it, which the line
// at the end of a page opens too.
import { $, dateText, request, setText, shift } from "./common.js";
import { clock, dayOf } from "./time.js";

const PATH = "/api/version";
const CLOSED = "new-version"; // in this browser: the version that was announced and closed
const BESIDE = globalThis.matchMedia?.("(min-width: 1400px)"); // whether the menu is beside the page, as in style.css
const TERMINAL = 75; // how install.sh ends if someone has to be there, for a password

// In milliseconds. change: for an answer to a change, as starting an update takes a while. patience: for how long the service may be
// away during an update.
export const WAITS = { updating: 2000, soon: 5000, away: 5000, otherwise: 60000, answer: 10000, change: 30000, patience: 120000 };

// ---- What is said. answer: the last one of the service. away: for how long there has been none since.
export function stateOf(answer, away = 0) {
  if (!answer.installed) return "by-hand";
  if (answer.updating) return away >= WAITS.patience ? "gone" : "updating";
  const { result, newer: [highest] } = answer;
  if (result && result.code !== TERMINAL) return "failed";
  if (result && (!highest || highest.version === result.version)) return "terminal";
  return highest ? "newer" : "newest"; // also after one that had to be done in the terminal, as this one may not
}

// How long until it asks again. soon: whether someone is reading the dialog, or the service has yet to look for the first time.
export const pause = (state, { away = 0, soon = false } = {}) =>
  (state === "updating" ? WAITS.updating : away ? WAITS.away : soon ? WAITS.soon : WAITS.otherwise);

// Whether to load the page again, now that another version answers than the one it came from. open: the dialog that is open, as
// "version" or "other". followed: whether the page showed the update. In front of the version nobody can be typing, but without
// it someone may be, on every page but the dashboard.
export function reloads({ loaded, answer, followed, dashboard, open }) {
  if (answer.version === loaded || answer.updating) return false;
  return open === "version" ? followed && !answer.result : dashboard && !open;
}

const WAITING = { backup: "A backup is running. You can update when it is done.", restore: "A backup is being restored. You can update when that is done." };
const longDay = (day) => dateText(day, { day: "numeric", month: "long", year: "numeric" });

// "today at 14:05", "yesterday at 14:05" or "on 28 December 2026 at 14:05"
export function moment(ts, now) {
  const day = dayOf(ts), today = dayOf(now);
  return `${day === today ? "today" : day === shift(today, -1) ? "yesterday" : `on ${longDay(day)}`} at ${clock(ts)}`;
}

function newest({ on, checked_at: checked }, now) {
  if (!checked) return on ? ["It is not known yet if there is a newer version."] : ["It does not look for new versions."];
  return on ? ["This is the newest version.", `Last checked ${moment(checked, now)}.`] : ["It does not look for new versions.", `Last checked ${moment(checked, now)}. This was the newest one then.`];
}

// Everything that depends on the state. line: what the menu says, and tip: what that means. says and more: the outcome, and what goes
// with it. run: what comes before the command, if that is shown. update: whether there is a button. target: the version it becomes.
export function texts(state, answer, { target, now }) {
  const { version, newer, busy, result, view_only: computer } = answer;
  const number = target ?? newer[0]?.version;
  const run = `un this in a terminal on ${computer ? `${computer}, or with ssh` : "this computer"}:`;
  const quiet = { line: `Version ${version}`, quiet: true };
  switch (state) {
    case "by-hand": return { ...quiet, says: "This one was started by hand, so it does not look for new versions.", tip: "This one was started by hand, so it does not look for new versions." };
    case "newest": {
      const [says, more] = newest(answer, now);
      return { ...quiet, says, more, tip: says };
    }
    case "newer": return { line: "Update available", tip: `Version ${number} is here. Click to see what is new.`,
      ...(computer ? { run: `To update, r${run}` } : { update: true, waits: Boolean(busy), more: WAITING[busy] ?? "Recording pauses for a moment.", run: "You can also run this in a terminal:" }) };
    case "updating": return { line: number ? `Updating to ${number}…` : "Updating…", tip: "Recording pauses for a moment.",
      says: number ? `Updating to ${number}…` : "Updating…", more: "Recording pauses for a moment. This can take a few minutes." };
    case "terminal": return { line: "Update available", tip: "This update has to be done in the terminal.", says: "This update has to be done in the terminal.", run: `R${run}` };
    case "failed": return { line: "Update not finished", bad: true, tip: "Click to see what to do.", says: "The update did not finish.",
      more: WAITING[busy] ?? result.text, run: `R${run}`, ...(newer.length && !computer && { update: true, waits: Boolean(busy), run: "You can also run this in a terminal:" }) };
    case "gone": return { line: "Update not finished", bad: true, tip: "The dashboard did not come back.", says: "The dashboard did not come back.", run: `R${run}` };
  }
}

// The version to announce, or null. closed: the one for which that was closed already.
export const announced = (state, { newer }, closed) => (state === "newer" && newer[0].version !== closed ? newer[0].version : null);

// The notes of a version in pieces: a text for each paragraph, and a list of texts for lines that start with "- "
export function pieces(notes) {
  const found = [];
  let open = null; // what the next line goes on with: [the list it is in, its place there]
  for (const line of notes.split(/\r?\n/)) {
    const text = line.trim();
    const item = /^\s*- +(.*)/.exec(line);
    if (!text) open = null;
    else if (item) {
      if (!Array.isArray(found.at(-1))) found.push([]);
      open = [found.at(-1), found.at(-1).push(item[1].trim()) - 1];
    } else if (open && (open[0] === found || /^\s/.test(line))) open[0][open[1]] += ` ${text}`;
    else open = [found, found.push(text) - 1];
  }
  return found;
}

// ---- The page
const make = (tag, properties = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
};
function show(node, text) {
  node.hidden = !text;
  setText(node, text ?? "");
}

class Version {
  constructor(button, end, dashboard) {
    Object.assign(this, { button, end, dashboard, answer: null, loaded: null, target: null, followed: false, starting: false, since: null, complaint: null, asked: 0 });
    this.build();
    for (const opener of [button, end]) {
      opener.addEventListener("click", () => this.open());
    }
    // Its content fills the dialog, so a click on the dialog itself is next to it
    this.dialog.addEventListener("click", (event) => { if (event.target === this.dialog || event.target.closest(".close")) this.dialog.close(); });
    document.addEventListener("close", () => this.reload(), true); // of any dialog: it may have been in the way
    for (const event of ["pointerover", "focusin"]) button.addEventListener(event, () => this.answer && this.explain()); // just before tips.js looks at it
    addEventListener("service-back", () => this.ask());
    addEventListener("storage", ({ key }) => { if (key === CLOSED && this.answer) this.announce(); }); // closed in another tab
    new ResizeObserver(() => this.place()).observe(button.parentElement);
  }

  open() {
    this.complaint = null;
    this.close();
    this.draw();
    this.dialog.showModal();
    this.news.scrollTop = 0;
    this.how.style.minHeight = "";
    this.ask();
  }

  // ---- The bubble that says once that there is a new version
  announce() {
    let version = null;
    try {
      version = announced(this.state, this.answer, localStorage.getItem(CLOSED));
    } catch {} // if it cannot be remembered that it was closed, it would come back every time
    if (version) setText(this.bubble.firstElementChild, `Version ${version} is here`);
    this.bubble.hidden = !version;
    this.place();
  }

  close() {
    try {
      const [highest] = this.answer?.newer ?? [];
      if (highest) localStorage.setItem(CLOSED, highest.version);
    } catch {}
    const focused = this.bubble.contains(document.activeElement);
    this.bubble.hidden = true;
    if (focused) this.button.focus();
  }

  // Beside the menu, or below the bar, with the arrow at the icon
  place() {
    if (this.bubble.hidden) return;
    const { hint, button } = this;
    const menu = button.parentElement.getBoundingClientRect(), at = button.getBoundingClientRect();
    const beside = BESIDE.matches;
    hint.dataset.side = beside ? "left" : "top";
    const { offsetWidth: width, offsetHeight: height } = hint;
    const middle = beside ? (at.top + at.bottom) / 2 - menu.top : at.left - menu.left + (at.width > 30 ? 19 : at.width / 2);
    const start = beside ? Math.min(middle - height / 2, menu.height - height - 8) : Math.max(8, Math.min(middle - width / 2, menu.width - width - 8));
    hint.style.left = `${beside ? menu.width + 8 : start}px`;
    hint.style.top = `${beside ? start : at.bottom - menu.top + 10}px`;
    hint.style.setProperty("--arrow", `${Math.min(middle - start, (beside ? height : width) - 18)}px`); // not on a round corner
  }

  build() {
    const note = () => make("p", { className: "note" });
    const see = make("button", { className: "see", textContent: "See what is new" });
    const gone = make("button", { className: "close icon", textContent: "×" });
    gone.setAttribute("aria-label", "Close");
    see.addEventListener("click", () => this.open());
    gone.addEventListener("click", () => this.close());
    this.bubble = make("div", { className: "bubble", hidden: true }, make("p"), see, gone);
    this.hint = make("div", { id: "version-hint" }, this.bubble);
    this.hint.setAttribute("role", "status");
    this.hint.addEventListener("keydown", (event) => { if (event.key === "Escape") this.close(); });
    this.button.parentElement.append(this.hint);
    this.title = make("h2", { id: "about-version-title" });
    this.says = make("p");
    this.more = note();
    this.news = make("div", { id: "version-news", tabIndex: 0 });
    this.news.setAttribute("role", "region");
    this.news.setAttribute("aria-label", "What is new");
    this.told = make("div", { tabIndex: -1 }, this.says, this.more);
    this.told.setAttribute("role", "status");
    this.update = make("button", { className: "primary", textContent: "Update now" });
    this.run = note();
    this.command = make("code");
    this.copy = make("button", { className: "text", textContent: "Copy", hidden: !navigator.clipboard });
    this.terminal = make("div", { id: "version-command" }, this.run, make("div", {}, this.command, this.copy));
    this.outcome = make("div", {}, this.told, this.update);
    this.how = make("div", { id: "version-how" }, this.outcome, this.terminal);
    this.daily = make("input", { type: "checkbox", className: "switch", autocomplete: "off" });
    this.daily.setAttribute("role", "switch");
    this.privacy = note();
    this.looks = make("div", { id: "version-daily" }, make("label", {}, "Look for a new version once a day", this.daily), this.privacy);
    const close = make("button", { className: "close icon", textContent: "×" });
    close.setAttribute("aria-label", "Close");
    this.dialog = document.body.appendChild(make("dialog", { id: "about-version" }, make("div", {}, this.title, close, this.news, this.how, this.looks)));
    this.dialog.setAttribute("aria-labelledby", this.title.id);

    this.update.addEventListener("click", () => {
      this.starting = true;
      this.how.style.minHeight = `${this.how.offsetHeight}px`; // in a narrow window it is higher than it needs to be later
      this.draw();
      this.told.focus(); // the button is gone
      this.ask("/api/update", "POST");
    });
    this.daily.addEventListener("change", () => this.ask(PATH, "PUT", { on: this.daily.checked }));
    this.copy.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(this.command.textContent);
        setText(this.copy, "Copied");
        setTimeout(() => setText(this.copy, "Copy"), 2000);
      } catch {
        getSelection().selectAllChildren(this.command); // the browser may not allow it
      }
    });
  }

  // A tip only where the words cannot be seen: in a small menu, or if there is only room for the dot
  explain() {
    const { width, right } = this.button.lastElementChild.getBoundingClientRect();
    const seen = width && right <= this.button.parentElement.getBoundingClientRect().right;
    Object.assign(this.button.dataset, { tipTitle: this.line, tip: seen ? "" : this.tip });
  }

  get away() {
    return this.since ? Math.max(1, Date.now() - this.since) : 0;
  }

  get state() {
    return this.starting ? "updating" : stateOf(this.answer, this.away);
  }

  // Asks how it is, or for a change. Only the answer to the last question counts.
  async ask(path = PATH, method = "GET", body) {
    const turn = ++this.asked;
    clearTimeout(this.timer);
    let answer = null, error = null;
    try {
      answer = await request(path, { method, signal: AbortSignal.timeout(method === "GET" ? WAITS.answer : WAITS.change), ...(body && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }) });
    } catch (problem) {
      error = problem;
    }
    if (turn !== this.asked) return;
    this.starting = false;
    if (method !== "GET") this.complaint = error && { about: method, text: error.message };
    if (error?.status && method !== "GET") return this.ask(); // it said no, and maybe because something else has changed
    if (answer) {
      Object.assign(this, { answer, since: null, loaded: this.loaded ?? answer.version });
      if (answer.updating) Object.assign(this, { followed: true, target: this.target ?? answer.newer[0]?.version ?? null });
      if (this.reload()) return;
      if (!answer.updating) Object.assign(this, { followed: false, target: null });
    } else this.since ??= Date.now();
    if (this.answer) this.draw();
    this.timer = setTimeout(() => this.ask(), pause(this.answer && this.state, { away: this.away, soon: this.dialog.open || (this.answer?.installed && this.answer.on && !this.answer.checked_at) }));
  }

  reload() {
    const open = document.querySelector("dialog[open]");
    const { loaded, answer, followed, dashboard } = this;
    const now = answer && reloads({ loaded, answer, followed, dashboard, open: open && (open === this.dialog ? "version" : "other") });
    if (now) location.reload();
    return now;
  }

  // Only what is different changes, as someone may be selecting text
  draw() {
    const { answer, state, complaint } = this;
    const said = texts(state, answer, { target: this.target, now: Date.now() / 1000 });
    const { line, tip, quiet = false, bad = false } = said;
    setText(this.button.lastElementChild, line);
    this.button.toggleAttribute("data-quiet", quiet);
    this.button.toggleAttribute("data-bad", bad);
    Object.assign(this, { line, tip });
    this.explain();
    this.announce();

    for (const node of [this.title, this.end.lastElementChild]) setText(node, `Version ${answer.version}`);
    const refused = complaint?.about === "POST" && said.update && complaint.text;
    show(this.says, said.says);
    show(this.more, refused || said.more);
    this.more.toggleAttribute("data-bad", Boolean(refused));
    this.update.hidden = !said.update;
    this.update.disabled = Boolean(said.waits);
    this.outcome.hidden = !said.update && !said.says;
    this.terminal.hidden = !said.run;
    show(this.run, said.run);
    setText(this.command, answer.command);
    const first = quiet ? this.how : this.news; // what to do comes after the notes, and that there is nothing to do before them
    const second = quiet ? this.news : this.how;
    if (first.nextSibling !== second) second.before(first);
    this.how.toggleAttribute("data-keeps", !quiet && !answer.view_only);
    this.drawNews(state);

    this.looks.hidden = state === "by-hand";
    this.daily.checked = answer.on;
    this.daily.disabled = Boolean(answer.view_only);
    const kept = complaint?.about === "PUT";
    setText(this.privacy, kept ? complaint.text : "This asks GitHub, which sees your internet address but nothing about your home.");
    this.privacy.toggleAttribute("data-bad", kept);
  }

  drawNews(state) {
    const { newer, current } = this.answer;
    if (state === "updating" && !newer.length && this.drawn) return; // the new version runs already, and the page waits for the rest
    const list = state === "by-hand" ? [] : newer.length ? newer : current && state === "newest" ? [current] : [];
    const key = JSON.stringify([state === "newest", list]);
    if (key === this.drawn) return;
    this.drawn = key;
    this.news.hidden = !list.length;
    const date = (day) => make("span", { className: "note", textContent: longDay(day) });
    const notes = (text) => pieces(text).map((piece) => (Array.isArray(piece) ? make("ul", {}, ...piece.map((item) => make("li", { textContent: item }))) : make("p", { textContent: piece })));
    this.news.replaceChildren(...(newer.length ? [make("h3", { textContent: "What is new" }), ...list.map((one) => make("section", {}, make("h4", {}, one.version, date(one.date)), ...notes(one.notes)))]
      : list.map((one) => make("section", {}, make("h3", {}, "What is new in this version", date(one.date)), ...notes(one.notes)))));
  }
}

// dashboard: whether this page loads itself again when there is another version
export function watchVersion({ dashboard = false } = {}) {
  new Version($("version"), $("version-end"), dashboard).ask();
}
