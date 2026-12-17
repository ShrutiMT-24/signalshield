/* SignalShield web app - vanilla JS, no build step. */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const S = { symbol: "BTCUSD", side: "buy", settings: null, status: null, products: {}, market: null,
  account: null, alerts: [], selected: null, lastSent: null, jsonDirty: false, rechecks: {}, valueInputs: null };

async function api(path, opts = {}) {
  const o = { ...opts };
  if (o.body && typeof o.body !== "string") { o.body = JSON.stringify(o.body); o.headers = { "content-type": "application/json", ...(o.headers || {}) }; }
  const r = await fetch(path, o);
  const t = await r.text();
  let d; try { d = JSON.parse(t); } catch { d = t; }
  if (!r.ok) throw new Error((d && d.detail) || (d && d.error) || r.statusText);
  return d;
}
function toast(m) { const t = $("#toast"); t.textContent = m; t.style.display = "block"; clearTimeout(t._h); t._h = setTimeout(() => t.style.display = "none", 2600); }
const esc = s => String(s ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fx = (n, d = 2) => n == null || isNaN(n) ? "–" : Number(n).toLocaleString("en-US", { minimumFractionDigits: d, maximumFractionDigits: d });
const usd = n => { if (n == null || isNaN(n)) return "–"; const a = Math.abs(n);
  return a >= 1e9 ? "$" + fx(n / 1e9, 2) + "B" : a >= 1e6 ? "$" + fx(n / 1e6, 2) + "M" : a >= 1e4 ? "$" + fx(n / 1e3, 1) + "K" : "$" + fx(n, 0); };
const tm = t => new Date(t * 1000).toLocaleTimeString([], { hour12: false });
const posLabel = s => s === 0 ? "flat" : (s > 0 ? "long " : "short ") + Math.abs(s);
const signedPos = (p, size) => p === "flat" ? 0 : p === "long" ? Math.abs(size) : -Math.abs(size);
const typical = () => (S.settings?.typical_qty || {})[S.symbol] || 100;

/* ---------------- tabs ---------------- */
$$(".tabs button").forEach(b => b.onclick = () => {
  $$(".tabs button").forEach(x => x.classList.toggle("on", x === b));
  $$(".tab").forEach(t => t.classList.toggle("on", t.id === "tab-" + b.dataset.tab));
  if (b.dataset.tab === "value") loadValue();
  if (b.dataset.tab === "setup") renderSetup();
});

/* ---------------- status ---------------- */
async function loadStatus() {
  try { S.status = await api("/api/status"); } catch { return; }
  const st = S.status, p = [];
  const m = st.market, ok = m.last_ok && Date.now() / 1000 - m.last_ok < 15 && !m.error;
  p.push(`<span class="pill ${ok ? "ok" : "bad"}" title="${esc(m.error || m.base)}"><i></i>Market: ${m.source === "delta-replay" ? "Delta replay" : "Delta live"}${m.latency_ms ? " · " + Math.round(m.latency_ms) + " ms" : ""}</span>`);
  const a = st.account;
  p.push(`<span class="pill ${a.error ? "bad" : "ok"}" title="${esc(a.error || a.base || "")}"><i></i>Account: ${a.mode === "paper" ? "Paper (live prices)" : "Delta " + a.env}</span>`);
  p.push(`<span class="pill ${a.send_orders ? "ok" : "warn"}"><i></i>Orders: ${a.mode === "paper" ? "paper fills" : a.send_orders ? "sent to Delta" : "signed, not sent"}</span>`);
  const sl = st.models.slippage;
  p.push(`<span class="pill ${sl.n_samples ? "ok" : "warn"}"><i></i>AI: IsolationForest · ${sl.n_samples ? "LightGBM (" + sl.n_samples + ")" : "slippage warming up"}</span>`);
  if (st.telegram.enabled) p.push(`<span class="pill ${st.telegram.error ? "warn" : "ok"}"><i></i>Telegram</span>`);
  if (st.llm.enabled) p.push(`<span class="pill ok"><i></i>LLM explanations</span>`);
  $("#pills").innerHTML = p.join("");
  if ($("#tab-setup").classList.contains("on")) renderSetup();
}

/* ---------------- settings / limits ---------------- */
const LIMITS = [
  ["leverage", "Leverage", 1, 100, 1, v => v + "x"],
  ["slip_margin_ask_pct", "Hold if slippage cost >", 0.5, 20, 0.5, v => v + "% of margin"],
  ["slip_margin_block_pct", "Block if slippage cost >", 1, 50, 1, v => v + "% of margin"],
  ["liq_buffer_pct", "Block if liquidation closer than", 0.5, 20, 0.5, v => v + "%"],
  ["stale_ask_s", "Hold alerts older than", 5, 300, 5, v => v + " s"],
  ["stale_block_s", "Block alerts older than", 30, 1800, 30, v => v + " s"],
  ["size_ask_multiple", "Hold if size above", 1.5, 20, 0.5, v => v + "x usual"],
  ["size_block_multiple", "Block if size above", 2, 50, 1, v => v + "x usual"],
  ["anomaly_ask_score", "AI anomaly hold threshold", 0.9, 0.999, 0.001, v => (v * 100).toFixed(1) + "th pct"],
  ["max_spread_bps", "Hold if spread wider than", 1, 100, 1, v => v + " bps"],
  ["approval_timeout_s", "Auto-skip unanswered after", 15, 600, 15, v => v + " s"],
];
async function loadSettings() { S.settings = await api("/api/settings"); renderLimits(); }
function renderLimits() {
  const s = S.settings, el = $("#limits");
  const SIMPLE_KEYS = ["leverage", "slip_margin_ask_pct", "liq_buffer_pct"];
  el.innerHTML = LIMITS.map(([k, l, mn, mx, st, f]) => `<div class="lim${SIMPLE_KEYS.includes(k) ? "" : " adv"}"><label>${l}<b id="lv-${k}">${f(s[k])}</b></label>
    <input type="range" data-k="${k}" min="${mn}" max="${mx}" step="${st}" value="${s[k]}"></div>`).join("") +
    `<div class="lim"><label>Your usual ${esc(S.symbol)} size<b>${typical()} contracts</b></label><input type="number" id="lim-typ" min="1" value="${typical()}"></div>
     <div class="lim tog adv">Block orders that leave the wrong position (don't ask) <input type="checkbox" data-k="block_wrong_way" ${s.block_wrong_way ? "checked" : ""}></div>
     <div class="lim tog adv">Block (not ask) when Delta data is missing <input type="checkbox" data-k="block_when_data_missing" ${s.block_when_data_missing ? "checked" : ""}></div>
     <p class="hint simple-only">More limits in Detailed view.</p>`;
  renderSafe();
  $$("input[type=range]", el).forEach(i => {
    const f = LIMITS.find(x => x[0] === i.dataset.k)[5];
    i.oninput = () => $("#lv-" + i.dataset.k).textContent = f(+i.value);
    i.onchange = () => saveSetting({ [i.dataset.k]: +i.value });
  });
  $$("input[type=checkbox]", el).forEach(i => i.onchange = () => saveSetting({ [i.dataset.k]: i.checked }));
  $("#lim-typ").onchange = e => saveSetting({ typical_qty: { [S.symbol]: +e.target.value } });
}
function renderSafe() {
  const on = !!S.settings.safe_mode;
  $("#safe-toggle").checked = on;
  $("#modebar").classList.toggle("off", !on);
  $("#safe-desc").textContent = on ? "ON: every TradingView alert is checked before it becomes a Delta order."
    : "OFF: alerts go straight to Delta with no checks, like the Trading Bot today.";
}
$("#safe-toggle").onchange = e => saveSetting({ safe_mode: e.target.checked });
S.view = (() => { try { return localStorage.getItem("ssView") || "simple"; } catch { return "simple"; } })();
function applyView() {
  document.body.classList.toggle("simple", S.view === "simple");
  $$("#view-seg button").forEach(b => b.classList.toggle("on", b.dataset.v === S.view));
}
$$("#view-seg button").forEach(b => b.onclick = () => { S.view = b.dataset.v; try { localStorage.setItem("ssView", S.view); } catch { } applyView(); renderJourney(); });
applyView();
async function saveSetting(patch) {
  S.settings = await api("/api/settings", { method: "POST", body: patch });
  renderLimits(); updateForm(); loadMarket(); toast("Limit saved - new alerts use it. Use 'Re-check' to apply it to an old one.");
}

/* ---------------- products ---------------- */
async function loadProducts() {
  let ps = [];
  try { ps = await api("/api/products"); } catch { }
  if (!ps.length) ps = (S.status?.symbols || ["BTCUSD"]).map(s => ({ symbol: s }));
  ps.forEach(p => S.products[p.symbol] = p);
  const opts = ps.map(p => `<option ${p.symbol === S.symbol ? "selected" : ""}>${esc(p.symbol)}</option>`).join("");
  $("#f-symbol").innerHTML = opts; $("#b-sym").innerHTML = opts;
}

/* ---------------- composer ---------------- */
function formVals() {
  const prevSigned = signedPos($("#f-prev").value, +$("#f-prevsize").value || 0);
  const qty = Math.max(1, Math.round(+$("#f-qty").value || 1));
  const target = prevSigned + (S.side === "buy" ? qty : -qty);
  return { qty, prevSigned, target, age: +$("#f-age").value, lev: +$("#f-lev").value || 10 };
}
function buildPayload() {
  const v = formVals();
  const tt = new Date(Date.now() - v.age * 1000).toISOString().replace(/\.\d+Z$/, "Z");
  const lab = x => x === 0 ? "flat" : x > 0 ? "long" : "short";
  return { symbol: S.symbol, side: S.side, qty: v.qty, trigger_time: tt, order_id: "tv-" + Math.random().toString(36).slice(2, 8),
    prev_position: lab(v.prevSigned), prev_position_size: Math.abs(v.prevSigned),
    position: lab(v.target), position_size: Math.abs(v.target), strategy: "demo", leverage: v.lev };
}
function updateForm() {
  const v = formVals();
  $("#f-age-v").textContent = v.age >= 60 ? (v.age / 60).toFixed(1) + " min" : v.age + " s";
  $("#f-target").textContent = `Strategy expects to end ${posLabel(v.target)} after this order.`;
  const p = S.products[S.symbol], mk = S.market;
  if (p?.contract_value && mk?.ticker?.mark_price) {
    const coins = v.qty * p.contract_value;
    $("#f-qty-hint").textContent = `= ${fx(coins, coins < 1 ? 3 : 2)} ${p.underlying || ""} ≈ ${usd(coins * mk.ticker.mark_price)} · usual ${typical()}`;
  } else $("#f-qty-hint").textContent = `usual size ${typical()}`;
  $$("#f-side button").forEach(b => b.classList.toggle("on", b.dataset.v === S.side));
  if (!S.jsonDirty) $("#f-json").value = JSON.stringify(buildPayload(), null, 1);
  drawCurve();
}
["#f-qty", "#f-age", "#f-prev", "#f-prevsize", "#f-lev"].forEach(id => $(id).addEventListener("input", () => { S.jsonDirty = false; updateForm(); }));
$("#f-json").addEventListener("input", () => S.jsonDirty = true);
$$("#f-side button").forEach(b => b.onclick = () => { S.side = b.dataset.v; S.jsonDirty = false; updateForm(); });
$("#f-symbol").onchange = e => { S.symbol = e.target.value; S.jsonDirty = false; renderLimits(); loadMarket(); loadAccount(); updateForm(); };

function setForm({ side, qty, prev, age = 1, lev }) {
  S.side = side; $("#f-qty").value = qty;
  $("#f-prev").value = prev === 0 ? "flat" : prev > 0 ? "long" : "short";
  $("#f-prevsize").value = Math.abs(prev); $("#f-age").value = age;
  $("#f-lev").value = lev ?? S.settings.leverage; S.jsonDirty = false; updateForm();
}
async function scenario(s) {
  await loadAccount();
  const A = S.account?.position?.size ?? 0, T = typical();
  const closing = () => A === 0 ? { side: "buy", qty: T, prev: 0 } : { side: A > 0 ? "sell" : "buy", qty: Math.abs(A), prev: A };
  const opening = () => ({ side: A >= 0 ? "buy" : "sell", prev: A });
  let msg = "";
  if (s === "normal") { setForm(closing()); msg = "A normal signal that matches your real position."; }
  if (s === "lost") { setForm({ side: "sell", qty: T, prev: A + T }); msg = `An earlier BUY alert never reached Delta. TradingView thinks you are ${posLabel(A + T)}, Delta really holds ${posLabel(A)}. Now the SELL arrives.`; }
  if (s === "late") { setForm({ ...closing(), age: 240 }); msg = "Same signal, delivered 4 minutes late."; }
  if (s === "fat") { setForm({ ...opening(), qty: T * 20 }); msg = "Order size typed with an extra zero (20x usual)."; }
  if (s === "lev") { setForm({ ...opening(), qty: T, lev: 50 }); msg = "Opening at 50x leverage."; }
  if (s === "big") {
    const c = S.market?.curve || [], lim = S.settings.slip_margin_ask_pct * 1.4;
    const hit = c.find(p => p.margin_pct > lim);
    setForm({ ...opening(), qty: hit ? hit.size : Math.round((S.market?.depth_total || T * 10) * 0.6) });
    msg = "Order large enough to eat through the live order book.";
  }
  if (s === "dup") {
    if (!S.lastSent) { toast("Send an alert first, then press Duplicate to fire the identical message again."); return; }
    $("#f-json").value = S.lastSent; S.jsonDirty = true; msg = "The exact same message again (TradingView double-fire).";
  }
  $("#fire-msg").className = "msg"; $("#fire-msg").textContent = msg;
}
$$("#scenarios button").forEach(b => b.onclick = () => scenario(b.dataset.s));

$("#fire").onclick = async () => {
  const body = S.jsonDirty ? $("#f-json").value : JSON.stringify(buildPayload());
  const btn = $("#fire"); btn.disabled = true;
  try {
    const t0 = performance.now();
    const r = await api("/webhook/tradingview", { method: "POST", body, headers: { "content-type": "application/json", "x-signalshield-source": "web simulator" } });
    S.lastSent = body; S.selected = r.id;
    $("#fire-msg").className = "msg";
    $("#fire-msg").textContent = `Webhook answered in ${Math.round(performance.now() - t0)} ms (TradingView allows 3 s). Checks are running…`;
    if (!S.jsonDirty) $("#f-json").value = JSON.stringify(buildPayload(), null, 1);
    await loadAlerts();
  } catch (e) { $("#fire-msg").className = "msg err"; $("#fire-msg").textContent = "Rejected: " + e.message; }
  btn.disabled = false;
};

/* ---------------- account ---------------- */
async function loadAccount() {
  try { S.account = await api("/api/account/" + S.symbol); } catch (e) { S.account = { error: e.message }; }
  const a = S.account, p = a.position;
  $("#acct-mode").textContent = a.mode === "paper" ? "paper" : "Delta " + (a.env || "");
  $("#acct").innerHTML = a.error && !p ? `<div class="msg err">${esc(a.error)}</div>` : `<div class="kvs">
    <span>Position (${esc(S.symbol)})</span><b class="${p.size > 0 ? "side-buy" : p.size < 0 ? "side-sell" : ""}">${posLabel(p.size)}</b>
    <span>Entry price</span><b>${p.size ? fx(p.entry_price) : "–"}</b>
    <span>Liquidation price</span><b>${p.size && p.liquidation_price ? fx(p.liquidation_price) : "–"}</b></div>`;
  $("#acct-hint").textContent = a.mode === "paper"
    ? "No API key set: positions live in a paper ledger and fill at the live Delta order book."
    : a.send_orders ? `Buttons send real market orders to Delta ${a.env}.` : "Orders are signed but not transmitted (SEND_ORDERS=false).";
}
async function manual(side) {
  try { const r = await api("/api/account/order", { method: "POST", body: { symbol: S.symbol, side, size: typical() } }); toast(r.status || "done"); }
  catch (e) { toast("Order failed: " + e.message); }
  loadAccount();
}
$("#open-long").onclick = () => manual("buy");
$("#open-short").onclick = () => manual("sell");
$("#flatten").onclick = async () => { try { const r = await api("/api/account/flatten", { method: "POST", body: { symbol: S.symbol } }); toast(r.status); } catch (e) { toast(e.message); } loadAccount(); };

/* ---------------- market ---------------- */
async function loadMarket() {
  try { S.market = await api(`/api/market/${S.symbol}?side=${S.side}&leverage=${+$("#f-lev").value || S.settings?.leverage || 10}`); }
  catch (e) { S.market = null; $("#mkt-head").innerHTML = `<div class="msg err">Delta market data unavailable: ${esc(e.message)}</div>`; return; }
  const m = S.market, t = m.ticker, bk = m.book;
  $("#mkt-src").textContent = m.source === "delta-replay" ? "replay" : "live";
  const sp = bk.bids[0] && bk.asks[0] ? (bk.asks[0][0] - bk.bids[0][0]) / ((bk.asks[0][0] + bk.bids[0][0]) / 2) * 1e4 : null;
  $("#mkt-head").innerHTML = `<div><small style="text-align:left">${esc(S.symbol)} mark price</small><span class="px">${fx(t.mark_price)}</span></div>
    <div><small>spread ${sp == null ? "–" : fx(sp, 1) + " bps"}</small><small>1m volatility ${fx(m.vol_1m_bps, 1)} bps</small></div>`;
  // sparkline
  const c = m.candles.map(x => x.c);
  if (c.length > 1) {
    const mn = Math.min(...c), mx = Math.max(...c), r = mx - mn || 1;
    const pts = c.map((v, i) => `${(i / (c.length - 1) * 300).toFixed(1)},${(50 - (v - mn) / r * 46).toFixed(1)}`).join(" ");
    const up = c[c.length - 1] >= c[0];
    $("#spark").innerHTML = `<polyline points="${pts}" fill="none" stroke="${up ? "var(--buy)" : "var(--sell)"}" stroke-width="1.6"/>`;
  } else $("#spark").innerHTML = "";
  const n = 7, asks = bk.asks.slice(0, n).reverse(), bids = bk.bids.slice(0, n);
  const mx = Math.max(1, ...asks.map(x => x[1]), ...bids.map(x => x[1]));
  const row = (cls, [p, s]) => `<div class="lvl ${cls}"><i style="width:${(s / mx * 100).toFixed(0)}%"></i><span>${fx(p)}</span><span>${fx(s, 0)}</span></div>`;
  $("#book").innerHTML = asks.map(x => row("ask", x)).join("") + `<div class="lvl mid">price · contracts</div>` + bids.map(x => row("bid", x)).join("");
  updateForm();
}
function drawCurve() {
  const m = S.market, svg = $("#curve");
  if (!m || !m.curve?.length) { svg.innerHTML = ""; return; }
  const W = 300, H = 150, L = 34, B = 20, cv = m.curve, s = S.settings;
  const xmax = Math.log(cv[cv.length - 1].size), lim2 = s.slip_margin_block_pct;
  const ymax = Math.max(lim2 * 1.2, Math.min(Math.max(...cv.map(p => p.margin_pct)), lim2 * 3));
  const X = sz => L + Math.log(Math.max(sz, 1)) / (xmax || 1) * (W - L - 6), Y = v => H - B - Math.min(v, ymax) / ymax * (H - B - 8);
  const pts = cv.map(p => `${X(p.size).toFixed(1)},${Y(p.margin_pct).toFixed(1)}`).join(" ");
  const q = formVals().qty, near = cv.reduce((a, p) => Math.abs(Math.log(p.size) - Math.log(q)) < Math.abs(Math.log(a.size) - Math.log(q)) ? p : a, cv[0]);
  const ticks = [1, 10, 100, 1000, 10000, 100000].filter(t => Math.log(t) <= xmax);
  svg.innerHTML = `
    <line x1="${L}" y1="${Y(s.slip_margin_ask_pct)}" x2="${W}" y2="${Y(s.slip_margin_ask_pct)}" stroke="var(--ask)" stroke-dasharray="4 3" stroke-width="1"/>
    <text x="${W - 2}" y="${Y(s.slip_margin_ask_pct) - 3}" fill="var(--ask)" font-size="9" text-anchor="end">hold ${s.slip_margin_ask_pct}%</text>
    <line x1="${L}" y1="${Y(lim2)}" x2="${W}" y2="${Y(lim2)}" stroke="var(--block)" stroke-dasharray="4 3" stroke-width="1"/>
    <text x="${W - 2}" y="${Y(lim2) - 3}" fill="var(--block)" font-size="9" text-anchor="end">block ${lim2}%</text>
    <polyline points="${pts}" fill="none" stroke="var(--accent)" stroke-width="2"/>
    <line x1="${X(q)}" y1="8" x2="${X(q)}" y2="${H - B}" stroke="#9fb3c8" stroke-width="1"/>
    <circle cx="${X(q)}" cy="${Y(near.margin_pct)}" r="3.5" fill="#fff"/>
    <line x1="${L}" y1="${H - B}" x2="${W}" y2="${H - B}" stroke="var(--line)"/>
    ${ticks.map(t => `<text x="${X(t)}" y="${H - 6}" fill="var(--dim)" font-size="9" text-anchor="middle">${t >= 1000 ? t / 1000 + "k" : t}</text>`).join("")}
    <text x="2" y="${Y(0)}" fill="var(--dim)" font-size="9">0%</text><text x="2" y="${Y(ymax) + 8}" fill="var(--dim)" font-size="9">${fx(ymax, 0)}%</text>`;
  $("#curve-hint").textContent = `At ${q} contracts: about ${fx(near.margin_pct, 1)}% of margin at ${+$("#f-lev").value || s.leverage}x, from the live book${S.status?.models?.slippage?.n_samples ? " + LightGBM forecast" : " + volatility forecast"}. Contracts on log scale.`;
}

/* ---------------- alerts ---------------- */
async function loadAlerts() {
  S.alerts = await api("/api/alerts?n=60");
  if (!S.selected && S.alerts[0]) S.selected = S.alerts[0].alert.id;
  renderFeed(); renderJourney();
}
function upsert(rec) {
  const i = S.alerts.findIndex(r => r.alert.id === rec.alert.id);
  if (i >= 0) S.alerts[i] = rec; else S.alerts.unshift(rec);
  renderFeed(); if (rec.alert.id === S.selected) renderJourney();
}
function outcomeText(r) {
  return { queued: "checking…", pending: "waiting for you", executing: "sending…", executed: (r.action?.summary?.split(":")[0] || "sent") + (r.safe_mode === false ? " (Safe Mode OFF)" : ""),
    blocked: "blocked", skipped: "skipped", order_error: "order failed" }[r.status] || r.status;
}
function renderFeed() {
  $("#feed").innerHTML = S.alerts.slice(0, 40).map(r => {
    const a = r.alert, v = r.decision?.verdict;
    return `<tr data-id="${a.id}" class="${a.id === S.selected ? "sel" : ""}"><td>${tm(a.received_at)}</td>
      <td><b class="side-${a.side}">${a.side.toUpperCase()}</b> ${a.qty} ${esc(a.symbol)}</td>
      <td>${r.safe_mode === false ? `<span class="badge OFFB">SAFE MODE OFF</span>` : v ? `<span class="badge ${v}">${v}</span>` : "…"}</td><td>${esc(outcomeText(r))}</td>
      <td>${r.latency_ms ? Math.round(r.latency_ms) + " ms" : ""}</td></tr>`;
  }).join("") || `<tr><td colspan="5" class="hint">No alerts yet.</td></tr>`;
  $$("#feed tr[data-id]").forEach(tr => tr.onclick = () => { S.selected = tr.dataset.id; renderFeed(); renderJourney(); });
}
const GNAME = { alert: "Alert check", position: "Position check", market: "Market check" };
const GSUB = { alert: "repeat · age · size · AI", position: "TradingView vs Delta", market: "slippage · liquidation" };
const SWORD = { pass: "pass", warn: "warning", fail: "stop", error: "no data" };
const PLAIN = { ALLOW: ["\u2713", "Sent to Delta"], ASK: ["!", "Needs your OK"], BLOCK: ["\u2715", "Stopped \u2013 not sent"] };
function actionsHtml(d) {
  const opts = [...d.options].sort((x, y) => (y.key === d.recommended) - (x.key === d.recommended));
  return `<div class="actions">${opts.map(o => `<button data-c="${o.key}" class="${o.key === d.recommended ? "rec" : ""}">${esc(o.label)}</button>`).join("")}
    <span class="countdown" id="cd"></span></div>`;
}
function gateLine(r, g) {
  const gr = (r.gates || []).find(x => x.gate === g); if (!gr) return "";
  const bad = gr.checks.find(c => ["block", "error"].includes(c.severity)) || gr.checks.find(c => c.severity === "ask");
  const cls = { pass: "ok", warn: "warn", error: "warn", fail: "bad" }[gr.status], ic = { ok: "\u2713", warn: "!", bad: "\u2715" }[cls];
  let text;
  if (bad) text = bad.detail;
  else if (g === "alert") text = "Alert looks normal: fresh, usual size, not a repeat.";
  else if (g === "position") text = gr.facts.expected_before != null ? "Your Delta position matches what TradingView expects." : "Delta position read (this alert carries no strategy position to compare).";
  else text = `Market OK: costs about ${fx(gr.facts.cost_margin_pct, 1)}% of margin${gr.facts.liq_distance_pct ? `, liquidation ${fx(gr.facts.liq_distance_pct, 1)}% away` : ""}.`;
  return `<li class="${cls}"><span>${ic}</span><span><b>${GNAME[g]}:</b> ${esc(text)}</span></li>`;
}
function simpleHtml(r) {
  const a = r.alert, d = r.decision, off = r.safe_mode === false;
  let cls = d.verdict, [icon, title] = PLAIN[d.verdict], reason = esc(r.explanation_llm || r.explanation);
  if (off) {
    cls = d.verdict === "ALLOW" ? "ALLOW" : "OFF"; icon = "\u2197"; title = "Sent straight to Delta (Safe Mode OFF)";
    reason = d.verdict === "ALLOW" ? "The checks found nothing wrong, so Safe Mode would have sent it too."
      : `With Safe Mode ON this order would have been ${d.verdict === "ASK" ? "held for your OK" : "stopped"}: ${esc(d.reasons.slice(0, 2).map(x => x.detail.replace(/\.$/, "")).join("; "))}.`;
  }
  if (r.status === "order_error") {
    const raw = JSON.stringify(r.order?.error || r.order?.response || r.action?.summary || "");
    const code = (raw.match(/insufficient_margin|ip_not_whitelisted|[a-z]+_[a-z_]+/) || [""])[0];
    const why = { insufficient_margin: "not enough free margin in the wallet (close the open position or add funds)",
      ip_not_whitelisted: "this network's IP is not whitelisted on the Delta API key" }[code] || (code ? code.replace(/_/g, " ") : "see Detailed view");
    cls = "ASK"; icon = "!"; title = "Allowed, but Delta refused the order";
    reason = `SignalShield's checks passed, but Delta did not accept it: ${esc(why)}. No position changed.`;
  }
  let h = `<div class="scard ${cls}"><div class="sicon">${icon}</div><div><div class="stitle">${title}</div>
    <div class="sorder"><b class="side-${a.side}">${a.side.toUpperCase()}</b> ${a.qty} ${esc(a.symbol)} \u00b7 ${tm(a.received_at)}${r.latency_ms ? " \u00b7 decided in " + Math.round(r.latency_ms) + " ms" : ""}</div>
    <div class="sreason">${reason}</div></div></div>`;
  if (r.status === "pending") h += actionsHtml(d);
  else if (r.action) h += `<div class="outcome"><b>${esc(r.action.summary)}</b>${r.order?.order_id ? `<small>Delta order id ${r.order.order_id}</small>` : ""}</div>`;
  return h + `<ul class="checklist">${["alert", "position", "market"].map(g => gateLine(r, g)).join("")}</ul>`;
}
function fullHtml(r, withActions) {
  const a = r.alert, d = r.decision;
  const head = `<div class="jhead"><span class="order"><span class="side-${a.side}">${a.side.toUpperCase()}</span> ${a.qty} ${esc(a.symbol)}</span>
    <span class="meta">from ${esc(a.source)} at ${tm(a.received_at)}${a.trigger_time ? " \u00b7 signal " + Math.max(0, Math.round(a.received_at - a.trigger_time)) + " s earlier" : ""}${r.latency_ms ? " \u00b7 decided in " + Math.round(r.latency_ms) + " ms" : ""}</span></div>`;
  const nodes = [`<div class="node pass"><b>Received</b><small>replied at once</small></div>`];
  ["alert", "position", "market"].forEach(g => {
    const gr = r.gates?.find(x => x.gate === g);
    nodes.push(gr ? `<div class="node ${gr.status}"><b>${GNAME[g]}</b><small>${SWORD[gr.status]} \u00b7 ${gr.ms < 1 ? "<1" : Math.round(gr.ms)} ms</small></div>`
      : `<div class="node wait"><b>${GNAME[g]}</b><small>${GSUB[g]}</small></div>`);
  });
  nodes.push(d ? `<div class="node ${{ ALLOW: "pass", ASK: "warn", BLOCK: "fail" }[d.verdict]}"><b>${{ ALLOW: "Allow", ASK: "Ask me", BLOCK: "Block" }[d.verdict]}</b><small>risk ${d.risk_score}/100</small></div>`
    : `<div class="node wait"><b>Decision</b><small>\u2026</small></div>`);
  let html = head + `<div class="pipe">${nodes.join("")}</div>`;
  if (!d) return html;
  if (r.safe_mode === false) html += `<div class="outcome" style="border-color:var(--block)"><b>Safe Mode was OFF</b><small>The order was sent straight to Delta without waiting for this decision.</small></div>`;
  const expl = r.explanation_llm || r.explanation, by = r.explanation_llm ? `Written by ${esc(r.explained_by_llm)} from the rule results (numbers checked)` : "Generated from the rule results";
  html += `<div class="verdict ${d.verdict}"><div class="vbig"><span class="badge ${d.verdict}">${d.verdict}</span><small>risk ${d.risk_score}/100</small><div class="risk"><i style="width:${d.risk_score}%"></i></div></div>
    <div class="expl">${esc(expl)}<span class="by">${by}</span></div></div>`;
  if (r.status === "pending" && withActions) html += actionsHtml(d);
  if (r.action) {
    const ord = r.order;
    html += `<div class="outcome"><b>${esc(r.action.summary)}</b><small>Decided by ${esc(r.action.via)} at ${tm(r.action.t)}${ord?.order_id ? " \u00b7 Delta order id " + ord.order_id : ""}</small>
      ${ord ? `<details class="raw"><summary>Order request${ord.response ? " and Delta response" : ""}</summary><pre>${esc(JSON.stringify(ord.request?.body ? { request: ord.request, response: ord.response, signed_headers: ord.signed_headers, error: ord.error } : ord, null, 1))}</pre></details>` : ""}</div>`;
  }
  html += `<div class="gates">${r.gates.map(g => `<div class="gate"><div class="gh">${GNAME[g.gate]}<span class="badge ${{ pass: "ALLOW", warn: "ASK", fail: "BLOCK", error: "ASK" }[g.status]}" style="font-size:10.5px">${SWORD[g.status].toUpperCase()}</span><small>${GSUB[g.gate]}</small></div>
      ${g.checks.map(c => `<div class="check sev-${c.severity}"><span class="ic"></span><span class="nm">${esc(c.name)}</span><span>${esc(c.detail)}</span>
      <span class="vl">${c.value != null ? esc(typeof c.value === "number" ? (c.value * 100).toFixed(1) + "%" : c.value) : ""}${c.threshold != null ? ` <small>/ ${esc(typeof c.threshold === "number" ? (c.threshold * 100).toFixed(1) + "%" : c.threshold)}</small>` : ""}</span></div>`).join("")}</div>`).join("")}</div>`;
  const rc = S.rechecks[a.id];
  html += `<div class="recheck"><button id="rc">Re-check with current limits &amp; live data</button><span class="res">${rc ? `<span class="badge ${rc.decision.verdict}">${rc.decision.verdict}</span> ${esc(rc.explanation)}` : `<small>Change a limit on the right, then re-check (nothing is sent).</small>`}</span></div>`;
  const mf = r.gates[2]?.facts || {};
  if (mf.notional_usd) html += `<p class="hint">Order value ${usd(mf.notional_usd)} \u00b7 margin ${usd(mf.margin_usd)} at ${mf.leverage}x \u00b7 expected cost ${usd(mf.cost_usd)} \u00b7 slippage model: ${esc(mf.forecast?.method)}. Market data: ${esc(r.market_source)}.</p>`;
  return html;
}
function renderJourney() {
  const r = S.alerts.find(x => x.alert.id === S.selected), el = $("#journey-body");
  if (!r) return;
  el.className = "";
  const a = r.alert, d = r.decision, simple = S.view === "simple";
  if (simple && !d) {
    el.innerHTML = `<div class="scard wait"><div class="sicon">\u2026</div><div><div class="stitle">Checking\u2026</div><div class="sorder">${a.side.toUpperCase()} ${a.qty} ${esc(a.symbol)}</div></div></div>`;
    return;
  }
  const full = fullHtml(r, !simple);
  el.innerHTML = simple ? simpleHtml(r) + `<details class="more"${S.moreOpen ? " open" : ""}><summary>Show all checks, numbers and the order sent</summary>${full}</details>` : full;
  const det = $("details.more", el); if (det) det.ontoggle = () => { S.moreOpen = det.open; };
  if (!d) return;
  $$(".actions button", el).forEach(b => b.onclick = async () => {
    $$(".actions button", el).forEach(x => x.disabled = true);
    try { upsert(await api(`/api/alerts/${a.id}/resolve`, { method: "POST", body: { choice: b.dataset.c } })); loadAccount(); loadStats(); }
    catch (e) { toast(e.message); loadAlerts(); }
  });
  const rcb = $("#rc", el);
  if (rcb) rcb.onclick = async () => { rcb.disabled = true; try { S.rechecks[a.id] = await api(`/api/alerts/${a.id}/recheck`, { method: "POST" }); } catch (e) { toast(e.message); } renderJourney(); };
}
setInterval(() => {
  const r = S.alerts.find(x => x.alert.id === S.selected), cd = $("#cd");
  if (r && r.status === "pending" && cd && r.expires_at) cd.textContent = `Auto-skips in ${Math.max(0, Math.round(r.expires_at - Date.now() / 1000))} s if nobody answers (safe default).`;
}, 500);

async function loadStats() {
  const s = await api("/api/stats");
  $("#stats").innerHTML = [
    [s.total, "alerts checked"], [s.by_verdict.ALLOW, "sent"], [s.by_verdict.ASK, "held for approval"], [s.by_verdict.BLOCK, "blocked"],
    [s.wrong_way_trades_stopped, "wrong-position orders stopped"], [usd(s.fees_slippage_avoided_usd), "fees + slippage avoided"],
  ].map(([v, l]) => `<div class="stat"><b>${v}</b><span>${l}</span></div>`).join("");
}

/* ---------------- websocket ---------------- */
function connectWS() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onmessage = e => {
    const m = JSON.parse(e.data);
    if (["alert", "decision", "update"].includes(m.event)) { upsert(m.data); if (m.event === "decision") { loadStats(); loadAccount(); } }
    if (m.event === "account") loadAccount();
    if (m.event === "reset") { S.alerts = []; S.selected = null; renderFeed(); $("#journey-body").innerHTML = "Send an alert to see each check, the decision and the reason."; loadStats(); loadAccount(); }
  };
  ws.onclose = () => setTimeout(connectWS, 1500);
}

