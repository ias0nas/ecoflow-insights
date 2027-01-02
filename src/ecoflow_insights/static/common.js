// What the pages have in common
export const $ = (id) => document.getElementById(id);

// Days are written as 2026-12-28. Noon UTC is on the same date everywhere it matters.
const noon = (day) => new Date(`${day}T12:00:00Z`);
export const dateText = (day, options) => noon(day).toLocaleDateString("en-GB", { ...options, timeZone: "UTC" });
export const weekday = (day) => noon(day).getUTCDay();
export function shift(day, by) {
  const date = noon(day);
  date.setUTCDate(date.getUTCDate() + by);
  return date.toISOString().slice(0, 10);
}

// Throws an error with a message for the page and the status of the answer. It is marked offline if there was
// no answer, or only part of one.
export async function request(path, options) {
  let response, body;
  try {
    response = await fetch(path, options);
    body = await response.json().catch((error) => {
      if (response.ok) throw error;
      return {}; // an error page need not be JSON
    });
  } catch {
    throw Object.assign(new Error("The dashboard service is not answering."), { offline: true });
  }
  if (!response.ok) {
    throw Object.assign(new Error(typeof body.detail === "string" ? body.detail : "Something went wrong."), { status: response.status });
  }
  return body;
}

// Changing the page only where something is different keeps it from flickering, and keeps selected text selected.
export function setText(node, text) {
  if (node.textContent !== text) node.textContent = text;
}

// The line at the end of the menu, about the recording: what it says, and what that means. offline: the page gets no
// answer, so it cannot tell.
const STATUS = {
  recording: ["Recording", "Your battery’s readings are being saved on this computer every few seconds. It carries on when this page is closed."],
  searching: ["Looking for your battery", "Your battery has not been found on your network yet. Nothing is saved until it is."],
  retrying: ["Trying to reconnect", "Your battery is not answering, so nothing is being saved right now. It keeps trying until it does."],
  stopped: ["Not recording", "No new readings are being saved. The top of the dashboard says what is wrong."],
  offline: ["Not connected", "This page cannot reach the service behind it, so it does not know if readings are being saved. It keeps trying."],
};
let answered = true;
export function showStatus(state) {
  if (state !== "offline" && !answered) dispatchEvent(new Event("service-back"));
  answered = state !== "offline";
  const color = state === "offline" ? "stopped" : state;
  const [name, about] = STATUS[state];
  for (const node of [$("status"), $("status-end")]) {
    if (node.dataset.state !== color) node.dataset.state = color;
    setText(node, name);
  }
  setText($("status-about"), about);
  Object.assign($("status").dataset, { tipTitle: name, tip: about });
}

// Other devices at home can look, but only the computer it runs on can change anything. The service refuses it too; this
// takes away what would not work. computer: its name, or null if this is that computer.
export function showViewOnly(computer) {
  document.documentElement.toggleAttribute("data-view-only", Boolean(computer));
  $("view-only").hidden = !computer;
  if (computer) setText($("view-only"), `You can look at everything here. To change something, open http://localhost:${location.port} on ${computer}.`);
}

// For pages that need nothing else from the recording. The dashboard has its own way, with everything in one request.
export async function watchStatus() {
  const status = await request("/api/now").then(({ logger }) => logger.state).catch(() => "offline");
  showStatus(status);
  setTimeout(watchStatus, status === "offline" ? 5000 : 30000);
}

// The "i" of a card opens its explanation
export function openExplanations() {
  for (const button of document.querySelectorAll("[data-about]")) {
    const dialog = $(button.dataset.about);
    button.addEventListener("click", () => dialog.showModal());
    // Its content fills the dialog, so a click on the dialog itself is next to it
    dialog.addEventListener("click", (event) => { if (event.target === dialog || event.target.closest(".close")) dialog.close(); });
  }
}
