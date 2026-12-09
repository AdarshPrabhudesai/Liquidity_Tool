const COLORS = {
  TWAP: "#9E9E9E",
  VWAP: "#FFA028",
  POV: "#4FC3F7",
  LIQUIDITY_SEEKING: "#E06CF0",
  AC_OPTIMAL: "#FFFFFF",
};
const INK = { grid: "#1E1E1E", tick: "#8C8C8C", text: "#D6D6D6", rule: "#333333" };
if (window.Chart) {
  Chart.defaults.font.family = '"IBM Plex Mono", Menlo, Consolas, monospace';
  Chart.defaults.font.size = 11;
  Chart.defaults.color = INK.tick;
  Chart.defaults.borderColor = INK.grid;
  Chart.defaults.plugins.tooltip.backgroundColor = "#000000";
  Chart.defaults.plugins.tooltip.cornerRadius = 0;
  Chart.defaults.plugins.tooltip.titleColor = "#FFA028";
  Chart.defaults.plugins.legend.labels.boxHeight = 8;
  Chart.defaults.plugins.tooltip.borderColor = INK.rule;
  Chart.defaults.plugins.tooltip.borderWidth = 1;
  Chart.defaults.plugins.tooltip.padding = 10;
  Chart.defaults.plugins.tooltip.titleFont = { weight: "600" };
}
const ORDER = ["TWAP", "VWAP", "POV", "LIQUIDITY_SEEKING", "AC_OPTIMAL"];
const charts = {};
let urgency = "medium";

const $ = (id) => document.getElementById(id);
const num = (s) => parseFloat(String(s).replace(/[, _]/g, ""));
const fmt = (v, d = 2) => (v == null || isNaN(v) ? "–" : v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d }));
const money = (v) => {
  const a = Math.abs(v);
  if (a >= 1e9) return "$" + fmt(v / 1e9, 2) + "B";
  if (a >= 1e6) return "$" + fmt(v / 1e6, 2) + "M";
  if (a >= 1e3) return "$" + fmt(v / 1e3, 1) + "K";
  return "$" + fmt(v, 0);
};
const shares = (v) => (v >= 1e6 ? fmt(v / 1e6, 2) + "M" : v >= 1e3 ? fmt(v / 1e3, 1) + "K" : fmt(v, 0));

// ---------- news event input ----------
function readEvent() {
  const type = $("evType").value;
  if (!type) return null;
  const out = document.querySelector("input[name=evWhen]:checked").value === "out";
  return { type, already_out: out, day: out ? 1 : Math.max(1, parseInt($("evDay").value || "1", 10)),
           time: out ? null : ($("evTime").value || "09:30"), profile: $("evProfile").value };
}
document.querySelectorAll("input[name=evWhen]").forEach((r) =>
  r.addEventListener("change", () => { $("evTiming").style.opacity = document.querySelector("input[name=evWhen]:checked").value === "out" ? 0.4 : 1; }));

// ---------- app bar clock (New York) ----------
function tick() {
  const now = new Date();
  const t = now.toLocaleTimeString("en-US", { timeZone: "America/New_York", hour12: false });
  const d = now.toLocaleDateString("en-US", { timeZone: "America/New_York", month: "short", day: "2-digit", year: "numeric" });
  $("clock").innerHTML = `${d.toUpperCase()} <b>${t}</b> NY`;
}
tick(); setInterval(tick, 1000);

// ---------- page tabs ----------
function showPage(name) {
  document.querySelectorAll("#pageTabs button").forEach((x) => x.classList.toggle("on", x.dataset.page === name));
  document.querySelectorAll("#out .page").forEach((p) => (p.hidden = p.id !== `page-${name}`));
  requestAnimationFrame(() => Object.values(charts).forEach((c) => { try { c.resize(); } catch (e) {} }));
}
document.querySelectorAll("#pageTabs button").forEach((b) => b.addEventListener("click", () => showPage(b.dataset.page)));
const PAGE_KEYS = { 1: "summary", 2: "algos", 3: "liquidity", 4: "news" };
document.addEventListener("keydown", (e) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(document.activeElement && document.activeElement.tagName);
  if (e.key === "F1" || e.key === "F2") {
    e.preventDefault();
    document.querySelector(`#tabs button[data-v="${e.key === "F1" ? "single" : "portfolio"}"]`).click();
    return;
  }
  if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
  if (e.key === "/") { e.preventDefault(); $("cmd").focus(); return; }
  if (PAGE_KEYS[e.key] && !$("out").hidden && !$("singleView").hidden) showPage(PAGE_KEYS[e.key]);
});

// ---------- command line: "AAPL 2M BUY", "MSFT 500K SELL", "NVDA" ----------
function parseSize(t) {
  const m = /^\$?([\d.,]+)([KMB])?$/i.exec(t);
  if (!m) return null;
  const v = num(m[1]) * ({ K: 1e3, M: 1e6, B: 1e9 }[(m[2] || "").toUpperCase()] || 1);
  return isFinite(v) && v > 0 ? Math.round(v) : null;
}
$("cmdForm").addEventListener("submit", (e) => {
  e.preventDefault();
  const toks = $("cmd").value.trim().toUpperCase().split(/\s+/).filter(Boolean);
  if (!toks.length) return;
  if (toks[0] === "PORT") { document.querySelector('#tabs button[data-v="portfolio"]').click(); $("cmd").value = ""; return; }
  let ticker = null;
  for (const t of toks) {
    if (t === "BUY" || t === "B") $("sideBuy").checked = true;
    else if (t === "SELL" || t === "S") $("sideSell").checked = true;
    else if (t === "EQUITY" || t === "US" || t === "GO" || t === "<GO>") continue;
    else if (parseSize(t)) $("quantity").value = parseSize(t).toLocaleString("en-US");
    else if (!ticker && /^[A-Z][A-Z.\-]{0,9}$/.test(t)) ticker = t;
  }
  if (ticker) $("ticker").value = ticker;
  document.querySelector('#tabs button[data-v="single"]').click();
  $("cmd").value = ""; $("cmd").blur();
  $("orderForm").requestSubmit();
});
document.addEventListener("click", (e) => {
  const g = e.target.closest("[data-goto]");
  if (g) { showPage(g.dataset.goto); window.scrollTo({ top: 0, behavior: "smooth" }); }
});

// ---------- form wiring ----------
$("pov").addEventListener("input", (e) => ($("povOut").textContent = e.target.value + "%"));
document.querySelectorAll("#urgency button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("#urgency button").forEach((x) => x.classList.remove("on"));
    b.classList.add("on");
    urgency = b.dataset.v;
  })
);
for (const id of ["quantity", "oAdv"]) {
  $(id).addEventListener("blur", (e) => {
    const v = num(e.target.value);
    if (!isNaN(v)) e.target.value = v.toLocaleString();
  });
}

$("orderForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = {
    ticker: $("ticker").value.trim().toUpperCase(),
    quantity: num($("quantity").value),
    side: document.querySelector("input[name=side]:checked").value,
    target_pov: num($("pov").value) / 100,
    urgency,
    horizon_days: $("horizon").value ? num($("horizon").value) : null,
    use_real_data: $("useReal").checked,
    use_wrds: $("useWrds").checked,
    event: readEvent(),
    overrides: {
      price: $("oPrice").value ? num($("oPrice").value) : null,
      adv: $("oAdv").value ? num($("oAdv").value) : null,
      daily_vol: $("oVol").value ? num($("oVol").value) / 100 : null,
      spread_bps: $("oSpread").value ? num($("oSpread").value) : null,
    },
  };
  if (!body.ticker || !(body.quantity > 0)) return showErr("Enter a ticker and a positive quantity.");

  showErr(null);
  $("runBtn").disabled = true;
  $("empty").hidden = true;
  $("out").hidden = true;
  $("loading").hidden = false;
  try {
    const r = await fetch("/api/analyze", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    const data = await r.json();
    if (!r.ok) throw new Error(typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail));
    $("out").hidden = false;
    showPage("summary");
    render(data);
  } catch (err) {
    showErr(err.message);
    $("empty").hidden = false;
  } finally {
    $("loading").hidden = true;
    $("runBtn").disabled = false;
  }
});

function showErr(msg) {
  $("err").hidden = !msg;
  $("err").textContent = msg || "";
}

