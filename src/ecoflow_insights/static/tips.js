// Short explanations that appear at once when the pointer or the keyboard gets to something with data-tip, below its
// data-tip-title if it has one. There is only one box, on top of everything, so that nothing can cut it off. It repeats
// what screen readers get in another way.
const tip = document.body.appendChild(document.createElement("div"));
tip.className = "tip";
tip.setAttribute("aria-hidden", "true");
tip.hidden = true;
const beside = matchMedia("(min-width: 1400px)"); // where the menu is, as in style.css
const GAP = 8;
let target = null; // what the pointer or the keyboard is at

function show(node) {
  if (node === target) return; // also after it was closed, until the pointer has been somewhere else
  target = node;
  changes.disconnect();
  if (node) changes.observe(node, { attributeFilter: ["data-tip", "data-tip-title"] });
  draw(node);
}

function draw(node) {
  tip.hidden = !node?.dataset.tip;
  if (tip.hidden) return;
  const { tip: text, tipTitle: title } = node.dataset;
  tip.replaceChildren(...(title ? [Object.assign(document.createElement("b"), { textContent: title })] : []), text);
  const at = node.getBoundingClientRect();
  const { offsetWidth: width, offsetHeight: height } = tip;
  const right = beside.matches && node.closest("header");
  const within = (value, size, whole) => Math.max(GAP, Math.min(value, whole - size - GAP));
  const x = right ? at.right + GAP : at.left + (at.width - width) / 2;
  const below = at.bottom + GAP + height < innerHeight;
  const y = right ? at.top + (at.height - height) / 2 : below ? at.bottom + GAP : at.top - GAP - height;
  tip.style.left = `${within(x, width, document.documentElement.clientWidth)}px`;
  tip.style.top = `${within(y, height, innerHeight)}px`;
}
const close = () => { tip.hidden = true; };
// What it is about can change while it is open, such as whether there is a recording
const changes = new MutationObserver(() => { if (!tip.hidden) draw(target); });

// A tap already does what a button is for. On anything else it opens the tip, until the next tap.
const tapped = (event, node) => event.pointerType === "touch" && !node?.matches("a, button");
document.addEventListener("pointerover", (event) => {
  const node = event.target.closest("[data-tip]");
  show(event.pointerType === "touch" && !tapped(event, node) ? null : node);
});
document.documentElement.addEventListener("pointerleave", (event) => { if (event.pointerType !== "touch") show(null); });
document.addEventListener("focusin", ({ target: node }) => { if (node.matches("[data-tip]:focus-visible")) show(node); });
document.addEventListener("focusout", () => show(null));
document.addEventListener("click", (event) => {
  const node = event.target.closest("[data-tip]");
  show(node);
  if (!tapped(event, node)) close(); // and it stays closed while the pointer is still there
});
document.addEventListener("keydown", (event) => { if (event.key === "Escape") close(); });
addEventListener("scroll", close, { capture: true, passive: true });
addEventListener("resize", close);
