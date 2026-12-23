import { h, num, pct, usd, compact, signClass, tile, table, chart, heatmap } from "./ui.js";

const $ = id => document.getElementById(id);
const state = { symbols: [], symbol: null, date: null, tab: "data", expiry: null, legs: [], name: "Custom", strategies: [],
  dte: 45, slippage: 0.5, commission: 0.65, maxDte: "", smiles: [], selected: null, bt: null, runs: [] };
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
const dates = () => state.symbols.find(q => q.symbol === state.symbol)?.dates ?? [];
const here = () => ({ symbol: state.symbol, date: state.date });
const legText = l => l.type === "S" ? `${l.qty > 0 ? "+" : ""}${l.qty * 100} shares`
  : `${l.qty > 0 ? "+" : ""}${l.qty} ${l.expiry} ${num(l.strike, l.strike % 1 ? 2 : 0)} ${l.type === "C" ? "call" : "put"}`;
const card = (title, sub, ...kids) => h("section", { class: "card" }, title && h("h2", {}, title), sub && h("p", { class: "sub" }, sub), ...kids);
const field = (label, input) => h("label", {}, label, input);
const numberInput = (value, onchange, attrs = {}) => h("input", { type: "number", value: value ?? "", onchange: e => onchange(e.target.value === "" ? null : +e.target.value), ...attrs });
const select = (options, value, onchange) => {
  const el = h("select", { onchange: e => onchange(e.target.value) }, options.map(([v, t]) => h("option", { value: v }, t)));
  el.value = value; return el;
};
const costFields = () => [
  field("Fill (0 mid – 1 full spread)", numberInput(state.slippage, v => { state.slippage = v ?? 0.5; render(); }, { min: 0, max: 1, step: .1 })),
  field("Commission / contract", numberInput(state.commission, v => state.commission = v ?? 0, { min: 0, step: .05 }))];

// ---- clock: the simulated "today" every screen is evaluated at

