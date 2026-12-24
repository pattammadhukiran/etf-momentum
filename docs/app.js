// NSE ETF Momentum: plain JavaScript, no build step. Reads docs/data/*.json written by pipeline/build.py.
const $ = (s) => document.querySelector(s);
const esc = (v) => String(v ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const num = (v, d = 1) => (v === null || v === undefined || Number.isNaN(v) ? "" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d }));
const sgn = (v, d = 1) => (v === null || v === undefined ? "" : `<span class="${v >= 0 ? "pos" : "neg"}">${v > 0 ? "+" : ""}${num(v, d)}</span>`);
const load = (f) => fetch(`data/${f}?v=${Date.now()}`).then((r) => r.json());

document.querySelectorAll("nav button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("nav button, .tab").forEach((x) => x.classList.remove("on"));
    b.classList.add("on"); $("#" + b.dataset.tab).classList.add("on");
  })
);

function table(el, cols, rows) {
  // cols: [key, label, render?, align]
  let sortKey = null, dir = -1;
  const draw = () => {
    const rs = [...rows];
    if (sortKey) rs.sort((a, b) => ((a[sortKey] ?? -1e18) > (b[sortKey] ?? -1e18) ? 1 : -1) * dir);
    el.innerHTML = `<thead><tr>${cols.map((c) => `<th class="${c[3] || ""}" data-k="${c[0]}">${c[1]}</th>`).join("")}</tr></thead>` +
      `<tbody>${rs.map((r) => `<tr>${cols.map((c) => `<td class="${c[3] || ""}">${c[2] ? c[2](r[c[0]], r) : esc(r[c[0]])}</td>`).join("")}</tr>`).join("")}</tbody>`;
    el.querySelectorAll("th").forEach((th) => th.addEventListener("click", () => { const k = th.dataset.k; dir = sortKey === k ? -dir : -1; sortKey = k; draw(); }));
  };
  draw();
}

function card(k, v, s = "") { return `<div class="card"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`; }