/* ---------------- benchmark ---------------- */
$("#b-fr").oninput = e => $("#b-fr-v").textContent = e.target.value + "%";
$("#b-run").onclick = async () => {
  const btn = $("#b-run"); btn.disabled = true; $("#b-out").innerHTML = `<p class="hint">Running… (uses a live ${esc($("#b-sym").value)} order book)</p>`;
  try {
    const r = await api("/api/benchmark", { method: "POST", body: { n: +$("#b-n").value, fault_rate: +$("#b-fr").value / 100, seed: +$("#b-seed").value, symbol: $("#b-sym").value, include_state: $("#b-state").checked } });
    S.lastBench = r;
    const bt = r.by_type, NAMES = { duplicate: "Duplicate alerts", late: "Late alerts", fat_finger: "Oversized alerts", after_lost: "Alerts after a lost alert" };
    $("#b-out").innerHTML = `
      <div class="cards">
        <div class="kpi ${r.caught_pct >= 95 ? "good" : "warn"}"><b>${fx(r.caught_pct, 1)}%</b><span>faulty alerts caught (${r.faulty}) · goal 95%+</span></div>
        <div class="kpi ${r.false_block_pct < 2 ? "good" : "warn"}"><b>${fx(r.false_block_pct, 1)}%</b><span>clean alerts blocked · goal under 2%</span></div>
        <div class="kpi"><b>${fx(r.false_hold_pct, 1)}%</b><span>clean alerts held to ask (${r.clean} clean)</span></div>
        <div class="kpi ${r.latency_ms_p95 < 1000 ? "good" : "warn"}"><b>${fx(r.latency_ms_avg, 1)} ms</b><span>avg decision · p95 ${fx(r.latency_ms_p95, 1)} ms · goal under 1 s</span></div>
      </div>
      <h3>How often the account was out of sync with the strategy</h3>
      <div class="bars">
        <div class="bar"><span>Without SignalShield</span><div><i style="width:${r.out_of_sync_pct_without}%;background:var(--block)"></i></div><b>${fx(r.out_of_sync_pct_without, 1)}%</b></div>
        <div class="bar"><span>With SignalShield</span><div><i style="width:${r.out_of_sync_pct_with}%;background:var(--allow)"></i></div><b>${fx(r.out_of_sync_pct_with, 1)}%</b></div>
      </div>
      <p class="hint">Final position: strategy wants ${posLabel(r.final_position.strategy)} · with SignalShield ${posLabel(r.final_position.with_signalshield)} · without ${posLabel(r.final_position.without)}. Remaining out-of-sync time is the gap between a lost alert and the next alert, when SignalShield re-syncs.</p>
      <table class="simple"><tr><th>Fault</th><th>Count</th><th>Caught</th></tr>${Object.entries(bt).map(([k, v]) => `<tr><td>${NAMES[k]}</td><td>${v.n}</td><td>${fx(v.caught_pct, 1)}%</td></tr>`).join("")}</table>
      <p class="hint">Injected: ${Object.entries(r.injected).map(([k, v]) => `${v} ${k.replace("_", " ")}`).join(", ")} across ${r.n_signals} signals (${r.n_deliveries} deliveries). Order book: ${esc(r.book_source)} ${esc(r.symbol)} at ${fx(r.mark_price)}. Seed ${r.seed} - change it to get a different run.</p>`;
  } catch (e) { $("#b-out").innerHTML = `<div class="msg err">${esc(e.message)}</div>`; }
  btn.disabled = false;
};

