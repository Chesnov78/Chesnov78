import { h, num, pct, usd, compact, signClass, tile, table, chart, heatmap } from "./ui.js";
import { explorerTab } from "./explorer.js";
import { HELP, helpButton } from "./help.js";
import { portfolioTab } from "./portfolio.js";
import { rangeTab } from "./range.js";
import { calendarTab, chartMarks, LEGEND } from "./calendar.js";
import { columns, grid, START_VIEW } from "./map3d.js";

const $ = id => document.getElementById(id);
const state = { symbols: [], symbol: null, date: null, tab: "data", x: null, strategies: [],
  slippage: 0.5, commission: 0.65, marginRate: null, maxDte: "", metric: "gamma", flat: false, view: START_VIEW(), atrDays: 45, atrExpiry: null, smiles: [], bt: null, runs: [] };
const COLORS = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)"];

async function api(path, { method = "GET", body, form, ...query } = {}) {
  const qs = new URLSearchParams(Object.entries(query).filter(([, v]) => v != null && v !== ""));
  const res = await fetch(`/api/${path}${qs.size ? "?" + qs : ""}`, {
    method, body: form ?? (body && JSON.stringify(body)), headers: body ? { "Content-Type": "application/json" } : {} });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail
    : Array.isArray(data.detail) ? data.detail.map(d => `${d.loc.slice(1).join(" ")}: ${d.msg}`).join("; ") : `Request failed (${res.status})`);
  return data;
}
let toastTimer;
function toast(msg) {
  $("toast").textContent = msg; $("toast").hidden = false;
  clearTimeout(toastTimer); toastTimer = setTimeout(() => $("toast").hidden = true, 6000);
}
/** Click handler that disables its button while running and reports errors. */
const act = fn => async e => {
  const b = e?.currentTarget; if (b) b.disabled = true;
  try { await fn(e); } catch (err) { toast(err.message); } finally { if (b) b.disabled = false; }
};
// state.date is a moment: "YYYY-MM-DD" for the close, or "YYYY-MM-DD HH:MM" for an intraday snapshot.
const current = () => state.symbols.find(q => q.symbol === state.symbol);
const dates = () => current()?.dates ?? [];
const times = day => current()?.times[day] ?? [];
const day = () => state.date?.slice(0, 10);
const exists = m => m != null && dates().includes(m.slice(0, 10)) && (m.length === 10 || times(m.slice(0, 10)).includes(m.slice(11)));
const here = () => ({ symbol: state.symbol, date: state.date });
const legText = l => l.type === "S" ? `${l.qty > 0 ? "+" : ""}${l.qty * 100} shares`
  : `${l.qty > 0 ? "+" : ""}${l.qty} ${l.expiry} ${num(l.strike, l.strike % 1 ? 2 : 0)} ${l.type === "C" ? "call" : "put"}`;
// `title` is a string, or [title, help key] where the title varies or is missing.
const card = (named, sub, ...kids) => {
  const [title, key] = Array.isArray(named) ? named : [named, named];
  return h("section", { class: "card" }, HELP[key] && helpButton(key), title && h("h2", {}, title), sub && h("p", { class: "sub" }, sub), ...kids);
};
const field = (label, input) => h("label", {}, label, input);
const numberInput = (value, onchange, attrs = {}) => h("input", { type: "number", value: value ?? "", onchange: e => onchange(e.target.value === "" ? null : +e.target.value), ...attrs });
const select = (options, value, onchange) => {
  const el = h("select", { onchange: e => onchange(e.target.value) }, options.map(([v, t]) => h("option", { value: v }, t)));
  el.value = value; return el;
};
const costFields = () => [
  field("Fill (0 mid – 1 full spread)", numberInput(state.slippage, v => { state.slippage = v ?? 0.5; render(); }, { min: 0, max: 1, step: .1 })),
  field("Commission / contract", numberInput(state.commission, v => state.commission = v ?? 0, { min: 0, step: .05 })),
  field("Naked margin %", numberInput(state.marginRate, v => { state.marginRate = v == null ? null : Math.min(100, Math.max(10, v)); render(); }, { min: 10, max: 100, step: 1, placeholder: "auto", title: "Share of the underlying's value your broker asks for an uncovered short option. Blank uses 15% for broad indexes and 20% for everything else." }))];
const marginRate = () => state.marginRate == null ? null : state.marginRate / 100;

// ---- clock: the simulated "today" every screen is evaluated at