async function loadSymbols(prefer) {
  state.symbols = await api("symbols");
  const names = state.symbols.map(q => q.symbol);
  if (prefer && names.includes(prefer)) state.symbol = prefer;
  if (!names.includes(state.symbol)) state.symbol = names[0] ?? null;
  $("symbol").replaceChildren(...names.map(n => h("option", { value: n }, n)));
  $("symbol").value = state.symbol ?? "";
  $("clock").hidden = !state.symbol;
  if (!dates().includes(state.date)) state.date = dates().at(-1) ?? null;
}
function setDate(d) {
  const all = dates();
  state.date = all.findLast(x => x <= d) ?? all[0];
  render();
}
const step = n => { const all = dates(); setDate(all[Math.max(0, Math.min(all.length - 1, all.indexOf(state.date) + n))]); };
$("date").addEventListener("change", e => e.target.value && setDate(e.target.value));
$("symbol").addEventListener("change", e => {
  state.symbol = e.target.value; state.legs = []; state.name = "Custom"; state.expiry = state.selected = null; state.runs = []; state.smiles = [];
  if (state.bt) state.bt.start = state.bt.end = null;
  if (!dates().includes(state.date)) state.date = dates().at(-1);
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
  const renderList = () => list.replaceChildren(state.symbols.length ? table(["Symbol", "From", "To", "Days", "Quotes", ""], state.symbols.map(q =>
    [q.symbol, q.dates[0], q.dates.at(-1), num(q.dates.length, 0), num(q.quotes, 0), h("button", { onclick: act(async () => {
      if (!confirm(`Delete all ${q.symbol} data and its positions?`)) return;
      await api(`symbols/${encodeURIComponent(q.symbol)}`, { method: "DELETE" }); state.legs = []; state.runs = []; await loadSymbols(); render();
    }) }, "Delete")])) : h("div", { class: "empty" }, "No data yet. Import a file or load the sample data."));
  renderList();

  // Provider downloads run on the server, so leaving this tab does not stop them.
  const job = await api("download");
  const past = new Date(); past.setMonth(past.getMonth() - 3);
  const dl = { symbol: h("input", { placeholder: "e.g. SPY", size: 8 }), start: h("input", { type: "date", value: past.toISOString().slice(0, 10) }),
    end: h("input", { type: "date", value: new Date().toISOString().slice(0, 10) }), dte: h("input", { type: "number", value: 90, min: 1 }) };
  const status = h("div", { role: "status" });
  const showJob = j => status.replaceChildren(...(j.running
    ? [h("p", {}, j.total ? `Downloading ${j.date}: day ${j.done + 1} of ${j.total}. ` : "Connecting… ", h("button", { onclick: act(() => api("download/stop", { method: "POST" })) }, "Stop"))]
    : j.error ? [h("p", { class: "note" }, j.error)]
    : j.result ? [h("p", {}, `${j.result.symbol}: ${num(j.result.days, 0)} days and ${num(j.result.quotes, 0)} quotes saved.${j.result.already ? ` ${num(j.result.already, 0)} days were already here.` : ""}`), ...j.result.warnings.map(w => h("p", { class: "note" }, w))] : []));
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
    await api("download", { method: "POST", body: { provider, symbol: dl.symbol.value.trim(), start: dl.start.value || null, end: dl.end.value || null, max_dte: +dl.dte.value || 90, rate: rate.value / 100 } });
    await watch();
  });
  showJob(job);
  if (job.running) setTimeout(() => watch().catch(e => toast(e.message)), 500);
  const missing = [["theta", "THETADATA_API_KEY"], ["massive", "MASSIVE_API_KEY"]].filter(([k]) => !job.configured[k]).map(([, v]) => v);
  return [
    card("Download from your provider", "Theta Data fills in daily history with open interest. Massive saves the current chain only.",
      missing.length > 0 && h("p", { class: "note" }, `To connect, add ${missing.join(" and ")} to the .env file in the project folder.`),
      h("div", { class: "row" }, field("Symbol", dl.symbol), field("From", dl.start), field("To", dl.end), field("Longest expiry (days)", dl.dte),
        h("button", { class: "primary", disabled: !job.configured.theta, onclick: start("theta") }, "Download from Theta Data"),
        h("button", { disabled: !job.configured.massive, onclick: start("massive") }, "Save today's chain from Massive")), status),
    card("Import option data", "CSV files from your provider (.csv, .txt, .gz or .zip). Columns are detected automatically: one row per contract, one row per strike with calls and puts side by side, or OCC contract symbols.",
      h("div", { class: "row" }, field("Files", file), field("Symbol (if not in the file)", symbol), field("Risk-free rate %", rate), h("button", { class: "primary", onclick: upload }, "Import")), log),
    card("Loaded data", null, list),
    card("Sample data", "About 18 months of made-up daily chains under the symbol DEMO. Use it to learn the app, not to judge a strategy.", h("button", { onclick: demo }, "Load sample data")),
  ];
}

// ---- trade

