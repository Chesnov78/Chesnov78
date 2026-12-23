// Portfolio tab: every open trade on one graph, against the percentage move of the S&P 500.
import { h, num, usd, signClass, tile, table, chart } from "./ui.js";

const COLORS = ["var(--s1)", "var(--s2)", "var(--s3)", "var(--s4)"];
const signed = (v, d = 0) => `${v > 0 ? "+" : v < 0 ? "−" : ""}${num(Math.abs(v), d)}`;

export async function portfolioTab({ state, api, act, render, card, field, numberInput, marginRate }) {
  const p = state.port ??= { days: null, shift: 0, width: 15, exclude: [], betas: {} };
  const ask = () => api("portfolio", { method: "POST", body: { date: state.date, days: p.days, iv_shift: p.shift / 100, width: p.width / 100, exclude: p.exclude, betas: p.betas, margin_rate: marginRate() } });
  const first = await ask();
  if (!first.trades.length) return [card("Portfolio risk", null, h("div", { class: "empty" }, `No open trades on ${state.date}. Open one on the Explorer tab, or move the date.`))];
  const money = v => h("td", { class: signClass(v) }, usd(v));
  const tiles = h("div", { class: "tiles" }), graph = h("div", {}), split = h("div", {}), rows = h("div", {}), grid = h("div", {}), problem = h("div", {});
  const daysOut = h("output", {}), shiftOut = h("output", {});
  const daysIn = h("input", { type: "range", min: 0, max: Math.max(first.span, 1), step: 1, value: first.days, disabled: !first.span, "aria-label": "Days forward" });
  const shiftIn = h("input", { type: "range", min: -15, max: 30, step: .5, value: p.shift, "aria-label": "Volatility change in points" });

  function draw(a) {
    daysOut.textContent = `+${a.days}d (${a.when})`; shiftOut.textContent = `${signed(p.shift, 1)} pts`;
    const kept = a.trades.filter(t => t.included), name = t => `${t.symbol} ${t.name}`;
    const later = `In ${a.days} day${a.days === 1 ? "" : "s"}${p.shift ? `, IV ${signed(p.shift, 1)}` : ""}`, moved = a.days > 0 || p.shift;
    tiles.replaceChildren(tile("Open trades", kept.length), tile("P&L so far", usd(a.sums.pnl), signClass(a.sums.pnl)), tile("If the market rises 1%", usd(a.sums.one_pct), signClass(a.sums.one_pct)),
      tile("Theta, per day", usd(a.sums.theta)), tile("Vega, per IV point", usd(a.sums.vega)),
      tile(`Worst in ±${num(p.width, 0)}%`, `${usd(a.worst.pnl)} at ${signed(a.worst.move * 100, 1)}%`, signClass(a.worst.pnl)),
      tile("Margin (Reg T)", usd(a.regt)), tile("Portfolio margin", a.portfolio == null ? "–" : usd(a.portfolio)));
    const pts = ys => a.x.map((v, i) => [v * 100, ys[i]]);
    const look = { xname: "Market move, %", xfmt: v => signed(v, 1), yfmt: v => usd(v), zero: true, refs: [{ x: 0, label: "Now" }] };
    graph.replaceChildren(kept.length ? chart({ ...look, height: 380, label: "Portfolio risk graph", series: [{ name: "Now", color: COLORS[1], points: pts(a.today) }, ...(moved ? [{ name: later, color: COLORS[0], points: pts(a.scenario) }] : [])] })
      : h("div", { class: "empty" }, "Tick at least one trade below."));
    // Four lines at most: the three trades that swing most, and the rest together.
    const swing = t => Math.max(...t.scenario) - Math.min(...t.scenario), order = [...kept].sort((q, r) => swing(r) - swing(q));
    const top = order.length > 4 ? order.slice(0, 3) : order, rest = order.slice(top.length);
    split.replaceChildren(...(kept.length > 1 ? [h("h3", {}, "Trade by trade"), h("p", { class: "sub" }, `${moved ? later : "Now"}. Shows which trades offset each other and which add up.`),
      chart({ ...look, height: 240, label: "Risk by trade", series: [...top.map((t, i) => ({ name: name(t), color: COLORS[i], points: pts(t.scenario) })),
        ...(rest.length ? [{ name: `${rest.length} others`, color: COLORS[3], points: pts(a.x.map((_, i) => rest.reduce((s, t) => s + t.scenario[i], 0))) }] : [])] })] : []));
    const at = q => a.slices.findIndex(s => s.pct === q), cols = [-10, -5, 5, 10];
    rows.replaceChildren(table(["", "Trade", "First expiry", "P&L so far", "Market +1%", "Theta", "Vega", ...cols.map(c => `At ${signed(c)}%`)], [
      ...a.trades.map(t => [h("input", { type: "checkbox", checked: t.included, "aria-label": `Include ${name(t)}`, onchange: () => { p.exclude = t.included ? [...p.exclude, t.id] : p.exclude.filter(i => i !== t.id); refresh(); } }),
        name(t), t.expiry ?? "–", money(t.pnl), money(t.one_pct), num(t.theta, 1), num(t.vega, 1), ...cols.map(c => money(t.slices[at(c)]))]),
      ["", h("b", {}, "Total of ticked trades"), "", money(a.sums.pnl), money(a.sums.one_pct), num(a.sums.theta, 1), num(a.sums.vega, 1), ...cols.map(c => money(a.slices[at(c)].scenario))]], 3));
    grid.replaceChildren(table(["IV change", ...a.grid.moves.map(m => `${signed(m)}%`)], a.grid.shifts.map((s, i) => [`${signed(s)} pts`, ...a.grid.values[i].map(money)])));
  }
  let turn = 0, timer;
  const refresh = async () => {
    const mine = ++turn;
    try { const a = await ask(); if (mine === turn) { problem.replaceChildren(); draw(a); } }
    catch (e) { if (mine === turn) problem.replaceChildren(h("p", { class: "note" }, e.message)); }
  };
  const slide = () => { clearTimeout(timer); timer = setTimeout(refresh, 40); };
  daysIn.addEventListener("input", () => { p.days = +daysIn.value; slide(); });
  shiftIn.addEventListener("input", () => { p.shift = +shiftIn.value; slide(); });
  draw(first);
  const old = first.symbols.filter(s => s.old), guess = first.symbols.filter(s => s.measured == null && !(s.symbol in p.betas));
  return [
    card("Portfolio risk", `All open trades together on ${state.date}: how much they would gain or lose from here if the S&P 500 moves.`, problem, tiles,
      old.map(s => h("p", { class: "note" }, `${s.symbol} has no data for ${state.date}, so its last prices from ${s.as_of} are used.`)),
      guess.map(s => h("p", { class: "note" }, `Not enough price history to measure how ${s.symbol} follows the S&P 500. It is assumed to move by the same percentage.`)),
      graph, h("div", { class: "sliders" }, h("label", {}, h("span", {}, "Days forward ", daysOut), daysIn), h("label", {}, h("span", {}, "Volatility ", shiftOut), shiftIn),
        field("Market move ±%", numberInput(p.width, v => { p.width = Math.min(50, Math.max(2, v ?? 15)); refresh(); }, { min: 2, max: 50 })),
        h("button", { onclick: () => { p.days = null; p.shift = 0; render(); } }, "Reset")), split),
    card("Trades", "Untick a trade to see the portfolio without it. The columns on the right are for the scenario set by the sliders.", rows),
    card("Stress table", "Total P&L on the scenario date for a market move combined with a change in implied volatility. A sharp fall usually comes with higher volatility, so read the left side towards the bottom.", grid),
    card("How symbols follow the market", "Beta is the move of a symbol when the S&P 500 moves 1%, measured on up to a year of daily prices. Change it to test another link.",
      table(["Symbol", "Price", "Prices from", "Measured beta", "Beta used", "Margin (Reg T)", "Portfolio margin"], first.symbols.map(s => [s.symbol, num(s.spot), s.as_of, num(s.measured),
        numberInput(Math.round(s.beta * 100) / 100, v => { if (v == null) delete p.betas[s.symbol]; else p.betas[s.symbol] = v; render(); }, { step: .05, "aria-label": `Beta of ${s.symbol}` }), usd(s.regt), s.portfolio == null ? "–" : usd(s.portfolio)])),
      h("p", { class: "sub", style: "margin:10px 0 0" }, "Margin is added up symbol by symbol; a broker may give relief for related ones. Options that expire before the scenario date are settled at the scenario price. In a crash symbols often move together more than their beta suggests.")),
  ];
}
