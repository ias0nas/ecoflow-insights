// The dashboard's charts, drawn by ECharts. Each one can be updated in place, without animation, so
// an open tooltip and the crosshair stay where they are.
const { echarts } = globalThis;
const dark = matchMedia("(prefers-color-scheme: dark)");

const color = (name) => getComputedStyle(document.documentElement).getPropertyValue(`--${name}`).trim();
const FONT = "Oxanium, system-ui, sans-serif"; // as in style.css
const tooltip = (padding) => ({
  transitionDuration: 0, className: "tooltip", padding,
  backgroundColor: color("surface"), borderColor: color("border"), borderWidth: 1,
  textStyle: { color: color("ink"), fontSize: 13, fontFamily: FONT },
});

class Chart {
  // describe(index) gives what the tooltip and screen readers say about one position:
  // { title, rows: [{ color, value, text }], notes }, or null if there is nothing there
  constructor(container, { describe, onOpen, onShape }) {
    Object.assign(this, { container, describe, onOpen, onShape, at: null });
    container.tabIndex = 0;
    container.setAttribute("role", "group");
    this.canvas = container.appendChild(document.createElement("div"));
    this.canvas.className = "canvas";
    this.spoken = container.appendChild(document.createElement("p"));
    this.spoken.className = "spoken";
    this.spoken.setAttribute("aria-live", "polite");
    container.addEventListener("keydown", (event) => this.key(event));
    container.addEventListener("blur", () => this.leave());
    container.addEventListener("pointermove", () => { this.at = null; });
    dark.addEventListener("change", () => this.draw());
    document.fonts.addEventListener("loadingdone", () => this.draw()); // a drawing does not change its font by itself
    new ResizeObserver(() => {
      if (!this.canvas.clientWidth) return;
      if (this.chart) this.chart.resize();
      this.draw();
    }).observe(container);
  }

  show(data) {
    this.data = data;
    this.draw();
  }

  draw() {
    if (!this.data || !this.canvas.clientWidth) return;
    if (!this.chart) {
      this.chart = echarts.init(this.canvas, null, { renderer: "canvas" });
      this.start?.();
    }
    const { trigger, ...frame } = this.frame(this.option(this.data, this.canvas.clientWidth));
    if (this.count !== frame.series.length) this.hide(); // an open pop-up would look for a series that is gone
    this.count = frame.series.length;
    this.chart.setOption({
      animation: false,
      textStyle: { fontFamily: FONT },
      ...frame,
      tooltip: { ...tooltip([10, 12]), confine: true, ...trigger, formatter: (items) => this.tooltip(this.about([items].flat()[0])) },
    }, { replaceMerge: ["series"] });
    if (this.at != null) this.point(this.at);
  }

  about({ dataIndex }) {
    return this.describe(dataIndex);
  }

  // The axes, and what the tooltip goes by
  frame(option) {
    const label = { show: true, color: color("ink-2"), fontSize: 12, fontFamily: FONT };
    const { xAxis2, ...rest } = option;
    const xAxis = {
      axisLine: { lineStyle: { color: color("axis") } }, axisTick: { show: false }, splitLine: { show: false },
      ...option.xAxis, axisLabel: { ...label, ...option.xAxis.axisLabel },
    };
    return {
      ...rest,
      grid: { left: 52, right: 16, top: 12, bottom: 22, ...option.grid },
      xAxis: xAxis2 ? [xAxis, xAxis2] : xAxis,
      yAxis: {
        type: "value", axisLine: { show: false }, axisTick: { show: false }, splitNumber: 4,
        splitLine: { show: !option.title?.show, lineStyle: { color: color("grid") } }, // no lines through a text
        ...option.yAxis, axisLabel: { ...label, ...option.yAxis.axisLabel },
      },
      trigger: { trigger: "axis", axisPointer: { type: "line", lineStyle: { color: color("axis"), type: "solid" }, ...option.pointer } },
    };
  }

  // Built from elements rather than HTML text, because the page's security policy blocks inline styles.
  tooltip(about) {
    if (!about) return "";
    const make = (tag, text) => Object.assign(document.createElement(tag), { textContent: text });
    const rows = about.rows.map((row) => {
      const line = make("div", "");
      const key = make("i", "");
      if (row.color) key.style.setProperty("--key", `var(--${row.color})`);
      line.append(key, make("b", row.value), make("span", row.text));
      return line;
    });
    return [make("p", about.title), ...rows, ...(about.notes ?? []).map((note) => make("p", note))];
  }

