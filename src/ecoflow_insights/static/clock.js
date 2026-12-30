// A 24-hour clock with midnight at the top and one hand. Twelve hours would not do: this evening and this
// morning would be in the same place.
const RADIUS = 70;
const NS = "http://www.w3.org/2000/svg";

function make(parent, tag, attributes) {
  const node = parent.appendChild(document.createElementNS(NS, tag));
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

const point = (turn, radius) => [Math.sin(turn * 2 * Math.PI) * radius, -Math.cos(turn * 2 * Math.PI) * radius].map((v) => v.toFixed(2)).join(" ");

export class Clock {
  constructor(svg) {
    this.svg = svg;
    make(svg, "circle", { r: RADIUS, class: "face" });
    this.arcs = make(svg, "g", {});
    for (let hour = 0; hour < 24; hour++) {
      make(svg, "path", { d: `M ${point(hour / 24, 60)} L ${point(hour / 24, hour % 6 ? 57 : 54)}`, class: "tick" });
    }
    for (const hour of [0, 6, 12, 18]) {
      const [x, y] = point(hour / 24, 43).split(" ");
      make(svg, "text", { x, y }).textContent = String(hour).padStart(2, "0");
    }
    this.hand = make(svg, "path", { class: "hand" });
    make(svg, "circle", { r: 4, class: "pin" });
  }

  // now, and the ends and length of each arc, are parts of a day. arcs: [{ from, to, length, color, text }]
  show({ now, arcs, label }) {
    const key = JSON.stringify([now, arcs, label]);
    if (key === this.key) return;
    this.key = key;
    this.svg.setAttribute("aria-label", label);
    this.hand.setAttribute("d", `M ${point(now + 0.5, 9)} L ${point(now, 62)}`);
    this.arcs.replaceChildren();
    for (const { from, to, length, color, text } of arcs) {
      // The ends alone do not tell a short arc from nearly a whole turn when the clocks change on the way
      const turns = [-1, 0, 1].map((n) => to - from + n).sort((a, b) => Math.abs(a - length) - Math.abs(b - length))[0];
      const span = Math.min(Math.max(turns, 0), 0.9999); // an arc cannot end where it starts
      const arc = make(this.arcs, "path", { class: "arc",
        d: `M ${point(from, RADIUS)} A ${RADIUS} ${RADIUS} 0 ${span > 0.5 ? 1 : 0} 1 ${point(from + span, RADIUS)}` });
      arc.style.setProperty("--key", `var(--${color})`);
      make(arc, "title", {}).textContent = text;
    }
  }
}