async function loadSymbols(prefer) {
  state.symbols = await api("symbols");
  const names = state.symbols.map(q => q.symbol);
  if (prefer && names.includes(prefer)) state.symbol = prefer;
  if (!names.includes(state.symbol)) state.symbol = names[0] ?? null;
  $("symbol").replaceChildren(...names.map(n => h("option", { value: n }, n)));
  $("symbol").value = state.symbol ?? "";
  $("clock").hidden = !state.symbol;
  if (!exists(state.date)) state.date = dates().at(-1) ?? null;
}
function setDate(d) {
  const all = dates();
  const to = all.findLast(x => x <= d) ?? all[0], same = to + state.date.slice(10);
  state.date = exists(same) ? same : to;  // keep the time of day if that day has it
  render();
}
document.addEventListener("keydown", e => {
  if (!state.symbol || e.target.closest("input, select, textarea")) return;
  const n = { "[": -1, "]": 1 }[e.key], t = { ",": -1, ".": 1 }[e.key];
  if (n) step(n); else if (t) stepTime(t);
});
const step = n => { const all = dates(); setDate(all[Math.max(0, Math.min(all.length - 1, all.indexOf(day()) + n))]); };
/** Move one snapshot, running on into the next or previous day. */
const stepTime = n => {
  const all = dates().flatMap(d => [...times(d).map(t => `${d} ${t}`), d]);
  const to = all[all.indexOf(state.date) + n];
  if (to) { state.date = to; render(); }
};

// ---- play: walk forward until stopped, so that a position can be adjusted on the way

let playing = null;
function pause(message) {
  if (!playing) return;
  playing = null; $("play").textContent = "▶ Play"; $("play").classList.add("primary");
  if (message) toast(message);
}
const nextMoment = () => {
  const all = $("unit").value === "time" ? dates().flatMap(d => [...times(d).map(t => `${d} ${t}`), d]) : dates();
  return $("unit").value === "time" ? all[all.indexOf(state.date) + 1] : all[all.indexOf(day()) + (state.date.length > 10 ? 0 : 1)];
};
async function play() {
  if (playing) return pause();
  if (state.x?.pending.length) return toast(state.x.trade ? "Execute or discard the adjustment first, then press Play." : "Open the trade first, then press Play.");
  const run = playing = {};
  $("play").textContent = "❚❚ Pause"; $("play").classList.remove("primary");
  if (state.tab !== "explore") { state.tab = "explore"; await render(); }
  for (let moved = false; playing === run; moved = true) {
    const to = nextMoment(), open = state.x?.live;
    if (!to) return pause("This is the last loaded date. Download more history on the Data tab to play on.");
    if (moved && open?.closed) return pause("The trade is finished.");
    // The last chance to act on a contract is the stop before it settles.
    if (moved && open?.front && (to + " 16:00").slice(0, 16) >= open.front + " 16:00") return pause(`Paused: contracts of ${open.front} settle at the next step. Close or roll them now, or press Play to let them expire.`);
    const started = Date.now();
    state.date = to;
    await render();
    await new Promise(r => setTimeout(r, Math.max(50, +$("pace").value - (Date.now() - started))));
  }
}
$("play").addEventListener("click", () => play().catch(e => pause(e.message)));
// Touching anything on the page means it is time to act.
document.addEventListener("pointerdown", e => { if (playing && e.target.closest("button, input, select") && !e.target.closest(".player")) pause(); }, true);
document.addEventListener("keydown", e => {
  if (e.key !== " " || document.querySelector("dialog[open]") || !state.symbol || e.target.closest("input, select, textarea, button, summary")) return;
  e.preventDefault(); $("play").click();
});
$("time").addEventListener("change", e => { state.date = day() + (e.target.value ? " " + e.target.value : ""); render(); });
$("timesteps").append(...[[-1, "◂", "Previous snapshot"], [1, "▸", "Next snapshot"]].map(([n, t, label]) => h("button", { onclick: () => stepTime(n), "aria-label": label, title: label }, t)));
$("date").addEventListener("change", e => e.target.value && setDate(e.target.value));
$("symbol").addEventListener("change", e => {
  state.symbol = e.target.value; state.x = null; state.runs = []; state.smiles = []; state.atrExpiry = null;
  if (state.bt) state.bt.start = state.bt.end = null;
  if (!exists(state.date)) state.date = dates().includes(day()) ? day() : dates().at(-1);
  render();
});
document.querySelector(".steps").append(...[[-5, "−5"], [-1, "−1"], [1, "+1"], [5, "+5"]].map(([n, t]) =>
  h("button", { onclick: () => step(n), "aria-label": `${n > 0 ? "Forward" : "Back"} ${Math.abs(n)} trading day${Math.abs(n) > 1 ? "s" : ""}` }, t)));

