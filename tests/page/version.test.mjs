import assert from "node:assert/strict";
import test from "node:test";
import { useTimezone } from "../../src/ecoflow_insights/static/time.js";
import { announced, moment, pause, pieces, reloads, stateOf, texts, WAITS } from "../../src/ecoflow_insights/static/version.js";

useTimezone("Europe/London");
const NOW = Date.parse("2027-01-03T14:05:00Z") / 1000;
const NEWER = [{ version: "0.10.0", date: "2027-01-03", notes: "B" }, { version: "0.3.0", date: "2027-01-02", notes: "A" }];
const quiet = { version: "0.2.0", on: true, installed: true, checked_at: NOW, newer: [], current: null, updating: false, busy: null, result: null, command: "update", view_only: null };
const answer = (changes) => ({ ...quiet, ...changes });
const said = (changes, { away, target = null } = {}) => texts(stateOf(answer(changes), away), answer(changes), { target, now: NOW });

test("what the service says decides what there is to tell", () => {
  const failed = { version: "0.3.0", code: 1, at: NOW };
  for (const [state, changes, away] of [["newest", {}], ["newer", { newer: NEWER }], ["updating", { newer: NEWER, updating: true }],
    ["terminal", { newer: NEWER, result: { ...failed, version: NEWER[0].version, code: 75 } }], ["terminal", { result: { ...failed, code: 75 } }],
    ["newer", { newer: NEWER, result: { ...failed, version: "0.2.5", code: 75 } }], // the one that came after it may not need the terminal
    ["failed", { newer: NEWER, result: failed }],
    ["failed", { version: "0.3.0", result: failed }], // the new version runs, but its recorder may not
    ["updating", { updating: true, result: failed }], ["by-hand", { installed: false }], ["by-hand", { installed: false, updating: true, newer: NEWER, result: failed }],
    ["updating", { updating: true }, WAITS.patience - 1], ["gone", { updating: true }, WAITS.patience],
    ["newer", { newer: NEWER }, WAITS.patience]]) assert.equal(stateOf(answer(changes), away), state);
});

test("it asks more often while something happens", () => {
  assert.equal(pause("updating", { away: 5, soon: true }), 2000);
  assert.equal(pause("gone", { away: WAITS.patience }), WAITS.away);
  assert.equal(pause(null, { away: 1 }), WAITS.away); // there never was an answer
  assert.equal(pause("newer", { soon: true }), WAITS.soon);
  assert.equal(pause("newest"), 60000);
});

test("a page is only loaded again when nobody can be typing", () => {
  const now = answer({ version: "0.3.0" });
  const page = (changes) => reloads({ loaded: "0.2.0", answer: now, followed: false, dashboard: false, open: null, ...changes });
  assert.equal(page({ dashboard: true }), true);
  assert.equal(page({ dashboard: true, open: "other" }), false);
  assert.equal(page({ dashboard: true, open: "version" }), false); // someone is reading what is new
  assert.equal(page({}), false);
  assert.equal(page({ followed: true }), false); // the dialog was closed, and maybe to go on typing
  for (const dashboard of [true, false]) {
    assert.equal(page({ dashboard, open: "version", followed: true }), true);
    for (const answer of [{ ...now, updating: true }, { ...now, result: { code: 1 } }, quiet]) assert.equal(page({ dashboard, open: "version", followed: true, answer }), false);
  }
});

test("the menu says what there is", () => {
  assert.equal(said({}).line, "Version 0.2.0");
  assert.equal(said({}).quiet, true);
  assert.equal(said({ newer: NEWER }).line, "Update available");
  assert.match(said({ newer: NEWER }).tip, /^Version 0\.10\.0 is here/);
  assert.equal(said({ newer: NEWER, updating: true }).line, "Updating to 0.10.0…");
  assert.equal(said({ version: "0.10.0", updating: true }, { target: "0.10.0" }).line, "Updating to 0.10.0…"); // it runs, but the update is not over
  assert.equal(said({ updating: true }).line, "Updating…"); // started in a terminal, before the daily check knew of it
  assert.equal(said({ result: { code: 1 } }).bad, true);
});

