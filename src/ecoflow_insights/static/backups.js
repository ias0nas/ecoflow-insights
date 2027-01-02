import { $, dateText, openExplanations, request, setText, showViewOnly, watchStatus } from "./common.js";
import { watchVersion } from "./version.js";

const NAMES = { maximum: "Maximum", balanced: "Balanced", minimal: "Minimal space" };
const KEPT = { day: "Daily", week: "Weekly", month: "Monthly", year: "Yearly" };
const PERIODS = { day: "Days", week: "Weeks", month: "Months", year: "Years" };
const LOOK = 30000, LOOK_BUSY = 700;

let shown = null; // what the page was last drawn from
let asked = 0; // only the answer to the last question counts
let timer;

const make = (tag, properties = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), properties);
  node.append(...children);
  return node;
};

function size(bytes) {
  const [unit, by] = bytes >= 999.5e6 ? ["GB", 1e9] : bytes >= 999.5e3 ? ["MB", 1e6] : ["KB", 1e3];
  const value = bytes / by;
  return `${value.toFixed(value < 9.95 && unit !== "KB" ? 1 : 0)} ${unit}`;
}

const date = (at) => new Date(at * 1000);
const time = (at) => date(at).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
function day(at) {
  const midnight = (d) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();
  const ago = Math.round((midnight(new Date()) - midnight(date(at))) / 86400000);
  if (ago === 0) return "Today";
  if (ago === 1) return "Yesterday";
  return date(at).toLocaleDateString("en-GB", { day: "numeric", month: "short", ...(date(at).getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" }) });
}
const moment = (at) => `${day(at)} ${time(at)}`;

// ---- Drawing. Lists are only made again if they changed.
function drawPlans(now) {
  if (!$("plan").querySelector("label")) {
    $("plan").querySelector(".plans").append(...now.plans.map(({ id, keeps }) => {
      const input = make("input", { type: "radio", name: "plan", value: id });
      input.addEventListener("change", () => act("/api/backup/plan", { plan: id }, "PUT"));
      const dots = Object.entries(keeps).map(([period, count]) => {
        const node = make("span", { className: "dots" }, ...(count ? Array.from({ length: count }, () => make("i")) : [count === null ? "Every year" : "–"]));
        if (count === null) node.prepend(make("i"));
        return node;
      });
      const label = make("label", {}, input, make("b", { textContent: NAMES[id] }), ...dots, make("span"));
      const words = Object.entries(keeps).filter(([, count]) => count !== 0).map(([period, count]) => (count === null ? "every year" : `${count} ${period}${count > 1 ? "s" : ""}`));
      input.setAttribute("aria-label", `${NAMES[id]}: ${words.join(", ")}`);
      return label;
    }));
  }
  for (const label of $("plan").querySelectorAll("label")) {
    const plan = now.plans.find(({ id }) => id === label.control.value);
    label.control.checked = plan.id === now.plan;
    label.control.disabled = Boolean(now.view_only);
    setText(label.lastElementChild, plan.later ? `about ${size(plan.later)}` : "–");
  }
}

// The dates that the chosen plan would have kept
function drawExample({ plan, plans }) {
  const { example } = plans.find(({ id }) => id === plan);
  const drawn = JSON.stringify([plan, example]);
  if ($("example").drawn === drawn) return;
  $("example").drawn = drawn;
  $("example").querySelector("h3").textContent = `An example with ${NAMES[plan]}`;
  $("example").querySelector("dl").replaceChildren(...Object.entries(PERIODS).flatMap(([period, name]) => {
    const days = example.filter(([, why]) => why === period);
    const year = period === "year" ? { year: "numeric" } : {};
    const dates = days.map(([day]) => make("span", { textContent: dateText(day, { day: "numeric", month: "short", ...year }) }));
    return days.length ? [make("dt", { textContent: name }), make("dd", {}, ...dates)] : [];
  }));
}

function drawList(now) {
  $("list").hidden = !now.connected;
  $("folder").hidden = !now.folder;
  if (now.folder) $("folder").href = `https://drive.google.com/drive/folders/${encodeURIComponent(now.folder)}`;
  $("list").querySelector(".scroll").hidden = !now.backups.length;
  $("none").hidden = now.backups.length > 0;
  setText($("none"), now.job ? "The first backup will be here in a moment." : "There are no backups yet.");
  const drawn = JSON.stringify([now.backups, day(Date.now() / 1000), new Date().getDate()]);
  if ($("list").drawn === drawn) return;
  $("list").drawn = drawn;
  $("list").querySelector("tbody").replaceChildren(...now.backups.map((backup) => {
    const button = make("button", { type: "button", className: "text", textContent: "Restore" });
    button.setAttribute("aria-label", `Restore the backup of ${moment(backup.at)}`);
    button.addEventListener("click", () => ask("Restore this backup?",
      `This adds the readings up to ${moment(backup.last)} that are missing here. Nothing is changed or removed, and recording goes on meanwhile.`,
      "Restore", () => act("/api/backup/restore", { id: backup.id })));
    const cells = [backup.earlier ? "Earlier recording" : backup.kept ? KEPT[backup.kept] : "Until the next backup",
      moment(backup.last), backup.readings.toLocaleString("en-GB"), size(backup.size)];
    const name = make("th", { textContent: moment(backup.at) });
    name.scope = "row";
    return make("tr", {}, name, ...cells.map((textContent) => make("td", { textContent })), make("td", {}, button));
  }));
}

function drawDrive(now) {
  const again = now.connected && now.error?.reconnect;
  $("without").hidden = now.connected;
  $("with").hidden = $("disconnect").hidden = !now.connected;
  $("run").hidden = !now.connected || again;
  $("connect").hidden = now.connected && !again;
  setText($("connect"), again ? "Connect again" : "Connect Google Drive");
  $("connect").disabled = !now.available;
  setText($("account"), now.account ?? "");
  setText($("last"), now.success_at ? moment(now.success_at) : "Not yet");
  setText($("next"), again ? "No new ones until you connect again." : "The next one is made at night, after 03:00.");
  $("space").hidden = now.taken == null;
  if (now.taken != null) {
    const others = Math.max(0, now.taken - now.used);
    const whole = now.limit ?? now.taken;
    for (const [name, bytes] of [["ours", now.used], ["others", others]]) $("space").querySelector(`.bar .${name}`).style.width = `${(100 * bytes) / whole}%`;
    setText($("ours"), `Backups ${size(now.used)}`);
    setText($("others"), `Everything else ${size(others)}`);
    $("free").hidden = now.limit == null;
    setText($("free"), `Free ${size(Math.max(0, whole - now.taken))}`);
  }
  for (const button of document.querySelectorAll("#run, #disconnect, #connect, #list td button")) button.disabled = Boolean(now.job) || (button.id === "connect" && !now.available);
  const told = now.job ? `${now.job.doing || "Starting"}…` : now.told?.text ?? (now.available || now.connected ? "" : "This copy of the program is not registered with Google yet, so it cannot connect.");
  setText($("doing").firstElementChild, told);
  $("doing").toggleAttribute("data-bad", !now.job && now.told?.ok === false);
  const bar = $("doing").querySelector("progress");
  bar.hidden = !now.job;
  if (now.job?.part == null) bar.removeAttribute("value"); else bar.value = now.job.part;
}

function draw(now) {
  shown = now;
  const last = now.success_at ? ` Your last good backup is from ${moment(now.success_at)}.` : "";
  fail(now.damaged ? `Some of your older readings are damaged. New ones are still being saved, but no backups are made.${last} The project’s README says how to repair it.`
    : now.forgotten ? "The settings of your backups could not be read, so no backups are made. Please connect Google Drive again."
    : now.connected && now.error && !now.job ? `The last backup did not work. ${now.error.text}${now.error.reconnect ? "" : " It tries again every hour."}` : "");
  showViewOnly(now.view_only);
  drawDrive(now);
  drawPlans(now);
  drawExample(now);
  drawList(now);
  $("page").hidden = false;
}

function fail(message) {
  setText($("problem"), message);
  $("problem").hidden = !message;
}

// ---- Asking and doing
async function send(path, options) {
  const number = ++asked;
  clearTimeout(timer);
  try {
    const now = await request(path, options);
    if (number === asked) draw(now);
  } catch (error) {
    if (number !== asked) return;
    if (shown && !error.offline) draw(shown); // a choice that was refused goes back to what it was
    fail(error.message);
  }
  if (number === asked) timer = setTimeout(look, shown?.job ? LOOK_BUSY : LOOK);
}
const look = () => send("/api/backup");
const act = (path, body, method = "POST") => send(path, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body ?? {}) });

function ask(title, text, yes, then) {
  const dialog = $("confirm");
  setText($("confirm-title"), title);
  setText(dialog.querySelector("p"), text);
  setText(dialog.querySelector("[value=yes]"), yes);
  dialog.returnValue = "";
  dialog.onclose = () => { if (dialog.returnValue === "yes") then(); };
  dialog.showModal();
}

$("run").addEventListener("click", () => act("/api/backup/run"));
$("connect").addEventListener("click", async () => {
  $("connect").disabled = true;
  try {
    location.href = (await request("/api/backup/connect", { method: "POST" })).url;
  } catch (error) {
    fail(error.message);
    $("connect").disabled = false;
  }
});
$("disconnect").addEventListener("click", () => ask("Disconnect Google Drive?",
  "No more backups are made. The ones in your Google Drive stay there, and you can connect again at any time.",
  "Disconnect", () => act("/api/backup/disconnect")));
addEventListener("visibilitychange", () => { if (!document.hidden) look(); });
addEventListener("pageshow", (event) => { if (event.persisted) look(); });

openExplanations();
look();
watchStatus();
watchVersion();