// ---- data

async function dataTab() {
  const file = h("input", { type: "file", multiple: true, accept: ".csv,.txt,.gz,.zip" });
  const symbol = h("input", { placeholder: "e.g. SPY", size: 10 });
  const rate = h("input", { type: "number", value: 4, step: .1, min: 0, max: 20 });
  const log = h("div", {});
  const report = (name, r) => log.append(h("p", {}, h("b", {}, name), `: ${num(r.quotes, 0)} quotes and ${num(r.prices, 0)} prices for ${r.symbols.join(", ")}, ${num(r.days, 0)} days analysed`
    + (r.dropped ? `; ${num(r.dropped, 0)} unusable rows skipped` : "") + "."), ...r.warnings.map(w => h("p", { class: "note" }, w)));
  const upload = act(async () => {
    if (!file.files.length) throw new Error("Choose a file first.");
    log.replaceChildren();
    for (const f of file.files) {
      const line = h("p", {}, `Importing ${f.name}…`); log.append(line);
      const form = new FormData();
      form.append("file", f); form.append("symbol", symbol.value); form.append("rate", rate.value / 100);
      try { const r = await api("import", { method: "POST", form }); line.remove(); report(f.name, r); await loadSymbols(r.symbols[0]); }
      catch (e) { line.className = "note"; line.textContent = `${f.name}: ${e.message}`; }
    }
    renderList(); syncClock();
  });
  const demo = act(async () => {
    log.replaceChildren(h("p", {}, "Generating sample data. This takes several seconds…"));
    const r = await api("demo", { method: "POST" }); log.replaceChildren(); report("Sample data", r);
    await loadSymbols("DEMO"); renderList(); syncClock();
  });
  const list = h("div", {});
  const renderList = () => list.replaceChildren(state.symbols.length ? table(["Symbol", "From", "To", "Days", "Quotes", "Intraday days", ""], state.symbols.map(q =>
    [q.symbol, q.dates[0], q.dates.at(-1), num(q.dates.length, 0), num(q.quotes, 0), num(Object.keys(q.times).length, 0), h("button", { class: "danger", onclick: act(async () => {
      if (!confirm(`Delete all ${q.symbol} data and its trades?`)) return;
      await api(`symbols/${encodeURIComponent(q.symbol)}`, { method: "DELETE" }); state.x = null; state.runs = []; await loadSymbols(); render();
    }) }, "Delete")])) : h("div", { class: "empty" }, "No data yet. Import a file or load the sample data."));
  renderList();

  // Provider downloads run on the server, so leaving this tab does not stop them.
  const job = await api("download");
  const past = new Date(); past.setMonth(past.getMonth() - 3);
  const dl = { symbol: h("input", { placeholder: "e.g. SPY", size: 8 }), start: h("input", { type: "date", value: past.toISOString().slice(0, 10) }),
    end: h("input", { type: "date", value: new Date().toISOString().slice(0, 10) }), dte: h("input", { type: "number", value: 90, min: 1 }),
    interval: select([["day", "Daily closes only"], ["1h", "Every hour"], ["30m", "Every 30 minutes"], ["15m", "Every 15 minutes"], ["5m", "Every 5 minutes"]], "day", v => {
      const ago = new Date(); if (v === "day") ago.setMonth(ago.getMonth() - 3); else ago.setDate(ago.getDate() - 7);
      dl.start.value = ago.toISOString().slice(0, 10); dl.dte.value = v === "day" ? 90 : 30;  // intraday is far slower to download
    }) };
  const status = h("div", { role: "status" });
  const showJob = j => status.replaceChildren(...(j.running
    ? [h("p", {}, j.total ? `Downloading ${j.date}: day ${j.done + 1} of ${j.total}. ` : "Connecting… ", h("button", { onclick: act(() => api("download/stop", { method: "POST" })) }, "Stop"))]
    : j.error ? [h("p", { class: "note" }, j.error)]
    : j.result ? [h("p", {}, `${j.result.symbol}: ${num(j.result.days, 0)} days and ${num(j.result.quotes, 0)} quotes saved${j.result.snapshots != null ? `, including ${num(j.result.snapshots, 0)} intraday snapshots on ${num(j.result.intraday_days, 0)} days` : ""}.${j.result.already ? ` ${num(j.result.already, 0)} daily closes were already here.` : ""}${j.result.intraday_already ? ` ${num(j.result.intraday_already, 0)} intraday days were already here.` : ""}`), ...j.result.warnings.map(w => h("p", { class: "note" }, w))] : []));
  const watch = async () => {
    for (;;) {
      const j = await api("download"); showJob(j);
      if (!j.running) { await loadSymbols(j.result?.symbol); renderList(); syncClock(); return; }
      await new Promise(r => setTimeout(r, 1000));
      if (!status.isConnected) return;
    }
  };
  const start = provider => act(async () => {
    if (!dl.symbol.value.trim()) throw new Error("Enter a symbol.");
    await api("download", { method: "POST", body: { provider, interval: dl.interval.value, symbol: dl.symbol.value.trim(), start: dl.start.value || null, end: dl.end.value || null, max_dte: +dl.dte.value || 90, rate: rate.value / 100 } });
    await watch();
  });
  showJob(job);
  if (job.running) setTimeout(() => watch().catch(e => toast(e.message)), 500);
  const missing = [["theta", "THETADATA_API_KEY"], ["massive", "MASSIVE_API_KEY"]].filter(([k]) => !job.configured[k]).map(([, v]) => v);
  return [
    card("Download from your provider", "Theta Data fills in history with open interest, daily or intraday. Intraday takes roughly 10 to 60 seconds per day and can be stopped and resumed. Massive saves the current chain only.",
      missing.length > 0 && h("p", { class: "note" }, `To connect, add ${missing.join(" and ")} to the .env file in the project folder.`),
      h("div", { class: "row" }, field("Symbol", dl.symbol), field("Detail", dl.interval), field("From", dl.start), field("To", dl.end), field("Longest expiry (days)", dl.dte),
        h("button", { class: "primary", disabled: !job.configured.theta, onclick: start("theta") }, "Download from Theta Data"),
        h("button", { disabled: !job.configured.massive, onclick: start("massive") }, "Save today's chain from Massive")), status),
    card("Import option data", "CSV files from your provider (.csv, .txt, .gz or .zip). Columns are detected automatically: one row per contract, one row per strike with calls and puts side by side, or OCC contract symbols.",
      h("div", { class: "row" }, field("Files", file), field("Symbol (if not in the file)", symbol), field("Risk-free rate %", rate), h("button", { class: "primary", onclick: upload }, "Import")), log),
    card("Loaded data", null, list),
    card("Sample data", "About 18 months of made-up daily chains under the symbol DEMO. Use it to learn the app, not to judge a strategy.", h("button", { onclick: demo }, "Load sample data")),
  ];
}

