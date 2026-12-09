/* AXON — espace de travail Vague A. Tout le contenu dynamique passe par textContent (pas d'innerHTML de données). */
"use strict";

const FUNCTIONS = [
  ["MKT", "Vue d'ensemble du marché", "partiel", "barre d'état + watchlist"],
  ["CHART", "Graphiques professionnels", "prêt", "chandeliers depuis transactions"],
  ["FLOW", "Footprint et flux d'ordres", "Vague B", "tâche 03"],
  ["LIQ", "Liquidité du carnet + liquidations", "partiel", "carnet Kraken validé par CRC32 ; heatmap et liquidations : Vague B"],
  ["WHALE", "Smart money", "Vague C", "tâche 04"],
  ["DERIV", "Perpétuels / futures", "Vague B", "tâche 05"],
  ["OPT", "Options", "Vague C", "tâche 06"],
  ["RADAR", "Actualités / réseaux sociaux", "Vague C", "tâche 07"],
  ["CAP", "Flux de capitaux", "Vague C", "tâche 08"],
  ["FUND", "Fondamentaux des actifs", "Vague C", "tâche 12"],
  ["CAL", "Calendrier des catalyseurs", "Vague C", "tâche 12"],
  ["MEM", "Intelligence historique", "Vague D", "tâche 09"],
  ["REGIME", "Classification du marché", "Vague D", "tâche 10"],
  ["XVEN", "Comparaisons inter-plateformes", "Vague B", "tâche 11"],
  ["LAB", "Recherche de stratégies", "Vague E", "tâche 13"],
  ["ORACLE", "Prévisions probabilistes", "Vague E", "tâche 14"],
  ["ALPHA", "File d'opportunités", "Vague F", "tâche 15"],
  ["AGENT", "Centre de commande", "Vague F", "section 4"],
  ["EXEC", "Exécution (paper)", "Vague F", "section 5"],
  ["RISK", "Exposition et garde-fous", "Vague F", "section 5"],
];
const INTERVALS = ["1s", "5s", "15s", "1m", "5m", "15m", "1h", "4h", "1d"];
const CITIES = [["UTC", "UTC"], ["New York", "America/New_York"], ["Londres", "Europe/London"], ["Paris", "Europe/Paris"], ["Hong Kong", "Asia/Hong_Kong"], ["Tokyo", "Asia/Tokyo"]];

const S = { mode: null, instruments: [], sel: null, interval: "1m", chart: null, candleSeries: null, volSeries: null, gapSeries: null, lastLoadKey: null, summary: {} };
const $ = (id) => document.getElementById(id);
const el = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };

async function api(path) {
  const r = await fetch(path, { cache: "no-store" });
  const body = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error((body.error && body.error.message) || `HTTP ${r.status}`);
  return body;
}

/* ------------------------------------------------------------------ démarrage */
async function boot() {
  const list = $("boot-checks"); list.replaceChildren();
  $("boot-enter").disabled = true; $("boot-note").textContent = "Contrôle des composants…";
  let health;
  try { health = await api("/api/health"); }
  catch (e) {
    const li = el("li"); li.append(el("span", "st OFFLINE", "OFFLINE"), el("span", null, "API AXON"), el("span", "detail", String(e.message)));
    list.append(li); $("boot-note").textContent = "L'API ne répond pas. Vérifiez que le serveur tourne, puis relancez.";
    return;
  }
  S.mode = health.meta.mode;
  for (const c of health.components) {
    const li = el("li"); li.append(el("span", `st ${c.status}`, c.status), el("span", null, c.label), el("span", "detail", c.detail || ""));
    list.append(li);
  }
  const db = health.components.find((c) => c.id === "database");
  if (db && db.status === "READY") {
    $("boot-enter").disabled = false;
    const degraded = health.components.some((c) => c.status === "DEGRADED" || c.status === "OFFLINE");
    $("boot-note").textContent = degraded ? "Entrée possible en mode dégradé : les composants non prêts restent signalés dans la barre d'état." : "Tous les composants actifs sont prêts.";
    $("boot-enter").focus();
  } else {
    $("boot-note").textContent = "Base de données indisponible : impossible d'entrer.";
  }
  S.health = health;
}

