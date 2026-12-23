// Exposure by strike and expiry, as a grid of cells or as columns that can be turned by hand.
import { h, num } from "./ui.js";

const POS = [51, 140, 237], NEG = [235, 98, 99], BASE = [29, 38, 51];
/** Colour runs from the background (zero) to blue or red. The root keeps small values visible. */
const tone = (v, max, light = 1) => {
  const w = .12 + .88 * Math.sqrt(Math.min(1, Math.abs(v) / max));
  return `rgb(${(v >= 0 ? POS : NEG).map((c, i) => Math.round((BASE[i] + (c - BASE[i]) * w) * light)).join(",")})`;
};
const biggest = m => Math.max(...m.values.flat().map(Math.abs)) || 1;
const label = k => num(k, k % 1 ? 1 : 0);
const legend = () => h("div", { class: "legend" }, [["Positive", POS], ["Negative", NEG]].map(([n, c]) =>
  h("span", {}, h("i", { class: "box", style: `background:rgb(${c})` }), n)));

export function grid(m, fmt) {
  const max = biggest(m), near = m.strikes.reduce((a, b) => Math.abs(b - m.spot) < Math.abs(a - m.spot) ? b : a);
  // Strikes run down the side, highest first, as in an option chain.
  const rows = m.strikes.map((k, i) => [k, i]).reverse();
  return h("div", {}, legend(), h("div", { class: "scroll heat", style: "max-height:620px" }, h("table", {},
    h("thead", {}, h("tr", {}, h("th", { class: "left" }, "Strike"), m.expiries.map(e => h("th", { style: "text-align:center" }, e.expiry.slice(5), h("br"), `${e.dte}d`)))),
    h("tbody", {}, rows.map(([k, i]) => h("tr", {}, h("th", { class: "left", style: k === near && "color:var(--ink);font-weight:700" }, label(k), k === near && " ◂ spot"),
      m.values.map(row => row[i] ? h("td", { style: `background:${tone(row[i], max)};color:${Math.abs(row[i]) > max * .45 ? "#0b0b0b" : "#fff"}` }, fmt(row[i])) : h("td", {}, ""))))))));
}