  point(index) {
    this.at = index;
    this.chart.dispatchAction({ type: "showTip", seriesIndex: this.anchor(index), dataIndex: index });
  }

  leave() {
    this.at = null;
    this.spoken.textContent = "";
    this.hide();
  }

  hide() {
    this.chart?.dispatchAction({ type: "hideTip" });
    this.chart?.dispatchAction({ type: "updateAxisPointer", currTrigger: "leave" });
  }

  key(event) {
    if (event.key === "Escape") this.leave();
    if (event.key === "Enter" && this.at != null) this.onOpen?.(this.at);
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!move || !this.data) return;
    event.preventDefault();
    const last = this.length() - 1;
    const step = move * (event.shiftKey ? this.leap ?? 1 : 1);
    let next = this.at ?? (move < 0 ? last + 1 : -1);
    do next += step; while (next >= 0 && next <= last && !this.describe(next));
    if (next < 0 || next > last) return;
    this.point(next);
    const about = this.describe(next);
    this.spoken.textContent = [about.title, ...about.rows.map((row) => `${row.value} ${row.text}`), ...(about.notes ?? [])].join(", ");
  }
}

// A day, in slots of a minute. Slots without a reading are null, so a gap stays a gap.
class DayChart extends Chart {
  start() {
    this.chart.group = "day"; // charts of the same day share their crosshair
    echarts.connect("day");
  }

  length() {
    return this.data.slots.length;
  }

  option({ start, end, bucket, slots, hours }, width) {
    this.moment = (index) => (start + (index + 0.5) * bucket) * 1000;
    this.leap = 3600 / bucket; // an hour, for the keyboard
    const every = width < 520 ? 6 : width < 1200 ? 3 : 2;
    const marks = hours.filter((hour) => hour.hour % every === 0);
    const names = new Map(marks.map((hour) => [hour.ts * 1000, hour.text]));
    return {
      grid: { left: 58, right: 20 }, // wide enough for every axis, so that the two charts of a day line up
      title: {
        show: !slots.some(Boolean), text: "Nothing was recorded on this day", left: "center", top: "middle",
        textStyle: { color: color("ink-2"), fontSize: 14, fontWeight: "normal" },
      },
      xAxis: {
        type: "time", min: start * 1000, max: end * 1000,
        axisLabel: { customValues: [...names.keys()], formatter: (ts) => names.get(ts) ?? "" },
      },
    };
  }

  line(name, value) {
    return { type: "line", name, symbol: "none", emphasis: { disabled: true },
      data: this.data.slots.map((slot, i) => [this.moment(i), value(slot, i) ?? null]) };
  }
}

// Half a ring, split into the parts of a whole. The figures are written next to it, so it takes no keyboard focus.
// parts: [{ color, value, text }], where text is for the tooltip, and a part without one is the empty track
export class Ring {
  constructor(container) {
    this.canvas = document.createElement("div");
    this.canvas.className = "canvas";
    this.canvas.setAttribute("aria-hidden", "true");
    container.prepend(this.canvas);
    dark.addEventListener("change", () => this.draw());
    new ResizeObserver(() => {
      if (!this.canvas.clientWidth) return;
      this.chart?.resize();
      this.draw();
    }).observe(container);
  }

  show(parts) {
    if (JSON.stringify(parts) === JSON.stringify(this.parts)) return;
    this.parts = parts;
    this.draw();
  }

  draw() {
    const { clientWidth: width, clientHeight: height } = this.canvas;
    if (!this.parts || !width) return;
    this.chart ??= echarts.init(this.canvas, null, { renderer: "canvas" });
    const radius = Math.min(width / 2, height) - 1;
    this.chart.setOption({
      animation: false,
      tooltip: {
        ...tooltip([6, 10]), trigger: "item",
        formatter: ({ dataIndex }) => this.parts[dataIndex].text ?? "",
      },
      series: [{
        type: "pie", startAngle: 180, endAngle: 360, center: ["50%", height - 1], radius: [radius * 0.78, radius],
        label: { show: false }, emphasis: { disabled: true }, cursor: "default",
        data: this.parts.map((part) => ({
          value: part.value, name: part.text ?? "",
          itemStyle: { color: color(part.color), borderColor: color("surface"), borderWidth: this.parts.length > 1 ? 2 : 0, borderRadius: 4 },
        })),
      }],
    });
  }
}

