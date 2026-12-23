// Calendar tab: what is scheduled, where the dates come from, and how much such days moved the price.
import { h, num, tile, table } from "./ui.js";

const LETTERS = { fomc: "F", cpi: "C", jobs: "J", dividend: "D", earnings: "E" };
export const LEGEND = "F Fed decision, C inflation, J jobs report, D ex-dividend, E earnings.";
/** Marks for a date chart starting at `start`. */
export const chartMarks = async (api, here, start) => (await api("events", { ...here(), start })).events
  .filter(e => LETTERS[e.kind]).map(e => ({ date: e.date, letter: LETTERS[e.kind], name: e.name }));
export const daysTo = (from, to) => Math.round((Date.parse(to.slice(0, 10)) - Date.parse(from.slice(0, 10))) / 864e5);

export async function calendarTab({ state, api, act, render, card, field, select, toast, here }) {
  const r = await api("events", here()), view = state.calendar ??= { days: 90, minor: true };
  const from = state.date, inDays = e => { const n = daysTo(from, e.date); return n ? `${n}d` : "today"; };
  const next = k => { const e = r.events.find(q => q.kind === k); return e ? `${e.date.slice(5)} (${inDays(e)})` : "–"; };
  const shown = r.events.filter(e => daysTo(from, e.date) <= view.days && (view.minor || ["fomc", "cpi", "jobs", "earnings", "other", "dividend"].includes(e.kind)));
  const saved = n => toast(`${n} event${n === 1 ? "" : "s"} saved.`);
  const own = { date: h("input", { type: "date", value: state.date.slice(0, 10) }), name: h("input", { placeholder: "e.g. Apple earnings", maxlength: 80 }),
    kind: select([["other", "Other"], ["earnings", "Earnings"]], "other", () => {}), scope: select([["one", `${state.symbol} only`], ["all", "All symbols"]], "one", () => {}) };
  const file = h("input", { type: "file", accept: ".ics,.csv,.txt" });
  const limit = r.until < new Date(Date.parse(from.slice(0, 10)) + view.days * 864e5).toISOString().slice(0, 10);
  return [
    card("Coming up", `Seen from ${from}. Times are New York.`,
      h("div", { class: "tiles" }, tile("Next Fed decision", next("fomc")), tile("Next inflation report", next("cpi")), tile("Next jobs report", next("jobs")),
        !r.index && tile("Next ex-dividend", next("dividend"))),
      h("div", { class: "row", style: "margin-bottom:10px" }, field("Show", select([[30, "30 days"], [90, "90 days"], [180, "6 months"], [366, "1 year"]], view.days, v => { view.days = +v; render(); })),
        field("Include", select([["1", "Everything"], ["", "Without expirations and holidays"]], view.minor ? "1" : "", v => { view.minor = !!v; render(); }))),
      limit && h("p", { class: "note" }, `Fed, inflation and jobs dates are known only until ${r.until}. Later dates are missing, not empty.`),
      shown.length ? table(["Date", "Time", "In", "Event", "Source"], shown.map(e => [e.date, ["holiday", "opex"].includes(e.kind) ? "–" : e.time, inDays(e), e.name + (e.symbol ? ` (${e.symbol})` : ""), e.source]), 4) : h("div", { class: "empty" }, "Nothing scheduled in this period.")),
    r.moves.length > 0 && card("How much these days moved the price", "The day's range compared with its usual size (the 45-day ATR known the day before). 1.0× is a normal day.",
      table(["Day", "Days counted", "Range vs usual", "Quieter than usual"], r.moves.map(m => [m.name, m.days, `${num(m.ratio)}×`, `${num(m.calmer * 100, 0)}%`])),
      h("p", { class: "sub", style: "margin:10px 0 0" }, "Few days are counted, so small differences can be chance. Past size says nothing about direction.")),
    card("Keep it up to date", null,
      h("p", { class: "sub" }, `Fed, inflation and jobs dates are built in until ${r.until}. Dates marked “unconfirmed” should be checked. Dividends, splits and holidays come from Massive, also with every download.`),
      h("div", { class: "row" }, h("button", { class: r.updated ? "" : "primary", disabled: !r.massive, onclick: act(async () => { saved((await api(`events/update/${encodeURIComponent(state.symbol)}`, { method: "POST" })).added); await render(); }) }, r.index ? "Update holidays" : "Update dividends and holidays"),
        !r.massive && h("span", { class: "sub" }, "Needs MASSIVE_API_KEY in the .env file.")),
      h("h3", {}, "Add your own"), h("div", { class: "row" }, field("Date", own.date), field("Name", own.name), field("Type", own.kind), field("For", own.scope),
        h("button", { onclick: act(async () => {
          if (!own.date.value) throw new Error("Choose a date.");
          saved((await api("events", { method: "POST", body: { date: own.date.value, name: own.name.value, kind: own.kind.value, symbol: own.scope.value === "one" ? state.symbol : null } })).added); await render();
        }) }, "Add event")),
      r.own.length > 0 && h("div", { style: "margin-top:10px" }, table(["Your events", "Name", "For", ""], r.own.map(e => [e.date, e.name, e.symbol ?? "All symbols",
        h("button", { class: "danger", "aria-label": `Delete ${e.name}`, onclick: act(async () => { await api(`events/${e.id}`, { method: "DELETE" }); await render(); }) }, "✕")]), 3)),
      h("h3", {}, "Import a file"), h("p", { class: "sub" }, "The official inflation and jobs calendar: open bls.gov/schedule/news_release/bls.ics in your browser and import the saved file. Or a CSV with the columns date, name and, if you like, kind (earnings or other) and symbol."),
      h("div", { class: "row" }, field("File (.ics or .csv)", file), h("button", { onclick: act(async () => {
        if (!file.files.length) throw new Error("Choose a file first.");
        const form = new FormData(); form.append("file", file.files[0]);
        saved((await api("events/import", { method: "POST", form })).added); await render();
      }) }, "Import"))),
  ];
}