/* ------------------------------------------------------------------ barre d'état */
function renderMode() {
  const b = $("mode-badge");
  b.textContent = S.mode === "demo" ? "DÉMO" : "LIVE · LECTURE SEULE";
  b.className = `mode-badge ${S.mode}`;
  $("demo-banner").hidden = S.mode !== "demo";
}
function renderClocks() {
  const now = new Date(); const box = $("clocks"); box.replaceChildren();
  for (const [name, tz] of CITIES) {
    const d = el("div", "clock mono" + (tz === "UTC" ? " utc" : ""));
    d.textContent = now.toLocaleTimeString("fr-FR", { timeZone: tz, hour12: false });
    d.append(el("span", null, name)); box.append(d);
  }
}
function renderPills(health) {
  const box = $("health-pills"); box.replaceChildren();
  for (const c of health.components) {
    const short = { database: "DB", history: "HIST", agents: "AGENTS", risk: "RISK", paper: "PAPER", live_exec: "LIVE" }[c.id] || (c.id.startsWith("ingest") ? "FEED " + (c.label.split(" ")[1] || "").toUpperCase().slice(0, 8) : c.id.toUpperCase());
    const p = el("span", `pill ${c.status}`, short.trim());
    p.title = `${c.label} : ${c.status} — ${c.detail || ""}`; box.append(p);
  }
}