// The axis for these values. unit is a small step, and the axis covers at least five of them.
// ECharts keeps what is left out from the last time, so every limit is given, even if there is none.
function limits(values, unit = 1, formatter = null) {
  return { min: Math.min(0, ...values) < 0 ? null : 0, max: Math.max(0, ...values) < 5 * unit ? 5 * unit : null, axisLabel: { formatter } };
}

export class SourceChart extends DayChart {
  anchor() {
    return 0;
  }

  option(data, width) {
    const option = super.option(data, width);
    const sums = data.slots.filter(Boolean).map(data.all);
    // A layer that is too thin to see is left out, because on a steep slope even an empty one is drawn as a coloured edge.
    // Next to a visible part it stays, so that the slope there starts at nothing.
    const thin = Math.max(...sums.map(Math.abs)) / 300; // with a negative price, a cost is negative too
    const layer = (part) => {
      const values = data.slots.map((slot) => slot && part.value(slot));
      return (_, i) => (values.slice(Math.max(i - 1, 0), i + 2).some((value) => Math.abs(value) > thin) ? values[i] : null);
    };
    return {
      ...option,
      yAxis: limits(sums, data.unit, data.axis),
      // Without the outline a short peak fades away towards its top. It also makes the gaps between layers on steep slopes smaller
      series: [
        { ...this.line("All", (slot) => slot && (data.all(slot) ?? 0)), lineStyle: { width: 0 } }, // for the tooltip, which needs one that is always there
        ...data.split.map((part) => ({
          ...this.line(part.name, layer(part)), stack: "sources", lineStyle: { width: 1, color: color(part.color) },
          areaStyle: { color: color(part.color), opacity: 1 },
        })),
      ],
    };
  }
}

export class ChargeChart extends DayChart {
  anchor(index) {
    return this.data.slots[index]?.soc_pct == null ? 1 : 0;
  }

  option(data, width) {
    const { expected, reserve, finish } = data;
    const line = { width: 2, color: color("battery"), cap: "round", join: "round" };
    const text = { color: color("ink-2"), fontSize: 12 };
    return {
      ...super.option(data, width),
      yAxis: { min: 0, max: 100, interval: 25, axisLabel: { formatter: "{value}%" } },
      series: [{
        ...this.line("Charge", (slot) => slot?.soc_pct), lineStyle: line,
        areaStyle: { color: color("battery"), opacity: 0.1 },
        markLine: {
          silent: true, symbol: "none", animation: false, lineStyle: { color: color("ink-2"), type: [6, 4], width: 1.5 },
          label: { ...text, position: "insideEndBottom", formatter: `Backup reserve ${reserve}%` },
          data: reserve == null ? [] : [{ yAxis: reserve }],
        },
      }, {
        ...this.line("Expected", (_, i) => expected[i]), lineStyle: { ...line, type: [5, 5] },
        markPoint: {
          silent: true, animation: false, symbol: "circle", symbolSize: 9,
          itemStyle: { color: color("battery"), borderColor: color("surface"), borderWidth: 2 },
          label: { ...text, color: color("ink"), fontWeight: 600, formatter: finish?.text ?? "",
            position: finish?.late ? "left" : finish?.percent > 80 ? "right" : "top" },
          data: finish ? [{ coord: [finish.ts * 1000, finish.percent] }] : [],
        },
      }],
    };
  }
}

export class DaysChart extends Chart {
  start() {
    const zr = this.chart.getZr();
    const column = (event) => {
      const place = [event.offsetX, event.offsetY];
      return this.chart.containPixel("grid", place) ? this.chart.convertFromPixel({ xAxisIndex: 0 }, event.offsetX) : null;
    };
    zr.on("click", (event) => { const index = column(event); if (index != null) this.onOpen(index); });
    zr.on("mousemove", (event) => zr.setCursorStyle(this.data.days[column(event)]?.length ? "pointer" : "default"));
  }

  length() {
    return this.data.days.length;
  }

  anchor() {
    return 0;
  }