function addLeg(type, side, strike) {
  const leg = { type, qty: side, expiry: type === "S" ? null : state.expiry, strike: type === "S" ? null : strike };
  const same = state.legs.find(l => l.type === leg.type && l.expiry === leg.expiry && l.strike === leg.strike);
  if (same) same.qty += side; else state.legs.push(leg);
  state.legs = state.legs.filter(l => l.qty);
  state.name = "Custom";
  render();
}
async function tradeTab() {
  const c = await api("chain", { ...here(), expiry: state.expiry });
  state.expiry = c.expiry;
  const live = new Set(c.expiries.map(e => e.expiry));
  state.legs = state.legs.filter(l => l.type === "S" || live.has(l.expiry));
  const byStrike = new Map();
  for (const r of c.rows) byStrike.set(r.strike, { ...byStrike.get(r.strike), [r.type]: r });
  const strikes = [...byStrike.keys()];
  const atm = strikes.find(k => k >= c.spot);
  const px = (r, side) => {
    const v = r && (side > 0 ? r.ask : r.bid);
    return h("td", {}, r ? h("button", { class: "px", "aria-label": `${side > 0 ? "Buy" : "Sell"} ${num(r.strike)} ${r.type === "C" ? "call" : "put"}`, onclick: () => addLeg(r.type, side, r.strike) }, num(v ?? r.mid)) : "");
  };
  const chain = h("div", { class: "scroll" }, h("table", {},
    h("thead", {}, h("tr", {}, ["Call OI", "IV", "Delta", "Bid", "Ask", "Strike", "Bid", "Ask", "Delta", "IV", "Put OI"].map((t, i) => h("th", { style: i === 5 && "text-align:center" }, t)))),
    h("tbody", {}, strikes.map(k => {
      const { C, P } = byStrike.get(k), td = t => h("td", {}, t);
      return h("tr", { class: k === atm && "atm" }, td(num(C?.oi, 0)), td(pct(C?.iv)), td(num(C?.delta)), px(C, -1), px(C, 1), h("td", { class: "k" }, num(k, k % 1 ? 2 : 0)),
        px(P, -1), px(P, 1), td(num(P?.delta)), td(pct(P?.iv)), td(num(P?.oi, 0)));
    }))));
  queueMicrotask(() => requestAnimationFrame(() => { const r = chain.querySelector(".atm"); if (r) chain.scrollTop = r.offsetTop - 250; }));

  let strategy = "bull_put_spread";
  const ticket = card("Order ticket", "Click a bid to sell or an ask to buy, or start from a strategy.",
    h("div", { class: "row" },
      field("Strategy", select(state.strategies.map(t => [t.id, t.name]), strategy, v => strategy = v)),
      field("Target days to expiry", numberInput(state.dte, v => state.dte = v ?? 45, { min: 1 })),
      h("button", { onclick: act(async () => {
        const id = strategy;
        state.legs = await api("resolve", { method: "POST", body: { ...here(), strategy: id, dte: state.dte } });
        state.name = state.strategies.find(t => t.id === id).name;
        state.expiry = state.legs.find(l => l.expiry)?.expiry ?? state.expiry; await render();
      }) }, "Use strategy"),
      h("button", { onclick: () => addLeg("S", 1) }, "+100 shares")));
  if (state.legs.length) {
    let p, error;
    try { p = await api("payoff", { method: "POST", body: { ...here(), legs: state.legs, slippage: state.slippage } }); } catch (e) { error = e.message; }
    ticket.append(table(["Leg", "Quantity", "Fill price", ""], state.legs.map((l, i) => [l.type === "S" ? "Shares (×100)" : legText(l).replace(/^\S+ /, ""),
      numberInput(l.qty, v => { if (v) l.qty = Math.trunc(v); state.legs = v ? state.legs : state.legs.filter(x => x !== l); render(); }, { step: 1, "aria-label": "Quantity, negative to sell" }),
      num(p?.legs[i].price), h("button", { "aria-label": "Remove leg", onclick: () => { state.legs.splice(i, 1); render(); } }, "✕")])));
    if (error) ticket.append(h("p", { class: "note" }, error));
    if (p) {
      const est = p.approximate ? " (est.)" : "";
      const name = h("input", { value: state.name, maxlength: 80, onchange: e => state.name = e.target.value || "Custom" });
      ticket.append(h("div", { class: "tiles", style: "margin-top:12px" }, tile(p.cost < 0 ? "Net credit" : "Net debit", usd(Math.abs(p.cost))),
        tile("Max profit" + est, p.max_profit == null ? "Unlimited" : usd(p.max_profit)), tile("Max loss" + est, p.max_loss == null ? "Unlimited" : usd(p.max_loss)),
        tile("Breakeven" + est, p.breakevens.map(b => num(b)).join(" / ") || "–"),
        tile("Delta", num(p.greeks.delta, 1)), tile("Gamma", num(p.greeks.gamma)), tile("Theta / day", usd(p.greeks.theta)), tile("Vega / vol pt", usd(p.greeks.vega))),
        h("div", { class: "row" }, field("Position name", name), ...costFields(),
          h("button", { class: "primary", onclick: act(async () => {
            await api("positions", { method: "POST", body: { ...here(), legs: state.legs, name: state.name, slippage: state.slippage, commission: state.commission } });
            state.legs = []; state.name = "Custom"; state.selected = null; toast("Position opened."); go("positions");
          }) }, "Open position")),
        h("div", { style: "margin-top:14px" }, chart({ xname: "Price", yfmt: v => usd(v), zero: true, label: "Profit and loss by underlying price",
          refs: [{ x: p.spot, label: `Spot ${num(p.spot)}` }],
          series: [{ name: `At expiry ${p.front_expiry}`, color: COLORS[0], points: p.x.map((x, i) => [x, p.expiry[i]]) }, { name: "Today", color: COLORS[1], points: p.x.map((x, i) => [x, p.today[i]]) }] })));
    }
  }
  return [h("div", { class: "trade" }, card("Option chain", null,
    h("div", { class: "row", style: "margin-bottom:10px" }, field("Expiry", select(c.expiries.map(e => [e.expiry, `${e.expiry} (${e.dte}d)`]), c.expiry, v => { state.expiry = v; render(); }))),
    c.rows.length ? chain : h("div", { class: "empty" }, "No unexpired options on this date.")), ticket)];
}