// ---- volatility

const interp = (x, xs, ys) => {
  if (x < xs[0] || x > xs.at(-1)) return null;
  const i = Math.max(1, xs.findIndex(v => v >= x));
  return ys[i - 1] + (x - xs[i - 1]) / (xs[i] - xs[i - 1]) * (ys[i] - ys[i - 1]);
};
async function volTab() {
  const v = await api("vol", here()), marks = await chartMarks(api, here, v.history[0][0]);
  if (!v.smiles.length) return [card("Implied volatility", null, h("div", { class: "empty" }, "No implied volatilities could be solved on this date."))];
  const has = new Set(v.smiles.map(q => q.expiry));
  let chosen = state.smiles.filter(e => has.has(e));
  if (!chosen.length) chosen = [...new Set([7, 30, 90].map(d => v.smiles.reduce((a, b) => Math.abs(b.dte - d) < Math.abs(a.dte - d) ? b : a).expiry))];
  const picked = v.smiles.filter(q => chosen.includes(q.expiry));
  const mny = [80, 85, 90, 95, 97.5, 100, 102.5, 105, 110, 115, 120];
  return [
    card("Implied volatility", "Solved from mid prices, with the forward for each expiry taken from put-call parity.", h("div", { class: "tiles" },
      tile("30-day IV", pct(v.now.iv30)), tile("20-day realised", pct(v.now.rv20)), tile("IV rank (1y)", num(v.now.iv_rank, 0)), tile("IV percentile (1y)", num(v.now.iv_pct, 0)),
      tile("25Δ put − call skew", v.now.skew25 == null ? "–" : num(v.now.skew25 * 100, 1) + " pts")),
      v.now.iv_rank == null && h("p", { class: "sub" }, "IV rank and percentile need at least 60 days of history.")),
    h("div", { class: "two" },
      card("Smile", "Out-of-the-money options. Pick up to three expiries.",
        h("div", { class: "row", style: "margin-bottom:8px" }, [0, 1, 2].map(i => select([["", "None"], ...v.smiles.map(q => [q.expiry, `${q.expiry} (${q.dte}d)`])], chosen[i] ?? "",
          e => { const n = [...chosen]; n[i] = e; state.smiles = [...new Set(n.filter(Boolean))]; render(); })).map((el, i) => field(`Expiry ${i + 1}`, el))),
        chart({ xname: "Strike", yfmt: x => pct(x), refs: [{ x: v.spot, label: `Spot ${num(v.spot)}` }], series: picked.map((q, i) => ({ name: `${q.expiry} (${q.dte}d)`, color: COLORS[i], points: q.strikes.map((k, j) => [k, q.ivs[j]]) })) })),
      card("Term structure", "At-the-money IV by days to expiry.", chart({ xname: "Days", yfmt: x => pct(x), series: [{ name: "ATM IV", color: COLORS[0], points: v.smiles.map(q => [q.dte, q.atm_iv]) }] }))),
    card("Surface", "IV by expiry and strike as a percentage of spot.", heatmap(mny.map(m => m + "%"), v.smiles.map(q => ({ name: `${q.expiry} (${q.dte}d)`, values: mny.map(m => interp(m / 100 * v.spot, q.strikes, q.ivs)) })), x => pct(x))),
    card("Implied vs realised", "30-day implied and trailing 20-day realised volatility. " + LEGEND, chart({ dates: true, marks, yfmt: x => pct(x), series: [
      { name: "30-day IV", color: COLORS[0], points: v.history.map(r => [r[0], r[1]]) }, { name: "20-day realised", color: COLORS[1], points: v.history.map(r => [r[0], r[2]]) }] })),
  ];
}