test("only the computer itself gets a button, and not during a backup or after a result", () => {
  const own = said({ newer: NEWER });
  assert.deepEqual([own.update, own.waits, own.more, own.run], [true, false, "Recording pauses for a moment.", "You can also run this in a terminal:"]);
  const busy = said({ newer: NEWER, busy: "backup" });
  assert.deepEqual([busy.update, busy.waits, busy.more], [true, true, "A backup is running. You can update when it is done."]);
  assert.match(said({ newer: NEWER, busy: "restore" }).more, /being restored/);
  const other = said({ newer: NEWER, view_only: "attic" });
  assert.deepEqual([other.update, other.run], [undefined, "To update, run this in a terminal on attic, or with ssh:"]);
  const terminal = said({ newer: NEWER, result: { version: NEWER[0].version, code: 75 } });
  const again = said({ newer: NEWER, result: { code: 1, text: "GitHub is busy." } }); // the newest version may be the one that repairs it
  assert.deepEqual([again.update, again.waits, again.says, again.more, again.run], [true, false, "The update did not finish.", "GitHub is busy.", "You can also run this in a terminal:"]);
  const nothing = said({ result: { code: 1 } });
  assert.deepEqual([nothing.update, nothing.run], [undefined, "Run this in a terminal on this computer:"]);
  assert.deepEqual([terminal.update, terminal.says, terminal.run], [undefined, "This update has to be done in the terminal.", "Run this in a terminal on this computer:"]);
  const failed = said({ newer: NEWER, result: { code: 1, text: "There is no internet connection." }, view_only: "attic" });
  assert.deepEqual([failed.update, failed.says, failed.more, failed.run],
    [undefined, "The update did not finish.", "There is no internet connection.", "Run this in a terminal on attic, or with ssh:"]);
  const gone = said({ newer: NEWER, updating: true }, { away: WAITS.patience });
  assert.deepEqual([gone.says, gone.run], ["The dashboard did not come back.", "Run this in a terminal on this computer:"]);
  assert.equal(said({ newer: NEWER, updating: true }).run, undefined);
});

test("it only calls a version the newest if it looked", () => {
  assert.deepEqual([said({}).says, said({}).more], ["This is the newest version.", "Last checked today at 14:05."]);
  assert.equal(said({ checked_at: null }).says, "It is not known yet if there is a newer version.");
  assert.equal(said({ on: false, checked_at: null }).says, "It does not look for new versions.");
  assert.equal(said({ on: false }).more, "Last checked today at 14:05. This was the newest one then.");
  assert.match(said({ installed: false }).says, /started by hand/);
  assert.equal(moment(NOW - 86400, NOW), "yesterday at 14:05");
  assert.equal(moment(NOW - 6 * 86400, NOW), "on 28 December 2026 at 14:05");
});

test("notes become paragraphs and lists", () => {
  assert.deepEqual(pieces("Title\n\nOne line\nand the next.\r\n\r\n- first\n  goes on\n- second\n\n- third\nAfter it"), ["Title", "One line and the next.", ["first goes on", "second", "third"], "After it"]);
  assert.deepEqual(pieces("Sentence:\n- one\n-5 degrees"), ["Sentence:", ["one"], "-5 degrees"]);
  assert.deepEqual(pieces("<b>bold</b>"), ["<b>bold</b>"]);
  assert.deepEqual(pieces(""), []);
});

test("a new version is announced once, and the next one again", () => {
  const answer = { newer: NEWER }, [{ version }] = NEWER;
  assert.equal(announced("newer", answer, null), version);
  assert.equal(announced("newer", answer, version), null);
  assert.equal(announced("newer", answer, "0.2.5"), version); // that was for the one before
  for (const state of ["newest", "updating", "terminal", "failed", "gone", "by-hand"]) assert.equal(announced(state, answer, null), null);
});
