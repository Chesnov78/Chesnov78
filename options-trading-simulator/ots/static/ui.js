// DOM helpers, formatting and SVG charts. All text goes in as text nodes.
export function h(tag, props = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else if (k === "style") el.style.cssText = v;
    else if (k === "value") el.value = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...kids.flat().filter(k => k != null && k !== false));
  return el;
}
const NS = "http://www.w3.org/2000/svg";
function s(tag, attrs = {}, text) {
  const el = document.createElementNS(NS, tag);
  for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
  if (text != null) el.textContent = text;
  return el;
}

const DASH = "–";
const nf = (d) => new Intl.NumberFormat("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const NF = [0, 1, 2, 3, 4].map(nf);
export const num = (v, d = 2) => v == null ? DASH : NF[d].format(v).replace("-", "−");
export const pct = (v, d = 1) => v == null ? DASH : num(v * 100, d) + "%";
export const usd = (v, d = 0) => v == null ? DASH : (v < 0 ? "−$" : "$") + NF[d].format(Math.abs(v));
export function compact(v) {
  if (v == null) return DASH;
  const a = Math.abs(v), [div, unit] = a >= 1e9 ? [1e9, "B"] : a >= 1e6 ? [1e6, "M"] : a >= 1e4 ? [1e3, "K"] : [1, ""];
  const scaled = a / div;
  return (v < 0 ? "−$" : "$") + NF[unit && scaled < 100 && scaled % 1 ? 1 : 0].format(scaled) + unit;
}
export const signClass = v => v > 0 ? "pos" : v < 0 ? "bad" : "";
export const tile = (label, value, cls = "") => h("div", { class: "tile" }, h("span", {}, label), h("b", { class: cls }, value));

export function table(head, rows, leftCols = 1) {
  const cls = i => i < leftCols ? "left" : "";
  return h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, head.map((c, i) => h("th", { class: cls(i) }, c)))),
    h("tbody", {}, rows.map(r => h("tr", {}, r.map((c, i) => c instanceof HTMLTableCellElement ? c : h("td", { class: cls(i) }, c)))))));
}
// The data table is only built when opened: charts can have thousands of points.
const dataTable = (head, rows) => {
  const d = h("details", {}, h("summary", {}, "View as table"));
  d.addEventListener("toggle", () => { if (d.open && d.children.length === 1) d.append(table(head, rows())); });
  return d;
};

function ticks(lo, hi, n) {
  const raw = (hi - lo) / n, p = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map(m => m * p).find(x => x >= raw);
  const out = [];
  for (let v = Math.ceil(lo / step - 1e-9) * step; v <= hi + step * 1e-9; v += step) out.push(Math.abs(v) < step * 1e-9 ? 0 : v);
  return out;
}

/** Line or signed-bar chart with crosshair, keyboard support and a table view.
 * series: [{name, color, points: [[x, y]]}]; dates: true when x is an ISO date, with or without a time.
 * marks: [{date, letter, name}] adds letters under a date chart. bars: draw the first series as columns, coloured by sign. refs: [{x|y, label}]. */