// ---------- rendering ----------
function render(d) {
  const m = d.market, s = d.summary, md = d.market_data, ov = d.overridden, ac = d.almgren_chriss;
  const algos = d.algorithms, rec = d.recommendation;
  const notional = s.notional;
  const flag = (k) => (ov[k] ? '<span class="src" title="Entered manually">manual</span>' : "");

  const side = d.inputs.side;
  $("symName").innerHTML = `${md.ticker}<span class="sec">US Equity</span><span class="side-tag ${side}">${side === "buy" ? "Buy" : "Sell"}</span>`;
  $("symMeta").innerHTML = `${md.name && md.name !== md.ticker ? `<b>${md.name}</b>, ` : ""}${shares(d.inputs.quantity)} shares, ${money(notional)}` +
    (md.as_of ? `. Data as of ${md.as_of}` : "");
  $("mktStrip").innerHTML = [
    ["Price", "$" + fmt(m.price, 2) + flag("price")],
    ["ADV, 20 days", shares(m.adv) + flag("adv")],
    ["Daily volatility", fmt(m.daily_vol * 100, 2) + "%" + flag("daily_vol")],
    ["Spread", fmt(m.spread_bps, 1) + " bps" + flag("spread_bps")],
    ["Dark pools", fmt(d.calibration.dark_share * 100, 1) + "%"],
  ].map(([k, v]) => `<div><dt>${k}</dt><dd>${v}</dd></div>`).join("");

  const best = (rec.basis === "historical replay" && d.replay ? d.replay : algos)[rec.best];
  $("verdict").innerHTML = `Use <b>${best.name.replace(" (IS)", "")}</b>: about <span class="num">${fmt(best.mean_cost_bps, 1)} bps</span> (${money(best.mean_cost_usd)}) ` +
    `with ±${fmt(best.std_cost_bps, 0)} bps of risk, finishing in about <span class="num">${fmt(best.days_mean, best.days_mean < 1 ? 2 : 1)} trading days</span>.` +
    (d.event ? ` Includes the ${d.event.type} event you entered.` : "");
  $("kpis").innerHTML = [
    ["Order size", fmt(s.pct_adv, 1) + "% of ADV", `${shares(d.inputs.quantity)} shares`],
    ["Days at your participation", fmt(s.days_at_target_pov, 2), `at ${fmt(d.inputs.target_pov * 100, 0)}% of volume`],
    ["Almgren–Chriss cost", fmt(ac.expected_cost_bps, 1) + " bps", `${money(ac.expected_cost)}, ±${money(ac.std)}`],
    ["Square-root law check", fmt(s.sqrt_law_impact_bps, 1) + " bps", "Rule-of-thumb impact"],
  ].map(([k, v, sub]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`).join("");

  $("rec").innerHTML = `<div class="lbl">Recommended, ranked on ${rec.basis === "Monte Carlo" ? "simulated days" : "real past days"}</div>
    <div class="best">${rec.best_name.replace(" (IS)", "")}</div>
    <ul>${rec.reasons.map((r) => `<li>${r}</li>`).join("")}</ul>`;

  // tables
  const lam = rec.lambda;
  $("algoTable").innerHTML = algoTable(algos, lam, notional, rec.basis === "Monte Carlo" ? rec.best : null);
  $("mcSub").textContent = `${algos.TWAP.n_paths.toLocaleString()} simulated days, bps of notional against the arrival price`;
  const R = d.replay;
  $("replayCard").hidden = !R;
  if (R) {
    const n = R.TWAP.n_paths, days = R.TWAP.per_day;
    $("replaySub").textContent = `${n} start days, ${days[0].start} to ${days[days.length - 1].start}`;
    $("replayTable").innerHTML = replayTable(R, lam, notional, rec.basis === "historical replay" ? rec.best : null);
  }
  renderSources(d);

  drawCharts(d);
  drawCalibrationCharts(d);
  renderEvent(d);
  renderLitDark(d);
  renderVenues(d);
  renderWeekly(d);
  renderWrds(d);
  loadNews(d.market_data.ticker);
  prepEventStudy(d.market_data.ticker);

  // AC box
  $("acBox").innerHTML = [
    ["Expected cost", fmt(ac.expected_cost_bps, 2) + " bps"],
    ["Std. dev (risk)", fmt(ac.std_bps, 2) + " bps"],
    ["Expected $", money(ac.expected_cost)],
    ["Permanent impact", money(ac.permanent)],
    ["Temporary impact", money(ac.temporary)],
    ["Spread cost", money(ac.spread)],
    ["κ (urgency)", fmt(ac.kappa, 3) + " /day"],
    ["λ (risk aversion)", ac.lambda.toExponential(2)],
    ["Half-life", ac.half_life_days ? fmt(ac.half_life_days, 2) + " days" : "∞"],
  ].map(([k, v]) => `<div><div class="k">${k}</div><div class="v">${v}</div></div>`).join("") +
    `<div class="note">x(t) = X·sinh(κ(T−t)) / sinh(κT). Higher urgency → larger κ → trades sooner, paying more impact for less price risk.
     Parameters: ε = ${fmt(d.impact_params.eps * 1e4, 2)} bps, η = ${fmt(d.impact_params.eta * 1e4, 1)} bps per 100% POV,
     γ = ${fmt(d.impact_params.gamma * 1e4, 1)} bps per 1×ADV, horizon T = ${fmt(s.horizon_days, 2)} days.
     The simulated AC schedule in the table usually costs a little more than this closed form, because random volume pushes participation up in thin buckets.</div>`;

  $("daysTable").innerHTML = `<thead><tr><th>Participation</th><th>Trading days</th><th>Shares / day</th></tr></thead><tbody>` +
    d.days_table.map((r) => `<tr class="${Math.abs(r.pov - d.inputs.target_pov) < 1e-9 ? "cur" : ""}">
      <td>${fmt(r.pov * 100, 0)}%</td><td>${fmt(r.days, 2)}</td><td>${shares(r.pov * m.adv)}</td></tr>`).join("") + "</tbody>";

  $("algoCards").innerHTML = ORDER.map((k) => {
    const a = algos[k];
    return `<div class="algo-card" style="border-top:3px solid ${COLORS[k]}">
      <h4>${a.name.replace(" (IS)", "")}<span class="c">${fmt(a.mean_cost_bps, 1)} bps</span></h4>
      <p><b>How it works</b>${a.how}</p>
      <p><b>Best for</b>${a.best_for}</p>
      <p><b>Watch out</b>${a.weakness}</p></div>`;
  }).join("");
}

function baseOpts(extra = {}) {
  return {
    responsive: true, maintainAspectRatio: false, animation: { duration: 300 },
    plugins: { legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } } },
    scales: {
      x: { ticks: { color: INK.tick }, grid: { color: INK.grid } },
      y: { ticks: { color: INK.tick }, grid: { color: INK.grid } },
    },
    ...extra,
  };
}

function mk(id, cfg) {
  if (charts[id]) charts[id].destroy();
  charts[id] = new Chart($(id), cfg);
}

function drawCharts(d) {
  const A = d.algorithms;
  const labels = ORDER.map((k) => A[k].name.replace(" (IS)", "").replace("Almgren-Chriss Optimal", "AC Optimal"));

  mk("costChart", {
    type: "bar",
    data: {
      labels,
      datasets: [
        { label: "Expected cost (bps)", data: ORDER.map((k) => A[k].mean_cost_bps), backgroundColor: ORDER.map((k) => COLORS[k]),
          barPercentage: 0.6, yAxisID: "y", order: 2 },
        { label: "Risk σ (bps)", type: "line", data: ORDER.map((k) => A[k].std_cost_bps), borderColor: "#F2F2F2",
          backgroundColor: "#F2F2F2", pointRadius: 5, pointStyle: "rectRot", borderWidth: 1.5, borderDash: [4, 4], yAxisID: "y2", order: 1 },
      ],
    },
    options: baseOpts({
      plugins: {
        legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } },
        tooltip: { callbacks: { afterBody: (items) => {
          const k = ORDER[items[0].dataIndex];
          return `5th–95th pct: ${fmt(A[k].p5_cost_bps, 1)} to ${fmt(A[k].p95_cost_bps, 1)} bps`;
        } } },
      },
      scales: {
        x: { ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
        y: { beginAtZero: true, title: { display: true, text: "expected cost (bps)", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
        y2: { position: "right", beginAtZero: true, title: { display: true, text: "risk σ (bps)", color: INK.tick }, ticks: { color: INK.tick }, grid: { display: false } },
      },
    }),
  });

  mk("trajChart", {
    type: "line",
    data: {
      datasets: ORDER.map((k, i) => ({
        label: labels[i],
        data: A[k].trajectory.days.map((x, j) => ({ x, y: A[k].trajectory.remaining_pct[j] })),
        borderColor: COLORS[k], backgroundColor: COLORS[k], pointRadius: 0, borderWidth: 2, tension: 0.15,
      })),
    },
    options: baseOpts({
      parsing: false,
      scales: {
        x: { type: "linear", title: { display: true, text: "trading days", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
        y: { min: 0, max: 100, title: { display: true, text: "% remaining", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
      },
    }),
  });

  const fr = d.almgren_chriss.frontier;
  mk("frontierChart", {
    type: "scatter",
    data: {
      datasets: [
        { label: "AC frontier", data: fr.map((p) => ({ x: p.std_bps, y: p.cost_bps })), showLine: true, borderColor: "#FFE14D",
          backgroundColor: "#FFE14D", pointRadius: 2, borderWidth: 1.5, borderDash: [5, 3] },
        ...ORDER.map((k, i) => ({ label: labels[i], data: [{ x: A[k].std_cost_bps, y: A[k].mean_cost_bps }],
          backgroundColor: COLORS[k], borderColor: "#000000", pointRadius: 7, pointStyle: "rectRot" })),
      ],
    },
    options: baseOpts({
      scales: {
        x: { title: { display: true, text: "risk σ (bps)", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
        y: { title: { display: true, text: "expected cost (bps)", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
      },
    }),
  });

  mk("breakChart", {
    type: "bar",
    data: {
      labels,
      datasets: [
        { label: "Spread / fees", data: ORDER.map((k) => A[k].spread_bps), backgroundColor: "#3A3A3A" },
        { label: "Temporary impact", data: ORDER.map((k) => A[k].temp_impact_bps), backgroundColor: "#4FC3F7" },
        { label: "Permanent impact", data: ORDER.map((k) => A[k].perm_impact_bps), backgroundColor: "#FF4B4B" },
      ],
    },
    options: baseOpts({ scales: { x: { stacked: true, ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
      y: { stacked: true, title: { display: true, text: "bps", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } } } }),
  });
}

// ---------- tables ----------
function riskAdj(a, lam, notional) {
  return (a.mean_cost_usd + lam * a.std_cost_usd ** 2) / notional * 1e4;
}
function ranks(A, lam, notional) {
  const order = ORDER.slice().sort((x, y) => riskAdj(A[x], lam, notional) - riskAdj(A[y], lam, notional));
  return Object.fromEntries(order.map((k, i) => [k, i + 1]));
}
function nameCell(k, a) {
  return `<td><span class="swatch" style="background:${COLORS[k]}"></span>${a.name}</td>`;
}
function algoTable(A, lam, notional, best) {
  const rk = ranks(A, lam, notional);
  const rows = ORDER.map((k) => {
    const a = A[k];
    return `<tr class="${k === best ? "best-row" : ""}">${nameCell(k, a)}
      <td>${fmt(a.mean_cost_bps, 1)}</td><td>${money(a.mean_cost_usd)}</td><td>${fmt(a.std_cost_bps, 1)}</td>
      <td>${fmt(a.p95_cost_bps, 1)}</td><td>${fmt(a.days_mean, 2)}</td><td>${fmt(a.avg_pov * 100, 1)}%</td>
      <td>${fmt(a.max_pov * 100, 1)}%</td><td>${fmt(riskAdj(a, lam, notional), 1)}</td><td class="rank">#${rk[k]}</td></tr>`;
  }).join("");
  return `<thead><tr><th>Algorithm</th><th>Exp. cost (bps)</th><th>Exp. cost ($)</th><th>Risk σ (bps)</th>
    <th>95th pct (bps)</th><th>Days</th><th>Avg POV</th><th>Peak POV</th><th>Risk-adj. (bps)</th><th>Rank</th></tr></thead><tbody>${rows}</tbody>`;
}
function replayTable(R, lam, notional, best) {
  const rk = ranks(R, lam, notional);
  const rows = ORDER.map((k) => {
    const a = R[k], pd = a.per_day.map((x) => x.cost_bps);
    return `<tr class="${k === best ? "best-row" : ""}">${nameCell(k, a)}
      <td>${fmt(a.mean_cost_bps, 1)}</td><td>${money(a.mean_cost_usd)}</td>
      <td>${fmt(a.realized_mean_bps, 1)}</td><td>${fmt(a.std_cost_bps, 1)}</td>
      <td>${fmt(Math.min(...pd), 1)}</td><td>${fmt(Math.max(...pd), 1)}</td>
      <td>${fmt(a.days_mean, 2)}</td><td>${fmt(a.max_pov * 100, 1)}%</td>
      <td>${fmt(riskAdj(a, lam, notional), 1)}</td><td class="rank">#${rk[k]}</td></tr>`;
  }).join("");
  return `<thead><tr><th>Algorithm</th><th>Impact cost (bps)</th><th>Impact cost ($)</th><th>Realized avg (bps)</th>
    <th>Realized σ (bps)</th><th>Best day</th><th>Worst day</th><th>Days</th><th>Peak POV</th><th>Risk-adj. (bps)</th><th>Rank</th></tr></thead><tbody>${rows}</tbody>`;
}