/* ------------------------------------------------------------------ watchlist + tickers */
const fmtPx = (s) => { if (s == null) return "—"; const n = Number(s); return n >= 1000 ? n.toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : n.toLocaleString("fr-FR", { minimumFractionDigits: 2, maximumFractionDigits: 4 }); };
const trimDec = (s) => { if (s == null) return "—"; const t = String(s).includes(".") ? String(s).replace(/0+$/, "").replace(/\.$/, "") : String(s); return t || "0"; };
const fmtSpan = (iso) => { if (!iso) return ""; const s = (Date.now() - Date.parse(iso)) / 1000; return s < 3600 ? `${Math.max(1, Math.round(s / 60))} min` : s < 86400 ? `${Math.round(s / 3600)} h` : "24 h"; };
const fmtAge = (s) => s == null ? "—" : s < 60 ? `${Math.round(s)} s` : s < 3600 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`;
const label = (id) => { const [venue, , pair] = id.split(":"); return { venue, pair }; };

function renderWatchlist() {
  const tb = $("watchlist").querySelector("tbody"); tb.replaceChildren();
  for (const inst of S.instruments) {
    const sm = S.summary[inst.instrument_id] || {}; const { venue, pair } = label(inst.instrument_id);
    const tr = el("tr"); tr.tabIndex = 0; tr.dataset.id = inst.instrument_id;
    if (inst.instrument_id === S.sel) tr.classList.add("sel");
    const c1 = el("td"); c1.append(el("span", null, pair + " "), el("span", "venue", `${venue} · spot`));
    const chg = sm.change_pct == null ? null : Number(sm.change_pct);
    const c3 = el("td", "num " + (chg == null ? "muted" : chg >= 0 ? "up cell-up" : "down cell-down"), chg == null ? "n/d" : `${chg >= 0 ? "+" : "−"}${Math.abs(chg).toFixed(2)} %`);
    if (chg != null) c3.append(el("span", "span-dur", " " + fmtSpan(sm.change_window_from)));
    c3.title = sm.change_window_from ? `Depuis ${sm.change_window_from} (première transaction couverte de la fenêtre 24 h)` : "Indisponible : aucune transaction dans la fenêtre";
    const c4 = el("td", "num " + (sm.status === "stale" ? "warn" : "muted"), sm.status === "unavailable" ? "indispo." : fmtAge(sm.age_s));
    tr.append(c1, el("td", "num", sm.status === "unavailable" ? "—" : fmtPx(sm.last)), c3, c4);
    tr.addEventListener("click", () => select(inst.instrument_id));
    tr.addEventListener("keydown", (e) => { if (e.key === "Enter") select(inst.instrument_id); });
    tb.append(tr);
  }
  $("wl-meta").textContent = `${S.instruments.length} instruments`;
  const tk = $("tickers"); tk.replaceChildren();
  for (const base of ["BTC", "ETH", "SOL"]) {
    const sm = S.summary[`coinbase:spot:${base}-USD`] || {};
    const d = el("div", "tick num" + (sm.status !== "fresh" ? " stale" : ""));
    d.append(el("b", null, base));
    d.append(document.createTextNode(sm.last ? fmtPx(sm.last) + " " : "n/d "));
    if (sm.change_pct != null) { const c = Number(sm.change_pct); d.append(el("span", "chg " + (c >= 0 ? "up" : "down"), `${c >= 0 ? "▲" : "▼"}${Math.abs(c).toFixed(2)}%`)); d.append(el("span", "span-dur", " /" + fmtSpan(sm.change_window_from))); }
    d.title = `coinbase:spot:${base}-USD — ${sm.status || "indisponible"}${sm.last_time ? " · " + sm.last_time : ""}`;
    tk.append(d);
  }
}

async function refreshSummary() {
  try {
    const r = await api("/api/market/summary");
    S.summary = Object.fromEntries(r.data.map((x) => [x.instrument_id, x]));
    renderWatchlist();
  } catch (e) { toast(`Résumé marché indisponible : ${e.message}`); }
}

/* ------------------------------------------------------------------ graphique */
function initChart() {
  const LC = window.LightweightCharts;
  S.chart = LC.createChart($("chart"), {
    autoSize: true,
    layout: { background: { color: "#0b0d0f" }, textColor: "#7d8791", fontFamily: "ui-monospace, Menlo, monospace", fontSize: 11 },
    grid: { vertLines: { color: "#14181d" }, horzLines: { color: "#14181d" } },
    rightPriceScale: { borderColor: "#1d2228" },
    timeScale: { borderColor: "#1d2228", timeVisible: true, secondsVisible: true },
    crosshair: { mode: LC.CrosshairMode.Normal },
    localization: { locale: "fr-FR", timeFormatter: (t) => new Date(t * 1000).toISOString().slice(0, 19).replace("T", " ") + " UTC" },
  });
  S.gapSeries = S.chart.addHistogramSeries({ priceScaleId: "gaps", priceLineVisible: false, lastValueVisible: false, color: "rgba(229,72,77,0.16)" });
  S.chart.priceScale("gaps").applyOptions({ scaleMargins: { top: 0, bottom: 0 }, visible: false });
  S.candleSeries = S.chart.addCandlestickSeries({ upColor: "#2fbf71", downColor: "#e5484d", borderVisible: false, wickUpColor: "#2fbf71", wickDownColor: "#e5484d" });
  S.volSeries = S.chart.addHistogramSeries({ priceScaleId: "vol", priceFormat: { type: "volume" }, priceLineVisible: false, lastValueVisible: false });
  S.chart.priceScale("vol").applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
  S.chart.subscribeCrosshairMove((p) => {
    const lg = $("legend"); lg.replaceChildren();
    const c = p && p.time ? (S.byTime || {})[p.time] : null;
    if (!c) return;
    const box = el("div");
    box.textContent = c.o == null
      ? ({ gap: "TROU DE FLUX — période non couverte par la collecte", before_history: "Avant le début de l'historique collecté", empty: "Aucune transaction (flux couvert)", incomplete: "Intervalle en cours, aucune transaction" }[c.status] || c.status)
      : `O ${fmtPx(c.o)}  H ${fmtPx(c.h)}  L ${fmtPx(c.l)}  C ${fmtPx(c.c)}  V ${Number(c.v).toFixed(4)}  n=${c.n}  ${c.status}${c.rev ? " rév." + c.rev : ""}`;
    lg.append(box);
  });
}

function toBars(data) {
  const candles = [], vols = [], gaps = [];
  for (const c of data) {
    if (c.o == null) {
      candles.push({ time: c.t }); // espace blanc : pas de fausse bougie
      gaps.push(c.status === "gap" ? { time: c.t, value: 1 } : { time: c.t });
      continue;
    }
    candles.push({ time: c.t, open: +c.o, high: +c.h, low: +c.l, close: +c.c });
    vols.push({ time: c.t, value: +c.v, color: +c.c >= +c.o ? "rgba(47,191,113,.45)" : "rgba(229,72,77,.45)" });
    gaps.push({ time: c.t });
  }
  return { candles, vols, gaps };
}

async function loadCandles(full) {
  if (!S.sel) return;
  const key = `${S.sel}|${S.interval}`;
  try {
    const r = await api(`/api/market/candles?instrument_id=${encodeURIComponent(S.sel)}&interval=${S.interval}`);
    S.byTime = Object.fromEntries(r.data.map((c) => [c.t, c]));
    const { candles, vols, gaps } = toBars(r.data);
    if (full || S.lastLoadKey !== key) {
      S.candleSeries.setData(candles); S.volSeries.setData(vols); S.gapSeries.setData(gaps);
      S.lastLoadKey = key;
      // cadrage : ne pas montrer des heures de vide avant le début de la collecte
      const firstData = candles.findIndex((b) => b.open !== undefined);
      if (firstData > 0) {
        const n = candles.length;
        S.chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, Math.min(firstData - 2, n - 15)), to: n + 2 });
      } else {
        S.chart.timeScale().scrollToRealTime();
      }
    } else {
      // rafraîchissement : les révisions tardives peuvent toucher des bougies anciennes, donc on
      // recharge la série complète puis on restaure exactement la plage visible (zoom conservé)
      const ts = S.chart.timeScale();
      const range = ts.getVisibleLogicalRange();
      const atEdge = range && range.to >= candles.length - 2;
      S.candleSeries.setData(candles); S.volSeries.setData(vols); S.gapSeries.setData(gaps);
      if (range && !atEdge) ts.setVisibleLogicalRange(range); else if (atEdge) ts.scrollToRealTime();
    }
    renderChartMeta(r.meta);
    const empty = !r.data.some((c) => c.o != null);
    $("chart-empty").hidden = !empty;
    if (empty) $("chart-empty").textContent = "Aucune transaction collectée pour cet instrument — voir l'état des flux dans la barre d'état.";
  } catch (e) {
    $("chart-meta").textContent = `Bougies indisponibles : ${e.message}`;
  }
}

function renderChartMeta(m) {
  const box = $("chart-meta"); box.replaceChildren();
  const add = (k, v, cls) => { const s = el("span", cls); s.append(el("span", "k", k + " "), document.createTextNode(v)); box.append(s); };
  add("source", m.source_ids.join(", "));
  add("qualité", m.quality, m.quality === "fixture" ? "warn" : null);
  const age = m.freshness.age_s;
  add("fraîcheur", age == null ? "aucune transaction" : fmtAge(age), age == null || age > 60 ? "warn" : null);
  const cnt = m.coverage.bucket_status_counts;
  add("intervalles", Object.entries(cnt).map(([k, v]) => `${k} ${v}`).join(" · "));
  add("méthode", "agrégation locale des transactions");
}

function select(id) {
  S.sel = id; const { venue, pair } = label(id);
  $("chart-symbol").textContent = `${pair} · ${venue} · spot`;
  try { localStorage.setItem("axon.sel", id); } catch (_) { /* stockage indisponible */ }
  renderWatchlist(); loadCandles(true); loadTape(); loadBook();
}

function renderIntervals() {
  const box = $("intervals"); box.replaceChildren();
  for (const iv of INTERVALS) {
    const b = el("button", null, iv); b.setAttribute("aria-pressed", String(iv === S.interval));
    b.addEventListener("click", () => { S.interval = iv; try { localStorage.setItem("axon.interval", iv); } catch (_) {} renderIntervals(); loadCandles(true); });
    box.append(b);
  }
}

/* ------------------------------------------------------------------ tape */
async function loadTape() {
  if (!S.sel) return;
  try {
    const r = await api(`/api/market/trades?instrument_id=${encodeURIComponent(S.sel)}&limit=80`);
    const tb = $("tape").querySelector("tbody"); tb.replaceChildren();
    for (const t of r.data) {
      const side = t.aggressor === "buy" ? ["ACHAT ▲", "up"] : t.aggressor === "sell" ? ["VENTE ▼", "down"] : ["inconnu", "muted"];
      const tr = el("tr");
      tr.append(el("td", "mono", t.event_time.slice(11, 23)), el("td", "num " + side[1], fmtPx(t.price)), el("td", "num", trimDec(t.size)), el("td", side[1], side[0]), el("td", "mono muted", t.venue_trade_id));
      tb.append(tr);
    }
    $("tape-meta").textContent = `${r.data.length} dernières · qualité ${r.meta.quality}`;
  } catch (e) { $("tape-meta").textContent = `Tape indisponible : ${e.message}`; }
}

/* ------------------------------------------------------------------ carnet */
const BOOK_ROWS = 12;
async function loadBook() {
  if (!S.sel) return;
  const box = $("book"), stats = $("book-stats"), meta = $("book-meta");
  let r;
  try {
    const resp = await fetch(`/api/market/book?instrument_id=${encodeURIComponent(S.sel)}&levels=${BOOK_ROWS}`, { cache: "no-store" });
    r = await resp.json();
    if (!resp.ok) {
      box.replaceChildren(); stats.replaceChildren(); meta.textContent = "indisponible";
      const d = el("div", "book-unavail"); d.append(el("strong", null, "Carnet indisponible. "), document.createTextNode((r.error && r.error.message) || ""));
      box.append(d); return;
    }
  } catch (e) { meta.textContent = `erreur : ${e.message}`; return; }
  const b = r.data;
  meta.textContent = `kraken WS · ${b.state}${r.meta.freshness.age_s != null ? " · " + fmtAge(r.meta.freshness.age_s) : ""}`;
  stats.replaceChildren();
  const stat = (k, v, cls) => { const d = el("div", cls); d.append(document.createTextNode(k + " "), el("b", null, v)); stats.append(d); };
  stat("spread", b.spread_bps != null ? `${Number(b.spread_bps).toFixed(2)} bps` : "n/d");
  const imb = b.bands_bps["25"] && b.bands_bps["25"].imbalance;
  stat("déséq. ±25 bps", imb != null ? `${Number(imb) >= 0 ? "+" : "−"}${Math.abs(Number(imb)).toFixed(3)}` : "n/d");
  stat("empreintes OK", String(b.checksum_ok));
  stat("fausses", String(b.checksum_fail), b.checksum_fail ? "warn" : null);
  box.replaceChildren();
  if (!b.usable) {
    const d = el("div", "book-unavail"); d.append(el("strong", null, "Carnet non utilisable. "), document.createTextNode(b.invalid_reason || "données périmées ou en attente de snapshot"));
    box.append(d); return;
  }
  const asks = b.levels.asks.slice(0, BOOK_ROWS).reverse(), bids = b.levels.bids.slice(0, BOOK_ROWS);
  const maxQ = Math.max(...asks.concat(bids).map(([, q]) => Number(q)), 1e-12);
  const hdr = el("div", "row hdr"); hdr.append(el("span", null, "Prix"), el("span", null, "Quantité"), el("span", null, "Notionnel $")); box.append(hdr);
  const row = (cls, p, q) => {
    const d = el("div", `row ${cls}`); d.setAttribute("role", "row");
    const bar = el("div", "bar"); bar.style.width = `${Math.min(100, (Number(q) / maxQ) * 100)}%`; d.append(bar);
    d.append(el("span", null, fmtPx(p)), el("span", null, trimDec(q)), el("span", null, Math.round(Number(p) * Number(q)).toLocaleString("fr-FR")));
    d.title = `${cls === "ask" ? "Vente" : "Achat"} au repos : ${p} × ${q}`; return d;
  };
  for (const [p, q] of asks) box.append(row("ask", p, q));
  box.append(el("div", "mid", `mid ${fmtPx(b.mid)} · spread ${b.spread_bps != null ? Number(b.spread_bps).toFixed(2) + " bps" : "n/d"}`));
  for (const [p, q] of bids) box.append(row("bid", p, q));
}

/* ------------------------------------------------------------------ commandes */
function paletteItems(q) {
  q = q.trim().toUpperCase();
  const fns = FUNCTIONS.filter(([c, n]) => !q || c.includes(q) || n.toUpperCase().includes(q)).map(([c, n, st, d]) => ({ kind: "fn", code: c, name: n, state: st, detail: d }));
  const syms = S.instruments.filter((i) => q && i.instrument_id.toUpperCase().includes(q)).map((i) => ({ kind: "sym", code: label(i.instrument_id).pair, name: i.instrument_id, state: "instrument" }));
  return [...syms, ...fns];
}
function runItem(it) {
  closePalette();
  if (it.kind === "sym") return select(it.name);
  if (it.code === "CHART" || it.code === "MKT") { $("chart").focus(); return toast(`${it.code} : ${it.name}`); }
  toast(`${it.code} — non implémenté (${it.state}, ${it.detail}). Aucune vue factice n'est affichée.`);
}
function execCommand(text) {
  const items = paletteItems(text);
  const exact = items.find((i) => i.code === text.trim().toUpperCase() || i.name.toUpperCase().endsWith(text.trim().toUpperCase() + "-USD"));
  if (exact) runItem(exact); else if (items[0]) runItem(items[0]); else toast(`Commande inconnue : ${text}`);
}
let palIdx = 0;
function openPalette() {
  $("palette").hidden = false; const inp = $("palette-input"); inp.value = ""; palIdx = 0; drawPalette(); inp.focus();
}
function closePalette() { $("palette").hidden = true; }
function drawPalette() {
  const items = paletteItems($("palette-input").value); const ul = $("palette-list"); ul.replaceChildren();
  items.forEach((it, i) => {
    const li = el("li", it.state === "prêt" || it.state === "partiel" || it.kind === "sym" ? "ready" : "");
    li.setAttribute("role", "option"); li.setAttribute("aria-selected", String(i === palIdx));
    li.append(el("span", "code", it.code), el("span", null, it.name), el("span", "state", it.state));
    li.addEventListener("click", () => runItem(it)); ul.append(li);
  });
  return items;
}
function toast(msg) { const t = $("toast"); t.textContent = msg; t.hidden = false; clearTimeout(toast._t); toast._t = setTimeout(() => (t.hidden = true), 4000); }

