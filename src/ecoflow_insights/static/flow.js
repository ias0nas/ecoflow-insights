// What the flow view shows: where the electricity of some time came from and where it went, or what its cost is made of.
// Unlike the charts it has no time in it, so a kWh that is stored first and used later is one band, through the battery.

const SMALL = 0.005; // too little to show: 5 Wh, or half a penny, or this share of the widest band, up to 1 kWh or £1
const ROUNDING = 0.1; // kWh: how far off what is stored can be, because the charge comes in whole percents

// nodes: { key: [name, colour, column, text if it is not just the value] } from top to bottom, chosen so that no bands cross. links: [from, to, amount, colour, text if it is not just the amount].
// The result is for FlowChart: each node and link has a value, and what the tooltip says about it.
function build(nodes, links, format) {
  const least = SMALL * Math.min(Math.max(1, ...links.map(([,, value]) => value)), 200);
  const shown = links.filter(([from,, value]) => value > (from === "unknown" ? SMALL : least)); // a warning is never left out
  const sum = (list) => list.reduce((total, [,, value]) => total + value, 0);
  const share = (value, whole) => `${Math.round((value / whole) * 100)}%`;
  const all = Object.entries(nodes).map(([key, [name, color, column, text]]) => {
    const [into, out] = [1, 0].map((end) => shown.filter((link) => link[end] === key));
    // What is too little to draw still counts
    const value = Math.max(...[1, 0].map((end) => sum(links.filter((link) => link[end] === key && link[2] > 0))));
    return { key, name, color, column, into, out, value, text: text ?? format(value) };
  }).filter(({ into, out }) => into.length || out.length);
  const last = Math.max(...all.map(({ column }) => column));
  const named = (key) => all.find((node) => node.key === key);
  return {
    nodes: all.map(({ key, name, color, column, into, out, value, text }) => ({
      key, name, color, column, text, side: column === 0 ? "start" : column === last ? "end" : "middle",
      about: { title: `${name}: ${text}`, rows: [
        ...into.map(([from,, amount, band, words]) => ({ color: band, value: words ?? format(amount), text: `from: ${named(from).name} (${share(amount, value)})` })),
        ...out.map(([, to, amount, band, words]) => ({ color: band, value: words ?? format(amount), text: `to: ${named(to).name} (${share(amount, value)})` })),
      ] },
    })),
    links: shown.map(([source, target, value, color, words]) => {
      const [from, to] = [named(source), named(target)];
      return { source, target, value, color, about: { title: `${from.name} → ${to.name}`, rows: [{ color, value: words ?? format(value), text: "" }],
        notes: [`${share(value, from.value)} of “${from.name}”`, `${share(value, to.value)} of “${to.name}”`] } };
    }),
  };
}

// flows: the energy in kWh. stored: what the battery held at the start and the end, null if not known.
// partly: some of the time was not recorded. running: the watts the battery needs itself while it supplies the home, null
// if not known. roughly: like format, for a figure that is not exact.
export function energyFlow({ flows, stored: [before, after], partly, supplying_seconds: supplying }, { running, cheap, solar, format, roughly }) {
  const { battery_charge: charged, battery_supply: supplied, grid_to_battery: bought, battery_to_home: used } = flows;
  const early = cheap ? flows.cheap_to_battery : 0;
  // Without panels this is next to nothing. If it is more, there are new panels that are not certain yet.
  const other = Math.max(charged - bought, 0);
  const sun = solar || other > 0.02 * charged ? other : 0;
  const sold = Math.min(Math.max(supplied - used, 0), flows.grid_export);
  // What went in and did not come out is still there or was lost. That can seem to be less than nothing: by a little
  // because the charge is rounded, and by more if some of the charging was not recorded.
  const known = before != null && after != null;
  const rest = bought + sun - used - sold;
  const held = known ? after - before : Math.min(rest, 0);
  const change = held > rest && held - rest <= ROUNDING ? rest : held;
  const lost = Math.max(rest - change, 0);
  const own = known && running ? Math.min((running * supplying) / 3600000, lost) : 0; // the rest is lost by converting it
  return build({
    before: ["Used from earlier", "battery", 0],
    unknown: ["Not recorded", "axis", 0],
    solar: solar ? ["Solar", "solar", 0] : ["Other", "axis", 0],
    cheap: ["Grid, cheap rate", "cheap-area", 0],
    grid: [cheap ? "Grid, higher rate" : "Grid", "mains", 0],
    battery: ["Battery", "battery", 1],
    lost: [!known ? "Lost or still stored" : partly ? "Lost or not recorded" : own ? "Charging and conversion" : "Lost", "axis", 2, roughly(lost - own)],
    own: ["Running the battery", "fixed", 2, roughly(own)],
    after: ["Kept for later", "battery", 2],
    sold: ["Sent to the grid", "ink-2", 2],
    home: ["Your home", "ink-2", 2],
  }, [
    ["before", "battery", -change, "battery-area"],
    ["unknown", "battery", change - rest, "axis"],
    ["solar", "battery", sun, solar ? "solar" : "axis"],
    ["cheap", "battery", early, "charging-area"],
    ["grid", "battery", bought - early, "charging-area"],
    ["battery", "lost", lost - own, "axis", roughly(lost - own)],
    ["battery", "own", own, "fixed", roughly(own)],
    ["battery", "after", change, "battery-area"],
    ["battery", "sold", sold, "battery-area"],
    ["solar", "sold", solar ? flows.grid_export - sold : 0, "solar"],
    ["battery", "home", used, "battery-area"],
    ["solar", "home", solar ? flows.solar_to_home : 0, "solar"],
    ["cheap", "home", flows.cheap_to_home, "cheap-area"],
    ["grid", "home", flows.grid_to_home, "mains"],
  ], format);
}

// total: how the page writes the whole cost
export function costFlow({ costs, standing_charge: fixed }, { cheap, format, total }) {
  const early = cheap ? costs.cheap_to_battery : 0;
  const late = costs.grid_to_battery - early;
  // With a price below zero, using power brings in money. There is no band for that, so the page says how much it was.
  const cost = (...amounts) => amounts.reduce((sum, amount) => sum + Math.max(amount, 0), 0);
  const earned = cost(-early, -late, -costs.cheap_to_home, -costs.grid_to_home);
  return { earned, ...build({
    total: ["Total", "ink-2", 0, total],
    higher: [cheap ? "Higher rate" : "Electricity", "mains", 1],
    cheap: ["Cheap rate", "cheap-area", 1],
    home: ["Used by your home", "ink-2", 2],
    battery: ["Put into the battery", "charging-area", 2],
    fixed: ["Standing charge", "fixed", 1],
  }, [
    ["total", "higher", cost(late, costs.grid_to_home), "mains"],
    ["total", "cheap", cost(early, costs.cheap_to_home), "cheap-area"],
    ["total", "fixed", fixed ?? 0, "fixed"],
    ["higher", "home", costs.grid_to_home, "mains"],
    ["cheap", "home", costs.cheap_to_home, "cheap-area"],
    ["higher", "battery", late, "charging-area"],
    ["cheap", "battery", early, "charging-area"],
  ], format) };
}