/* ---------------- value ---------------- */
const VLAB = { bot_users: "Active Trading Bot / API traders", alerts_per_user_day: "Alerts per trader per day", avg_order_usd: "Average order (USD) - live",
  fault_rate_pct: "Faulty alerts (%)", caught_pct: "Caught by SignalShield (%) - benchmark", loss_per_fault_pct: "Avg cost of an unwanted order (% of order)",
  churn_after_bad_trade_pct: "Traders who quit bots after a bad trade (%)", manual_traders: "Manual F&O traders", new_automators_pct: "Who start automating with Safe Mode (%)",
  taker_rate_pct: "Delta taker fee (%) - live", pro_price_usd: "Optional Safe Mode Pro fee (USD / trader / month)",
  pro_adoption_pct: "Bot traders who buy Pro (%)" };
async function loadValue(inputs) {
  const body = { symbol: S.symbol, ...(inputs || S.valueInputs || {}) };
  if (!inputs && S.lastBench) body.caught_pct = S.lastBench.caught_pct;
  let v; try { v = await api("/api/value", { method: "POST", body }); } catch (e) { $("#v-out").innerHTML = `<div class="msg err">${esc(e.message)}</div>`; return; }
  S.valueInputs = v.inputs;
  if (!inputs) {
    $("#v-inputs").innerHTML = Object.entries(VLAB).map(([k, l]) => `<label>${l}<input data-k="${k}" type="number" step="any" value="${+(+v.inputs[k]).toFixed(4)}"></label>`).join("");
    $$("#v-inputs input").forEach(i => i.onchange = () => { const inp = {}; $$("#v-inputs input").forEach(x => inp[x.dataset.k] = +x.value); loadValue(inp); });
  }
  const s = v.session;
  $("#v-out").innerHTML = `<div class="kpi good" style="margin-bottom:12px"><b style="font-size:34px">${usd(v.total_extra_revenue_usd)}</b>
      <span>extra revenue for Delta every month (+${fx(v.total_extra_revenue_usd / Math.max(v.baseline_fee_revenue_usd, 1) * 100, 1)}% on today's Trading Bot fees)</span></div>
    <h3>Where the money comes from</h3>
    <table class="simple revsrc">
      <tr><td><b>1. Traders who stay.</b> A bad automated trade makes traders quit bots. Safe Mode stops ${fx(v.caught_per_month, 0)} bad orders a month, so ${fx(v.traders_retained_per_month, 0)} traders keep trading and paying fees.</td><td>${usd(v.retained_fee_revenue_usd)}</td></tr>
      <tr><td><b>2. New traders who start automating.</b> ${fx(v.new_automators, 0)} cautious manual traders switch on bots because Safe Mode exists.</td><td>${usd(v.new_fee_revenue_usd)}</td></tr>
      <tr><td><b>3. Optional Safe Mode Pro.</b> ${fx(v.inputs.pro_adoption_pct, 0)}% of bot traders pay ${usd(v.inputs.pro_price_usd)} a month (set to 0 to keep it free).</td><td>${usd(v.pro_revenue_usd)}</td></tr>
    </table>
    <p class="hint">Traders also avoid about ${usd(v.trader_losses_avoided_usd)} of losses a month, so they keep more money to trade on Delta.</p>
    <h3>If Delta adds it later: one extra step, no new infrastructure</h3>
    <div class="flow"><div><b>TradingView alert</b>same message as today</div><i>\u2192</i>
      <div><b>Delta Trading Bot</b>existing webhook</div><i>\u2192</i>
      <div class="new"><b>Safe Mode check</b>one small service \u00b7 about 25 ms</div><i>\u2192</i>
      <div><b>Delta order engine</b>unchanged</div></div>
    <p class="hint">How Delta would add it: (1) run this one small service (one Docker container) next to the Trading Bot, (2) call it once before each bot order, (3) show a Safe Mode ON/OFF switch in Trading Bot settings. It only reads data Delta already has (position, order book, recent prices) through 6 existing API endpoints, about 4 reads per alert. No change to matching, margin or the order engine; turning it OFF gives today's behaviour back.</p>
    <details class="more"><summary>Show the maths and this session's numbers</summary>
      <table class="simple"><tr><td>Bad orders caught per month</td><td>${fx(v.caught_per_month, 0)} of ${fx(v.faulty_orders_per_month, 0)}</td></tr>
        <tr><td>Volume kept on Delta (traders who stay)</td><td>${usd(v.retained_volume_usd)}</td></tr>
        <tr><td>New automated volume</td><td>${usd(v.new_volume_usd)}</td></tr>
        <tr><td>Extra orders per month</td><td>${fx(v.extra_orders_per_month, 0)}</td></tr>
        <tr><td>Today's bot volume at these inputs</td><td>${usd(v.baseline_bot_volume_usd)}</td></tr></table>
      <pre>${Object.values(v.formulae).join("\n")}</pre>
      <p>${s.total} alerts checked \u00b7 ${s.by_verdict.ASK} held \u00b7 ${s.by_verdict.BLOCK} blocked \u00b7 ${s.wrong_way_trades_stopped} wrong-position orders stopped \u00b7 avg decision ${s.avg_latency_ms ? Math.round(s.avg_latency_ms) + " ms" : "\u2013"}</p>
    </details>`;
}