export function chart({ series, dates = false, xfmt = v => num(v, 0), yfmt = v => num(v), xname = "Date", refs = [], marks = [], zero = false, bars = false, height = 270, label = "" }) {
  const key = x => dates && x.length === 10 ? x + " 16:00" : x;  // a plain date is that day's close
  const xs = [...new Set(series.flatMap(q => q.points.filter(p => p[1] != null).map(p => p[0])))].sort((a, b) => key(a) < key(b) ? -1 : 1);
  if (xs.length < 2) return h("div", { class: "empty" }, "Not enough data to draw this chart.");
  const pos = dates ? new Map(xs.map((x, i) => [x, i])) : null;
  const X = x => dates ? pos.get(x) : x;
  const maps = series.map(q => new Map(q.points));
  const ys = series.flatMap(q => q.points.map(p => p[1]).filter(v => v != null)).concat(refs.filter(r => r.y != null).map(r => r.y), zero || bars ? [0] : []);
  let lo = Math.min(...ys), hi = Math.max(...ys);
  const pad = (hi - lo) * .06 || Math.abs(hi) * .1 || 1;
  if (!(zero || bars) || lo < 0) lo -= pad;
  if (!(zero || bars) || hi > 0) hi += pad;
  if (hi === lo) { lo -= 1; hi += 1; }
  const x0 = X(xs[0]), x1 = X(xs.at(-1));
  const inRange = refs.filter(r => r.x != null && r.x >= x0 && r.x <= x1).sort((a, b) => a.x - b.x);

  const marked = new Map();
  if (dates) for (const m of marks) if (pos.has(m.date)) marked.set(m.date, [...marked.get(m.date) ?? [], m]);
  const box = h("div", { class: "chart" });
  const tip = h("div", { class: "tip", hidden: true });
  const wrap = h("div", {},
    (series.length > 1 || bars) && h("div", { class: "legend" }, bars
      ? [["Positive", "var(--s1)"], ["Negative", "var(--neg)"]].map(([n, c]) => h("span", {}, h("i", { class: "box", style: `background:${c}` }), n))
      : series.map(q => h("span", {}, h("i", { style: `border-color:${q.color}` }), q.name))),
    box, dataTable([xname, ...series.map(q => q.name)], () => xs.map(x => [dates ? x : xfmt(x), ...maps.map(m => yfmt(m.get(x)))])));

  function draw(W) {
    const L = 62, R = 14, T = inRange.length ? 14 + 14 * inRange.length : 10, B = marked.size ? 42 : 26, H = height + T + B - 26;
    const px = x => L + 6 + (X(x) - x0) / (x1 - x0) * (W - L - R - 12);
    const rx = x => L + 6 + (x - x0) / (x1 - x0) * (W - L - R - 12);
    const py = y => T + (hi - y) / (hi - lo) * (H - T - B);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": label || series.map(q => q.name).join(", "), tabindex: 0 });
    for (const t of ticks(lo, hi, 6)) {
      svg.append(s("line", { x1: L, x2: W - R, y1: py(t), y2: py(t), stroke: t === 0 ? "var(--axis)" : "var(--grid)" }),
        s("text", { x: L - 8, y: py(t) + 4, "text-anchor": "end" }, yfmt(t)));
    }
    const nx = Math.max(2, Math.floor((W - L) / 110));
    const xt = dates ? Array.from({ length: Math.min(nx, xs.length) }, (_, i, a) => xs[Math.round(i * (xs.length - 1) / (Math.min(nx, xs.length) - 1))]) : ticks(x0, x1, Math.max(3, nx));
    if (dates && xt.length > 2 && px(xt.at(-1)) - px(xt.at(-2)) < 105) xt.splice(-2, 1);
    xt.forEach((t, i) => svg.append(s("text", { x: px(t), y: H - 7, "text-anchor": dates && i === xt.length - 1 ? "end" : "middle" }, !dates ? xfmt(t) : t.length > 10 ? t.slice(5) : t)));
    let free = -99;  // letters that would overlap are left out; the tooltip still names them
    for (const x of xs) if (marked.has(x) && px(x) - free >= 9 * marked.get(x).length) {
      svg.append(s("text", { x: px(x), y: H - 25, "text-anchor": "middle", "font-size": 10, "font-weight": 700 }, marked.get(x).map(m => m.letter).join("")));
      free = px(x) + 4 * (marked.get(x).length - 1);
    }
    if (bars) {
      const gap = Math.min(...xs.slice(1).map((x, i) => px(x) - px(xs[i])));
      const w = Math.max(1, Math.min(24, gap - 2));
      for (const [x, y] of series[0].points) {
        if (!y) continue;
        const a = px(x) - w / 2, b = py(0), e = py(y), dir = Math.sign(b - e), r = Math.min(4, w / 2, Math.abs(b - e));
        svg.append(s("path", { d: `M${a},${b}V${e + dir * r}Q${a},${e} ${a + r},${e}H${a + w - r}Q${a + w},${e} ${a + w},${e + dir * r}V${b}Z`, fill: y > 0 ? "var(--s1)" : "var(--neg)" }));
      }
    }
    inRange.forEach((r, i) => {
      const x = rx(r.x), right = x > W * .6 || (i < inRange.length - 1 && x > L + 90);
      svg.append(s("line", { x1: x, x2: x, y1: 14 + 14 * i, y2: H - B, stroke: "var(--ink-2)", "stroke-width": 1.5, "stroke-dasharray": "6 4" }),
        s("text", { x: x + (right ? -5 : 5), y: 11 + 14 * i, "text-anchor": right ? "end" : "start" }, r.label));
    });
    if (!bars) for (const q of series) {
      let d = "", pen = false;
      for (const [x, y] of q.points) { if (y == null) { pen = false; continue; } d += `${pen ? "L" : "M"}${px(x).toFixed(1)},${py(y).toFixed(1)}`; pen = true; }
      svg.append(s("path", { d, fill: "none", stroke: q.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round" }));
    }
    const cross = s("line", { y1: T, y2: H - B, stroke: "var(--ink-2)", visibility: "hidden" });
    svg.append(cross);
    const pxs = xs.map(px);
    let at = xs.length - 1;
    const show = i => {
      at = Math.max(0, Math.min(xs.length - 1, i));
      cross.setAttribute("x1", pxs[at]); cross.setAttribute("x2", pxs[at]); cross.setAttribute("visibility", "visible");
      tip.hidden = false;
      tip.replaceChildren(h("div", {}, dates ? xs[at] : `${xname} ${xfmt(xs[at])}`), ...series.map((q, j) => maps[j].get(xs[at]) == null ? "" :
        h("div", {}, h("i", { style: `border-color:${bars ? (maps[j].get(xs[at]) < 0 ? "var(--neg)" : "var(--s1)") : q.color}` }), h("b", {}, yfmt(maps[j].get(xs[at]))), q.name)), ...(marked.get(xs[at]) ?? []).map(m => h("div", {}, m.name)));
      tip.style.left = pxs[at] > W / 2 ? "auto" : pxs[at] + 12 + "px";
      tip.style.right = pxs[at] > W / 2 ? W - pxs[at] + 12 + "px" : "auto";
    };
    const hide = () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); };
    svg.addEventListener("pointermove", e => {
      const x = e.clientX - svg.getBoundingClientRect().left;
      let a = 0, b = pxs.length - 1;
      while (b - a > 1) { const m = (a + b) >> 1; pxs[m] < x ? a = m : b = m; }
      show(x - pxs[a] < pxs[b] - x ? a : b);
    });
    svg.addEventListener("pointerleave", hide);
    svg.addEventListener("focus", () => svg.matches(":focus-visible") && show(at));
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", e => {
      const step = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
      if (step) { e.preventDefault(); show(at + step); }
    });
    box.replaceChildren(svg, tip);
  }
  let width = 0;
  new ResizeObserver(([e]) => { const w = Math.round(e.contentRect.width); if (w && w !== width) draw(width = w); }).observe(box);
  return wrap;
}