// ---- gamma

const METRICS = {
  gamma: ["Gamma", "How much dealers' delta grows if the price rises 1%.", compact],
  vanna: ["Vanna", "How much dealers' delta grows if implied volatility rises one point. Matters most when IV jumps or collapses.", compact],
  charm: ["Charm", "How much dealers' delta changes by this time tomorrow if nothing else moves. Matters most near expiry.", compact],
  oi: ["Open interest", "Open calls minus open puts, in contracts.", v => num(v, 0)] };
function exposureCard(first) {
  const box = h("div", {}), about = h("p", { class: "sub" }), note = h("p", { class: "sub", style: "margin:10px 0 0" });
  let m = first;
  const draw = () => {
    const [, text, fmt] = METRICS[state.metric];
    about.textContent = text; reset.hidden = state.flat;
    note.textContent = m.strikes.length ? `Net ${fmt(m.net)}. The picture holds ${pct(m.shown, 0)} of the total; far strikes and later expiries are left out.${state.flat ? "" : " Height is size and colour is sign. Drag to turn it."}` : "";
    box.replaceChildren(m.strikes.length ? (state.flat ? grid(m, fmt) : columns(m, fmt, state.view)) : h("div", { class: "empty" }, "This needs open interest."));
  };
  const reload = act(async () => { m = await api("exposure", { ...here(), metric: state.metric, max_dte: state.maxDte }); draw(); });
  const look = h("button", { onclick: () => { state.flat = !state.flat; look.textContent = state.flat ? "Show in 3D" : "Show as a map"; draw(); } }, state.flat ? "Show in 3D" : "Show as a map");
  const reset = h("button", { onclick: () => { Object.assign(state.view, START_VIEW()); draw(); } }, "Reset view");
  draw();
  return card("By strike and expiry", null, about, h("div", { class: "row", style: "margin-bottom:10px" },
    field("Measure", select(Object.entries(METRICS).map(([k, [n]]) => [k, n]), state.metric, v => { state.metric = v; reload(); })), look,
    reset), box, note);
}
async function gammaTab() {
  const [g, map] = await Promise.all([api("gex", { ...here(), max_dte: state.maxDte }), api("exposure", { ...here(), metric: state.metric, max_dte: state.maxDte })]);
  const filter = card([null, "Expiry filter"], null, h("div", { class: "row" }, field("Expiries included", select([["", "All"], ["7", "Next 7 days"], ["30", "Next 30 days"], ["60", "Next 60 days"]], state.maxDte, v => { state.maxDte = v; render(); }))));
  if (!g.strikes.length) return [filter, card("Gamma exposure", null, h("div", { class: "empty" }, "Gamma exposure needs open interest, and there is none for this selection."))];
  const refs = [{ x: g.spot, label: `Spot ${num(g.spot)}` }, ...(g.flip ? [{ x: g.flip, label: `Gamma flip ${num(g.flip)}` }] : [])];
  return [filter,
    card("Gamma exposure", "Dollars dealers would need to trade per 1% move, assuming they are long calls and short puts. That positioning is a convention, not something the data shows.", h("div", { class: "tiles" },
      tile("Net GEX per 1%", compact(g.net_gex)), tile("Regime", g.net_gex > 0 ? "Positive: dampens moves" : "Negative: amplifies moves"), tile("Gamma flip", num(g.flip)), tile("Call wall", num(g.call_wall)), tile("Put wall", num(g.put_wall)))),
    h("div", { class: "two" },
      card("Net GEX by strike", "Strikes within 15% of spot.", chart({ bars: true, xname: "Strike", yfmt: compact, refs, series: [{ name: "Net GEX", color: COLORS[0], points: g.strikes.filter(q => Math.abs(q.strike / g.spot - 1) <= .15).map(q => [q.strike, q.net]) }] })),
      card("GEX profile", "Total exposure if spot moved to each price, holding IV fixed.", chart({ xname: "Spot", yfmt: compact, zero: true, refs, series: [{ name: "Net GEX", color: COLORS[0], points: g.profile }] }))),
    exposureCard(map),
    g.today.length > 1 && card([`Net GEX through ${day()}`, "Net GEX through the day"], "All expiries, with that morning's open interest.", chart({ dates: true, zero: true, yfmt: compact, height: 200, series: [{ name: "Net GEX", color: COLORS[0], points: g.today }] })),
    card("Net GEX over time", "All expiries.", chart({ dates: true, zero: true, yfmt: compact, series: [{ name: "Net GEX", color: COLORS[0], points: g.history }] })),
  ].filter(Boolean);
}

