// Tenor: front end for the bond engine API.
// Everything is computed by the Python engine through POST /v1/price.
// This file only reads the form, calls the API and draws the results.
//
//   1. Helpers            small utilities ($, fmt, post)
//   2. Form               term sheet from the form, presets, price/yield mode
//   3. Calculate          one API call, then render everything
//   4. Panels             KPI cards, breakdown, scenarios, donut, risk, schedule
//   5. Charts             cash-flow bars and price–yield curve (plain SVG)
//   6. Sliders            rate-shock slider and settlement time travel
//   7. Wiring             events: edits mark results out of date; only Calculate/Enter re-price

/* ---------- 1. Helpers ---------- */
const $ = (id) => document.getElementById(id);
const num = Number;
const fmt = (x, d = 4) => (x === null || x === undefined || Number.isNaN(num(x))) ? "—"
  : num(x).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
const sign = (x) => (x >= 0 ? "+" : "−");
const isoDate = (dt) => dt.toISOString().slice(0, 10);
const niceDate = (dt) => dt.toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" });

// POST /v1/price. Throws an Error listing every validation problem on HTTP 422.
async function priceApi(body) {
  const r = await fetch("/v1/price", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  const data = await r.json();
  if (!r.ok) throw new Error((data.problems || (data.detail || []).map((d) => d.msg || JSON.stringify(d))).join("\n"));
  return data;
}

// Tooltip that follows the mouse over charts.
const tip = $("tip");
const showTip = (e, html) => { tip.innerHTML = html; tip.style.opacity = 1; tip.style.left = e.clientX + 14 + "px"; tip.style.top = e.clientY + 14 + "px"; };
const hideTip = () => { tip.style.opacity = 0; };

/* ---------- 2. Form ---------- */
const FIELDS = ["market", "issue", "maturity", "coupon", "frequency", "face"];
let mode = "price";             // "price" = price from yield, "yield" = yield from price
let state = {};                 // last term sheet and API result, used by sliders

const PRESETS = {
  ncd:   { market: "INR_CORPORATE", issue: "2024-03-15", maturity: "2029-03-15", coupon: "7.95", frequency: "2", face: "100000", y: "7.10" },
  gsec:  { market: "INR_GSEC",      issue: "2024-08-14", maturity: "2034-08-14", coupon: "7.18", frequency: "2", face: "100",    y: "6.85" },
  tbill: { market: "INR_TBILL",     issue: "2026-10-01", maturity: "2027-09-30", coupon: "0",    frequency: "0", face: "100",    y: "5.75" },
  ust:   { market: "US_TREASURY",   issue: "2025-11-15", maturity: "2035-11-15", coupon: "4.25", frequency: "2", face: "1000",   y: "4.30" },
};

// Build the term sheet the API expects from the form fields.
function termsheetFromForm() {
  const freq = num($("frequency").value);
  const ts = { id: "UI-BOND", market: $("market").value, issue_date: $("issue").value, maturity_date: $("maturity").value,
    frequency: freq, coupon_rate: freq === 0 ? 0 : (num($("coupon").value) / 100).toFixed(8), face_value: num($("face").value) };
  if (ts.market === "INR_TBILL") { delete ts.frequency; delete ts.coupon_rate; }   // T-bills are discount instruments
  return ts;
}
function syncJson() {
  $("json").value = JSON.stringify(termsheetFromForm(), null, 2);
  const zero = $("frequency").value === "0" || $("market").value === "INR_TBILL";
  $("coupon").disabled = zero; $("frequency").disabled = $("market").value === "INR_TBILL";
}
function setMode(m) {
  mode = m;
  $("mPrice").classList.toggle("on", m === "price");
  $("mYield").classList.toggle("on", m === "yield");
  $("valueLabel").textContent = m === "price" ? "Yield (% p.a.)" : "Clean price (per 100 face)";
  // Keep the bond the same: show the current yield or price as the starting value.
  if (state.result) $("value").value = m === "price" ? (state.result.yield * 100).toFixed(4) : num(state.result.clean).toFixed(4);
  markDirty();
}
function loadPreset(key) {
  const p = PRESETS[key];
  FIELDS.forEach((id) => { $(id).value = p[id]; });
  mode = "price"; setMode("price"); $("value").value = p.y;
  document.querySelectorAll("#presets button").forEach((b) => b.classList.toggle("on", b.dataset.p === key));
  syncJson(); markDirty();
}

/* ---------- 3. Calculate ---------- */
async function calculate() {
  showError("");
  $("go").disabled = true; $("go").textContent = "Calculating…"; document.body.classList.add("busy");
  try {
    let ts;
    try { ts = JSON.parse($("json").value); } catch (e) { throw new Error("Term sheet JSON is not valid: " + e.message); }
    const body = { termsheet: ts, settlement_date: $("settle").value };
    const v = num($("value").value);
    if (mode === "price") body.yield = v / 100; else body.clean_price = v;

    const d = await priceApi(body);
    state = { ts, result: d };
    document.body.classList.remove("empty", "dirty");
    $("status").textContent = "Up to date"; $("status").className = "chip ok";
    renderPanels(d, ts);
    drawBars(d);
    setupTimeSlider(ts, d);
    drawCurve(ts, d).catch(() => {});
  } catch (e) {
    showError(e.message);
  } finally {
    $("go").disabled = false; $("go").textContent = "Calculate"; document.body.classList.remove("busy");
  }
}
// Errors are shown in the form; old results are greyed out so they are not mistaken for current ones.
function showError(msg) {
  $("error").textContent = msg; $("error").style.display = msg ? "block" : "none";
  document.body.classList.toggle("stale", Boolean(msg));
}

/* ---------- 4. Panels ---------- */
function countUp(el, to, dec, pre = "", suf = "") {
  const from = num(el.dataset.v ?? to), t0 = performance.now(); el.dataset.v = to;
  const step = (t) => { const k = Math.min(1, (t - t0) / 200), e = 1 - (1 - k) ** 3;
    el.textContent = pre + fmt(from + (to - from) * e, dec) + suf; if (k < 1) requestAnimationFrame(step); };
  requestAnimationFrame(step);
}

function renderPanels(d, ts) {
  const ai = d.accrued_interest, risk = d.risk;
  // KPI cards
  const k = $("kpis").children;
  countUp(k[0].querySelector("b"), num(d.clean), 4);
  countUp(k[1].querySelector("b"), d.yield * 100, 4, "", " %");
  countUp(k[2].querySelector("b"), num(risk.modified_duration), 3);
  countUp(k[3].querySelector("b"), num(d.settlement_amount_per_bond), 2, "₹");
  const prem = num(d.clean) - 100;
  $("dPar").className = "delta " + (prem >= 0 ? "pos" : "neg");
  $("dPar").textContent = (prem >= 0 ? "▲ " : "▼ ") + fmt(Math.abs(prem), 2) + (prem >= 0 ? " premium" : " discount");
  $("kY").textContent = d.conventions.yield_convention;

  // Pricing breakdown
  $("conv").innerHTML = [d.conventions.day_count, d.conventions.calendar].map((c) => `<span class="chip">${c}</span>`).join("")
    + (ai.ex_interest ? '<span class="chip warn">Ex-interest</span>' : "");
  const rows = [["Clean price (per 100)", fmt(d.clean)], ["Accrued interest (per 100)", fmt(d.accrued)], ["Dirty price (per 100)", fmt(d.dirty)],
    ["Days accrued", ai.elapsed_days], ["Convexity", fmt(risk.convexity, 2)], ["Yield elasticity", fmt(risk.yield_elasticity, 4)],
    ["Settlement date", d.settlement_date]];
  $("breakdown").innerHTML = rows.map(([a, b]) => `<dt>${a}</dt><dd>${b}</dd>`).join("");

  // Interest-rate risk
  const years = (new Date(ts.maturity_date) - new Date(d.settlement_date)) / 3.15576e10;
  $("ttm").textContent = fmt(years, 2) + " y to maturity";
  $("durBar").style.width = Math.min(100, (risk.macaulay_duration / Math.max(years, 1e-9)) * 100) + "%";
  $("mac").textContent = fmt(risk.macaulay_duration, 3) + " y";
  $("dv").textContent = fmt(risk.dv01, 5);
  $("bpCost").textContent = "−₹" + fmt((num(risk.dv01) * num(ts.face_value || 100)) / 100, 2);

  renderDonut(d);
  renderSchedule(d);
}

// Donut: coupons vs principal still owed to the buyer.
function renderDonut(d) {
  const rest = d.flows.slice(d.first_buyer_flow);
  const c = rest.reduce((a, f) => a + num(f.coupon), 0), p = rest.reduce((a, f) => a + num(f.principal), 0), tot = c + p || 1;
  const R = 46, C = 2 * Math.PI * R, arc = (c / tot) * C;
  const sw = (col) => `<i style="display:inline-block;width:10px;height:10px;border-radius:3px;background:${col};margin-right:6px"></i>`;
  $("donut").innerHTML = `<circle cx="60" cy="60" r="${R}" fill="none" stroke="#2f6690" stroke-width="16"/>
    <circle cx="60" cy="60" r="${R}" fill="none" stroke="#14b8a6" stroke-width="16" stroke-dasharray="${arc} ${C}" transform="rotate(-90 60 60)"/>
    <text x="60" y="58" text-anchor="middle" style="font-size:15px;font-weight:700;fill:#10221f">₹${tot >= 1e5 ? fmt(tot / 1e5, 2) + "L" : fmt(tot, 0)}</text>
    <text x="60" y="74" text-anchor="middle">per bond</text>`;
  $("donutLeg").innerHTML = `<div>${sw("#14b8a6")}Coupons <b class="num">${fmt(c, 2)}</b> · ${fmt((c / tot) * 100, 1)}%</div>
    <div>${sw("#2f6690")}Principal <b class="num">${fmt(p, 2)}</b> · ${fmt((p / tot) * 100, 1)}%</div>
    <div style="color:var(--mute)">${rest.length} payments left</div>`;
}

function renderSchedule(d) {
  $("flows").innerHTML = d.flows.map((f, i) => `<tr class="${i < d.first_buyer_flow ? "past" : ""}"><td>${i + 1}</td>
    <td>${f.accrual_start} → ${f.accrual_end}${f.regular ? "" : '<span class="badge">stub</span>'}</td><td>${f.payment_date}</td>
    <td>${fmt(num(f.rate) * 100, 3)}%</td><td>${fmt(f.coupon, 2)}</td><td>${fmt(f.principal, 2)}</td></tr>`).join("");
  $("nflows").textContent = `${d.flows.length - d.first_buyer_flow} of ${d.flows.length} paid to buyer`;
}

/* ---------- 5. Charts ---------- */
// Stacked bars: coupon on top of principal for every payment date.
function drawBars(d) {
  const W = 900, H = 200, L = 44, R = 12, T = 12, B = 28, fl = d.flows, n = fl.length, ih = H - T - B;
  const max = Math.max(...fl.map((f) => num(f.coupon) + num(f.principal)), 1);
  const bw = Math.max(2, Math.min(34, (W - L - R) / n - 4));
  const xAt = (i) => L + ((i + 0.5) * (W - L - R)) / n;
  let s = '<g class="grid">';
  for (let g = 0; g <= 4; g++) { const y = T + (ih * g) / 4;
    s += `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}"/><text x="${L - 6}" y="${y + 4}" text-anchor="end">${fmt(max * (1 - g / 4), 0)}</text>`; }
  s += `</g><line class="axis" x1="${L}" y1="${H - B}" x2="${W - R}" y2="${H - B}"/>`;
  fl.forEach((f, i) => {
    const x = xAt(i) - bw / 2, past = i < d.first_buyer_flow;
    const hc = (num(f.coupon) / max) * ih, hp = (num(f.principal) / max) * ih;
    s += `<g class="b" data-i="${i}" style="cursor:pointer"><rect x="${x - 2}" y="${T}" width="${bw + 4}" height="${ih}" fill="transparent"/>
      <rect x="${x}" y="${H - B - hp}" width="${bw}" height="${hp}" fill="${past ? "#cbd5e1" : "#2f6690"}"/>
      <rect x="${x}" y="${H - B - hp - hc}" width="${bw}" height="${Math.max(hc, 1)}" fill="${past ? "#e2e8f0" : "#14b8a6"}" rx="3"/></g>`;
  });
  [...new Set(n <= 1 ? [0] : [0, Math.floor((n - 1) / 2), n - 1])].forEach((i, j, a) => {
    s += `<text x="${xAt(i)}" y="${H - 8}" text-anchor="${j === 0 ? "start" : j === a.length - 1 ? "end" : "middle"}">${fl[i].payment_date}</text>`; });
  $("bars").innerHTML = s;
  $("bars").querySelectorAll(".b").forEach((g) => { const f = fl[g.dataset.i];
    g.onmousemove = (e) => showTip(e, `<b>${f.payment_date}</b><br>Coupon ${fmt(f.coupon, 2)}<br>Principal ${fmt(f.principal, 2)}`);
    g.onmouseleave = hideTip; });
}

// Price–yield curve: 13 real engine prices from −300 bp to +300 bp around today's yield.
let curve = null;               // sampled points and scales, used by the rate slider
async function drawCurve(ts, d) {
  const y0 = d.yield;
  const ys = Array.from({ length: 13 }, (_, i) => y0 + (i - 6) * 0.005).filter((y) => y > -0.5);
  const pts = (await Promise.all(ys.map((y) => priceApi({ termsheet: ts, settlement_date: d.settlement_date, yield: y })
    .then((r) => [y, num(r.dirty)]).catch(() => null)))).filter(Boolean);
  if (pts.length < 3) return;

  const W = 560, H = 260, L = 50, R = 14, T = 14, B = 30;
  const x0 = pts[0][0], x1 = pts[pts.length - 1][0];
  const p0 = Math.min(...pts.map((p) => p[1])), p1 = Math.max(...pts.map((p) => p[1]));
  const X = (y) => L + ((y - x0) / (x1 - x0)) * (W - L - R);
  const Y = (p) => T + ((p1 - p) / (p1 - p0 || 1)) * (H - T - B);

  let s = '<g class="grid">';
  for (let g = 0; g <= 4; g++) { const y = T + ((H - T - B) * g) / 4;
    s += `<line x1="${L}" y1="${y}" x2="${W - R}" y2="${y}"/><text x="${L - 6}" y="${y + 4}" text-anchor="end">${fmt(p1 - ((p1 - p0) * g) / 4, 1)}</text>`; }
  s += "</g>";
  const line = pts.map((p, i) => (i ? "L" : "M") + X(p[0]).toFixed(1) + " " + Y(p[1]).toFixed(1)).join(" ");
  s += `<path d="${line} L${X(x1)} ${H - B} L${X(x0)} ${H - B} Z" fill="#14b8a6" fill-opacity=".12"/>`;
  s += `<path d="${line}" fill="none" stroke="#14b8a6" stroke-width="3" stroke-linecap="round"/>`;
  s += `<line x1="${X(y0)}" y1="${T}" x2="${X(y0)}" y2="${H - B}" stroke="#2f6690" stroke-dasharray="4 4" opacity=".6"/>`;
  s += `<circle cx="${X(y0)}" cy="${Y(num(d.dirty))}" r="4.5" fill="#fff" stroke="#2f6690" stroke-width="2.5"/>`;
  [x0, y0, x1].forEach((v, j) => { s += `<text x="${X(v)}" y="${H - 10}" text-anchor="${["start", "middle", "end"][j]}">${fmt(v * 100, 2)}%</text>`; });
  // Movable marker for the rate slider
  s += `<g id="mk"><line id="mkL" y1="${T}" y2="${H - B}" stroke="#0f766e" stroke-width="1.5"/><circle id="mkC" r="6.5" fill="#0f766e" stroke="#fff" stroke-width="2.5"/>
    <rect id="mkB" width="118" height="40" rx="8" fill="#10221f"/><text id="mkT1" style="fill:#fff;font-size:12px;font-weight:600"></text><text id="mkT2" style="fill:#99f6e4;font-size:12px"></text></g>`;
  $("curve").innerHTML = s;
  $("curve").classList.add("drag");

  curve = { pts, X, Y, x0, x1, y0, T, W, R, L, d };
  renderScenarios(pts, y0, num(d.dirty));
  $("shock").value = 0; moveShock();
}

// Rate-shock table, read straight from the sampled curve points.
function renderScenarios(pts, y0, base) {
  $("scen").innerHTML = [-200, -100, -50, 50, 100, 200].map((bp) => {
    const q = pts.find((p) => Math.abs((p[0] - y0) * 1e4 - bp) < 1); if (!q) return "";
    const ch = (q[1] / base - 1) * 100;
    return `<tr><td>${bp > 0 ? "+" : ""}${bp} bp</td><td>${fmt(q[0] * 100, 2)}%</td><td>${fmt(q[1], 2)}</td>
      <td class="${ch >= 0 ? "pos" : "neg"}">${sign(ch)}${fmt(Math.abs(ch), 2)}%</td></tr>`; }).join("");
}

/* ---------- 6. Sliders ---------- */
// Price at any yield between samples: quadratic through the 3 nearest engine prices.
function priceAt(y) {
  const p = curve.pts; let i = p.findIndex((q) => q[0] >= y);
  i = Math.min(Math.max(i, 1), p.length - 2);
  const [a, b, c] = [p[i - 1], p[i], p[i + 1]];
  return a[1] * ((y - b[0]) * (y - c[0])) / ((a[0] - b[0]) * (a[0] - c[0]))
       + b[1] * ((y - a[0]) * (y - c[0])) / ((b[0] - a[0]) * (b[0] - c[0]))
       + c[1] * ((y - a[0]) * (y - b[0])) / ((c[0] - a[0]) * (c[0] - b[0]));
}

let shockTimer = null;
// Rate slider: move the marker and explain the move as duration + convexity.
function moveShock() {
  if (!curve) return;
  const bp = num($("shock").value), d = curve.d, base = num(d.dirty);
  const y = Math.min(Math.max(curve.y0 + bp / 1e4, curve.x0), curve.x1), p = priceAt(y);
  const x = curve.X(y), py = curve.Y(p), bx = Math.min(Math.max(x - 59, curve.L), curve.W - curve.R - 118), by = py - 54 < curve.T ? py + 14 : py - 54;
  const set = (id, attrs) => Object.entries(attrs).forEach(([k, v]) => $(id).setAttribute(k, v));
  set("mkL", { x1: x, x2: x }); set("mkC", { cx: x, cy: py }); set("mkB", { x: bx, y: by });
  set("mkT1", { x: bx + 10, y: by + 16 }); set("mkT2", { x: bx + 10, y: by + 31 });
  $("mkT1").textContent = `Yield ${fmt(y * 100, 2)}%`; $("mkT2").textContent = `Dirty ${fmt(p, 3)}`;
  $("shockLbl").textContent = (bp > 0 ? "+" : "") + bp + " bp";
  // Re-price at the shocked yield so the KPI cards, breakdown and schedule all follow the slider.
  clearTimeout(shockTimer);
  shockTimer = setTimeout(() => priceApi({ termsheet: state.ts, settlement_date: d.settlement_date, yield: y })
    .then((r) => renderPanels(r, state.ts)).catch(() => {}), 60);

  const dy = y - curve.y0, actual = (p / base - 1) * 100;
  const byDuration = -num(d.risk.modified_duration) * dy * 100;          // first-order estimate
  const byConvexity = 0.5 * num(d.risk.convexity) * dy * dy * 100;        // second-order correction
  const rupees = ((p - base) / 100) * num(state.ts?.face_value || 100);
  $("curveInsight").innerHTML = bp === 0
    ? `At today's yield the dirty price is <b>${fmt(base, 3)}</b> per 100. A 1% rate move shifts it by about <b>${fmt(d.risk.modified_duration, 2)}%</b> (modified duration).`
    : `A <b>${bp > 0 ? "+" : ""}${bp} bp</b> move takes the price to <b>${fmt(p, 3)}</b> (<b class="${actual >= 0 ? "pos" : "neg"}">${sign(actual)}${fmt(Math.abs(actual), 2)}%</b>, ${sign(rupees)}₹${fmt(Math.abs(rupees), 0)} per bond). Duration alone predicts ${sign(byDuration)}${fmt(Math.abs(byDuration), 2)}%; convexity adds <b>+${fmt(byConvexity, 3)}%</b>, so ${bp > 0 ? "losses are smaller" : "gains are larger"} than duration suggests.`;
}

// Time travel: re-price the same bond at the same yield on another settlement date.
let timeTimer = null;
function setupTimeSlider(ts, d) {
  const start = new Date(ts.issue_date), days = Math.round((new Date(ts.maturity_date) - start) / 864e5) - 1;
  state.timeStart = start;
  $("tSlide").max = Math.max(days, 1);
  $("tSlide").value = Math.round((new Date(d.settlement_date) - start) / 864e5);
  showTime(d);
}
function showTime(r) {
  $("tLbl").textContent = niceDate(new Date(r.settlement_date));
  $("tClean").textContent = fmt(r.clean, 3); $("tAcc").textContent = fmt(r.accrued, 3);
  $("tDirty").textContent = fmt(r.dirty, 3); $("tDur").textContent = fmt(r.risk.modified_duration, 3);
  const left = r.flows.length - r.first_buyer_flow, prem = num(r.clean) - 100, ai = r.accrued_interest;
  const accrued = ai.ex_interest
    ? `Accrued interest is <b>negative (${fmt(r.accrued, 3)})</b>: settlement is in the ex-interest window, so the seller keeps the next coupon and compensates the buyer.`
    : `Accrued interest is <b>${fmt(r.accrued, 3)}</b> after ${ai.elapsed_days} days.`;
  $("tInsight").innerHTML = `${left} payment${left === 1 ? "" : "s"} left. ${accrued} The clean price is <b>${fmt(Math.abs(prem), 3)}</b> ${prem >= 0 ? "above" : "below"} par and drifts toward 100 as maturity nears.`;
  drawBars(r);
  renderPanels(r, state.ts);
}
function onTimeSlide() {
  if (!state.ts) return;
  const dt = new Date(state.timeStart.getTime() + num($("tSlide").value) * 864e5);
  $("tLbl").textContent = niceDate(dt);
  clearTimeout(timeTimer);
  timeTimer = setTimeout(() => priceApi({ termsheet: state.ts, settlement_date: isoDate(dt), yield: state.result.yield })
    .then(showTime).catch((e) => { $("tInsight").textContent = e.message; }), 60);
}

/* ---------- 7. Wiring ---------- */
// Editing never re-prices by itself: it only marks the results as out of date.
function markDirty() {
  if (!state.result) return;                       // nothing calculated yet
  document.body.classList.add("dirty");
  $("status").textContent = "Edited"; $("status").className = "chip dirty";
}
FIELDS.forEach((id) => $(id).addEventListener("input", () => { syncJson(); markDirty(); }));
["settle", "value", "json"].forEach((id) => $(id).addEventListener("input", markDirty));
$("mPrice").onclick = () => setMode("price");
$("mYield").onclick = () => setMode("yield");
$("presets").addEventListener("click", (e) => { if (e.target.dataset.p) loadPreset(e.target.dataset.p); });
$("go").addEventListener("click", calculate);
document.addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.tagName !== "TEXTAREA") { e.preventDefault(); calculate(); } });
$("shock").addEventListener("input", moveShock);
$("tSlide").addEventListener("input", onTimeSlide);

