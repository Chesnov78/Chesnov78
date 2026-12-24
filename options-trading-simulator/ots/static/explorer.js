// Explorer: one screen to build, test, adjust and replay a trade.
import { daysTo } from "./calendar.js";
import { h, num, pct, usd, signClass, tile, table, chart, candles } from "./ui.js";

const COLORS = { expiry: "var(--s1)", today: "var(--s2)", scenario: "var(--s3)" };
const GREEKS = [["delta", "Delta"], ["gamma", "Gamma"], ["theta", "Theta"], ["vega", "Vega"]];
const key = l => `${l.type}|${l.expiry ?? ""}|${l.strike ?? ""}`;
const strikeText = k => num(k, k % 1 ? 2 : 0);

/** state.x holds what belongs to this screen; ctx gives access to the shared shell. */
export const fresh = () => ({ trade: null, pending: [], name: "Custom", expiry: null, days: 0, shift: 0, width: 12, greek: "delta", span: 63, strategy: "bull_put_spread", dte: 45 });

export async function explorerTab(ctx) {
  const { state, api, act, render, card, field, numberInput, select, toast, here } = ctx;
  const x = state.x ??= fresh();
  const [trades, bars, first] = await Promise.all([api("trades", here()), api(`bars/${encodeURIComponent(state.symbol)}`, { date: state.date, days: x.span ?? 63 }), api("chain", { ...here(), expiry: x.expiry })]);
  const chains = new Map([[first.expiry, first]]);
  const chainFor = async e => chains.get(e) ?? chains.set(e, await api("chain", { ...here(), expiry: e })).get(e);
  x.expiry = first.expiry;
  const trade = trades.find(t => t.id === x.trade) ?? null;
  if (!trade) x.trade = null;
  // What Play needs to know to stop in time.
  x.live = trade && { closed: trade.status === "closed", front: trade.legs.map(l => l.expiry).filter(Boolean).sort()[0] };
  const live = new Set(first.expiries.map(e => e.expiry));
  x.pending = x.pending.filter(l => l.type === "S" || live.has(l.expiry));

  const add = legs => {
    for (const l of legs) {
      const same = x.pending.find(p => key(p) === key(l));
      if (same) same.qty += l.qty; else x.pending.push({ type: l.type, expiry: l.expiry ?? null, strike: l.strike ?? null, qty: l.qty });
    }
    x.pending = x.pending.filter(l => l.qty);
    return render();
  };
  const pick = id => { x.trade = id; x.pending = []; x.days = x.shift = 0; x.name = "Custom"; render(); };
  const scenario = () => ({ ...here(), trade_id: x.trade, legs: x.pending, slippage: state.slippage, commission: state.commission, margin_rate: ctx.marginRate(), days: x.days, iv_shift: x.shift / 100, width: x.width / 100 });

  // ---- trades bar
  const bar = card([null, "Trade bar"], null, h("div", { class: "row" },
    field("Trade", select([["", "New trade"], ...trades.map(t => [t.id, `${t.name} · ${t.open_date} · ${t.status} · ${usd(t.pnl)}`])], x.trade ?? "", v => pick(v ? +v : null))),
    trade ? [h("button", { disabled: !trade.legs.length, onclick: () => { x.pending = []; add(trade.legs.map(l => ({ ...l, qty: -l.qty }))); } }, "Close all legs"),
      h("button", { onclick: act(async () => { if (confirm(`Undo the last change to “${trade.name}”, made on ${trade.last_date}?`)) { await api(`trades/${trade.id}/undo`, { method: "POST" }); await render(); } }) }, "Undo last change"),
      h("button", { class: "danger", onclick: act(async () => { if (confirm(`Delete “${trade.name}” and its history?`)) { await api(`trades/${trade.id}`, { method: "DELETE" }); pick(null); } }) }, "Delete trade")]
    : [field("Start from", select(state.strategies.map(t => [t.id, t.name]), x.strategy, v => x.strategy = v)),
      field("Days to expiry", numberInput(x.dte, v => x.dte = v ?? 45, { min: 1 })),
      h("button", { onclick: act(async () => {
        x.pending = await api("resolve", { method: "POST", body: { ...here(), strategy: x.strategy, dte: x.dte } });
        x.name = state.strategies.find(t => t.id === x.strategy).name;
        x.expiry = x.pending.find(l => l.expiry)?.expiry ?? x.expiry; await render();
      }) }, "Load")],
    trades.length > 1 && h("span", { class: "sub", style: "margin:0 0 6px auto" }, `All trades: `, h("b", { class: signClass(trades.reduce((a, t) => a + t.pnl, 0)) }, usd(trades.reduce((a, t) => a + t.pnl, 0))))));

  // ---- chain, with the position marked on it
  const held = new Map(trade?.legs.map(l => [key(l), l.qty]) ?? []);
  const wanted = new Map(x.pending.map(l => [key(l), l.qty]));
  const byStrike = new Map();
  for (const r of first.rows) byStrike.set(r.strike, { ...byStrike.get(r.strike), [r.type]: r });
  const strikes = [...byStrike.keys()], atm = strikes.find(k => k >= first.spot);
  const signed = q => (q > 0 ? "+" : "−") + Math.abs(q);
  const pos = (type, k) => {
    const id = `${type}|${first.expiry}|${k}`, a = held.get(id), b = wanted.get(id);
    return h("td", { class: "qty" }, a ? h("span", { class: `chip ${a > 0 ? "long" : "short"}`, title: "Open position" }, signed(a)) : "", b ? h("span", { class: "chip try", title: "Not executed yet" }, signed(b)) : "");
  };
  const px = (r, side) => h("td", {}, r ? h("button", { class: `px ${side > 0 ? "buy" : "sell"}`, "aria-label": `${side > 0 ? "Buy" : "Sell"} ${strikeText(r.strike)} ${r.type === "C" ? "call" : "put"}`,
    onclick: () => add([{ type: r.type, expiry: first.expiry, strike: r.strike, qty: side }]) }, num((side > 0 ? r.ask : r.bid) ?? r.mid)) : "");
  const td = t => h("td", {}, t);
  const chainBox = h("div", { class: "scroll chain" }, h("table", {},
    h("thead", {}, h("tr", {}, ["Pos", "Delta", "IV", "Bid", "Ask", "Strike", "Bid", "Ask", "IV", "Delta", "Pos"].map((t, i) => h("th", { style: i === 5 && "text-align:center" }, t)))),
    h("tbody", {}, strikes.map(k => {
      const { C, P } = byStrike.get(k);
      return h("tr", { class: k === atm && "atm" }, pos("C", k), td(num(C?.delta)), td(pct(C?.iv)), px(C, -1), px(C, 1), h("td", { class: "k" }, strikeText(k)), px(P, -1), px(P, 1), td(pct(P?.iv)), td(num(P?.delta)), pos("P", k));
    }))));
  const keepScroll = x.scroll?.[0] === first.expiry ? x.scroll[1] : null;
  // The table can only be scrolled once it is on the page, which is when it first gets a size.
  new ResizeObserver((_, seen) => {
    if (!chainBox.clientHeight) return;
    seen.disconnect();
    const r = chainBox.querySelector(".atm");
    chainBox.scrollTop = keepScroll ?? (r ? r.offsetTop - chainBox.clientHeight / 2 : 0);
    chainBox.addEventListener("scroll", () => x.scroll = [first.expiry, chainBox.scrollTop]);
  }).observe(chainBox);
  // Distance from the current price in average daily ranges: a scale that compares calm and wild markets.
  const away = l => l.type === "S" || !first.atr ? "–" : `${num(Math.abs(l.strike - first.spot) / first.atr, 1)} ${l.strike >= first.spot ? "above" : "below"}`;
  const dte = e => first.expiries.find(q => q.expiry === e)?.dte;
  const chain = card("Option chain", "Click a red bid to sell, a green ask to buy.",
    h("div", { class: "row", style: "margin-bottom:8px" }, field("Expiry", select(first.expiries.map(e => [e.expiry, `${e.expiry} (${e.dte}d)`]), first.expiry, v => { x.expiry = v; render(); })),
      h("button", { onclick: () => add([{ type: "S", qty: 1 }]) }, "+100 shares"), h("button", { onclick: () => add([{ type: "S", qty: -1 }]) }, "−100 shares")),
    strikes.length ? chainBox : h("div", { class: "empty" }, "No unexpired options on this date."));

  // ---- risk graph: only this part refreshes while a slider moves
  const tiles = h("div", { class: "tiles" }), marginBox = h("div", {}), eventBox = h("div", {}), graph = h("div", {}), greekBox = h("div", {}), below = h("div", {}), problem = h("div", {});
  const daysOut = h("output", {}), shiftOut = h("output", {});
  const daysIn = h("input", { type: "range", min: 0, max: 1, step: 1, "aria-label": "Days forward" });
  const shiftIn = h("input", { type: "range", min: -15, max: 30, step: .5, "aria-label": "Volatility change in points" });
  shiftIn.value = x.shift;
  const pendingBox = h("div", {});
  let turn = 0, timer;
  const refresh = async () => {
    const mine = ++turn;
    let a;
    try { a = await api("analyze", { method: "POST", body: scenario() }); }
    catch (e) { if (mine === turn) { problem.replaceChildren(h("p", { class: "note" }, e.message)); drawPending(null); } return; }
    if (mine !== turn) return;
    problem.replaceChildren();
    x.days = Math.min(x.days, a.span);
    daysIn.max = Math.max(a.span, 1); daysIn.value = x.days; daysIn.disabled = !a.span;
    daysOut.textContent = `+${x.days}d (${a.when})`; shiftOut.textContent = `${x.shift > 0 ? "+" : ""}${num(x.shift, 1)} pts`;
    const est = a.approximate ? " (est.)" : "", moved = x.days > 0 || x.shift !== 0;
    tiles.replaceChildren(tile("P&L now", usd(a.pnl), signClass(a.pnl)), ...GREEKS.map(([g, n]) => tile(n, num(a.greeks[g], g === "gamma" ? 2 : 1))),
      tile("Max profit" + est, a.max_profit == null ? "Unlimited" : usd(a.max_profit)), tile("Max loss" + est, a.max_loss == null ? "Unlimited" : usd(a.max_loss)),
      tile("Breakeven" + est, a.breakevens.map(b => num(b)).join(" / ") || "–"), tile("Chance of profit", a.prob == null ? "–" : pct(a.prob, 0)));
    const major = a.events.filter(e => !["opex", "holiday", "early"].includes(e.kind)), last = a.last_expiry;
    eventBox.replaceChildren(...(last ? [h("h3", {}, `Events before ${last}`), major.length ? h("div", { class: "events" }, major.map(e => h("span", { class: "chip", title: e.source }, `${e.date.slice(5)} ${e.name} (${daysTo(state.date, e.date) || "today"}${daysTo(state.date, e.date) ? "d" : ""})`))) : h("p", { class: "sub" }, "None on the calendar."),
      ...a.event_warnings.map(w => h("p", { class: "note" }, w)), last > a.events_until && h("p", { class: "note" }, `Fed, inflation and jobs dates are known only until ${a.events_until}.`)].filter(Boolean) : []));
    const m = a.margin, big = Math.max(m.regt, m.portfolio ?? 0) > 0, move = v => `${v > 0 ? "+" : "−"}${num(Math.abs(v) * 100, 0)}%`;
    marginBox.replaceChildren(...(big ? [h("div", { class: "tiles", style: "margin-bottom:6px" }, tile("Margin (Reg T)", usd(m.regt)), tile("Portfolio margin", m.portfolio == null ? "–" : usd(m.portfolio)),
      tile("Max profit / margin", a.max_profit == null ? "Unlimited" : a.max_profit > 0 && m.regt > 0 ? num(a.max_profit / m.regt * 100, 1) + "%" : "–"),
      a.account && tile("Margin, all trades", usd(a.account.regt)), a.account?.portfolio != null && tile("Portfolio, all trades", usd(a.account.portfolio))),
      h("p", { class: "sub" }, `Estimated account equity this ties up. Uncovered shorts use ${num(a.margin_rate * 100, 0)}% of the underlying${a.stress ? `; portfolio margin tests moves of ${move(a.stress[0])} to ${move(a.stress[1])}` : ""}. Your broker may ask for more.`)] : []));
    const pts = ys => a.x.map((v, i) => [v, ys[i]]);
    const sd = a.move ? [{ x: a.spot - a.move, label: "−1 SD" }, { x: a.spot + a.move, label: "+1 SD" }] : [];
    graph.replaceChildren(chart({ xname: "Price", yfmt: v => usd(v), zero: true, height: 360, label: "Risk graph", refs: [{ x: a.spot, label: `Spot ${num(a.spot)}` }, ...sd],
      series: [{ name: `Expiry ${a.front}`, color: COLORS.expiry, points: pts(a.expiry) }, { name: "Today", color: COLORS.today, points: pts(a.today) },
        ...(moved ? [{ name: `Scenario ${a.when}, IV ${x.shift >= 0 ? "+" : "−"}${num(Math.abs(x.shift), 1)}`, color: COLORS.scenario, points: pts(a.scenario) }] : [])] }));
    const drawGreek = () => greekBox.replaceChildren(h("div", { class: "row", style: "margin:14px 0 6px" }, field("Greek along the price", select(GREEKS, x.greek, v => { x.greek = v; drawGreek(); }))),
      chart({ xname: "Price", yfmt: v => num(v, x.greek === "gamma" ? 2 : 1), zero: true, height: 150, label: x.greek, refs: [{ x: a.spot, label: "Spot" }], series: [{ name: GREEKS.find(g => g[0] === x.greek)[1], color: COLORS.scenario, points: pts(a.along[x.greek]) }] }));
    drawGreek();
    const money = v => h("td", { class: signClass(v) }, usd(v));
    below.replaceChildren(table(["Move", "Price", "Today", "Scenario", "At expiry", "Margin", "Delta", "Gamma", "Theta", "Vega"], a.slices.map(s =>
      [`${s.pct > 0 ? "+" : s.pct < 0 ? "−" : ""}${Math.abs(s.pct)}%`, num(s.price), money(s.today), money(s.scenario), money(s.expiry), usd(s.margin), num(s.delta, 1), num(s.gamma), num(s.theta, 1), num(s.vega, 1)])));
    drawPending(a.pending);
  };
  const slide = () => { clearTimeout(timer); timer = setTimeout(refresh, 40); };
  daysIn.addEventListener("input", () => { x.days = +daysIn.value; slide(); });
  shiftIn.addEventListener("input", () => { x.shift = +shiftIn.value; slide(); });

  const risk = card("Risk graph", null, problem, tiles, marginBox, graph, eventBox,
    h("div", { class: "sliders" }, h("label", {}, h("span", {}, "Days forward ", daysOut), daysIn), h("label", {}, h("span", {}, "Volatility ", shiftOut), shiftIn),
      field("Price range ±%", numberInput(x.width, v => { x.width = Math.min(90, Math.max(1, v ?? 12)); refresh(); }, { min: 1, max: 90 })),
      h("button", { onclick: () => { x.days = 0; x.shift = 0; shiftIn.value = 0; refresh(); } }, "Reset")),
    greekBox);

  // ---- legs being tried out
  const shiftStrike = (l, step) => act(async () => {
    const ks = [...new Set((await chainFor(l.expiry)).rows.filter(r => r.type === l.type).map(r => r.strike))];
    const k = ks[ks.indexOf(l.strike) + step];
    if (k != null) { l.strike = k; await render(); }
  });
  const moveExpiry = (l, e) => act(async () => {
    const ks = (await chainFor(e)).rows.filter(r => r.type === l.type).map(r => r.strike);
    if (!ks.length) throw new Error("No contracts at that expiry.");
    l.strike = ks.reduce((a, b) => Math.abs(b - l.strike) < Math.abs(a - l.strike) ? b : a); l.expiry = e; await render();
  })();
  function drawPending(fills) {
    if (!x.pending.length) { pendingBox.replaceChildren(h("p", { class: "sub" }, trade ? "To adjust, click prices in the chain, or use Close and Roll next to a leg. The graph shows the result before you execute." : "Click prices in the chain or load a strategy to start.")); return; }
    const cost = fills?.reduce((a, l) => a + l.qty * l.price * 100, 0);
    pendingBox.replaceChildren(
      table(["Leg", "Quantity", "Strike", "ATRs away", "Expiry", "Fill price", ""], x.pending.map((l, i) => [l.type === "S" ? "Shares ×100" : l.type === "C" ? "Call" : "Put",
        numberInput(l.qty, v => { if (v) l.qty = Math.trunc(v); else x.pending.splice(i, 1); render(); }, { step: 1, "aria-label": "Quantity, negative to sell" }),
        l.type === "S" ? "–" : h("span", { class: "nudge" }, h("button", { "aria-label": "Lower strike", onclick: shiftStrike(l, -1) }, "−"), h("b", {}, strikeText(l.strike)), h("button", { "aria-label": "Higher strike", onclick: shiftStrike(l, 1) }, "+")), away(l),
        l.type === "S" ? "–" : select(first.expiries.map(e => [e.expiry, `${e.expiry} (${e.dte}d)`]), l.expiry, v => moveExpiry(l, v)),
        num(fills?.[i]?.price), h("button", { "aria-label": "Remove leg", onclick: () => { x.pending.splice(i, 1); render(); } }, "✕")])),
      h("div", { class: "row", style: "margin-top:10px" }, !trade && field("Trade name", h("input", { value: x.name, maxlength: 80, onchange: e => x.name = e.target.value || "Custom" })),
        ...ctx.costFields(), h("button", { onclick: () => { x.pending = []; render(); } }, "Discard"),
        h("button", { class: "primary", disabled: !fills, onclick: act(async () => {
          const r = await api("trades", { method: "POST", body: { ...here(), trade_id: x.trade, name: x.name, legs: x.pending, slippage: state.slippage, commission: state.commission } });
          x.trade = r.id; x.pending = []; x.name = "Custom"; toast(trade ? "Adjustment executed. Press Play to go on." : "Trade opened. Press Play to move forward."); await render();
        }) }, trade ? "Execute adjustment" : "Open trade"),
        cost != null && h("span", { class: "sub", style: "margin:0 0 6px" }, `${cost < 0 ? "Credit" : "Debit"} ${usd(Math.abs(cost), 2)}`)));
  }
  const ticket = card(trade ? "Adjustment" : "New trade", null, pendingBox);

  // ---- the open trade: result so far, legs, and what was done when
  const top = [], log = [];
  let steps = [];
  if (trade) {
    const hist = await api(`trades/${trade.id}/history`, { date: state.date });
    const estimated = trade.legs.some(l => l.source === "model" || l.source === "intrinsic");
    const at = new Map(hist), before = hist.at(-2)?.[1], step = before == null ? null : trade.pnl - before;
    const batches = [...new Set(trade.transactions.map(q => q.batch))].map(b => trade.transactions.filter(q => q.batch === b));
    const title = i => i ? `Adjustment ${i}` : "Opened";
    steps = batches.map((q, i) => ({ date: q[0].date, letter: i ? `A${i}` : "O", name: title(i) }));
    top.push(card([trade.name, "Your trade"], `Opened ${trade.open_date}, ${daysTo(trade.open_date, state.date)} days ago. ${trade.status === "closed" ? "Finished." : x.live.front ? `Next expiry ${x.live.front}, in ${daysTo(state.date, x.live.front)} days.` : ""}`,
      h("div", { class: "tiles" }, tile("Total P&L", usd(trade.pnl), signClass(trade.pnl)), tile("Last step", step == null ? "–" : usd(step), signClass(step ?? 0)), tile("Realised", usd(trade.realized), signClass(trade.realized)), tile("Open", usd(trade.unrealized), signClass(trade.unrealized)), tile("Commissions", usd(trade.fees, 2)), tile(state.symbol, num(first.spot))),
      hist.length > 1 ? chart({ dates: true, zero: true, height: 200, yfmt: v => usd(v), label: "P&L of the trade", marks: steps, series: [{ name: "P&L", color: "var(--s1)", points: hist }] })
        : h("p", { class: "sub" }, "Press ▶ Play at the top to move forward. Pause when you want to adjust.")));
    if (trade.legs.length) top.push(card("Open legs", "Close or roll a leg here, or click prices in the chain. The change is executed at the prices of this date.",
      table(["Leg", "Qty", "Paid", "Now", "Delta", "ATRs away", "P&L", ""], trade.legs.map(l => [l.type === "S" ? "Shares ×100" : `${l.expiry} (${dte(l.expiry) ?? "–"}d) ${strikeText(l.strike)} ${l.type === "C" ? "call" : "put"}`,
        num(l.qty, 0), num(l.price), num(l.mark) + (l.source === "quote" || l.source === "spot" ? "" : " *"), num(l.qty * l.delta * 100, 1), away(l), h("td", { class: signClass(l.pnl) }, usd(l.pnl)),
        h("span", {}, h("button", { onclick: () => add([{ ...l, qty: -l.qty }]) }, "Close"), " ", l.type !== "S" && h("button", { onclick: act(async () => {
          const later = first.expiries.find(e => e.expiry > l.expiry);
          if (!later) throw new Error("There is no later expiry to roll to.");
          const ks = (await chainFor(later.expiry)).rows.filter(r => r.type === l.type).map(r => r.strike);
          await add([{ ...l, qty: -l.qty }, { ...l, expiry: later.expiry, strike: ks.reduce((a, b) => Math.abs(b - l.strike) < Math.abs(a - l.strike) ? b : a) }]);
        }) }, "Roll"))])),
      estimated && h("p", { class: "sub", style: "margin:8px 0 0" }, "* No quote on this date; estimated from the contract's last known IV.")));
    log.push(card("What was done", "P&L after each change, and how much was made or lost until the next one.", table(["Date", "Step", "Trades", "P&L then", "Until the next step", "Commission"], batches.map((q, i) => {
      const was = at.get(q[0].date), next = i + 1 < batches.length ? at.get(batches[i + 1][0].date) : trade.pnl, made = was == null || next == null ? null : next - was;
      return [q[0].date, title(i), q.map(l => `${l.qty > 0 ? "Buy" : "Sell"} ${Math.abs(l.qty)} ${l.type === "S" ? "×100 shares" : `${l.expiry} ${strikeText(l.strike)} ${l.type === "C" ? "call" : "put"}`} at ${num(l.price)}`).join(", "),
        h("td", { class: signClass(was ?? 0) }, usd(was)), h("td", { class: signClass(made ?? 0) }, usd(made)), usd(q.reduce((s, l) => s + l.fee, 0), 2)];
    }), 3)));
  }
  // ---- the price itself, up to the date on screen
  const loadBars = h("button", { onclick: act(async () => {
    const got = await api(`bars/${encodeURIComponent(state.symbol)}`, { method: "POST" });
    toast(got.days ? `${got.days} days of price history loaded.` : "No newer price history was found."); await render();
  }) }, bars.length ? "Update price history" : "Load price history");
  const last = bars.at(-1), behind = last && state.date.length === 10 && last[0] < state.date;
  const price = card([`${state.symbol} price`, "Price"], last ? `Daily candles up to ${last[0]}. Hollow green: closed above the open; solid red: below.${trade ? " Dashed lines: your strikes, green bought and red sold." : ""}` : "Daily candles need price history from Theta Data or Massive.",
    last ? [h("div", { class: "steps", style: "margin-bottom:8px" }, [["1M", 21], ["3M", 63], ["6M", 126], ["1Y", 252], ["2Y", 504]].map(([n, d]) => h("button", { class: (x.span ?? 63) === d ? "primary" : "", "aria-pressed": String((x.span ?? 63) === d), onclick: () => { x.span = d; render(); } }, n)), behind && loadBars),
      candles({ bars, height: trade ? 420 : 320, label: `${state.symbol} daily candles`, marks: steps.map(m => ({ ...m, date: m.date.slice(0, 10) })),
        levels: (trade?.legs ?? []).filter(l => l.type !== "S").map(l => ({ y: l.strike, label: `${l.qty > 0 ? "+" : "−"}${Math.abs(l.qty)} ${strikeText(l.strike)} ${l.type}`, color: l.qty > 0 ? "var(--good-text)" : "var(--bad-text)" })) })] : loadBars);
  drawPending(null);
  await refresh();
  return [bar, top.length ? h("div", { class: "two" }, price, h("div", { class: "stack" }, top)) : price, h("div", { class: "explorer" }, risk, h("div", { class: "stack" }, x.pending.length ? [ticket, chain] : [chain, ticket])), ...log,
    card("Price slices", "P&L, margin (Reg T) and Greeks if the price moves. Margin and Greeks are for the scenario set by the sliders.", below)].filter(Boolean);
}