// ---- backtest

const copyLegs = id => structuredClone(state.strategies.find(t => t.id === id).legs);
async function backtestTab() {
  const b = state.bt ??= { strategy: "bull_put_spread", legs: copyLegs("bull_put_spread"), start: null, end: null, dte: 45, contracts: 1, every: 5, max_open: 3, profit_target: 50, stop_loss: 200, exit_dte: 21, capital: 100000, margin: "regt", avoid: "none", avoid_days: 3, min_iv_rank: null, max_iv_rank: null, gex: "any" };
  b.start ??= dates()[0]; b.end ??= dates().at(-1);
  const n = (label, key, attrs) => field(label, numberInput(b[key], v => b[key] = v, attrs));
  const legRow = (l, i) => [select([["C", "Call"], ["P", "Put"], ["S", "100 shares"]], l.type, v => { l.type = v; if (v !== "S") l.by ??= "atm"; render(); }),
    numberInput(l.qty, v => l.qty = Math.trunc(v ?? 0), { step: 1, "aria-label": "Quantity" }),
    l.type === "S" ? "–" : select([["delta", "Delta"], ["atm", "At the money"], ["atr", "ATRs from spot"], ["leg", "Same strike as leg"]], l.by, v => { l.by = v; l.value = v === "delta" ? .3 : v === "atr" ? 3 : 0; render(); }),
    l.type === "S" || l.by === "atm" ? "–" : l.by === "leg" ? numberInput(l.value + 1, v => l.value = (v ?? 1) - 1, { min: 1, step: 1, "aria-label": "Leg number" }) : l.by === "atr" ? numberInput(l.value, v => l.value = Math.max(.1, v ?? 3), { min: .1, step: .5, "aria-label": "ATRs from spot" }) : numberInput(l.value, v => l.value = v ?? .3, { min: .01, max: .99, step: .01, "aria-label": "Delta" }),
    l.type === "S" ? "–" : numberInput(l.dte ?? 1, v => l.dte = v || 1, { min: .1, step: .5, "aria-label": "Expiry multiple" }),
    h("button", { "aria-label": "Remove leg", onclick: () => { b.legs.splice(i, 1); render(); } }, "✕")];
  const run = act(async () => {
    if (!b.legs.length) throw new Error("Add at least one leg.");
    const { strategy, ...body } = b;
    $("main").classList.add("busy");
    const r = await api("backtest", { method: "POST", body: { ...body, legs: b.legs.map(l => ({ by: "atm", value: 0, ...l })), symbol: state.symbol, slippage: state.slippage, commission: state.commission, margin_rate: marginRate() } });
    const base = state.strategies.find(t => t.id === strategy);
    const edited = JSON.stringify(base.legs) !== JSON.stringify(b.legs);
    const filters = [b.min_iv_rank != null && `IVR≥${b.min_iv_rank}`, b.max_iv_rank != null && `IVR≤${b.max_iv_rank}`, b.gex !== "any" && `${b.gex} gamma`, b.margin === "portfolio" && "portfolio margin", b.avoid !== "none" && `no ${b.avoid === "major" ? "events" : b.avoid.toUpperCase()} within ${b.avoid_days}d`].filter(Boolean).join(", ");
    const slot = [0, 1, 2, 3].find(i => !state.runs.some(q => q.slot === i)) ?? state.runs[0].slot;
    state.runs = state.runs.filter(q => q.slot !== slot);
    state.runs.push({ ...r, slot, name: `${base.name}${edited ? " (edited)" : ""}, ${b.dte}d${filters ? ", " + filters : ""}` });
    await render();
  });
  const out = [card("Strategy", "Runs on daily closes. Run several strategies to compare them; the four most recent are kept.",
    h("div", { class: "row" }, field("Template", select(state.strategies.map(t => [t.id, t.name]), b.strategy, v => { b.strategy = v; b.legs = copyLegs(v); render(); })),
      field("From", h("input", { type: "date", value: b.start, onchange: e => b.start = e.target.value || dates()[0] })), field("To", h("input", { type: "date", value: b.end, onchange: e => b.end = e.target.value || dates().at(-1) })),
      n("Days to expiry", "dte", { min: 1 }), n("Contracts", "contracts", { min: 1 }), n("Enter every N days", "every", { min: 1 }), n("Max open", "max_open", { min: 1 }), n("Starting capital", "capital", { min: 1, style: "width:110px" })),
    h("div", { style: "margin:12px 0" }, table(["Leg", "Quantity", "Strike by", "Value", "Expiry ×", ""], b.legs.map(legRow)), h("button", { style: "margin-top:8px", onclick: () => { b.legs.push({ type: "C", qty: 1, by: "delta", value: .3 }); render(); } }, "Add leg")),
    h("div", { class: "row" }, n("Profit target %", "profit_target", { min: 0 }), n("Stop loss %", "stop_loss", { min: 0 }), n("Exit at days left", "exit_dte", { min: 0 }), n("Min IV rank", "min_iv_rank", { min: 0, max: 100 }), n("Max IV rank", "max_iv_rank", { min: 0, max: 100 }),
      field("Dealer gamma", select([["any", "Any"], ["positive", "Positive only"], ["negative", "Negative only"]], b.gex, v => b.gex = v)), field("Skip entry before", select([["none", "No filter"], ["major", "Fed, inflation or jobs"], ["fomc", "Fed decision"], ["cpi", "Inflation report"], ["jobs", "Jobs report"]], b.avoid, v => { b.avoid = v; render(); })), b.avoid !== "none" && n("Days before event", "avoid_days", { min: 1, max: 30 }), field("Margin rules", select([["regt", "Strategy (Reg T)"], ["portfolio", "Portfolio"]], b.margin, v => b.margin = v)), ...costFields(), h("button", { class: "primary", onclick: run }, "Run backtest")),
    h("p", { class: "sub", style: "margin:10px 0 0" }, "Profit target and stop are percentages of the premium paid or received at entry. Leave blank to switch off. A trade is skipped when the account cannot cover its margin."))];
  if (!state.runs.length) return out;
  const runs = [...state.runs].sort((x, y) => x.slot - y.slot), last = state.runs.at(-1);
  const st = f => runs.map(f);
  const row = (name, f, cls) => [name, ...runs.map(r => h("td", { class: cls ? signClass(cls(r.stats)) : "" }, f(r.stats)))];
  out.push(card("Results", "Profit and loss after commissions, on past data. This is not a forecast. Margin is an estimate; early assignment is not modelled.",
    chart({ dates: true, zero: true, yfmt: v => usd(v), series: runs.map(r => ({ name: r.name, color: COLORS[r.slot], points: r.dates.map((d, i) => [d, r.equity[i] - (r.equity.at(-1) - r.stats.total_pnl)]) })) }),
    h("div", { style: "margin-top:12px" }, table(["", ...st(r => r.name)], [
      row("Total P&L", q => usd(q.total_pnl), q => q.total_pnl), row("Return on capital", q => num(q.return_pct, 1) + "%"), row("Trades", q => q.trades), row("Win rate", q => q.win_rate == null ? "–" : num(q.win_rate, 0) + "%"),
      row("Average win", q => usd(q.avg_win)), row("Average loss", q => usd(q.avg_loss)), row("Worst trade", q => usd(q.worst_trade)), row("Profit factor", q => num(q.profit_factor)), row("Max drawdown", q => usd(q.max_drawdown)), row("Sharpe ratio", q => num(q.sharpe)),
      row("Average margin", q => usd(q.avg_margin)), row("Peak margin", q => usd(q.peak_margin)), row("P&L / average margin", q => q.return_on_margin == null ? "–" : num(q.return_on_margin, 1) + "%"), row("Days short of margin", q => q.short_days)])),
    h("h3", {}, "Margin in use"), chart({ dates: true, zero: true, height: 180, yfmt: v => usd(v), label: "Margin in use", series: runs.map(r => ({ name: r.name, color: COLORS[r.slot], points: r.dates.map((d, i) => [d, r.margin[i]]) })) }),
    h("button", { style: "margin-top:10px", onclick: () => { state.runs = []; render(); } }, "Clear results")));
  const skips = Object.entries(last.skipped);
  out.push(card(["Trades: " + last.name, "Backtest trades"], skips.length ? "Entries skipped: " + skips.map(([k, v]) => `${k} (${v} days)`).join(", ") + "." : null,
    last.trades.length ? table(["Entry", "Exit", "Legs", "Reason", "Days", "Entry cost", "Margin", "P&L", "P&L / margin"], last.trades.map(t => [t.entry, t.exit, t.legs.map(legText).join(" / "), t.reason, t.days, usd(t.cost), usd(t.margin), h("td", { class: signClass(t.pnl) }, usd(t.pnl)), t.margin ? num(t.pnl / t.margin * 100, 1) + "%" : "–"]), 4) : h("div", { class: "empty" }, "No trades were opened.")));
  return out;
}