  option({ days, stacks, axis, total, unit }, width) {
    const few = days.length <= 7;
    const largest = Math.max(...days.map((day) => day.size));
    const visible = largest / 100; // less than this is too thin to see
    const top = days.map((day) => stacks.findLastIndex((stack) => stack.value(day) > visible));
    const gap = width / days.length > 14 ? 1 : 0;
    const barMaxWidth = width > 560 ? 40 : 24;
    return {
      grid: { left: 62, top: few ? 26 : 12, right: 8 }, // the same for both charts of a card, so their bars line up
      pointer: { type: "shadow", shadowStyle: { color: color("ink"), opacity: 0.06 } },
      xAxis: {
        type: "category", data: days.map((day) => day.last),
        axisLabel: {
          hideOverlap: true, interval: Math.ceil((days.length * 66) / (width - 68)) - 1,
          formatter: (_, i) => days[i].label,
        },
        // Days with missing recording get a shaded background
        splitArea: { show: true, interval: 0, areaStyle: { color: days.map((day) => (day.incomplete ? color("missing") : "transparent")) } },
      },
      yAxis: limits(days.flatMap((day) => [day.size, ...stacks.map((stack) => stack.value(day))]), unit, axis),
      series: [...stacks.map((stack, s) => ({
        type: "bar", name: stack.name, stack: "bought", barMaxWidth, barCategoryGap: "25%", emphasis: { disabled: true },
        data: days.map((day, i) => ({
          value: stack.value(day),
          itemStyle: {
            color: color(stack.color), borderColor: color("surface"), borderWidth: stack.value(day) > visible ? gap : 0,
            borderRadius: top[i] === s ? [4, 4, 0, 0] : 0,
          },
        })),
      })), {
        type: "bar", name: "Total", stack: "bought", barMaxWidth, silent: true,
        label: { show: few, position: "top", color: color("ink"), fontSize: 12, formatter: (item) => total(days[item.dataIndex]) },
        data: days.map(() => 0),
      }],
    };
  }
}

// How the charge went down and up over the days. If they are too narrow for that, or taken together by week or month, it is how many
// hours a day the battery was empty.
export class ChargeDaysChart extends DaysChart {
  option(data, width) {
    const room = (width - 70) / data.days.length >= 8;
    const line = room && data.days.some((day) => day.course);
    this.onShape(line); // what it shows then, for its title
    return line ? this.line(data, width) : this.hours(data, width);
  }

  line(data, width) {
    const { days } = data;
    const option = super.option(data, width);
    return {
      ...option,
      title: { show: false },
      grid: { left: 62, top: 12, right: 8 },
      xAxis2: { type: "value", min: 0, max: days.length, show: false, axisPointer: { show: false } }, // in days
      yAxis: { min: 0, max: 100, interval: 25, axisLabel: { formatter: "{value}%" } },
      series: [
        { type: "bar", name: "Days", silent: true, data: days.map(() => 0) }, // for the tooltip, which is about a day
        { type: "line", name: "Charge", xAxisIndex: 1, symbol: "none", silent: true, emphasis: { disabled: true }, tooltip: { show: false },
          lineStyle: { width: days.length > 31 ? 1.25 : 2, color: color("battery"), cap: "round", join: "round" }, areaStyle: { color: color("battery"), opacity: 0.1 },
          data: days.flatMap(({ course }, day) => (course ?? [null]).map((charge, i, all) => [day + i / all.length, charge])) },
      ],
    };
  }

  hours(data, width) {
    const { days, never } = data;
    const hours = days.map(({ empty }) => (never || empty.seconds == null ? null : empty.seconds / 3600));
    const top = [4, 8, 12, 24].find((most) => most >= Math.max(...hours)) ?? 25; // a day can have 25
    return {
      ...super.option(data, width),
      title: {
        show: Boolean(never), text: never, left: "center", top: "middle",
        textStyle: { color: color("ink-2"), fontSize: 14, fontWeight: "normal", fontFamily: FONT, width: width - 90, overflow: "break" },
      },
      grid: { left: 62, top: 12, right: 8 },
      yAxis: { min: 0, max: top, interval: top / 4, axisLabel: { show: !never, formatter: (value) => (value ? `${value} h` : "0") } },
      series: [{
        type: "bar", name: "Empty", barMaxWidth: width > 560 ? 40 : 24, barCategoryGap: "25%", emphasis: { disabled: true },
        itemStyle: { color: color("critical"), borderRadius: [4, 4, 0, 0] }, data: hours,
      }],
    };
  }
}

// What was saved so far and what is expected, up to what it cost. data: { points, cost, name, axis }, as from course() in payoff.js
export class PaybackChart extends Chart {
  length() {
    return this.data.points.length;
  }

  anchor() {
    return 0;
  }