async function main() {
  const [meta, scr, rk, bt] = await Promise.all([load("meta.json"), load("screen.json"), load("ranking.json"), load("backtest.json")]);
  const S = meta.settings;
  $("#asof").textContent = `Data to ${meta.data_to} close · built ${meta.built_at_utc} UTC · v${meta.version}`;

  // ranking
  const top = rk.filter((r) => r.eligible).slice(0, S.backtest.top_n);
  $("#picks").innerHTML = top.length ? top.map((r, i) => card(`#${i + 1} pick · ${esc(r.category)}`, esc(r.symbol), `${esc(r.underlying)} · score ${num(r.score)}`)).join("")
    : card("Picks", "Cash", "No ETF passes the 200 DMA filter");
  $("#rk-note").textContent = `Score = annualised exponential regression slope × R² over ${S.ranking.lookback_sessions} sessions. ` +
    `Eligible = close above ${S.ranking.dma_sessions}-day average and score above 0. One ETF per underlying (the most liquid passing one). Debt and liquid ETFs excluded. ` +
    `The backtest uses a wider universe (median traded value ≥ ₹${S.backtest.backtest_min_median_turnover_cr} cr) so it has enough choices in early years; its monthly picks can include Watch-tier ETFs that are not ranked here.`;
  table($("#rk-table"), [
    ["rank", "#", null], ["symbol", "Symbol", (v) => `<b>${esc(v)}</b>`, "l"], ["underlying", "Underlying", null, "l"], ["category", "Category", null, "l"],
    ["score", "Score", (v) => num(v)], ["ann_slope_pct", "Slope %/yr", (v) => sgn(v)], ["r2", "R²", (v) => num(v, 2)],
    ["pct_above_dma", "vs 200 DMA %", (v) => sgn(v)], ["eligible", "Eligible", (v) => (v ? "yes" : "no")],
    ["ret_1m_pct", "1m %", (v) => sgn(v)], ["ret_3m_pct", "3m %", (v) => sgn(v)], ["ret_6m_pct", "6m %", (v) => sgn(v)],
    ["med_turnover_cr", "Med. value ₹cr", (v) => num(v)],
  ], rk);

  // screen
  const cats = [...new Set(scr.map((r) => r.category))];
  $("#f-cat").innerHTML += cats.map((c) => `<option>${esc(c)}</option>`).join("");
  const sc = S.screen;
  $("#sc-note").textContent = `Pass: median daily traded value ≥ ₹${sc.pass_min_median_turnover_cr} cr (last ${sc.liquidity_window_sessions} sessions), traded ≥ ${sc.min_days_traded_pct}% of days, ` +
    `weekly tracking error ≤ ${sc.max_tracking_error_pct}%, close noise ≤ ${sc.max_close_noise_bp} bp/day, ≥ ${sc.min_history_sessions} sessions of history. Watch: ≥ ₹${sc.watch_min_median_turnover_cr} cr. ★ = representative ETF for its underlying.`;
  const drawScreen = () => {
    const c = $("#f-cat").value, t = $("#f-tier").value, q = $("#f-q").value.trim().toUpperCase();
    const rows = scr.filter((r) => (!c || r.category === c) && (t === "all" || (t ? r.tier === t : r.tier !== "Fail")) &&
      (!q || (r.symbol + " " + (r.underlying || "") + " " + (r.aka || "")).toUpperCase().includes(q)));
    table($("#sc-table"), [
      ["symbol", "Symbol", (v, r) => `<b>${esc(v)}</b>${r.representative ? " ★" : ""}${r.aka ? `<div class="muted" style="font-size:11px">was ${esc(r.aka)}</div>` : ""}`, "l"],
      ["category", "Category", null, "l"], ["underlying", "Underlying", null, "l"], ["tier", "Tier", (v) => `<span class="chip ${v}">${v}</span>`, "l"],
      ["med_turnover_cr", "Med. value ₹cr", (v) => num(v, 2)], ["med_turnover_20d_cr", "20d ₹cr", (v) => num(v, 2)], ["days_traded_pct", "Days traded %", (v) => num(v)],
      ["tracking_error_pct", "TE %/yr", (v) => num(v, 2)], ["close_noise_bp", "Close noise bp", (v) => num(v, 0)], ["tracking_diff_pct", "TD 1y %", (v) => sgn(v, 2)],
      ["vol_pct", "Vol %", (v) => num(v)], ["listed_since", "Data since", null], ["why_not", "Why not Pass", null, "l"],
    ], rows);
  };
  ["#f-cat", "#f-tier"].forEach((s) => $(s).addEventListener("change", drawScreen));
  $("#f-q").addEventListener("input", drawScreen);
  drawScreen();

  // backtest
  if (bt) {
    const s = bt.summary, st = s.strategy, bm = s.benchmark;
    $("#bt-stats").innerHTML = [
      card("CAGR", `${num(st.cagr_pct)}%`, `Nifty BeES ${num(bm.cagr_pct)}%`),
      card("Max drawdown", `${num(st.max_dd_pct)}%`, `Nifty BeES ${num(bm.max_dd_pct)}%`),
      card("Months beating BeES", `${num(s.hit_rate_vs_benchmark_pct)}%`, `${s.months} months`),
      card("Turnover", `${num(s.annual_turnover_x, 2)}× / yr`, `cost ${S.backtest.cost_per_side_pct}% per side`),
      card("Period", `${s.years} yrs`, `${s.start} to ${s.end}`),
    ].join("");
    chart($("#bt-chart"), bt.curve);
    table($("#bt-years"), [["year", "Year", null, "l"], ["strategy_pct", "Strategy %", (v) => sgn(v)], ["benchmark_pct", "Nifty BeES %", (v) => sgn(v)]], s.yearly);
    table($("#bt-sens"), [["lookback", "Lookback", null], ["top_n", "Held", null], ["cagr_pct", "CAGR %", (v) => num(v)], ["max_dd_pct", "Max DD %", (v) => num(v)],
      ["hit_rate_pct", "Hit %", (v) => num(v)], ["turnover_x", "Turnover ×", (v) => num(v, 2)], ["variant", "Note", (v) => esc(v || ""), "l"]], bt.sensitivity || []);
    table($("#bt-reb"), [["date", "Rebalance", null, "l"], ["universe", "Choices", null], ["picks", "Held", (v) => esc((v || []).join(", ") || "cash"), "l"],
      ["cash_slots", "Cash slots", null], ["top10", "Top of ranking (score, above 200 DMA)", (v) => esc((v || []).slice(0, 6).map((x) => `${x[0]} ${x[1]}${x[2] ? "" : "↓"}`).join(" · ")), "l"]],
      [...bt.rebalances].reverse());
    $("#bt-cav").innerHTML = bt.caveats.map((c) => `<li>${esc(c)}</li>`).join("");
  }

  $("#about-body").innerHTML = `
  <h3>What this does</h3>
  <ol><li><b>Screen</b> every NSE ETF (ISIN starting INF) still trading: liquidity, underlying index, tracking error, category.</li>
  <li><b>Rank</b> the representative ETF of each passing underlying by annualised exponential regression slope × R² (${S.ranking.lookback_sessions} sessions), keeping only those above their ${S.ranking.dma_sessions}-day average.</li>
  <li><b>Backtest</b> holding the top ${S.backtest.top_n} each month against buy-and-hold ${S.backtest.benchmark}, filled at the next session's close, ${S.backtest.cost_per_side_pct}% cost per side, empty slots in cash.</li></ol>
  <h3>Data</h3>
  <ul><li>NSE cash-market bhavcopy from ${meta.data_from}: close, previous close, traded value (high/low/trades from the daily job onwards). Index closes from NSE's daily index file.</li>
  <li>Symbol renames are chained through ISINs (for example SETFNIF50 → SBINIFTY50) and unit splits (${meta.splits_adjusted.length} found) are adjusted automatically.</li>
  <li>Tracking error uses weekly returns, because daily ETF closes carry premium/discount noise that reverses the next day. That daily noise is shown separately as "close noise", a stand-in for the spread you face at the close.</li></ul>
  <h3>Not included</h3>
  <ul><li>Live bid-ask spreads, iNAV premium/discount and expense ratios.</li><li>Taxes. ATR risk-parity sizing (needs high/low history; collected from now on).</li></ul>
  <p class="muted">Settings live in config/settings.json; manual labels in config/overrides.json. Change either and push: the job rebuilds the site.</p>`;
}