// ---------- sources ----------
function renderSources(d) {
  if (!$("sourcesBox")) return;
  const S = d.sources || {}, C = d.calibration.source || {}, md = d.market_data;
  const dot = (ok) => `<i class="dot ${ok ? "ok" : "bad"}"></i>`;
  const meas = (txt) => (txt || "").startsWith("measured");
  const items = [];
  const names = { daily_bars: "Price / ADV / volatility", minute_bars: "1-minute bars", quotes: "Quotes (spread)",
    finra_ats: "Dark-pool volume (FINRA)", finra_daily: "Daily off-exchange (FINRA)",
    finra_venues: "Venues (FINRA)", wrds: "WRDS TAQ", alpaca: "Alpaca", error: "Data error" };
  for (const [k, v] of Object.entries(S)) {
    const esc = (t) => String(t ?? "").replace(/<[^>]*>/g, " ").replace(/\s+/g, " ").trim()
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
    let detail = v.ok ? (v.source || "ok") : `<span class="err">${esc(v.error)}</span>`;
    if (v.ok && v.sessions) detail += ` · ${v.sessions} sessions (${v.first} → ${v.last})`;
    if (v.ok && v.samples) detail += ` · ${v.samples} samples`;
    if (v.ok && v.latest_week) detail += ` · ${v.weeks} weeks, latest ${v.latest_week}`;
    if (v.ok && v.days) detail += ` · ${v.days} days (${v.first} → ${v.last})`;
    if (v.ok && v.n && k === "finra_venues") detail += ` · ${v.n} venues`;
    items.push(`<div class="row">${dot(v.ok)}<div><div class="k">${names[k] || k}</div><div class="v">${detail}</div></div></div>`);
  }
  const calNames = { profile: "Volume curve", spread_by_bucket: "Intraday spread", volume_noise: "Volume variability", dark_share: "Dark liquidity",
    impact_eps: "Spread cost (ε)", impact_gamma: "Permanent impact (γ)", impact_eta: "Temporary impact (η)" };
  for (const [k, v] of Object.entries(C)) {
    items.push(`<div class="row"><i class="dot ${meas(v) ? "ok" : "warn"}"></i><div><div class="k">${calNames[k] || k}</div><div class="v">${v}</div></div></div>`);
  }
  if (d.replay_note) items.push(`<div class="row"><i class="dot warn"></i><div><div class="k">Replay</div><div class="v">${d.replay_note}</div></div></div>`);
  $("sourcesBox").innerHTML = items.join("");
}

const BUCKET_LABELS = ["9:30", "10:00", "10:30", "11:00", "11:30", "12:00", "12:30", "13:00", "13:30", "14:00", "14:30", "15:00", "15:30"];
function drawCalibrationCharts(d) {
  const c = d.calibration, measured = (c.source.profile || "").startsWith("measured");
  mk("profileChart", {
    type: "bar",
    data: {
      labels: BUCKET_LABELS,
      datasets: [
        { label: measured ? `${d.market_data.ticker} (measured)` : "Default U-curve", data: c.profile.map((x) => x * 100), backgroundColor: "#FFA028" },
        ...(measured ? [{ label: "Generic U-curve", type: "line", data: c.default_profile.map((x) => x * 100), borderColor: INK.tick,
          borderDash: [4, 4], pointRadius: 0, borderWidth: 1.5 }] : []),
      ],
    },
    options: baseOpts({ scales: { x: { ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
      y: { title: { display: true, text: "% of day", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } } } }),
  });
  const spMeasured = (c.source.spread_by_bucket || "").startsWith("measured");
  mk("spreadChart", {
    type: "line",
    data: { labels: BUCKET_LABELS, datasets: [{ label: spMeasured ? "Quoted spread (measured)" : "Spread (flat assumption)",
      data: c.spread_bps_by_bucket, borderColor: "#FFE14D", backgroundColor: "rgba(255,225,77,.12)", fill: true, pointRadius: 3, tension: 0.25 }] },
    options: baseOpts({ scales: { x: { ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
      y: { beginAtZero: true, title: { display: true, text: "bps", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } } } }),
  });
  if (d.replay) {
    const days = d.replay.TWAP.per_day.map((x) => x.start);
    mk("replayChart", {
      type: "line",
      data: { labels: days.map(shortDate), datasets: ORDER.map((k) => ({ label: d.replay[k].name.replace(" (IS)", ""),
        data: d.replay[k].per_day.map((x) => x.cost_bps), borderColor: COLORS[k], backgroundColor: COLORS[k], pointRadius: 2, borderWidth: 1.5 })) },
      options: baseOpts({ plugins: { legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } },
          title: { display: true, text: "Realized cost if the order had started on each day", color: INK.tick, font: { size: 11, weight: "normal" } } },
        scales: { x: { ticks: { color: INK.tick, font: { size: 10 }, maxRotation: 0, autoSkip: true, maxTicksLimit: 12 }, grid: { display: false } },
          y: { title: { display: true, text: "Realized cost, bps", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } } } }),
    });
  }
}

// ---------- lit vs dark ----------
const DARK_COLORS = { lit: "#2F6FD6", dark: "#7E57C2", pct: "#FFE14D", ats: "#C792EA" };
function renderLitDark(d) {
  const L = d.market_data.lit_dark_daily;
  $("litDarkCard").hidden = !(L && L.length);
  if (!L || !L.length) return;
  const md = d.market_data;
  const avg = (a) => a.reduce((x, y) => x + y, 0) / a.length;
  const tot = L.reduce((x, r) => x + r.total, 0), dk = L.reduce((x, r) => x + r.dark, 0);
  const last = L[L.length - 1];
  const last20 = L.slice(-20);
  const atsPct = md.dark_share;
  const V = md.venues;
  const otcPct = V && V.consolidated_shares ? V.otc_shares / V.consolidated_shares : null;
  $("litDarkSub").textContent = `${L.length} trading days · ${L[0].date} → ${last.date}`;
  $("litDarkKpis").innerHTML = [
    ["Off-exchange, period", fmt(dk / tot * 100, 1) + "%", `${shares(dk)} of ${shares(tot)} sh`],
    ["Off-exchange, last 20d", fmt(avg(last20.map((r) => r.dark_pct)) * 100, 1) + "%", "average of daily %"],
    ["Latest day", fmt(last.dark_pct * 100, 1) + "%", last.date],
    ["Dark pools (ATS)", atsPct != null ? fmt(atsPct * 100, 1) + "%" : "–", "weekly FINRA, lagged"],
    ["Wholesalers / other OTC", otcPct != null ? fmt(otcPct * 100, 1) + "%" : "–", "weekly FINRA, lagged"],
  ].map(([k, v, sub]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`).join("");

  // weekly ATS % mapped onto days (step line)
  const atsWeeks = (md.ats_weeks || []).map((w) => ({ start: w.week_start, share: w.share }));
  const atsByDay = L.map((r) => {
    const w = atsWeeks.filter((x) => x.start <= r.date).pop();
    if (!w) return null;
    const end = new Date(w.start); end.setDate(end.getDate() + 7);
    return new Date(r.date) < end ? w.share * 100 : null;
  });

  mk("litDarkChart", {
    type: "bar",
    data: {
      labels: L.map((r) => shortDate(r.date)),
      datasets: [
        { type: "bar", label: "Lit (exchanges)", data: L.map((r) => r.lit), backgroundColor: DARK_COLORS.lit, stack: "v", yAxisID: "y", order: 3 },
        { type: "bar", label: "Off-exchange (dark)", data: L.map((r) => r.dark), backgroundColor: DARK_COLORS.dark, stack: "v", yAxisID: "y", order: 3 },
        { type: "line", label: "Off-exchange %", data: L.map((r) => r.dark_pct * 100), borderColor: DARK_COLORS.pct, backgroundColor: DARK_COLORS.pct,
          pointRadius: 0, borderWidth: 2, tension: 0.2, yAxisID: "y2", order: 1 },
        ...(atsByDay.some((x) => x != null) ? [{ type: "line", label: "Dark pools (ATS) % · weekly", data: atsByDay, borderColor: DARK_COLORS.ats,
          backgroundColor: DARK_COLORS.ats, borderDash: [5, 4], pointRadius: 0, borderWidth: 2, stepped: true, spanGaps: false, yAxisID: "y2", order: 2 }] : []),
      ],
    },
    options: baseOpts({
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } },
        tooltip: { callbacks: { label: (c) => c.dataset.yAxisID === "y2"
          ? `${c.dataset.label}: ${fmt(c.parsed.y, 1)}%` : `${c.dataset.label}: ${shares(c.parsed.y)} sh` } },
      },
      scales: {
        x: { stacked: true, ticks: { color: INK.tick, font: { size: 10 }, maxRotation: 0, autoSkip: true, maxTicksLimit: 12 }, grid: { display: false } },
        y: { stacked: true, title: { display: true, text: "shares", color: INK.tick },
          ticks: { color: INK.tick, callback: (v) => shares(v) }, grid: { color: INK.grid } },
        y2: { position: "right", min: 0, max: 100, title: { display: true, text: "% of total volume", color: INK.tick },
          ticks: { color: INK.tick, callback: (v) => v + "%" }, grid: { display: false } },
      },
    }),
  });
}

// ---------- top venues ----------
function renderVenues(d) {
  const V = d.market_data.venues;
  $("venuesCard").hidden = !(V && V.top && V.top.length);
  if (!V || !V.top || !V.top.length) return;
  const wk = Object.values(V.weeks).flat().sort();
  $("venuesSub").textContent = `by shares · ${V.n_venues} venues reported · weeks ${wk[0]} → ${wk[wk.length - 1]} (FINRA, 2–4 week lag)`;
  const col = (v) => (v.type.startsWith("ATS") ? "#C792EA" : "#4FC3F7");
  const short = (n) => (n.length > 28 ? n.slice(0, 26) + "…" : n);
  mk("venuesChart", {
    type: "bar",
    data: { labels: V.top.map((v) => short(v.venue)),
      datasets: [{ label: "Shares", data: V.top.map((v) => v.shares), backgroundColor: V.top.map(col) }] },
    options: baseOpts({
      indexAxis: "y",
      plugins: { legend: { display: false },
        tooltip: { callbacks: { title: (i) => V.top[i[0].dataIndex].venue,
          label: (c) => `${shares(c.parsed.x)} sh · ${V.top[c.dataIndex].type}` } } },
      scales: {
        x: { ticks: { color: INK.tick, callback: (v) => shares(v) }, grid: { color: INK.grid } },
        y: { ticks: { color: INK.text, font: { size: 11 } }, grid: { display: false } },
      },
    }),
  });
  $("venuesTable").innerHTML = `<thead><tr><th>#</th><th>Venue</th><th>Type</th><th>Shares</th><th>% off-exch.</th><th>% total</th><th>Avg trade</th></tr></thead><tbody>` +
    V.top.map((v, i) => `<tr><td class="rank">${i + 1}</td>
      <td style="text-align:left;font-family:var(--sans);font-weight:600" title="${v.venue}">${short(v.venue)}${v.mpid ? ` <span class="dim small">${v.mpid}</span>` : ""}</td>
      <td class="${v.type.startsWith("ATS") ? "tag-ats" : "tag-otc"}" style="font-family:var(--sans)">${v.type.startsWith("ATS") ? "Dark pool" : "Wholesaler/OTC"}</td>
      <td>${shares(v.shares)}</td><td>${v.pct_offex != null ? fmt(v.pct_offex * 100, 1) + "%" : "–"}</td>
      <td>${v.pct_total != null ? fmt(v.pct_total * 100, 1) + "%" : "–"}</td>
      <td>${v.avg_trade_size ? fmt(v.avg_trade_size, 0) : "–"}</td></tr>`).join("") + "</tbody>";
}

// ---------- weekly view ----------
let weeklyMode = "shares", lastData = null;
document.querySelectorAll("#weeklyMode button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("#weeklyMode button").forEach((x) => x.classList.remove("on"));
    b.classList.add("on");
    weeklyMode = b.dataset.v;
    if (lastData) renderWeekly(lastData);
  })
);
const VENUE_PALETTE = ["#C792EA", "#4FC3F7", "#FFA028", "#FF7A45", "#FFE14D", "#FF4B4B", "#FFA028", "#e879a6", "#a3be8c", "#8fa1b3"];
const wkLabel = (w) => { const d = new Date(w + "T12:00:00"); return d.toLocaleDateString(undefined, { month: "short", day: "numeric" }); };