  option({ points, cost, name, axis }) {
    this.leap = 30; // about a month, for the keyboard
    const line = (title, value, more) => ({ type: "line", name: title, symbol: "none", silent: true, emphasis: { disabled: true }, lineStyle: { width: 0 },
      data: points.map((point, i) => [Date.parse(point.day), value(point, i) ?? null]), ...more });
    const drawn = { color: color("battery"), width: 2, cap: "round", join: "round" };
    return {
      useUTC: true,
      grid: { left: 62, right: 20, top: 24 },
      xAxis: { type: "time", min: Date.parse(points[0].day), max: Date.parse(points.at(-1).day), axisLabel: { hideOverlap: true, formatter: { year: "{yyyy}", month: "{MMM}", day: "{d} {MMM}" } } },
      yAxis: { min: Math.min(0, ...points.map((point) => point.saved ?? 0)) < 0 ? null : 0, max: null, axisLabel: { formatter: axis } },
      series: [
        // For the tooltip, which needs one that is always there. It also keeps the cost in view.
        line("All", (point) => point.saved ?? point.expected ?? point.estimated, {
          markLine: {
            silent: true, symbol: "none", animation: false, lineStyle: { color: color("ink-2"), type: [6, 4], width: 1.5 },
            label: { color: color("ink-2"), fontSize: 12, fontFamily: FONT, position: "insideStartTop", formatter: name }, data: [{ yAxis: cost }],
          },
        }),
        line("Cost", () => cost),
        line("Least", (point) => point.low, { stack: "range" }),
        line("Most", (point) => (point.high == null ? null : point.high - point.low), { stack: "range", areaStyle: { color: color("battery"), opacity: 0.16 } }),
        line("Estimated", (point) => point.estimated, { lineStyle: { ...drawn, opacity: 0.45 }, areaStyle: { color: color("battery"), opacity: 0.05 } }),
        line("Saved", (point) => point.saved, { lineStyle: drawn, areaStyle: { color: color("battery"), opacity: 0.12 } }),
        line("Expected", (point, i) => (points[i - 1]?.expected >= cost ? null : point.expected), { lineStyle: { ...drawn, type: [5, 5] } }),
      ],
    };
  }
}

// Where something came from and where it went, as bands. data is what flow.js makes.
export class FlowChart extends Chart {
  length() {
    return this.data.nodes.length;
  }

  anchor() {
    return 0;
  }

  frame(option) {
    return { ...option, trigger: { trigger: "item" } };
  }

  about({ dataType, dataIndex }) {
    return dataType === "edge" ? this.data.links[dataIndex].about : this.describe(dataIndex);
  }

  option({ nodes, links, empty }, width) {
    const narrow = width < 640; // no room beside the bands, so the names go on top of them
    const place = {
      start: { position: narrow ? "right" : "left", align: narrow ? "left" : "right" },
      middle: { position: "top", align: "center" },
      end: { position: narrow ? "left" : "right", align: narrow ? "right" : "left" },
    };
    const text = { fontFamily: FONT, lineHeight: 17 };
    return {
      title: {
        show: !nodes.length, text: empty, left: "center", top: "middle",
        textStyle: { color: color("ink-2"), fontSize: 14, fontWeight: "normal", fontFamily: FONT },
      },
      series: [{
        type: "sankey", draggable: false, layoutIterations: 0, // keeps the order given, so nothing jumps when a figure changes
        left: narrow ? 2 : 170, right: narrow ? 2 : 170, top: 40, bottom: 12, nodeWidth: 14, nodeGap: 40,
        emphasis: { focus: "adjacency" }, blur: { itemStyle: { opacity: 0.3 }, lineStyle: { opacity: 0.12 }, label: { opacity: 0.4 } },
        lineStyle: { opacity: 0.5, curveness: 0.5 },
        data: nodes.map((node) => ({
          name: node.key, depth: node.column, itemStyle: { color: color(node.color), borderWidth: 0, borderRadius: 3 },
          label: {
            ...place[node.side], distance: 8, formatter: `{name|${node.name}}\n{value|${node.text}}`,
            rich: { name: { ...text, color: color(narrow ? "ink" : "ink-2"), fontSize: 13 }, value: { ...text, color: color("ink"), fontSize: 15, fontWeight: 600 } },
          },
        })),
        links: links.map((link) => ({ source: link.source, target: link.target, value: link.value, lineStyle: { color: color(link.color) } })),
      }],
    };
  }
}