// ---- positions

async function positionsTab() {
  const all = await api("positions", here());
  if (!all.length) return [card("Positions", null, h("div", { class: "empty" }, `No ${state.symbol} positions opened on or before ${state.date}. `, h("button", { onclick: () => go("trade") }, "Open one")))];
  const open = all.filter(p => p.status === "open"), sum = f => open.reduce((a, p) => a + f(p), 0);
  const done = all.filter(p => p.status !== "open").reduce((a, p) => a + p.pnl, 0), live = sum(p => p.pnl);
  if (!all.some(p => p.id === state.selected)) state.selected = all[0].id;
  const cur = all.find(p => p.id === state.selected);
  const hist = await api(`positions/${cur.id}/history`, { date: state.date });
  const closeBtn = p => h("button", { onclick: act(async () => { await api(`positions/${p.id}/close`, { method: "POST", body: { date: state.date, slippage: state.slippage, commission: state.commission } }); toast("Position closed."); await render(); }) }, "Close");
  const delBtn = p => h("button", { onclick: act(async () => { if (confirm(`Delete “${p.name}” from the record?`)) { await api(`positions/${p.id}`, { method: "DELETE" }); await render(); } }) }, "Delete");
  const estimated = cur.legs.some(l => l.source === "model" || l.source === "intrinsic");
  return [
    card("Portfolio", `As of ${state.date}. Move the date at the top to step through time.`, h("div", { class: "tiles" },
      tile("Open P&L", usd(live), signClass(live)), tile("Closed P&L", usd(done), signClass(done)), tile("Open positions", open.length),
      tile("Delta", num(sum(p => p.greeks.delta), 1)), tile("Gamma", num(sum(p => p.greeks.gamma))), tile("Theta / day", usd(sum(p => p.greeks.theta))), tile("Vega / vol pt", usd(sum(p => p.greeks.vega)))),
      table(["Position", "Status", "Opened", "Entry cost", "P&L", "Delta", "Theta", "Vega", ""], all.map(p => [
        h("button", { "aria-pressed": p.id === cur.id, style: p.id === cur.id && "border-color:var(--s1)", onclick: () => { state.selected = p.id; render(); } }, p.name),
        p.status + (p.close_date ? ` ${p.close_date}` : ""), p.open_date, usd(p.cost), h("td", { class: signClass(p.pnl) }, usd(p.pnl)), num(p.greeks.delta, 1), usd(p.greeks.theta), usd(p.greeks.vega),
        h("span", {}, p.status === "open" ? closeBtn(p) : "", " ", delBtn(p))]), 2),
      h("div", { class: "row", style: "margin-top:12px" }, ...costFields())),
    card(cur.name, `P&L after ${usd(cur.fees, 2)} in commissions, marked at mid.`,
      table(["Leg", "Entry", "Mark", "IV", "P&L"], cur.legs.map(l => [legText(l), num(l.entry), num(l.mark) + (l.source === "model" || l.source === "intrinsic" ? " *" : ""), pct(l.iv), h("td", { class: signClass(l.pnl) }, usd(l.pnl))])),
      estimated && h("p", { class: "sub" }, "* No quote on this date; estimated from the contract's last known IV."),
      h("div", { style: "margin-top:14px" }, chart({ dates: true, zero: true, yfmt: v => usd(v), series: [{ name: "P&L", color: COLORS[0], points: hist }] }))),
  ];
}

// ---- volatility

const interp = (x, xs, ys) => {
  if (x < xs[0] || x > xs.at(-1)) return null;
  const i = Math.max(1, xs.findIndex(v => v >= x));
  return ys[i - 1] + (x - xs[i - 1]) / (xs[i] - xs[i - 1]) * (ys[i] - ys[i - 1]);
};
async function volTab() {
  const v = await api("vol", here());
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
    card("Implied vs realised", "30-day implied and trailing 20-day realised volatility.", chart({ dates: true, yfmt: x => pct(x), series: [
      { name: "30-day IV", color: COLORS[0], points: v.history.map(r => [r[0], r[1]]) }, { name: "20-day realised", color: COLORS[1], points: v.history.map(r => [r[0], r[2]]) }] })),
  ];
}