function bindKeys() {
  document.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openPalette(); }
    else if (e.key === "Escape" && !$("palette").hidden) closePalette();
    else if (e.key === "/" && document.activeElement.tagName !== "INPUT") { e.preventDefault(); $("cmd").focus(); }
  });
  $("palette-input").addEventListener("input", () => { palIdx = 0; drawPalette(); });
  $("palette-input").addEventListener("keydown", (e) => {
    const items = paletteItems($("palette-input").value);
    if (e.key === "ArrowDown") { palIdx = Math.min(items.length - 1, palIdx + 1); drawPalette(); e.preventDefault(); }
    if (e.key === "ArrowUp") { palIdx = Math.max(0, palIdx - 1); drawPalette(); e.preventDefault(); }
    if (e.key === "Enter" && items[palIdx]) runItem(items[palIdx]);
  });
  $("cmd").addEventListener("keydown", (e) => { if (e.key === "Enter" && e.target.value.trim()) { execCommand(e.target.value); e.target.value = ""; } });
}

/* ------------------------------------------------------------------ entrée */
async function enter() {
  $("boot").hidden = true; $("app").hidden = false;
  renderMode(); renderPills(S.health); renderClocks(); setInterval(renderClocks, 1000);
  const r = await api("/api/market/instruments"); S.instruments = r.data;
  try { S.interval = localStorage.getItem("axon.interval") || S.interval; } catch (_) {}
  let saved = null; try { saved = localStorage.getItem("axon.sel"); } catch (_) {}
  renderIntervals(); initChart(); bindKeys();
  await refreshSummary();
  select(S.instruments.some((i) => i.instrument_id === saved) ? saved : S.instruments[0].instrument_id);
  setInterval(refreshSummary, 3000);
  setInterval(() => loadCandles(false), 3000);
  setInterval(loadTape, 3000);
  setInterval(loadBook, 1000);
  setInterval(async () => { try { S.health = await api("/api/health"); renderPills(S.health); } catch (_) { /* reste affiché */ } }, 10000);
}

$("boot-enter").addEventListener("click", enter);
$("boot-retry").addEventListener("click", boot);
boot();