/** Daily candles. bars: [[date, open, high, low, close]]; a day that closed higher is hollow.
 * levels: [{y, label, color}] are drawn across and named on the right. Far ones are left out, so the candles stay readable.
 * marks: as in chart(). */
export function candles({ bars, levels = [], marks = [], height = 300, label = "Price" }) {
  if (bars.length < 2) return h("div", { class: "empty" }, "Not enough data to draw this chart.");
  let lo = Math.min(...bars.map(b => b[3])), hi = Math.max(...bars.map(b => b[2]));
  const reach = hi - lo || hi * .02, near = levels.filter(l => l.y >= lo - reach && l.y <= hi + reach), far = levels.filter(l => !near.includes(l));
  lo = Math.min(lo, ...near.map(l => l.y)); hi = Math.max(hi, ...near.map(l => l.y));
  const pad = (hi - lo) * .05 || 1; lo -= pad; hi += pad;
  const marked = new Map(), days = new Set(bars.map(b => b[0]));
  for (const m of marks) if (days.has(m.date)) marked.set(m.date, [...marked.get(m.date) ?? [], m]);
  const box = h("div", { class: "chart" }), tip = h("div", { class: "tip", hidden: true });
  const color = b => b[4] >= b[1] ? "var(--good-text)" : "var(--bad-text)";
  function draw(W) {
    const L = 62, R = levels.length ? 96 : 14, T = 10, B = marked.size ? 42 : 26, H = height, step = (W - L - R) / bars.length, w = Math.max(1, Math.min(16, step * .65));
    const px = i => L + step * (i + .5), py = y => T + (hi - y) / (hi - lo) * (H - T - B);
    const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, height: H, role: "img", "aria-label": label, tabindex: 0 });
    for (const t of ticks(lo, hi, 6)) if (py(t) >= T && py(t) <= H - B) svg.append(s("line", { x1: L, x2: W - R, y1: py(t), y2: py(t), stroke: "var(--grid)" }), s("text", { x: L - 8, y: py(t) + 4, "text-anchor": "end" }, num(t, hi - lo < 10 ? 2 : 0)));
    const n = Math.max(2, Math.min(bars.length, Math.floor((W - L - R) / 110)));
    for (let i = 0; i < n; i++) { const k = Math.round(i * (bars.length - 1) / (n - 1)); svg.append(s("text", { x: px(k), y: H - 7, "text-anchor": i === n - 1 ? "end" : "middle" }, bars[k][0])); }
    bars.forEach((b, i) => {
      const x = px(i), top = py(Math.max(b[1], b[4])), size = Math.max(1, Math.abs(py(b[1]) - py(b[4]))), up = b[4] >= b[1];
      svg.append(s("path", { d: `M${x},${py(b[2])}V${top}M${x},${top + size}V${py(b[3])}`, stroke: color(b), "stroke-width": 1 }),
        s("rect", { x: x - w / 2, y: top, width: w, height: size, fill: up && w > 3 ? "none" : color(b), stroke: color(b), "stroke-width": w > 3 ? 1 : 0 }));
      if (marked.has(b[0])) svg.append(s("text", { x, y: H - 25, "text-anchor": "middle", "font-size": 10, "font-weight": 700 }, marked.get(b[0]).map(m => m.letter).join(" ")));
    });
    let free = -99;  // names of levels close together are pushed down so that both can be read
    for (const l of [...near].sort((a, b) => b.y - a.y)) {
      const at = Math.max(py(l.y) + 4, free + 13); free = at;
      svg.append(s("line", { x1: L, x2: W - R, y1: py(l.y), y2: py(l.y), stroke: l.color, "stroke-width": 1.5, "stroke-dasharray": "6 4" }), s("text", { x: W - R + 6, y: at, style: `fill:${l.color}` }, l.label));
    }
    const cross = s("line", { y1: T, y2: H - B, stroke: "var(--ink-2)", visibility: "hidden" });
    svg.append(cross);
    let at = bars.length - 1;
    const show = i => {
      at = Math.max(0, Math.min(bars.length - 1, i));
      const b = bars[at], x = px(at), was = bars[at - 1]?.[4];
      cross.setAttribute("x1", x); cross.setAttribute("x2", x); cross.setAttribute("visibility", "visible");
      tip.hidden = false;
      tip.replaceChildren(h("div", {}, b[0]), ...["Open", "High", "Low", "Close"].map((q, k) => h("div", {}, h("b", {}, num(b[k + 1])), q)),
        was ? h("div", {}, h("b", { class: signClass(b[4] - was) }, pct(b[4] / was - 1, 2)), "Day") : "", ...(marked.get(b[0]) ?? []).map(m => h("div", {}, m.name)));
      tip.style.left = x > W / 2 ? "auto" : x + 12 + "px"; tip.style.right = x > W / 2 ? W - x + 12 + "px" : "auto";
    };
    const hide = () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); };
    svg.addEventListener("pointermove", e => show(Math.floor((e.clientX - svg.getBoundingClientRect().left - L) / step)));
    svg.addEventListener("pointerleave", hide);
    svg.addEventListener("focus", () => svg.matches(":focus-visible") && show(at));
    svg.addEventListener("blur", hide);
    svg.addEventListener("keydown", e => { const d = { ArrowLeft: -1, ArrowRight: 1 }[e.key]; if (d) { e.preventDefault(); show(at + d); } });
    box.replaceChildren(svg, tip);
  }
  let width = 0;
  new ResizeObserver(([e]) => { const w = Math.round(e.contentRect.width); if (w && w !== width) draw(width = w); }).observe(box);
  return h("div", {}, box, far.length > 0 && h("p", { class: "sub", style: "margin:6px 0 0" }, `Too far from the price to draw: ${far.map(l => l.label).join(", ")}.`),
    dataTable(["Date", "Open", "High", "Low", "Close"], () => [...bars].reverse().map(b => [b[0], ...b.slice(1).map(v => num(v))])));
}

// Low values sit close to the dark background, high ones stand out.
const RAMP = ["#0e3d7e", "#0f4a96", "#1757ac", "#1b64be", "#2370cd", "#257de0", "#338ced", "#519ced", "#6aabf1", "#84b9f3", "#9dc8f7", "#b6d5f8", "#cce3fd"];
export function heatmap(cols, rows, fmt) {
  const all = rows.flatMap(r => r.values).filter(v => v != null);
  const lo = Math.min(...all), hi = Math.max(...all);
  const cell = v => {
    if (v == null) return h("td", {}, "");
    const i = Math.round((v - lo) / (hi - lo || 1) * (RAMP.length - 1));
    return h("td", { style: `background:${RAMP[i]};color:${i <= 5 ? "#fff" : "#0b0b0b"}` }, fmt(v));
  };
  return h("div", { class: "scroll heat" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { class: "left" }, "Expiry"), cols.map(c => h("th", { style: "text-align:center" }, c)))),
    h("tbody", {}, rows.map(r => h("tr", {}, h("th", { class: "left" }, r.name), r.values.map(cell))))));
}