// ---- gamma

async function gammaTab() {
  const g = await api("gex", { ...here(), max_dte: state.maxDte });
  const filter = card(null, null, h("div", { class: "row" }, field("Expiries included", select([["", "All"], ["7", "Next 7 days"], ["30", "Next 30 days"], ["60", "Next 60 days"]], state.maxDte, v => { state.maxDte = v; render(); }))));
  if (!g.strikes.length) return [filter, card("Gamma exposure", null, h("div", { class: "empty" }, "Gamma exposure needs open interest, and there is none for this selection."))];
  const refs = [{ x: g.spot, label: `Spot ${num(g.spot)}` }, ...(g.flip ? [{ x: g.flip, label: `Gamma flip ${num(g.flip)}` }] : [])];
  return [filter,
    card("Gamma exposure", "Dollars dealers would need to trade per 1% move, assuming they are long calls and short puts. That positioning is a convention, not something the data shows.", h("div", { class: "tiles" },
      tile("Net GEX per 1%", compact(g.net_gex)), tile("Regime", g.net_gex > 0 ? "Positive: dampens moves" : "Negative: amplifies moves"), tile("Gamma flip", num(g.flip)), tile("Call wall", num(g.call_wall)), tile("Put wall", num(g.put_wall)))),
    h("div", { class: "two" },
      card("Net GEX by strike", null, chart({ bars: true, xname: "Strike", yfmt: compact, refs, series: [{ name: "Net GEX", color: COLORS[0], points: g.strikes.map(q => [q.strike, q.net]) }] })),
      card("GEX profile", "Total exposure if spot moved to each price, holding IV fixed.", chart({ xname: "Spot", yfmt: compact, zero: true, refs, series: [{ name: "Net GEX", color: COLORS[0], points: g.profile }] }))),
    card("Net GEX over time", "All expiries.", chart({ dates: true, zero: true, yfmt: compact, series: [{ name: "Net GEX", color: COLORS[0], points: g.history }] })),
  ];
}

// ---- backtest