function renderWeekly(d) {
  lastData = d;
  const W = d.market_data.weekly, VW = d.market_data.venues && d.market_data.venues.weekly;
  $("weeklyCard").hidden = !(W && W.length);
  if (!W || !W.length) return;
  const pct = weeklyMode === "pct";
  const tot = Object.fromEntries(W.map((r) => [r.week_start, r.total]));
  const val = (x, wk) => (x == null ? null : pct ? (tot[wk] ? x / tot[wk] * 100 : null) : x);
  const yFmt = (v) => (pct ? fmt(v, 0) + "%" : shares(v));
  const labels = W.map((r) => wkLabel(r.week_start) + (r.partial ? "*" : ""));

  // 1) composition
  const pending = W.map((r) => (r.breakdown === "pending" ? r.offex : null));
  mk("weeklyCompChart", {
    type: "bar",
    data: {
      labels,
      datasets: [
        { label: "Lit (exchanges)", data: W.map((r) => val(r.lit, r.week_start)), backgroundColor: "#2F6FD6", stack: "s" },
        { label: "Dark pools (ATS)", data: W.map((r) => val(r.ats, r.week_start)), backgroundColor: "#C792EA", stack: "s" },
        { label: "Wholesalers / non-ATS OTC", data: W.map((r) => val(r.otc, r.week_start)), backgroundColor: "#7E57C2", stack: "s" },
        { label: "Other off-exchange", data: W.map((r) => val(r.other_offex, r.week_start)), backgroundColor: "#3A3A3A", stack: "s" },
        { label: "Off-exchange (breakdown pending)", data: W.map((r, i) => val(pending[i], r.week_start)),
          backgroundColor: "rgba(140,140,140,.22)", borderColor: INK.tick, borderWidth: 1, borderDash: [3, 3], stack: "s" },
        ...(pct ? [] : [{ type: "line", label: "Total volume", data: W.map((r) => r.total), borderColor: "#F2F2F2",
          pointRadius: 2, borderWidth: 1, borderDash: [4, 4], fill: false }]),
      ],
    },
    options: baseOpts({
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } },
        tooltip: { callbacks: {
          title: (i) => { const r = W[i[0].dataIndex]; return `Week of ${r.week_start} · ${r.days}/${r.sessions} days` + (r.breakdown === "pending" ? " · venue breakdown pending" : ""); },
          label: (c) => c.parsed.y == null ? null : `${c.dataset.label}: ${yFmt(c.parsed.y)}` +
            (!pct && W[c.dataIndex].total && c.dataset.label !== "Total volume" ? ` (${fmt(c.parsed.y / W[c.dataIndex].total * 100, 1)}%)` : ""),
        } },
      },
      scales: {
        x: { stacked: true, ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
        y: { stacked: true, beginAtZero: true, max: pct ? 100 : undefined, ticks: { color: INK.tick, callback: yFmt }, grid: { color: INK.grid } },
      },
    }),
  });

  // 2) venues week by week, on the stock's weeks
  if (VW && VW.venues && VW.venues.length) {
    const idx = Object.fromEntries(VW.weeks.map((w, i) => [w, i]));
    const pick = (arr, wk) => (idx[wk] == null ? null : arr[idx[wk]]);
    const ds = VW.venues.map((v, j) => ({
      label: `${v.venue.length > 24 ? v.venue.slice(0, 22) + "…" : v.venue}${v.type.startsWith("ATS") ? " (ATS)" : ""}`,
      data: W.map((r) => val(pick(v.by_week, r.week_start), r.week_start)),
      backgroundColor: VENUE_PALETTE[j % VENUE_PALETTE.length], stack: "v",
    }));
    ds.push({ label: "All other venues", data: W.map((r) => val(pick(VW.other, r.week_start), r.week_start)), backgroundColor: "#2A2A2A", stack: "v" });
    ds.push({ type: "line", label: "Off-exchange total (Reg SHO)", data: W.map((r) => val(r.offex, r.week_start)),
      borderColor: "#FFE14D", backgroundColor: "#FFE14D", pointRadius: 2, borderWidth: 2, fill: false });
    mk("weeklyVenueChart", {
      type: "bar",
      data: { labels, datasets: ds },
      options: baseOpts({
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: { position: "right", labels: { color: INK.text, boxWidth: 10, font: { size: 10 } } },
          tooltip: { callbacks: {
            title: (i) => `Week of ${W[i[0].dataIndex].week_start}` + (idx[W[i[0].dataIndex].week_start] == null ? " · not yet published by FINRA" : ""),
            label: (c) => (c.parsed.y == null || c.parsed.y === 0 ? null : `${c.dataset.label}: ${yFmt(c.parsed.y)}`),
          } },
        },
        scales: {
          x: { stacked: true, ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
          y: { stacked: true, beginAtZero: true, ticks: { color: INK.tick, callback: yFmt }, grid: { color: INK.grid } },
        },
      }),
    });
  }

  // 3) table
  const cell = (x, wk) => (x == null ? '<span class="dim">pending</span>' : pct ? fmt(x / tot[wk] * 100, 1) + "%" : shares(x));
  const p = (x, t) => (x == null || !t ? "–" : fmt(x / t * 100, 1) + "%");
  $("weeklyTable").innerHTML = `<thead><tr><th>Week of</th><th>Days</th><th>Total volume</th><th>Lit</th><th>Off-exchange</th>
    <th>Dark pools (ATS)</th><th>Wholesalers / OTC</th><th>Other off-exch.</th><th>Off-exch. %</th><th>ATS %</th><th>Top venue</th></tr></thead><tbody>` +
    W.slice().reverse().map((r) => {
      let topV = "–";
      if (VW && VW.weeks.includes(r.week_start)) {
        const i = VW.weeks.indexOf(r.week_start);
        const b = VW.venues.slice().sort((a, c) => c.by_week[i] - a.by_week[i])[0];
        if (b && b.by_week[i] > 0) topV = `${b.venue.length > 20 ? b.venue.slice(0, 18) + "…" : b.venue} · ${p(b.by_week[i], r.total)}`;
      }
      return `<tr class="${r.breakdown === "pending" ? "pending" : ""}"><td>${r.week_start}${r.partial ? "*" : ""}</td><td>${r.days}/${r.sessions}</td>
        <td>${pct ? "100%" : shares(r.total)}</td><td>${cell(r.lit, r.week_start)}</td><td>${cell(r.offex, r.week_start)}</td>
        <td>${cell(r.ats, r.week_start)}</td><td>${cell(r.otc, r.week_start)}</td><td>${r.other_offex == null ? "–" : cell(r.other_offex, r.week_start)}</td>
        <td>${p(r.offex, r.total)}</td><td>${p(r.ats, r.total)}</td><td style="font-family:var(--sans);text-align:left">${topV}</td></tr>`;
    }).join("") + `</tbody>`;
}