function chart(el, data) {
  const W = 1100, H = 360, P = { l: 52, r: 14, t: 14, b: 28 };
  const keys = [["strategy", "Top-3 rotation", "var(--acc)"], ["benchmark", "Nifty BeES", "var(--muted)"]];
  const ys = data.flatMap((d) => keys.map((k) => d[k[0]]));
  const lo = Math.log(Math.min(...ys)), hi = Math.log(Math.max(...ys));
  const x = (i) => P.l + (i / (data.length - 1)) * (W - P.l - P.r);
  const y = (v) => P.t + (1 - (Math.log(v) - lo) / (hi - lo)) * (H - P.t - P.b);
  let g = "";
  const ticks = [0.5, 0.75, 1, 1.5, 2, 3, 4, 5, 6, 8, 10].filter((t) => Math.log(t) >= lo && Math.log(t) <= hi);
  ticks.forEach((t) => { g += `<line x1="${P.l}" x2="${W - P.r}" y1="${y(t)}" y2="${y(t)}" stroke="var(--line)"/><text x="${P.l - 6}" y="${y(t) + 4}" text-anchor="end" font-size="11" fill="var(--muted)">${t}×</text>`; });
  let lastY = "";
  data.forEach((d, i) => { const yy = d.date.slice(0, 4); if (yy !== lastY) { lastY = yy; g += `<text x="${x(i)}" y="${H - 8}" font-size="11" fill="var(--muted)">${yy}</text>`; } });
  keys.forEach(([k, , c]) => { g += `<polyline fill="none" stroke="${c}" stroke-width="${k === "strategy" ? 2 : 1.5}" points="${data.map((d, i) => `${x(i).toFixed(1)},${y(d[k]).toFixed(1)}`).join(" ")}"/>`; });
  el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Growth of 1 rupee, log scale">${g}</svg>` +
    `<div class="legend">${keys.map(([, l, c]) => `<span><span class="sw" style="background:${c}"></span>${l}</span>`).join("")}<span class="muted">Growth of ₹1, log scale, after costs</span></div>`;
}

main().catch((e) => { $("#asof").textContent = "Could not load data: " + e; });