const copyLegs = id => structuredClone(state.strategies.find(t => t.id === id).legs);
async function backtestTab() {
  const b = state.bt ??= { strategy: "bull_put_spread", legs: copyLegs("bull_put_spread"), start: null, end: null, dte: 45, contracts: 1, every: 5, max_open: 3, profit_target: 50, stop_loss: 200, exit_dte: 21, capital: 100000, min_iv_rank: null, max_iv_rank: null, gex: "any" };
  b.start ??= dates()[0]; b.end ??= dates().at(-1);
  const n = (label, key, attrs) => field(label, numberInput(b[key], v => b[key] = v, attrs));
  const legRow = (l, i) => [select([["C", "Call"], ["P", "Put"], ["S", "100 shares"]], l.type, v => { l.type = v; if (v !== "S") l.by ??= "atm"; render(); }),
    numberInput(l.qty, v => l.qty = Math.trunc(v ?? 0), { step: 1, "aria-label": "Quantity" }),
    l.type === "S" ? "–" : select([["delta", "Delta"], ["atm", "At the money"], ["leg", "Same strike as leg"]], l.by, v => { l.by = v; l.value = v === "delta" ? .3 : 0; render(); }),
    l.type === "S" || l.by === "atm" ? "–" : l.by === "leg" ? numberInput(l.value + 1, v => l.value = (v ?? 1) - 1, { min: 1, step: 1, "aria-label": "Leg number" }) : numberInput(l.value, v => l.value = v ?? .3, { min: .01, max: .99, step: .01, "aria-label": "Delta" }),
    l.type === "S" ? "–" : numberInput(l.dte ?? 1, v => l.dte = v || 1, { min: .1, step: .5, "aria-label": "Expiry multiple" }),
    h("button", { "aria-label": "Remove leg", onclick: () => { b.legs.splice(i, 1); render(); } }, "✕")];
  const run = act(async () => {
    if (!b.legs.length) throw new Error("Add at least one leg.");
    const { strategy, ...body } = b;
    $("main").classList.add("busy");
    const r = await api("backtest", { method: "POST", body: { ...body, legs: b.legs.map(l => ({ by: "atm", value: 0, ...l })), symbol: state.symbol, slippage: state.slippage, commission: state.commission } });
    const base = state.strategies.find(t => t.id === strategy);
    const edited = JSON.stringify(base.legs) !== JSON.stringify(b.legs);
    const filters = [b.min_iv_rank != null && `IVR≥${b.min_iv_rank}`, b.max_iv_rank != null && `IVR≤${b.max_iv_rank}`, b.gex !== "any" && `${b.gex} gamma`].filter(Boolean).join(", ");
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
      field("Dealer gamma", select([["any", "Any"], ["positive", "Positive only"], ["negative", "Negative only"]], b.gex, v => b.gex = v)), ...costFields(), h("button", { class: "primary", onclick: run }, "Run backtest")),
    h("p", { class: "sub", style: "margin:10px 0 0" }, "Profit target and stop are percentages of the premium paid or received at entry. Leave blank to switch off."))];
  if (!state.runs.length) return out;
  const runs = [...state.runs].sort((x, y) => x.slot - y.slot), last = state.runs.at(-1);
  const st = f => runs.map(f);
  const row = (name, f, cls) => [name, ...runs.map(r => h("td", { class: cls ? signClass(cls(r.stats)) : "" }, f(r.stats)))];
  out.push(card("Results", "Profit and loss after commissions. Margin and early assignment are not modelled.",
    chart({ dates: true, zero: true, yfmt: v => usd(v), series: runs.map(r => ({ name: r.name, color: COLORS[r.slot], points: r.dates.map((d, i) => [d, r.equity[i] - (r.equity.at(-1) - r.stats.total_pnl)]) })) }),
    h("div", { style: "margin-top:12px" }, table(["", ...st(r => r.name)], [
      row("Total P&L", q => usd(q.total_pnl), q => q.total_pnl), row("Return on capital", q => num(q.return_pct, 1) + "%"), row("Trades", q => q.trades), row("Win rate", q => q.win_rate == null ? "–" : num(q.win_rate, 0) + "%"),
      row("Average win", q => usd(q.avg_win)), row("Average loss", q => usd(q.avg_loss)), row("Worst trade", q => usd(q.worst_trade)), row("Profit factor", q => num(q.profit_factor)), row("Max drawdown", q => usd(q.max_drawdown)), row("Sharpe ratio", q => num(q.sharpe))])),
    h("button", { style: "margin-top:10px", onclick: () => { state.runs = []; render(); } }, "Clear results")));
  const skips = Object.entries(last.skipped);
  out.push(card("Trades: " + last.name, skips.length ? "Entries skipped: " + skips.map(([k, v]) => `${k} (${v} days)`).join(", ") + "." : null,
    last.trades.length ? table(["Entry", "Exit", "Legs", "Reason", "Days", "Entry cost", "P&L"], last.trades.map(t => [t.entry, t.exit, t.legs.map(legText).join(" / "), t.reason, t.days, usd(t.cost), h("td", { class: signClass(t.pnl) }, usd(t.pnl))]), 4) : h("div", { class: "empty" }, "No trades were opened.")));
  return out;
}

// ---- shell

const TABS = { data: ["Data", dataTab], trade: ["Trade", tradeTab], positions: ["Positions", positionsTab], vol: ["Volatility", volTab], gamma: ["Gamma exposure", gammaTab], backtest: ["Backtest", backtestTab] };
function go(tab) { state.tab = tab; render(); }
function syncClock() {
  $("date").value = state.date ?? ""; $("date").min = dates()[0] ?? ""; $("date").max = dates().at(-1) ?? "";
  $("tabs").replaceChildren(...Object.entries(TABS).map(([id, [name]]) => h("button", { "aria-current": id === state.tab && "page", disabled: id !== "data" && !state.symbol, onclick: () => go(id) }, name)));
}
let turn = 0;
async function render() {
  const mine = ++turn;
  if (!state.symbol) state.tab = "data";
  syncClock();
  $("main").classList.add("busy");
  try {
    const kids = await TABS[state.tab][1]();
    if (mine === turn) $("main").replaceChildren(...kids);
  } catch (e) { if (mine === turn) { $("main").replaceChildren(card("Something went wrong", null, h("p", {}, e.message))); } }
  finally { if (mine === turn) $("main").classList.remove("busy"); }
}
try {
  state.strategies = await api("strategies");
  await loadSymbols();
  state.tab = state.symbol ? "trade" : "data";
} catch (e) { toast(e.message); }
render();