// ---- shell

const ctx = { state, api, act, render, card, field, numberInput, select, toast, here, costFields, marginRate };
const TABS = { explore: ["Explorer", () => explorerTab(ctx)], portfolio: ["Portfolio", () => portfolioTab(ctx)], vol: ["Volatility", volTab], gamma: ["Gamma exposure", gammaTab], range: ["ATR", () => rangeTab(ctx)], events: ["Calendar", () => calendarTab(ctx)], backtest: ["Backtest", backtestTab], data: ["Data", dataTab] };
function go(tab) { pause(); state.tab = tab; render(); }
function syncClock() {
  const now = times(day());
  $("time").replaceChildren(...now.map(t => h("option", { value: t }, t)), h("option", { value: "" }, "Close"));
  $("time").value = state.date?.slice(11) ?? "";
  $("timebox").hidden = !now.length; $("timesteps").hidden = $("unit").hidden = !dates().some(d => times(d).length);
  if ($("unit").hidden) $("unit").value = "day";
  $("date").value = day() ?? ""; $("date").min = dates()[0] ?? ""; $("date").max = dates().at(-1) ?? "";
  $("tabs").replaceChildren(...Object.entries(TABS).map(([id, [name]]) => h("button", { "aria-current": id === state.tab && "page", disabled: id !== "data" && !state.symbol, onclick: () => go(id) }, name)));
}
let turn = 0;
async function render() {
  const mine = ++turn;
  if (!state.symbol) state.tab = "data";
  syncClock();
  if (!playing) $("main").classList.add("busy");
  try {
    const kids = await TABS[state.tab][1]();
    if (mine === turn) {
      // Charts are drawn after they are on the page; hold the height so that the page does not jump meanwhile.
      const main = $("main"), y = scrollY;
      main.style.minHeight = main.offsetHeight + "px";
      main.replaceChildren(...kids);
      scrollTo(0, y);
      requestAnimationFrame(() => requestAnimationFrame(() => main.style.minHeight = ""));
    }
  } catch (e) { if (mine === turn) { $("main").replaceChildren(card("Something went wrong", null, h("p", {}, e.message))); } }
  finally { if (mine === turn) $("main").classList.remove("busy"); }
}
try {
  state.strategies = await api("strategies");
  await loadSymbols();
  state.tab = state.symbol ? "explore" : "data";
} catch (e) { toast(e.message); }
render();