export function columns(m, fmt, view) {
  const canvas = h("canvas", { tabindex: 0, role: "img", "aria-label": "Exposure by strike and expiry in 3D. Drag or use the arrow keys to turn it. The map view has the same numbers.", style: "display:block;width:100%;touch-action:pan-y;cursor:grab" });
  const tip = h("div", { class: "tip", hidden: true }), box = h("div", { class: "chart" }, canvas, tip);
  const nx = m.strikes.length, nz = m.expiries.length, max = biggest(m), g = canvas.getContext("2d");
  const H = 520, TALL = .62, WIDE = 1.45, sx = 2 * WIDE / nx, sz = 1.5 / nz;
  let W = 0, tops = [];

  function draw() {
    const ratio = devicePixelRatio || 1;
    canvas.width = W * ratio; canvas.height = H * ratio; canvas.style.height = H + "px";
    g.setTransform(ratio, 0, 0, ratio, 0, 0); g.clearRect(0, 0, W, H);
    const css = getComputedStyle(document.documentElement), ink = css.getPropertyValue("--ink-2"), line = css.getPropertyValue("--axis");
    const [cy, sy, cp, sp] = [Math.cos(view.yaw), Math.sin(view.yaw), Math.cos(view.pitch), Math.sin(view.pitch)];
    const depth = (x, z) => x * sy + z * cy;                       // larger is nearer
    const flat = (x, y, z) => [x * cy - z * sy, depth(x, z) * sp - y * cp];
    // Fit the whole block into the canvas, whichever way it is turned, leaving room for the labels.
    const X = i => -WIDE + i * sx, Z = j => -.75 + j * sz;
    const corners = [-WIDE, WIDE].flatMap(x => [-.75, .75].map(z => flat(x, 0, z))).concat(
      m.values.flatMap((row, j) => row.map((v, i) => flat(X(i + .5), Math.abs(v) / max * TALL, Z(j + .5)))));
    const [l, r, t, b] = [Math.min(...corners.map(c => c[0])), Math.max(...corners.map(c => c[0])), Math.min(...corners.map(c => c[1])), Math.max(...corners.map(c => c[1]))];
    const scale = Math.min((W - 190) / (r - l), (H - 76) / (b - t));
    const at = (x, y, z) => { const [u, v] = flat(x, y, z); return [W / 2 + (u - (l + r) / 2) * scale, (H - 30) / 2 + (v - (t + b) / 2) * scale]; };
    const face = (pts, fill, stroke) => {
      g.beginPath(); pts.forEach((p, i) => i ? g.lineTo(...p) : g.moveTo(...p)); g.closePath();
      if (fill) { g.fillStyle = fill; g.fill(); }
      if (stroke) { g.strokeStyle = stroke; g.lineWidth = 1; g.stroke(); }
    };
    const nearZ = cy >= 0 ? .75 : -.75, nearX = sy >= 0 ? WIDE : -WIDE;
    const floor = () => {
      face([at(-WIDE, 0, -.75), at(WIDE, 0, -.75), at(WIDE, 0, .75), at(-WIDE, 0, .75)], "rgba(154,167,184,.07)", line);
      const p = X((m.spot - m.strikes[0]) / m.step + .5);
      g.strokeStyle = "#edf1f7"; g.setLineDash([6, 4]); g.lineWidth = 1.5;
      g.beginPath(); g.moveTo(...at(p, 0, -.75)); g.lineTo(...at(p, 0, .75)); g.stroke(); g.setLineDash([]);
    };
    const cells = [];
    m.values.forEach((row, j) => row.forEach((v, i) => v && cells.push({ i, j, v, d: depth(X(i + .5), Z(j + .5)) })));
    cells.sort((a, b) => a.d - b.d);
    tops = [];
    const bar = ({ i, j, v }) => {
      const x0 = X(i + .1), x1 = X(i + .9), z0 = Z(j + .14), z1 = Z(j + .86), y = Math.abs(v) / max * TALL;
      const zf = cy >= 0 ? z1 : z0, xf = sy >= 0 ? x1 : x0;
      const a = [at(x0, 0, zf), at(x1, 0, zf), at(x1, y, zf), at(x0, y, zf)], b = [at(xf, 0, z0), at(xf, 0, z1), at(xf, y, z1), at(xf, y, z0)];
      const c = [at(x0, y, z0), at(x1, y, z0), at(x1, y, z1), at(x0, y, z1)];
      face(a, tone(v, max, .8)); face(b, tone(v, max, .62)); face(c, tone(v, max, 1), "rgba(12,16,22,.55)");
      tops.push({ i, j, v, faces: [a, b, c] });
    };
    // Every column rises from the floor, so none is hidden beneath it: height is size and colour is sign.
    floor(); cells.forEach(bar);
    g.fillStyle = ink; g.font = "11px system-ui, sans-serif"; g.textBaseline = "middle"; g.textAlign = "center";
    const every = Math.ceil(nx / 9), out = 1.1;
    m.strikes.forEach((k, i) => { if (i % every === 0) g.fillText(label(k), ...at(X(i + .5), 0, nearZ * out)); });
    const skip = Math.ceil(nz / 8);
    g.textAlign = nearX * cy >= 0 ? "left" : "right";
    m.expiries.forEach((e, j) => { if (j % skip === 0) g.fillText(`${e.expiry.slice(5)} (${e.dte}d)`, ...at(nearX * 1.04, 0, Z(j + .5))); });
    g.fillStyle = "#edf1f7"; g.textAlign = "center";
    const [px, py] = at(X((m.spot - m.strikes[0]) / m.step + .5), 0, nearZ * 1.27);
    g.fillText(`Spot ${num(m.spot)}`, px, py);
  }
  const inside = (pts, x, y) => pts.reduce((hit, [ax, ay], i) => {
    const [bx, by] = pts[(i + 1) % pts.length];
    return (ay > y) !== (by > y) && x < (bx - ax) * (y - ay) / (by - ay) + ax ? !hit : hit;
  }, false);
  const turn = (dx, dy) => { view.yaw += dx; view.pitch = Math.max(.15, Math.min(1.45, view.pitch + dy)); tip.hidden = true; draw(); };
  let from = null;
  canvas.addEventListener("pointerdown", e => { from = [e.clientX, e.clientY]; canvas.setPointerCapture(e.pointerId); canvas.style.cursor = "grabbing"; });
  const stop = () => { from = null; canvas.style.cursor = "grab"; };
  canvas.addEventListener("pointerup", stop); canvas.addEventListener("pointercancel", stop);
  canvas.addEventListener("pointermove", e => {
    if (from) { turn((from[0] - e.clientX) * .008, (e.clientY - from[1]) * .006); from = [e.clientX, e.clientY]; return; }
    const r = canvas.getBoundingClientRect(), x = e.clientX - r.left, y = e.clientY - r.top;
    const hit = tops.findLast(t => t.faces.some(f => inside(f, x, y)));
    tip.hidden = !hit;
    if (!hit) return;
    const ex = m.expiries[hit.j];
    tip.replaceChildren(h("div", {}, `Strike ${label(m.strikes[hit.i])}, ${ex.expiry} (${ex.dte}d)`), h("div", {}, h("b", {}, fmt(hit.v))));
    tip.style.top = Math.max(0, y - 56) + "px";
    tip.style.left = x > W / 2 ? "auto" : x + 12 + "px"; tip.style.right = x > W / 2 ? W - x + 12 + "px" : "auto";
  });
  canvas.addEventListener("pointerleave", () => tip.hidden = true);
  canvas.addEventListener("keydown", e => {
    const d = { ArrowLeft: [.1, 0], ArrowRight: [-.1, 0], ArrowUp: [0, -.08], ArrowDown: [0, .08] }[e.key];
    if (d) { e.preventDefault(); turn(...d); }
  });
  new ResizeObserver(([e]) => { const w = Math.round(e.contentRect.width); if (w && w !== W) { W = w; draw(); } }).observe(box);
  return h("div", {}, legend(), box);
}
export const START_VIEW = () => ({ yaw: -.55, pitch: .62 });
