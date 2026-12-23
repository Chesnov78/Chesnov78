// ATR tab: how far the price really moves, against what options charge for it.
import { chartMarks, LEGEND } from "./calendar.js";
import { h, num, pct, tile, table, chart } from "./ui.js";

export async function rangeTab({ state, api, act, render, card, field, numberInput, select, toast, here }) {
  const r = await api("range", { ...here(), days: state.atrDays, expiry: state.atrExpiry });
  const period = field("ATR period (trading days)", numberInput(state.atrDays, v => { state.atrDays = Math.min(252, Math.max(2, Math.round(v ?? 45))); render(); }, { min: 2, max: 252 }));
  const load = h("button", { class: r.atr == null ? "primary" : "", onclick: act(async () => {
    const got = await api(`bars/${encodeURIComponent(state.symbol)}`, { method: "POST" });
    toast(got.days ? `${got.days} days of price history loaded.` : "Price history is already up to date."); await render();
  }) }, r.atr == null ? "Load price history" : "Update price history");
  if (r.atr == null) return [card("Average true range", null, h("p", { class: "sub" }, `ATR over ${state.atrDays} days needs at least ${state.atrDays} daily highs and lows before this date; ${r.bars} are loaded. They come from Theta Data or Massive and take a few seconds.`), h("div", { class: "row" }, period, load))];
  const marks = await chartMarks(api, here, r.channel[0][0]);
  const gap = r.iv30 == null ? null : (r.iv30 - r.vol) * 100;
  const down = r.levels.filter(l => l.k < 0), up = r.levels.filter(l => l.k > 0);
  const line = f => [...down.map(l => [l.price, l[f] ?? null]), [r.spot, null], ...up.map(l => [l.price, l[f] ?? null])];
  const kind = l => l.type === "C" ? "call" : "put", d = k => num(k, k % 1 ? 2 : 0);
  const levels = [...r.levels].reverse();
  return [
    card("Average true range", `The usual distance the price covers in one session, gaps included, averaged over ${r.days} trading days.`,
      h("div", { class: "row" }, period, load),
      h("div", { class: "tiles", style: "margin-top:14px" }, tile(`ATR (${r.days})`, num(r.atr)), tile("Share of price", pct(r.atr_pct, 2)), tile("ATR (14)", num(r.atr14)),
        tile("Recent vs usual", r.atr14 == null ? "–" : `${num(r.atr14 / r.atr)}× ${r.atr14 > r.atr * 1.1 ? "expanding" : r.atr14 < r.atr * .9 ? "contracting" : "steady"}`),
        tile("Rank in past year", r.rank == null ? "–" : num(r.rank, 0)), tile(`Range on ${r.last_date.slice(5)}`, `${num(r.last_range)} (${num(r.last_range / r.atr * 100, 0)}% of ATR)`))),
    card("Are options expensive?", "ATR turned into a yearly volatility, so it can be compared with the 30-day implied volatility.",
      h("div", { class: "tiles" }, tile("30-day IV", pct(r.iv30)), tile("ATR as volatility", pct(r.vol)),
        tile("Difference", gap == null ? "–" : `${gap > 0 ? "+" : ""}${num(gap, 1)} pts`)),
      gap != null && h("p", { class: "sub", style: "margin:0" }, gap > 1 ? "Options price in more movement than the recent past showed. That favours sellers only if the future stays as calm." : gap < -1 ? "Options price in less movement than the recent past showed. That favours buyers only if the future stays as active." : "Options price in about as much movement as the recent past showed.")),
    card("Strikes measured in ATR", "How far each strike is, what the option costs, and how often the price got that far in the same number of sessions.",
      r.expiries.length ? [h("div", { class: "row", style: "margin-bottom:12px" }, field("Expiry", select(r.expiries.map(e => [e.expiry, `${e.expiry} (${e.dte}d)`]), r.expiry, v => { state.atrExpiry = v; render(); }))),
        chart({ xname: "Price", yfmt: v => pct(v, 0), zero: true, height: 260, label: "Chance of finishing beyond each level", refs: [{ x: r.spot, label: `Spot ${num(r.spot)}` }],
          series: [{ name: "Chance of finishing beyond, priced by options", color: "var(--s1)", points: line("implied") }, { name: "How often it happened", color: "var(--s2)", points: line("ended") }] }),
        h("div", { style: "margin-top:14px" }, table(["Distance", "Price", "Move", "Nearest strike", "Mid", "Delta", "Options say", "Finished beyond", "Touched"], levels.map(l =>
          [`${l.k > 0 ? "+" : "−"}${Math.abs(l.k)} ATR`, num(l.price), pct(l.pct), l.strike == null ? "–" : `${d(l.strike)} ${kind(l)}`, num(l.mid), num(l.delta), pct(l.implied, 0), pct(l.ended, 0), pct(l.touched, 0)]))),
        h("p", { class: "sub", style: "margin:10px 0 0" }, `${r.horizon} sessions to expiry. History uses ${num(r.samples, 0)} overlapping starting days${r.samples ? ` (about ${num(Math.max(1, Math.floor(r.samples / Math.max(r.horizon, 1))), 0)} separate periods)` : ""}, so treat it as a rough guide, not a forecast.`)]
      : h("div", { class: "empty" }, "No unexpired options on this date.")),
    card("Price channel", `Closing price with its ${r.days}-day average and a band 2 ATR either side. ${LEGEND}`, chart({ dates: true, marks, height: 300, series: [
      { name: "Close", color: "var(--s1)", points: r.channel.map(c => [c[0], c[1]]) }, { name: `${r.days}-day average`, color: "var(--s2)", points: r.channel.map(c => [c[0], c[2]]) },
      { name: "+2 ATR", color: "var(--s3)", points: r.channel.map(c => [c[0], c[3]]) }, { name: "−2 ATR", color: "var(--s4)", points: r.channel.map(c => [c[0], c[4]]) }] })),
  ];
}