/* ---------------- setup ---------------- */
function renderSetup() {
  const st = S.status; if (!st) return;
  $("#s-url").textContent = st.webhook_url; $("#s-tmpl").textContent = st.alert_template;
  const sl = st.models.slippage, an = st.models.anomaly, co = st.collector;
  const rows = [
    ["Market data", `${st.market.source} · ${st.market.base}${st.market.error ? " · ERROR " + st.market.error : ""}`],
    ["Account", st.account.mode === "paper" ? "Paper ledger (set DELTA_API_KEY/SECRET for a real Delta account)" : `Delta ${st.account.env} · ${st.account.base}${st.account.send_orders ? "" : " · prepare-only"}`],
    ["Anomaly model", `${an.type} · ${an.n_train} training rows (${an.n_user_alerts} from your alerts)`],
    ["Slippage model", `${sl.type} · ${sl.n_samples} samples${sl.metrics?.p90_coverage_model != null ? ` · held-out test: p90 covers ${fx(sl.metrics.p90_coverage_model * 100, 0)}% of real costs (target 90%, heuristic ${fx(sl.metrics.p90_coverage_heuristic * 100, 0)}%) · quantile loss ${fx(sl.metrics.pinball_p90_model, 2)} vs ${fx(sl.metrics.pinball_p90_heuristic, 2)} heuristic` : ""}`],
    ["Order-book recorder", `${co.running ? "running" : "off"} · ${co.snapshots_this_run} snapshots this run · ${co.file_mb} MB${co.last_train ? " · last train: " + (co.last_train.trained ? "ok" : co.last_train.reason) : ""}`],
    ["Telegram approvals", st.telegram.enabled ? "on" + (st.telegram.error ? " · " + st.telegram.error : "") : "off (set TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID)"],
    ["LLM explanations", st.llm.enabled ? "on (rules decide; LLM only rewords, numbers checked)" : "off - rule-based explanations"],
  ];
  $("#s-status").innerHTML = rows.map(([k, v]) => `<span>${k}</span><b style="font-weight:500">${esc(v)}</b>`).join("");
}
$$("[data-copy]").forEach(b => b.onclick = () => { navigator.clipboard?.writeText($("#" + b.dataset.copy).textContent); toast("Copied"); });
$("#s-train").onclick = async () => { $("#s-msg").textContent = "Training…"; try { const r = await api("/api/train", { method: "POST" }); $("#s-msg").textContent = r.trained ? `Trained on ${r.n} samples. On the newest 20% (held out): p90 covers ${fx(r.metrics.p90_coverage_model * 100, 0)}% of real costs (target 90%; heuristic ${fx(r.metrics.p90_coverage_heuristic * 100, 0)}%).` : "Not yet: " + r.reason; loadStatus(); } catch (e) { $("#s-msg").textContent = e.message; } };
$("#s-reset").onclick = async () => { if (!confirm("Clear all alerts, the strategy ledger and paper positions?")) return; await api("/api/reset", { method: "POST" }); toast("Demo reset"); };

/* ---------------- boot ---------------- */
(async function boot() {
  await loadStatus();
  await loadSettings();
  $("#f-lev").value = S.settings.leverage;
  $("#f-qty").value = typical();
  await loadProducts();
  await Promise.all([loadMarket(), loadAccount(), loadAlerts(), loadStats()]);
  updateForm(); connectWS();
  setInterval(loadMarket, 2500); setInterval(loadStatus, 6000); setInterval(loadAccount, 5000);
})();
