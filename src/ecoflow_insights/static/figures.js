// Figures with what they mean and what they are made of. What is there is changed in place, so nothing flickers.
import { setText } from "./common.js";

export function fit(parent, count, make) {
  while (parent.childElementCount > count) parent.lastElementChild.remove();
  while (parent.childElementCount < count) parent.append(make());
  return [...parent.children];
}

export function setKey(node, color) {
  const key = color ? `var(--${color})` : "";
  if (node.style.getPropertyValue("--key") !== key) node.style.setProperty("--key", key);
  if (node.hasAttribute("data-key") !== Boolean(color)) node.toggleAttribute("data-key", Boolean(color));
}

export function legend(list, items) {
  fit(list, items.length, () => document.createElement("span")).forEach((node, i) => {
    setText(node, items[i].name);
    setKey(node, items[i].color);
  });
}

// rows: [label, value, parts of the value as for a legend]. The label is shown after the value: "6.4 kWh used at home".
export function tiles(list, rows) {
  const make = () => {
    const row = document.createElement("div");
    const parts = document.createElement("dd");
    parts.className = "legend";
    row.append(document.createElement("dt"), document.createElement("dd"), parts);
    return row;
  };
  fit(list, rows.length, make).forEach((row, i) => {
    const [label, value, parts = []] = rows[i];
    const [dt, dd, details] = row.children;
    setText(dt, label);
    setText(dd, value);
    legend(details, parts);
  });
}