// Drag directly on the curve to move the rate slider.
(() => {
  const svg = $("curve"); let dragging = false;
  const moveTo = (e) => { if (!curve) return;
    const r = svg.getBoundingClientRect(), vx = ((e.clientX - r.left) / r.width) * curve.W;
    const y = curve.x0 + ((vx - curve.L) / (curve.W - curve.L - curve.R)) * (curve.x1 - curve.x0);
    $("shock").value = Math.round(((y - curve.y0) * 1e4) / 5) * 5; moveShock(); };
  svg.addEventListener("pointerdown", (e) => { dragging = true; svg.setPointerCapture(e.pointerId); moveTo(e); });
  svg.addEventListener("pointermove", (e) => dragging && moveTo(e));
  svg.addEventListener("pointerup", () => { dragging = false; });
})();

// Download the cash-flow schedule as CSV.
$("csv").onclick = () => {
  if (!state.result) return;
  const rows = [["#", "accrual_start", "accrual_end", "payment_date", "rate", "coupon", "principal"],
    ...state.result.flows.map((f, i) => [i + 1, f.accrual_start, f.accrual_end, f.payment_date, f.rate, f.coupon, f.principal])];
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([rows.map((r) => r.join(",")).join(String.fromCharCode(10))], { type: "text/csv" }));
  a.download = "tenor-cashflows.csv"; a.click();
};

syncJson();   // nothing is priced until the user presses Calculate