// ---------- WRDS microstructure ----------
function renderWrds(d) {
  const W = d.wrds;
  $("wrdsCard").hidden = !W;
  if (!W) return;
  const o = W.overall, b = W.buckets, L = W.lambda_30min;
  $("wrdsSub").textContent = `${W.days} trading days · ${W.first} → ${W.last}`;
  const bpsF = (x) => (x == null ? "–" : fmt(x, 2) + " bps");
  $("wrdsKpis").innerHTML = [
    ["Effective spread", bpsF(o.effective_spread_bps), `quoted ${bpsF(o.quoted_spread_bps)}`],
    ["Price impact (5m)", bpsF(o.price_impact_bps), `realized spread ${bpsF(o.realized_spread_bps)}`],
    ["Depth at NBBO", o.depth_usd ? money(o.depth_usd) : "–", o.depth_shares ? `${shares(o.depth_shares)} sh bid+ask` : ""],
    ["Kyle's lambda (30m)", L ? fmt(L.slope / 100, 2) + " bps" : "–", L ? `per 1% ADV net flow · t = ${fmt(L.t, 1)}` : "not estimated"],
    ["Square-root impact Y", W.sqrt_impact ? fmt(W.sqrt_impact.slope, 2) : "–",
      W.sqrt_impact ? `t = ${fmt(W.sqrt_impact.t, 1)} · R² = ${fmt(W.sqrt_impact.r2, 2)} · literature ≈ 1` : "not estimated"],
    ["Avg trade size", o.avg_trade_size ? fmt(o.avg_trade_size, 0) + " sh" : "–", o.odd_lot_share != null ? `odd lots ${fmt(o.odd_lot_share * 100, 1)}% of vol` : ""],
  ].map(([k, v, sub]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`).join("");

  mk("wrdsSpreadChart", {
    type: "line",
    data: { labels: BUCKET_LABELS, datasets: [
      { label: "Quoted", data: b.map((x) => x.quoted_spread_bps), borderColor: INK.tick, borderDash: [4, 4], pointRadius: 2, borderWidth: 1.5 },
      { label: "Effective", data: b.map((x) => x.effective_spread_bps), borderColor: "#FFE14D", backgroundColor: "#FFE14D", pointRadius: 3, borderWidth: 2 },
      { label: "Price impact 5m", data: b.map((x) => x.price_impact_bps), borderColor: "#FF4B4B", backgroundColor: "#FF4B4B", pointRadius: 2, borderWidth: 2 },
      { label: "Realized spread 5m", data: b.map((x) => x.realized_spread_bps), borderColor: "#FFA028", backgroundColor: "#FFA028", pointRadius: 2, borderWidth: 1.5 },
    ] },
    options: baseOpts({ scales: { x: { ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
      y: { title: { display: true, text: "bps", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } } } }),
  });
  mk("wrdsDepthChart", {
    type: "bar",
    data: { labels: BUCKET_LABELS, datasets: [{ label: "Bid + ask size at NBBO ($)", data: b.map((x) => x.depth_usd), backgroundColor: "#4FC3F7" }] },
    options: baseOpts({ plugins: { legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } },
        tooltip: { callbacks: { label: (c) => `${money(c.parsed.y)} · ${shares(b[c.dataIndex].depth_shares || 0)} sh` } } },
      scales: { x: { ticks: { color: INK.tick, font: { size: 10 } }, grid: { display: false } },
        y: { ticks: { color: INK.tick, callback: (v) => money(v) }, grid: { color: INK.grid } } } }),
  });

  const G = d.impact_generic, P = d.impact_params, src = d.calibration.source || {};
  const row = (name, g, p, unit, key) => {
    const measured = (src[key] || "").startsWith("measured");
    return `<tr><td>${name}</td><td>${g}</td><td class="${measured ? "ok" : ""}">${p}</td>
      <td style="font-family:var(--sans);text-align:left;white-space:normal;font-size:11px" class="dim">${src[key] || "generic"}</td></tr>`;
  };
  $("wrdsParams").innerHTML = `<thead><tr><th>Parameter</th><th>Generic</th><th>Used</th><th style="text-align:left">Source</th></tr></thead><tbody>` +
    row("ε half spread", fmt(G.eps * 1e4, 2) + " bps", fmt(P.eps * 1e4, 2) + " bps", "", "impact_eps") +
    row("η temp. impact", fmt(G.eta * 1e4, 1) + " bps", fmt(P.eta * 1e4, 1) + " bps", "", "impact_eta") +
    row("γ perm. impact", fmt(G.gamma * 1e4, 1) + " bps", fmt(P.gamma * 1e4, 1) + " bps", "", "impact_gamma") + "</tbody>";

  const V = (W.venues || []).slice(0, 12);
  mk("wrdsVenueChart", {
    type: "bar",
    data: { labels: V.map((v) => v.venue), datasets: [{ label: "Share of volume", data: V.map((v) => v.share * 100),
      backgroundColor: V.map((v) => (v.ex === "D" ? "#7E57C2" : "#2F6FD6")) }] },
    options: baseOpts({ indexAxis: "y", plugins: { legend: { display: false },
        tooltip: { callbacks: { label: (c) => `${fmt(c.parsed.x, 1)}% · ${shares(V[c.dataIndex].volume)} sh · avg ${fmt(V[c.dataIndex].avg_trade_size || 0, 0)} sh/trade` } } },
      scales: { x: { ticks: { color: INK.tick, callback: (v) => v + "%" }, grid: { color: INK.grid } },
        y: { ticks: { color: INK.text, font: { size: 11 } }, grid: { display: false } } } }),
  });
}

// ---------- news feed ----------
let newsData = null, newsSort = "date", newsSel = null;
document.querySelectorAll("#newsSort button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("#newsSort button").forEach((x) => x.classList.remove("on"));
    b.classList.add("on"); newsSort = b.dataset.v; if (newsData) renderNewsFeed();
  })
);
const TYPE_COLORS = { earnings: "#FFE14D", analyst: "#4FC3F7", "m&a": "#C792EA", "legal/regulatory": "#FF4B4B",
  management: "#FFA028", filing: "#8C8C8C", product: "#3BD16F", other: "#5A5A5A" };
const TYPE_NAMES = { earnings: "Earnings", analyst: "Analyst", "m&a": "M&A", "legal/regulatory": "Legal", management: "Management",
  filing: "Filing", product: "Product", other: "Other", all: "All" };
const esc = (t) => String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const isHot = (w) => w && (Math.abs(w.volume_z || 0) >= 2 || Math.abs(w.return_z || 0) >= 2);
const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const shortDate = (d) => `${MONTHS[+d.slice(5, 7) - 1]} ${+d.slice(8, 10)}`;

async function loadNews(ticker) {
  $("newsCard").hidden = false;
  $("newsFeed").innerHTML = `<p class="muted" style="padding:16px 18px">Loading news and how ${esc(ticker)} reacted.</p>`;
  $("sumNews").innerHTML = `<p class="muted">Loading news.</p>`;
  $("newsBadge").hidden = true;
  $("newsDetailBody").hidden = true; $("newsDetailEmpty").hidden = false;
  $("newsSub").textContent = "";
  $("newsStatus").innerHTML = "";
  try {
    const r = await fetch(`/api/news/${encodeURIComponent(ticker)}`);
    const js = await r.json();
    if (!r.ok) throw new Error(js.detail || "News could not be loaded.");
    newsData = js; newsSel = null;
    renderNews();
  } catch (e) {
    newsData = null;
    $("newsStatus").innerHTML = `<i class="dot bad"></i>${esc(e.message)}`;
    $("newsFeed").innerHTML = `<p class="muted" style="padding:16px 18px">No news feed. ${esc(e.message)}</p>`;
    $("sumNews").innerHTML = `<p class="muted">News needs Alpaca keys. ${esc(e.message)}</p>`;
    if (charts.newsDailyChart) { charts.newsDailyChart.destroy(); delete charts.newsDailyChart; }
  }
}

function renderNews() {
  const N = newsData;
  $("newsStatus").innerHTML = Object.entries(N.sources).map(([k, v]) => v.ok
    ? `<span style="margin-right:16px"><i class="dot ok"></i>${v.source}: ${v.n} items</span>`
    : `<span style="margin-right:16px"><i class="dot bad"></i>${k === "sec" ? "SEC EDGAR" : "Alpaca News"}: ${esc(v.error)}</span>`).join("");
  $("newsSub").textContent = `${N.events.length} stories over ${N.sessions} sessions, ${shortDate(N.first)} to ${shortDate(N.last)}. β to ${N.market} ${fmt(N.beta, 2)}`;
  const hot = N.events.filter((e) => (e.max_abs_z || 0) >= 2).length;
  $("newsBadge").hidden = !hot; $("newsBadge").textContent = hot;
  const D = N.daily;
  mk("newsDailyChart", {
    type: "bar",
    data: {
      labels: D.map((x) => shortDate(x.date)),
      datasets: [
        { label: "Volume", data: D.map((x) => x.volume), yAxisID: "y", order: 3,
          backgroundColor: D.map((x) => (x.events.length ? TYPE_COLORS[N.events[x.events[0]].type] || "#FFE14D" : "#2A2A2A")) },
        { type: "line", label: "Normal (20-day ADV)", data: D.map((x) => x.expected), yAxisID: "y", borderColor: INK.tick,
          borderDash: [4, 4], pointRadius: 0, borderWidth: 1.5, order: 2 },
        { type: "line", label: "Abnormal return, bps", data: D.map((x) => x.abnormal_return_bps), yAxisID: "y2", order: 1,
          showLine: false, pointRadius: D.map((x) => (x.events.length ? 5 : 2.5)),
          pointBackgroundColor: D.map((x) => (x.abnormal_return_bps >= 0 ? "#3BD16F" : "#FF4B4B")), backgroundColor: "#3BD16F", borderColor: "transparent" },
      ],
    },
    options: baseOpts({
      interaction: { mode: "index", intersect: false },
      onClick: (_, els) => { if (els.length) { const ev = D[els[0].index].events; if (ev.length) selectNews(ev[0]); } },
      plugins: {
        legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } },
        tooltip: { callbacks: {
          afterTitle: (i) => D[i[0].dataIndex].events.map((k) => `${TYPE_NAMES[N.events[k].type]}: ${N.events[k].items[0].headline.slice(0, 70)}`).join("\n"),
          label: (c) => c.dataset.yAxisID === "y2" ? `Abnormal return: ${fmt(c.parsed.y, 0)} bps` : `${c.dataset.label}: ${shares(c.parsed.y)}`,
        } },
      },
      scales: {
        x: { ticks: { color: INK.tick, font: { size: 10 }, maxRotation: 0, autoSkip: true, maxTicksLimit: 12 }, grid: { display: false } },
        y: { ticks: { color: INK.tick, callback: (v) => shares(v) }, grid: { color: INK.grid }, title: { display: true, text: "Volume, colored by news type", color: INK.tick } },
        y2: { position: "right", ticks: { color: INK.tick }, grid: { display: false }, title: { display: true, text: "Abnormal return, bps", color: INK.tick } },
      },
    }),
  });
  renderNewsFeed();
  renderSummaryNews();
}

function chips(e, compact) {
  const w = e.windows["60m"] || e.windows["30m"] || e.windows.close;
  if (!w) return "";
  const r = w.abnormal_return_bps;
  const vol = `<span class="chip ${Math.abs(w.volume_z || 0) >= 2 ? "hot" : ""}" title="Volume in the first hour against normal">Vol ${fmt(w.volume_multiple, 1)}×</span>`;
  const ret = r == null ? "" : `<span class="chip ${r >= 0 ? "pos" : "neg"} ${Math.abs(w.return_z || 0) >= 2 ? "hot" : ""}" title="Market-adjusted move in the first hour">${r >= 0 ? "+" : ""}${fmt(r, 0)} bps</span>`;
  const z = compact || e.max_abs_z == null ? "" : `<span title="How unusual, against non-news days">z ${fmt(e.max_abs_z, 1)}</span>`;
  return vol + ret + z;
}

function storyHTML(e, i, compact) {
  const dir = e.direction_hint > 0 ? '<span class="dir-up" title="Headline reads positive">▲</span> ' : e.direction_hint < 0 ? '<span class="dir-down" title="Headline reads negative">▼</span> ' : "";
  const when = e.timing === "intraday" ? e.market_time : `${e.time_et.slice(11)}`;
  const timing = e.timing === "intraday" ? "" : `<span>${e.timing}, counted from ${e.market_time}</span>`;
  return `<div class="story ${newsSel === i ? "sel" : ""}" role="listitem" tabindex="0" data-i="${i}">
    <div class="story-time"><b>${shortDate(e.date)}</b>${when}</div>
    <div class="story-head">${dir}${esc(e.items[0].headline)}${e.n_items > 1 ? ` <span class="more">and ${e.n_items - 1} more</span>` : ""}</div>
    <div class="story-meta"><span class="pill ${e.type}">${TYPE_NAMES[e.type] || e.type}</span>${chips(e, compact)}${compact ? "" : `<span>${e.sources.join(", ")}</span>${timing}`}</div>
  </div>`;
}

function bindStories(root) {
  root.querySelectorAll(".story[data-i]").forEach((el) => {
    const go = () => { if (root.id === "sumNews") showPage("news"); selectNews(+el.dataset.i); };
    el.addEventListener("click", go);
    el.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); go(); } });
  });
}

function renderNewsFeed() {
  const E = newsData.events.map((e, i) => ({ e, i }));
  E.sort((a, b) => newsSort === "z" ? (b.e.max_abs_z || 0) - (a.e.max_abs_z || 0) : (b.e.date + b.e.market_time).localeCompare(a.e.date + a.e.market_time));
  $("newsFeed").innerHTML = E.length ? E.map(({ e, i }) => storyHTML(e, i, false)).join("")
    : `<p class="muted" style="padding:16px 18px">No news found for this period.</p>`;
  bindStories($("newsFeed"));
}

function renderSummaryNews() {
  const E = newsData.events.map((e, i) => ({ e, i })).sort((a, b) => (b.e.date + b.e.market_time).localeCompare(a.e.date + a.e.market_time)).slice(0, 4);
  $("sumNews").innerHTML = E.length ? E.map(({ e, i }) => storyHTML(e, i, true)).join("") : `<p class="muted">No news in the last ${newsData.sessions} sessions.</p>`;
  bindStories($("sumNews"));
}

function selectNews(i) {
  newsSel = i;
  renderNewsFeed();
  const e = newsData.events[i], P = e.path;
  $("newsDetailEmpty").hidden = true; $("newsDetailBody").hidden = false;
  $("newsDetailTitle").textContent = e.items[0].headline;
  const W = e.windows;
  const cell = (label, w, kind) => {
    if (!w) return `<div><div class="k">${label}</div><div class="v">–</div></div>`;
    if (kind === "vol") return `<div><div class="k">${label}</div><div class="v ${Math.abs(w.volume_z || 0) >= 2 ? "hot" : ""}">${fmt(w.volume_multiple, 1)}×</div><div class="s">z ${fmt(w.volume_z, 1)}</div></div>`;
    const r = w.abnormal_return_bps;
    return `<div><div class="k">${label}</div><div class="v ${Math.abs(w.return_z || 0) >= 2 ? "hot" : ""}">${r == null ? "–" : (r >= 0 ? "+" : "") + fmt(r, 0) + " bps"}</div><div class="s">z ${fmt(w.return_z, 1)}</div></div>`;
  };
  $("newsDetailStats").innerHTML =
    cell("Volume, 30 min", W["30m"], "vol") + cell("Volume, 1 hour", W["60m"], "vol") + cell("Volume, rest of day", W.close, "vol") + cell("Volume, next day", W.next_day, "vol") +
    cell("Move, 30 min", W["30m"], "ret") + cell("Move, 1 hour", W["60m"], "ret") + cell("Move, rest of day", W.close, "ret") + cell("Move, next day", W.next_day, "ret");
  const lab = P.minutes.map((m) => `${String(Math.floor((570 + m) / 60)).padStart(2, "0")}:${String((570 + m) % 60).padStart(2, "0")}`);
  mk("newsPathChart", {
    type: "bar",
    data: { labels: lab, datasets: [
      { label: "Volume against normal", data: P.volume_vs_normal, yAxisID: "y",
        backgroundColor: P.minutes.map((m) => (m >= P.event_minute ? "#4FC3F7" : "rgba(91,157,255,.28)")), order: 2 },
      { type: "line", label: "Market-adjusted move, bps", data: P.cum_abnormal_return_bps, yAxisID: "y2",
        borderColor: "#FFE14D", backgroundColor: "#FFE14D", pointRadius: 0, borderWidth: 2, order: 1 },
    ] },
    options: baseOpts({
      interaction: { mode: "index", intersect: false },
      plugins: { legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } },
        title: { display: true, text: `${shortDate(e.date)}, news reached the market at ${e.market_time}${e.timing === "intraday" ? "" : " (" + e.timing + ")"}. Grey bars are before the news.`, color: INK.tick, font: { size: 11, weight: "normal" } } },
      scales: {
        x: { ticks: { color: INK.tick, font: { size: 10 }, maxTicksLimit: 10, maxRotation: 0 }, grid: { display: false } },
        y: { beginAtZero: true, ticks: { color: INK.tick, callback: (v) => v + "×" }, grid: { color: INK.grid } },
        y2: { position: "right", ticks: { color: INK.tick }, grid: { display: false }, title: { display: true, text: "bps", color: INK.tick } },
      },
    }),
  });
  $("newsItems").innerHTML = e.items.map((it) => `<div><span class="t">${it.time_et.slice(5)}, ${esc(it.source)}</span><br>
    ${it.url ? `<a href="${esc(it.url)}" target="_blank" rel="noopener">${esc(it.headline)}</a>` : esc(it.headline)}</div>`).join("");
}

// ---------- event study ----------
let esData = null, esCarMode = "abs";
function prepEventStudy(ticker) {
  $("esCard").hidden = false;
  const cur = $("esTickers").value.trim().toUpperCase();
  if (!cur || !cur.split(/[\s,;]+/).includes(ticker)) $("esTickers").value = cur ? `${ticker} ${cur}` : ticker;
  if (!esData) $("esStatus").innerHTML = "";
}
document.querySelectorAll("#esCarMode button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("#esCarMode button").forEach((x) => x.classList.remove("on"));
    b.classList.add("on"); esCarMode = b.dataset.v; if (esData) drawEsCar();
  })
);
$("esForm").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const tickers = $("esTickers").value.trim();
  if (!tickers) return;
  $("esRun").disabled = true;
  $("esStatus").innerHTML = `<i class="dot warn"></i>Collecting news and intraday reactions for ${tickers.toUpperCase()}. About 10–20 seconds per new ticker.`;
  try {
    const r = await fetch("/api/event_study", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ tickers }) });
    const js = await r.json();
    if (!r.ok) throw new Error(js.detail || "error");
    esData = js; renderEventStudy();
  } catch (e) {
    $("esStatus").innerHTML = `<i class="dot bad"></i>${e.message}`;
  } finally { $("esRun").disabled = false; }
});

const ES_COLORS = { ...TYPE_COLORS, all: "#F2F2F2" };
function renderEventStudy() {
  const S = esData;
  $("esOut").hidden = false;
  const ok = S.tickers.filter((t) => t.ok), bad = S.tickers.filter((t) => !t.ok);
  $("esStatus").innerHTML = `<i class="dot ok"></i>${S.n_events} events from ${ok.length} tickers (${ok.map((t) => `${t.ticker}: ${t.events}`).join(", ")})` +
    (bad.length ? `<br><i class="dot bad"></i>skipped: ${bad.map((t) => `${t.ticker} (${t.error})`).join("; ")}` : "");
  $("esSub").textContent = ok.length ? `${ok[0].first} → ${ok[0].last}` : "";
  const W = (b, k, f) => (b.windows[k] && b.windows[k][f] != null ? b.windows[k][f] : null);
  const hl = (b) => (b.half_life_min == null ? (b.volume_path.mean[S.offsets.indexOf(0)] > 1.2 ? "> close" : "–") : `${fmt(b.half_life_min, 0)} min`);
  const cont = (c) => (c == null ? "–" : `${fmt(c, 2)} <span class="dim">${c > 1.1 ? "continues" : c >= 0.9 ? "holds" : c >= 0.25 ? "partly reverses" : c >= 0 ? "mostly reverses" : "fully reverses"}</span>`);
  $("esTable").innerHTML = `<thead><tr><th>Type</th><th>Events</th><th>Volume half-life</th><th style="text-align:left">Continuation</th><th>Significant</th>
    <th>Vol × 30m</th><th>Vol × 60m</th><th>Vol × rest of day</th><th>Vol × next day</th>
    <th>|Move| 30m</th><th>|Move| rest of day</th><th>|Move| next day</th></tr></thead><tbody>` +
    S.types.map((t) => {
      const b = S.by_type[t];
      const x = (k) => { const v = W(b, k, "median_volume_multiple"); return v == null ? "–" : fmt(v, 1) + "×"; };
      const m = (k) => { const v = W(b, k, "mean_abs_return_bps"); return v == null ? "–" : fmt(v, 0) + " bps"; };
      const sig = W(b, "60m", "share_significant");
      return `<tr class="${b.thin ? "thin" : ""} ${t === "all" ? "all" : ""}"><td><span class="pill ${t}">${TYPE_NAMES[t] || t}</span>${b.thin ? ' <span class="dim">thin</span>' : ""}</td>
        <td>${b.n_events}<span class="dim"> · ${b.n_tickers} tk</span></td><td>${hl(b)}</td>
        <td style="font-family:var(--sans);text-align:left">${cont(b.continuation)}</td><td>${sig == null ? "–" : fmt(sig * 100, 0) + "%"}</td>
        <td>${x("30m")}</td><td>${x("60m")}</td><td>${x("close")}</td><td>${x("next_day")}</td>
        <td>${m("30m")}</td><td>${m("close")}</td><td>${m("next_day")}</td></tr>`;
    }).join("") + "</tbody>";
  drawEsVol(); drawEsCar();
  const ex = S.by_type.all.examples;
  $("esExamples").innerHTML = `<thead><tr><th>Ticker</th><th>When</th><th style="text-align:left">Headline</th><th>Max |z|</th></tr></thead><tbody>` +
    ex.map((e) => `<tr><td style="font-family:var(--sans);font-weight:600">${e.ticker}</td><td>${e.date} ${e.market_time}</td>
      <td style="text-align:left;font-family:var(--sans);white-space:normal">${e.headline}</td><td>${e.max_abs_z == null ? "–" : fmt(e.max_abs_z, 1)}</td></tr>`).join("") + "</tbody>";
}

function esDatasets(pathKey, fmtFn, withAll = true) {
  const S = esData, ds = [];
  S.types.forEach((t) => {
    const b = S.by_type[t], p = b[pathKey], c = ES_COLORS[t] || INK.tick;
    if (b.n_events < 2 || (t === "all" && !withAll)) return;
    const dash = t === "all" ? [5, 4] : [];
    if (t !== "all" && !b.thin) {
      ds.push({ label: `${t} band`, data: p.hi.map(fmtFn), borderColor: "transparent", backgroundColor: c + "22", pointRadius: 0, fill: "+1", legendHide: true });
      ds.push({ label: `${t} lo`, data: p.lo.map(fmtFn), borderColor: "transparent", pointRadius: 0, fill: false, legendHide: true });
    }
    ds.push({ label: `${t} (${b.n_events})`, data: p.mean.map(fmtFn), borderColor: c, backgroundColor: c, pointRadius: 0,
      borderWidth: t === "all" ? 1.5 : 2, borderDash: dash, fill: false, spanGaps: true });
  });
  return ds;
}
function esOpts(yTitle, yFmt) {
  return baseOpts({
    interaction: { mode: "index", intersect: false },
    plugins: {
      legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 }, filter: (i, d) => !d.datasets[i.datasetIndex].legendHide } },
      tooltip: { filter: (i) => !i.dataset.legendHide, callbacks: { title: (i) => `${i[0].label} min after news`, label: (c) => c.parsed.y == null ? null : `${c.dataset.label}: ${yFmt(c.parsed.y)}` } },
    },
    scales: {
      x: { ticks: { color: INK.tick, font: { size: 10 }, maxTicksLimit: 12 }, grid: { display: false }, title: { display: true, text: "minutes after the news", color: INK.tick } },
      y: { ticks: { color: INK.tick, callback: yFmt }, grid: { color: INK.grid }, title: { display: true, text: yTitle, color: INK.tick } },
    },
  });
}
function drawEsVol() {
  mk("esVolChart", { type: "line", data: { labels: esData.offsets, datasets: esDatasets("volume_path", (x) => x) },
    options: esOpts("× normal volume", (v) => fmt(v, 1) + "×") });
}
function drawEsCar() {
  const key = esCarMode === "abs" ? "abs_car_path" : "signed_car_path";
  mk("esCarChart", { type: "line", data: { labels: esData.offsets, datasets: esDatasets(key, (x) => x, false) },
    options: esOpts(esCarMode === "abs" ? "mean |CAR|, bps" : "CAR in direction of first 30 min, bps", (v) => fmt(v, 0)) });
}

// ---------- event impact ----------
function renderEvent(d) {
  const ev = d.event;
  $("eventCard").hidden = !ev;
  if (!ev) return;
  const B = d.event_baseline, A = d.algorithms;
  $("evTitle").textContent = `${ev.type} · ${ev.label}`;
  $("evSub").textContent = ev.already_out ? "news already out" : `jump ±${fmt(ev.jump_bps_sd, 0)} bps (1 s.d.) · peak volume ${fmt(ev.peak_mult, 1)}×`;
  $("evAdvice").innerHTML = d.event_advice.map((x) => `<li>${x}</li>`).join("");

  // schedules: event-aware AC vs standard AC vs VWAP / POV, with the news marked
  const T = d.almgren_chriss.trajectory;
  const pts = (days, rem) => days.map((x, i) => ({ x, y: rem[i] }));
  const evDay = ev.minute / 390;
  const mult = ev.bucket_multipliers;
  const horizon = Math.max(T.days[T.days.length - 1], ...["VWAP", "POV"].map((k) => A[k].trajectory.days.slice(-1)[0]));
  const xmax = Math.max(0.5, Math.ceil(Math.max(horizon, ev.already_out ? 0 : evDay + 0.1) * 2) / 2);
  const ds = [
    { label: "AC event-aware", data: pts(T.days, T.remaining_pct), borderColor: "#FFE14D", borderWidth: 2.5, pointRadius: 0 },
    { label: "AC standard", data: pts(T.days, ev.ac_plain_remaining_pct), borderColor: "#FFE14D", borderDash: [5, 4], borderWidth: 1.5, pointRadius: 0 },
    { label: "VWAP", data: pts(A.VWAP.trajectory.days, A.VWAP.trajectory.remaining_pct), borderColor: COLORS.VWAP, borderWidth: 1.5, pointRadius: 0 },
    { label: "POV", data: pts(A.POV.trajectory.days, A.POV.trajectory.remaining_pct), borderColor: COLORS.POV, borderWidth: 1.5, pointRadius: 0 },
    { label: "Volume × normal", yAxisID: "y2", stepped: "before", fill: "origin", pointRadius: 0, borderWidth: 1,
      data: [{ x: 0, y: mult[0] }, ...mult.map((m, i) => ({ x: (i + 1) / 13, y: m }))].filter((p) => p.x <= xmax + 1e-9),
      backgroundColor: "rgba(199,146,234,.18)", borderColor: "rgba(199,146,234,.6)" },
  ];
  if (!ev.already_out) ds.push({ label: "News", data: [{ x: evDay, y: 0 }, { x: evDay, y: 100 }], borderColor: "#FF4B4B", borderWidth: 2, pointRadius: 0, borderDash: [2, 2] });
  mk("evTrajChart", {
    type: "line",
    data: { datasets: ds },
    options: baseOpts({
      parsing: false,
      plugins: { legend: { labels: { color: INK.text, boxWidth: 10, font: { size: 11 } } } },
      scales: {
        x: { type: "linear", min: 0, max: xmax, title: { display: true, text: "trading days", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
        y: { min: 0, max: 100, title: { display: true, text: "% remaining", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
        y2: { position: "right", min: 0, title: { display: true, text: "volume × normal", color: INK.tick }, ticks: { color: INK.tick }, grid: { display: false } },
      },
    }),
  });

  const dlt = (a, b, dp = 1) => { const x = a - b; return `<span class="${x > 0.05 ? "up" : x < -0.05 ? "down" : "dim"}">${x >= 0 ? "+" : ""}${fmt(x, dp)}</span>`; };
  $("evTable").innerHTML = `<thead><tr><th>Algorithm</th><th>Exp. cost</th><th>Δ</th><th>Risk σ</th><th>Δ</th><th>Days</th><th>Δ</th>${ev.already_out ? "" : "<th>Unfilled at news</th>"}</tr></thead><tbody>` +
    ORDER.map((k) => {
      const a = A[k], b = B.algorithms[k];
      return `<tr class="${k === d.recommendation.best ? "best-row" : ""}"><td><span class="swatch" style="background:${COLORS[k]}"></span>${a.name.replace(" (IS)", "")}</td>
        <td>${fmt(a.mean_cost_bps, 1)}</td><td>${dlt(a.mean_cost_bps, b.mean_cost_bps)}</td>
        <td>${fmt(a.std_cost_bps, 0)}</td><td>${dlt(a.std_cost_bps, b.std_cost_bps, 0)}</td>
        <td>${fmt(a.days_mean, 2)}</td><td>${dlt(a.days_mean, b.days_mean, 2)}</td>
        ${ev.already_out ? "" : `<td>${a.pct_remaining_at_event == null ? "–" : fmt(a.pct_remaining_at_event, 0) + "%"}</td>`}</tr>`;
    }).join("") + `</tbody>`;
}

// ======================= PORTFOLIO LIQUIDATION =======================
document.querySelectorAll("#tabs button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("#tabs button").forEach((x) => x.classList.remove("on"));
    b.classList.add("on");
    $("singleView").hidden = b.dataset.v !== "single";
    $("portView").hidden = b.dataset.v !== "portfolio";
  })
);
let portUrgency = "medium", portData = null, portSort = { key: "days", dir: -1 };
$("portPov").addEventListener("input", (e) => ($("portPovOut").textContent = e.target.value + "%"));
document.querySelectorAll("#portUrgency button").forEach((b) =>
  b.addEventListener("click", () => {
    document.querySelectorAll("#portUrgency button").forEach((x) => x.classList.remove("on"));
    b.classList.add("on"); portUrgency = b.dataset.v;
  })
);
$("portFile").addEventListener("change", async (e) => {
  const f = e.target.files[0];
  if (f) $("portText").value = (await f.text()).trim();
  e.target.value = "";
});
$("portForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const body = { positions: $("portText").value, pov: num($("portPov").value) / 100, urgency: portUrgency,
                 horizon_days: $("portHorizon").value ? num($("portHorizon").value) : null };
  $("portErr").hidden = true;
  if (!body.positions.trim()) { $("portErr").hidden = false; $("portErr").textContent = "Paste at least one position."; return; }
  $("portRun").disabled = true; $("portEmpty").hidden = true; $("portOut").hidden = true; $("portLoading").hidden = false;
  try {
    const r = await fetch("/api/portfolio", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
    const js = await r.json();
    if (!r.ok) throw new Error(js.detail || "error");
    portData = js; renderPortfolio(); $("portOut").hidden = false;
  } catch (err) {
    $("portErr").hidden = false; $("portErr").textContent = err.message; $("portEmpty").hidden = false;
  } finally { $("portLoading").hidden = true; $("portRun").disabled = false; }
});

function renderPortfolio() {
  const P = portData, ps = P.pov_schedule, ac = P.ac_schedule;
  $("portKpis").innerHTML = [
    ["Gross value", money(P.gross_value), `${P.n_names} names · long ${money(P.long_value)} / short ${money(P.short_value)}`],
    ["Days to liquidate", fmt(ps.days_total, 1), `50% in ${fmt(ps.days_50, 1)} d · 90% in ${fmt(ps.days_90, 1)} d`],
    ["Day-1 liquidity", fmt(ps.day1_pct, 0) + "%", `of gross value at ${fmt(P.pov * 100, 0)}% participation`],
    ["Expected cost", money(ps.cost_usd), `${fmt(ps.cost_bps, 1)} bps of gross (capped schedule)`],
    ["Timing risk (1σ)", money(ps.risk_usd), `${fmt(ps.risk_bps, 0)} bps · correlation-aware`],
  ].map(([k, v, sub]) => `<div class="kpi"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${sub}</div></div>`).join("");
  const warn = [];
  if (P.skipped.length) warn.push(`<i class="dot bad"></i>No data, skipped: ${P.skipped.map((x) => `${x.ticker} (${x.error})`).join("; ")}`);
  if (ac && ac.breaches.length) warn.push(`<i class="dot warn"></i>Portfolio AC would exceed the participation cap in: ${ac.breaches.join(", ")}`);
  if (!ac) warn.push(`<i class="dot warn"></i>Portfolio AC skipped (too many names × days); capped schedule shown.`);
  warn.push(`Correlations from ${P.covariance_days} common trading days.`);
  $("portWarn").innerHTML = warn.join("<br>");

  const days = ps.remaining_pct.map((_, i) => i);
  const ds = [{ label: `Capped at ${fmt(P.pov * 100, 0)}% POV`, data: days.map((d) => ({ x: d, y: ps.remaining_pct[d] })), borderColor: "#C792EA", borderWidth: 2, pointRadius: 2, stepped: false }];
  if (ac) ds.push({ label: `Portfolio AC (${P.urgency})`, data: ac.remaining_pct.map((y, d) => ({ x: d, y })), borderColor: "#FFE14D", borderWidth: 2, pointRadius: 2 });
  mk("portTimeline", { type: "line", data: { datasets: ds }, options: baseOpts({ parsing: false,
    scales: { x: { type: "linear", min: 0, title: { display: true, text: "trading days", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } },
      y: { min: 0, max: 100, title: { display: true, text: "% of gross value held", color: INK.tick }, ticks: { color: INK.tick }, grid: { color: INK.grid } } } }) });
  mk("portBuckets", { type: "bar", data: { labels: P.buckets.map((b) => b.label),
      datasets: [{ label: "% of gross value", data: P.buckets.map((b) => b.pct), backgroundColor: ["#FFA028", "#7FE0D2", "#FFE14D", "#FF7A45", "#FF4B4B", "#B03A3A"] }] },
    options: baseOpts({ plugins: { legend: { display: false }, tooltip: { callbacks: { label: (c) => `${fmt(c.parsed.y, 1)}% · ${money(P.buckets[c.dataIndex].value)} · ${P.buckets[c.dataIndex].names} names` } } },
      scales: { x: { ticks: { color: INK.tick }, grid: { display: false } }, y: { min: 0, ticks: { color: INK.tick, callback: (v) => v + "%" }, grid: { color: INK.grid } } } }) });

  const cmpRow = (name, days, cost, bps, risk, note) => `<tr><td>${name}</td><td>${days}</td><td>${money(cost)}</td><td>${fmt(bps, 1)}</td><td>${money(risk)}</td><td>${fmt(risk / P.gross_value * 1e4, 0)}</td><td style="text-align:left;font-family:var(--sans);white-space:normal">${note}</td></tr>`;
  $("portCompare").innerHTML = `<thead><tr><th>Schedule</th><th>Days</th><th>Expected cost</th><th>bps</th><th>Risk (1σ)</th><th>Risk bps</th><th style="text-align:left">Notes</th></tr></thead><tbody>` +
    cmpRow(`Capped at ${fmt(P.pov * 100, 0)}% POV`, fmt(ps.days_total, 1), ps.cost_usd, ps.cost_bps, ps.risk_usd,
      `Risk if positions were uncorrelated ${money(ps.risk_if_uncorrelated_usd)}, perfectly correlated ${money(ps.risk_if_perfectly_correlated_usd)}.`) +
    (ac ? cmpRow(`Portfolio Almgren–Chriss`, ac.days, ac.cost_usd, ac.cost_bps, ac.risk_usd,
      `${ac.cost_usd <= ps.cost_usd && ac.risk_usd <= ps.risk_usd ? "Cheaper and less risky." :
        ac.cost_usd <= ps.cost_usd ? `Cheaper (${money(ps.cost_usd - ac.cost_usd)}) but carries ${money(ac.risk_usd - ps.risk_usd)} more risk: it is patient where positions hedge each other. Raise urgency to trade cost for lower risk.` :
        `Costs ${money(ac.cost_usd - ps.cost_usd)} more but cuts risk by ${money(ps.risk_usd - ac.risk_usd)}: it front-loads the risky, undiversified positions.`}
       Hedged positions (e.g. long/short pairs) are unwound together.${ac.breaches.length ? ` Exceeds the cap in ${ac.breaches.join(", ")}.` : " Stays within the cap."}`) : "") + "</tbody>";
  renderPortTable();
}

const PORT_COLS = [
  ["ticker", "Ticker"], ["side", "Side"], ["value", "Value"], ["weight_pct", "Weight"], ["pct_adv", "% ADV"], ["participation", "POV"],
  ["days", "Days"], ["spread_bps", "Spread"], ["cost_bps", "Cost bps"], ["cost_usd", "Cost $"], ["risk_usd", "Risk 1σ (alone)"],
  ["ac_day1_pct", "AC day-1 %"], ["ac_max_pov", "AC max POV"], ["impact_source", "Impact"],
];
function renderPortTable() {
  const P = portData, k = portSort.key;
  const rows = P.names.slice().sort((a, b) => (typeof a[k] === "string" ? a[k].localeCompare(b[k]) : (a[k] ?? -1) - (b[k] ?? -1)) * portSort.dir);
  const cell = (n, key) => {
    const v = n[key];
    switch (key) {
      case "ticker": return `<td style="font-family:var(--sans);font-weight:600">${v}</td>`;
      case "side": return `<td style="font-family:var(--sans)" class="${n.shares > 0 ? "bad" : "ok"}">${v}</td>`;
      case "value": case "cost_usd": case "risk_usd": return `<td>${money(v)}</td>`;
      case "weight_pct": case "pct_adv": return `<td>${fmt(v, 1)}%</td>`;
      case "participation": return `<td>${fmt(v * 100, 0)}%${v > P.pov + 1e-9 ? '<span class="flag">over cap</span>' : ""}</td>`;
      case "days": return `<td class="${v > 5 ? "warn" : ""}">${fmt(v, 1)}</td>`;
      case "spread_bps": case "cost_bps": return `<td>${fmt(v, 1)}</td>`;
      case "ac_day1_pct": return `<td>${v == null ? "–" : fmt(v, 0) + "%"}</td>`;
      case "ac_max_pov": return `<td>${v == null ? "–" : fmt(v * 100, 0) + "%"}${v != null && v > Math.max(P.pov, n.participation) * 1.001 ? '<span class="flag">over cap</span>' : ""}</td>`;
      case "impact_source": return `<td style="font-family:var(--sans);text-align:left" class="dim">${v.startsWith("WRDS") ? "WRDS" : "generic"}</td>`;
      default: return `<td>${v}</td>`;
    }
  };
  $("portTable").innerHTML = `<thead><tr>${PORT_COLS.map(([key, lab]) => `<th data-k="${key}">${lab}${portSort.key === key ? (portSort.dir > 0 ? " ▲" : " ▼") : ""}</th>`).join("")}</tr></thead><tbody>` +
    rows.map((n) => `<tr>${PORT_COLS.map(([key]) => cell(n, key)).join("")}</tr>`).join("") +
    `<tr class="best-row"><td style="font-family:var(--sans);font-weight:700">Total</td><td></td><td>${money(P.gross_value)}</td><td>100%</td><td></td><td></td>
      <td>${fmt(P.pov_schedule.days_total, 1)}</td><td></td><td>${fmt(P.pov_schedule.cost_bps, 1)}</td><td>${money(P.pov_schedule.cost_usd)}</td><td>${money(P.pov_schedule.risk_usd)}<span class="z">portfolio</span></td><td></td><td></td><td></td></tr></tbody>`;
  document.querySelectorAll("#portTable th[data-k]").forEach((th) => th.addEventListener("click", () => {
    const key = th.dataset.k;
    portSort = { key, dir: portSort.key === key ? -portSort.dir : (typeof P.names[0][key] === "string" ? 1 : -1) };
    renderPortTable();
  }));
}
