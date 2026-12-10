"use strict";
const $ = (s, r = document) => r.querySelector(s);
const LV = ["Normal", "Vigilance", "Alert"];
const LVCLS = ["ok", "vig", "alert"];
const LVCOL = ["#3c8d5a", "#c9a227", "#e07b00"];
const MODE = ["Normal", "Vigilance", "Fire"];
const NAMES = { household: "Household", farmer: "Farmer", municipality: "Municipality", civil_protection: "Civil Protection" };
let S = null, prevT = -1, armed = false, lastFireT0 = null, lastPulse = 0;
const anim = [];
const cache = {};

const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const fmt = (v, d = 1) => (v === null || v === undefined ? "n/a" : Number(v).toFixed(d));
const mmss = (s) => (s === null || s === undefined ? "n/a" : s >= 90 ? Math.floor(s / 60) + " min " + Math.round(s % 60) + " s" : Math.round(s) + " s");

async function post(action, params = {}) {
  try {
    await fetch("/api/control", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ action, ...params }) });
  } catch (e) { /* server stopped */ }
}

/* ---------- actions (pointerdown so a re-render between press and release cannot swallow the click) ---------- */
function act(el) {
  const a = el.dataset.act;
  const p = el.dataset.p ? JSON.parse(el.dataset.p) : {};
  switch (a) {
    case "speed": case "scenario": case "ignite": case "attack": return post(a, p);
    case "extinguish": case "reset": return post(a);
    case "pause": return post("pause", { on: !S.paused });
    case "armfire": armed = !armed; return updateArm();
    case "source": return post("source", { node: +$("#fa-node").value, kind: el.dataset.kind, duration: el.dataset.kind === "sun" ? 150 : 200 });
    case "cloudy": return post("cloudy", { on: !S.world.cloudy });
    case "link": {
      const w = el.dataset.which;
      const cur = w === "pi" ? S.gateway.pi_alive : w === "board" ? S.gateway.board_alive : S.links[w];
      return post("link", { which: w, up: !cur });
    }
    case "kill": return post("node_kill", { node: +el.dataset.node });
    case "revive": return post("node_revive", { node: +el.dataset.node });
    case "fault": {
      const n = S.nodes.find((x) => x.id === +el.dataset.node);
      return post("node_fault", { node: n.id, fault: el.dataset.fault, on: !n.faults.includes(el.dataset.fault) });
    }
    case "gwop": return post("operator", { where: "gateway", action: el.dataset.op, incident: el.dataset.inc });
    case "cenop": return post("operator", { where: "central", action: el.dataset.op, incident: el.dataset.inc });
  }
}
document.addEventListener("pointerdown", (e) => {
  const el = e.target.closest("button[data-act]");
  if (el && e.button === 0) act(el);
});
document.addEventListener("click", (e) => {
  const el = e.target.closest("button[data-act]");
  if (el && e.detail === 0) act(el);           // keyboard activation only
});
let wt = null;
const sendWind = () => { clearTimeout(wt); wt = setTimeout(() => post("wind", { wind_from: +$("#wind-from").value, speed: +$("#wind-speed").value }), 80); };
$("#wind-from").addEventListener("input", () => { $("#wind-from-v").textContent = $("#wind-from").value + "°"; sendWind(); });
$("#wind-speed").addEventListener("input", () => { $("#wind-speed-v").textContent = $("#wind-speed").value + " m/s"; sendWind(); });
$("#radio-loss").addEventListener("input", () => { $("#radio-loss-v").textContent = $("#radio-loss").value + " dB"; post("radio_loss", { db: +$("#radio-loss").value }); });
for (const id of ["p-quorum", "p-window", "p-siren"]) {
  $("#" + id).addEventListener("change", (e) => post("param", { name: e.target.dataset.name, value: e.target.value }));
}

function updateArm() {
  $("#armfire").classList.toggle("on", armed);
  $("#armfire").textContent = armed ? "Click the map…" : "Place fire";
  $("#map").classList.toggle("arm", armed);
  $("#maphint").style.display = armed ? "block" : "none";
}
updateArm();

/* ---------- polling ---------- */
async function poll() {
  try {
    const r = await fetch("/api/state", { cache: "no-store" });
    S = await r.json();
    if (S.t < prevT) { lastFireT0 = null; lastPulse = 0; anim.length = 0; }
    prevT = S.t;
    for (const p of S.pulses) if (p.id > lastPulse) { lastPulse = p.id; anim.push({ ...p, t0: performance.now() }); }
    if (S.world.fires.length) lastFireT0 = S.world.fires[0].t0;
    render();
  } catch (e) {
    $("#chain").innerHTML = '<div class="stage s-off"><h3>Simulator not reachable</h3><div class="state">Start it with <code>python run.py</code> and reload this page.</div></div>';
  }
  setTimeout(poll, 350);
}

function setHTML(id, html) {
  if (cache[id] !== html) { cache[id] = html; $("#" + id).innerHTML = html; }
}

function render() {
  $("#clock").textContent = S.clock;
  document.querySelectorAll("[data-speed]").forEach((b) => b.classList.toggle("on", +b.dataset.speed === S.speed));
  $("#pausebtn").textContent = S.paused ? "Resume" : "Pause";
  $("#pausebtn").classList.toggle("on", S.paused);
  syncControls();
  renderBanner();
  renderChain();
  setHTML("nodes", S.nodes.map(nodeCard).join(""));
  setHTML("gw", gatewayPanel());
  setHTML("central", centralPanel());
  setHTML("kpi", kpiPanel());
  renderLog();
}

function syncControls() {
  const L = S.links, G = S.gateway;
  const tog = (id, label, up) => { const b = $(id); b.textContent = label + (up ? ": up" : ": DOWN"); b.classList.toggle("down", !up); };
  tog("#lk-internet", "Internet", L.internet); tog("#lk-cell", "Cellular", L.cell);
  tog("#lk-pi", "Raspberry Pi", G.pi_alive); tog("#lk-board", "Gateway board", G.board_alive);
  $("#cloudy").textContent = S.world.cloudy ? "On" : "Off";
  $("#cloudy").classList.toggle("on", S.world.cloudy);
  const setSel = (id, v) => { const e = $(id); if (document.activeElement !== e) e.value = String(v); };
  setSel("#p-quorum", G.params.quorum); setSel("#p-window", G.params.window); setSel("#p-siren", G.params.siren_on);
  for (const [id, v, unit, out] of [["#wind-from", S.world.wind_from, "°", "#wind-from-v"], ["#wind-speed", S.world.wind_speed, " m/s", "#wind-speed-v"]]) {
    if (document.activeElement !== $(id)) { $(id).value = v; $(out).textContent = (id === "#wind-from" ? Math.round(v) : v) + unit; }
  }
}

function renderBanner() {
  const b = $("#banner");
  if (S.banner && S.t - S.banner.t < 150) { b.textContent = S.banner.text; b.classList.add("show"); } else b.classList.remove("show");
}

/* ---------- the chain: Detect, Communicate, Coordinate, Respond ---------- */
function renderChain() {
  const G = S.gateway, C = S.central, M = S.metrics;
  const alive = S.nodes.filter((n) => n.alive);
  const maxL = Math.max(0, ...alive.map((n) => n.level));
  const worst = alive.filter((n) => n.level === maxL && maxL > 0).map((n) => "Node " + n.id).join(", ");
  const dead = S.nodes.filter((n) => !n.alive).length;
  const det = { cls: ["s-ok", "s-vig", "s-alert"][maxL], state: maxL ? worst + ": " + LV[maxL] : "All nodes normal",
    detail: dead ? dead + " node(s) down" : "Sampling " + S.nodes.map((n) => MODE[n.mode].toLowerCase()).join(" / ") };
  const lost = M.lost_collision + M.lost_fading;
  const com = { cls: !G.board_alive ? "s-conf" : S.radio_loss_db > 0 || lost > 0 ? "s-vig" : "s-ok",
    state: !G.board_alive ? "Gateway board down: uplinks lost" : M.uplinks + " LoRa uplinks",
    detail: lost + " lost (" + (M.uplinks ? Math.round((100 * lost) / M.uplinks) : 0) + " %), " + M.retransmissions + " alert retransmissions" };
  const inc = G.incident;
  let coo;
  if (!G.pi_alive) coo = { cls: "s-off", state: "Raspberry Pi down", detail: "Board keeps radio and fail-safe siren" };
  else if (inc && inc.state === "CONFIRMED") coo = { cls: "s-conf", state: inc.id + " confirmed by " + Object.keys(inc.members).length + " nodes", detail: C.online ? "Central online, " + C.events_total + " events" : "Central unreachable, " + G.queue + " events queued" };
  else if (inc) coo = { cls: "s-alert", state: inc.id + " waiting for neighbours", detail: "Node " + inc.origin + " alone cannot confirm" };
  else coo = { cls: "s-ok", state: "No incident", detail: C.online ? "Central online, " + C.events_total + " events" : "Central unreachable, " + G.queue + " events queued" };
  const delivered = G.outbox.filter((s) => s.status === "delivered").length;
  const total = G.outbox.length;
  const res = G.siren ? { cls: "s-conf", state: "Siren sounding", detail: total ? "SMS " + delivered + " of " + total + " delivered" : G.siren_reason }
    : total && inc ? { cls: "s-alert", state: "SMS " + delivered + " of " + total + " delivered", detail: "Siren off" } : { cls: "s-ok", state: "Standing by", detail: "Siren and SMS ready" };
  const st = (h, o) => '<div class="stage ' + o.cls + '"><h3>' + h + '</h3><div class="state">' + esc(o.state) + '</div><div class="detail">' + esc(o.detail) + "</div></div>";
  setHTML("chain", st("Detect", det) + st("Communicate", com) + st("Coordinate", coo) + st("Respond", res));
}

/* ---------- node cards ---------- */
function spark(n) {
  const c = n.chart;
  if (c.length < 2) return '<svg class="spark" viewBox="0 0 300 38"></svg>';
  const t0 = c[0][0], t1 = c[c.length - 1][0] || t0 + 1;
  const pts = c.map((p) => ((p[0] - t0) / Math.max(1, t1 - t0)) * 300 + "," + (36 - (p[1] / 100) * 34)).join(" ");
  const y = (v) => 36 - (v / 100) * 34;
  return '<svg class="spark" viewBox="0 0 300 38" preserveAspectRatio="none"><line x1="0" x2="300" y1="' + y(30) + '" y2="' + y(30) + '" stroke="#c9a227" stroke-dasharray="3 3" stroke-width="1"/>' +
    '<line x1="0" x2="300" y1="' + y(60) + '" y2="' + y(60) + '" stroke="#e07b00" stroke-dasharray="3 3" stroke-width="1"/>' +
    '<polyline fill="none" stroke="#17241f" stroke-width="1.6" points="' + pts + '"/></svg>';
}
function nodeCard(n) {
  const L = n.last, g = S.gateway.views[n.id];
  const hot = (v, th) => (v !== null && v !== undefined && v >= th ? "hot" : "");
  const sil = g && g.silent;
  const faults = n.faults.map((f) => '<span class="chip off">fault: ' + esc(f) + "</span>").join(" ") + n.degraded.map((f) => ' <span class="chip alert">degraded: ' + esc(f) + "</span>").join("");
  return '<div class="ncard l' + n.level + (n.alive ? "" : " dead") + '">' +
    '<div class="row"><span class="title">Node ' + n.id + '</span>' +
    (n.alive ? '<span class="chip ' + LVCLS[n.level] + '">' + LV[n.level] + '</span><span class="chip">' + MODE[n.mode] + ' mode</span>' : '<span class="chip off">DOWN</span>') +
    (sil ? '<span class="chip conf">silent at gateway</span>' : "") +
    (n.remote ? (n.connected ? '<span class="chip blue">on PC ' + esc(n.host || "?") + "</span>" : '<span class="chip conf">waiting for this node\'s PC</span>') : "") +
    '<span style="margin-left:auto"><span class="score num">' + n.score + '</span> <span style="color:var(--muted);font-size:12px">score</span></span></div>' +
    (n.alive ? '<div class="vals num"><span>Temp <b class="' + hot(L.dtemp, 4) + '">' + fmt(L.temp) + '°C</b></span><span>PM2.5 <b class="' + hot(L.dpm, 35) + '">' + fmt(L.pm25, 0) + '</b></span><span>CO <b class="' + hot(L.dco, 5) + '">' + (L.co === null ? "n/a" : fmt(L.co)) + ' ppm</b></span><span>Flame <b>' + (L.flame ? "yes" : "no") + '</b></span></div>' : "") +
    spark(n) +
    '<div class="row" style="font-size:12px;margin-top:4px">Battery <span class="bar ' + (n.low_batt ? "low" : "") + '"><i style="width:' + n.batt + '%"></i></span> <span class="num">' + fmt(n.batt, 0) + ' %</span>' +
    '<span class="num" title="Projected with no sun at the current consumption">' + (n.autonomy_days === null ? "" : "· " + n.autonomy_days + " days left") + '</span>' +
    '<span class="num">· duty ' + n.duty_pct.toFixed(2) + ' %</span><span class="num">· clock ' + (n.clock_offset >= 0 ? "+" : "") + n.clock_offset + ' s</span></div>' +
    (faults ? '<div style="margin-top:4px">' + faults + "</div>" : "") +
    '<div class="acts">' + (n.alive ? '<button class="sm danger" data-act="kill" data-node="' + n.id + '">Destroy node</button>' : '<button class="sm primary" data-act="revive" data-node="' + n.id + '">Swap in spare node</button>') +
    '<button class="sm ' + (n.faults.includes("co_fail") ? "on" : "") + '" data-act="fault" data-node="' + n.id + '" data-fault="co_fail">CO sensor fails</button>' +
    '<button class="sm ' + (n.faults.includes("co_stuck") ? "on" : "") + '" data-act="fault" data-node="' + n.id + '" data-fault="co_stuck">CO sensor stuck</button></div></div>';
}

/* ---------- gateway ---------- */
function incBox(inc, forGateway) {
  const cls = inc.state === "CONFIRMED" ? "conf" : inc.state === "CANDIDATE" ? "cand" : "";
  const chip = inc.state === "CONFIRMED" ? "conf" : inc.state === "CANDIDATE" ? "alert" : "off";
  const base = Math.max(0, ...Object.values(inc.members).map((m) => m.score));
  const nodes = Object.keys(inc.members).map((k) => "N" + k).join(", ");
  let h = '<div class="incbox ' + cls + '"><h3>' + inc.id + ' <span class="chip ' + chip + '">' + inc.state + '</span><span class="chip">opened ' + inc.clock_open + '</span></h3><dl class="kv">';
  h += "<dt>Origin</dt><dd>Node " + inc.origin + " reached Alert first</dd>";
  h += "<dt>Corroboration</dt><dd>" + Object.keys(inc.members).length + " node(s) reporting: " + (nodes || "none") + (inc.state === "CANDIDATE" ? " (needs " + S.gateway.params.quorum + ")" : "") + "</dd>";
  h += "<dt>Score</dt><dd class=num>" + inc.score + (inc.bonus ? " = " + base + " (node) + 20 (neighbour bonus, applied once)" : " (node " + base + ")") + "</dd>";
  if (inc.centroid) {
    h += "<dt>Centre of reporting nodes</dt><dd class=num>" + inc.centroid.latlon[0] + ", " + inc.centroid.latlon[1] + " ± " + inc.uncertainty_m + " m <span class='chip'>provisional</span></dd>";
    const d = inc.direction;
    if (d) {
      h += "<dt>Direction of spread</dt><dd><b>" + d.compass + " (" + d.bearing + "°)</b> <span class='chip alert'>provisional, " + esc(d.confidence) + "</span><br><span style='font-size:12px;color:var(--muted)'>wind says " + d.wind_bearing + "°, detection order says " + (d.detection_bearing === null ? "n/a" : d.detection_bearing + "°") + "</span></dd>";
    }
    h += "<dt>Village reached in</dt><dd class=num>" + (inc.village_eta_min === null ? "n/a" : "~" + inc.village_eta_min + " min") + " <span class='chip'>exploratory</span></dd>";
  }
  if (inc.confirm_source) h += "<dt>Confirmed by</dt><dd>" + esc(inc.confirm_source) + "</dd>";
  h += "</dl>";
  if (inc.silent && inc.silent.length) h += '<div class="warnnote">Silent node(s) ' + inc.silent.map((x) => "N" + x).join(", ") + " while neighbours are in alert: risk raised, node treated as possibly destroyed.</div>";
  if (inc.state === "CANDIDATE") h += '<div class="warnnote">Not confirmed. A single node can be dust, a barbecue or sunlight on the shield. The gateway waits for a neighbour or a human.</div>';
  if (forGateway && (inc.state === "CANDIDATE" || inc.state === "CONFIRMED" || inc.state === "CLEAR")) {
    h += '<div class="acts">' + (inc.state === "CANDIDATE" ? '<button class="sm primary" data-act="gwop" data-op="confirm" data-inc="' + inc.id + '">Confirm (operator at gateway)</button>' : "") +
      '<button class="sm" data-act="gwop" data-op="false_alarm" data-inc="' + inc.id + '">Mark false alarm</button>' +
      '<button class="sm" data-act="gwop" data-op="silence" data-inc="' + inc.id + '">Silence siren</button>' +
      '<button class="sm" data-act="gwop" data-op="close" data-inc="' + inc.id + '">Close</button></div>';
  }
  return h + "</div>";
}
function gatewayPanel() {
  const G = S.gateway;
  let h = '<div class="row" style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:8px">' +
    '<span class="chip ' + (G.board_alive ? "ok" : "conf") + '">Board ' + (G.board_alive ? "up" : "down") + "</span>" +
    '<span class="chip ' + (G.pi_alive ? "ok" : "conf") + '">Raspberry Pi ' + (G.pi_alive ? "up" : "down") + "</span>" +
    '<span><span class="siren ' + (G.siren ? "on" : "") + '"></span> Siren ' + (G.siren ? "ON" : "off") + "</span>" +
    (G.beacon ? '<span class="chip ' + (G.beacon === "red" ? "conf" : "alert") + '">' + G.beacon + " beacon</span>" : "") +
    '<span class="chip blue">' + G.queue + " event(s) in local queue</span></div>";
  if (G.siren) h += '<div style="font-size:12px;color:var(--muted);margin-bottom:6px">Siren reason: ' + esc(G.siren_reason) + "</div>";
  h += '<table style="width:100%;font-size:12.5px;border-collapse:collapse" class="num"><tr style="color:var(--muted);text-align:left"><th>Node</th><th>Level</th><th>Mode</th><th>Last report</th><th>Clock offset</th><th>RSSI</th></tr>';
  for (const n of S.nodes) {
    const v = G.views[n.id];
    h += "<tr><td>N" + n.id + "</td>" + (v ? "<td>" + LV[v.level] + " (" + v.score + ")</td><td>" + MODE[v.mode] + "</td><td>" + (v.silent ? '<span class="hot">silent ' : "") + mmss(v.age) + " ago" + (v.silent ? "</span>" : "") + "</td><td>" + v.offset + " s</td><td>" + v.rssi + " dBm</td>" : '<td colspan="5" style="color:var(--muted)">no report yet</td>') + "</tr>";
  }
  h += "</table>";
  if (G.incident) h += incBox(G.incident, true);
  else {
    const last = G.closed[G.closed.length - 1];
    h += '<div class="incbox"><b>No active incident.</b>' + (last ? ' <span style="color:var(--muted)">Last: ' + last.id + " " + last.state + ".</span>" : "") + "</div>";
  }
  if (G.outbox.length) {
    h += '<h3 style="font-size:14px;margin:10px 0 2px">Messages (SMS now, Telegram only with Internet)</h3>';
    for (const m of G.outbox.slice(-4)) {
      h += '<details class="sms"><summary><b>' + NAMES[m.to] + '</b> <span class="chip ' + (m.status === "delivered" ? "ok" : "alert") + '">' + esc(m.status) + "</span>" + (m.latency !== null ? ' <span class="num" style="color:var(--muted)">' + Math.round(m.latency) + " s after confirmation</span>" : "") +
        '</summary><div class="txt">' + esc(m.fr) + '</div><div class="txt ar" lang="ar">' + esc(m.ar) + "</div></details>";
    }
  }
  const R = G.rejected;
  h += '<div style="font-size:12px;color:var(--muted);margin-top:8px">Rejected frames: ' + R["bad MAC"] + " bad MAC, " + R.replay + " replay, " + R.stale + " stale clock. Duplicates ignored: " + S.metrics.duplicates_gw + ".</div>";
  return h;
}

/* ---------- central ---------- */
function centralPanel() {
  const C = S.central;
  let h = '<div style="display:flex;gap:8px;flex-wrap:wrap;margin-bottom:8px"><span class="chip ' + (C.online ? "ok" : "conf") + '">' + (C.online ? "Online" : "Unreachable") + '</span><span class="chip">' + C.events_total + ' events stored</span><span class="chip">' + S.metrics.duplicates_central + ' duplicates dropped</span>' +
    (C.last_event_age !== null ? '<span class="chip">last event ' + mmss(C.last_event_age) + " ago</span>" : "") + "</div>";
  if (!C.incidents.length) h += '<div class="incbox"><b>No incident recorded.</b></div>';
  for (const i of C.incidents.slice().reverse().slice(0, 3)) {
    const a = i.auto || {};
    h += '<div class="incbox"><h3>' + i.id + ' <span class="chip ' + (a.state === "CONFIRMED" ? "conf" : a.state === "CANDIDATE" ? "alert" : "off") + '">automatic: ' + esc(a.state || "?") + '</span><span class="chip blue">operator: ' + esc(i.status) + "</span></h3>" +
      '<div style="font-size:12.5px;color:var(--muted)">The automatic level and the human decision are stored separately. Score ' + (a.score ?? "n/a") + (a.direction ? ", provisional direction " + a.direction.compass : "") + ".</div>" +
      '<div class="acts"><button class="sm" data-act="cenop" data-op="ack" data-inc="' + i.id + '">Acknowledge</button><button class="sm primary" data-act="cenop" data-op="confirm" data-inc="' + i.id + '">Confirm</button><button class="sm" data-act="cenop" data-op="false_alarm" data-inc="' + i.id + '">False alarm</button><button class="sm" data-act="cenop" data-op="close" data-inc="' + i.id + '">Close</button></div></div>';
  }
  h += '<h3 style="font-size:14px;margin:10px 0 3px">Audit trail</h3><div class="audit">' + (C.audit.length ? C.audit.slice().reverse().slice(0, 14).map((a) => "<div>" + a.clock + " " + esc(a.text) + "</div>").join("") : "<div>nothing yet</div>") + "</div>";
  if (C.labels.length) h += '<div style="font-size:12px;color:var(--muted);margin-top:6px">Labels saved for retraining (data/labels.csv): ' + C.labels.map((l) => l.incident + "=" + l.label).join(", ") + "</div>";
  return h;
}

/* ---------- KPIs against the report's own targets (section 1.3) ---------- */
function kpiPanel() {
  const G = S.gateway, M = S.metrics;
  const inc = G.incident || G.closed[G.closed.length - 1];
  const k = [];
  const add = (v, t, ok) => k.push('<div class="kpi ' + (ok === null ? "na" : ok ? "pass" : "fail") + '"><div class="v num">' + v + '</div><div class="t">' + t + "</div></div>");
  const d1 = inc && lastFireT0 !== null && inc.t_open >= lastFireT0 ? inc.t_open - lastFireT0 : null;
  add(d1 === null ? "n/a" : mmss(d1), "Ignition to Alert (target 5 min)", d1 === null ? null : d1 <= 300);
  const d2 = inc && inc.t_confirm && lastFireT0 !== null ? inc.t_confirm - lastFireT0 : null;
  add(d2 === null ? "n/a" : mmss(d2), "Ignition to Confirmed", null);
  const sms = G.outbox.filter((m) => m.latency !== null).map((m) => m.latency);
  add(sms.length ? mmss(Math.max(...sms)) : "n/a", "Confirmed to last SMS (target 60 s where 2G exists)", sms.length ? Math.max(...sms) <= 60 : null);
  const lat = M.set_mode_latency;
  add(lat.length ? Math.max(...lat).toFixed(1) + " s" : "n/a", "Neighbour wake-up, worst measured (target 30 s)", lat.length ? Math.max(...lat) <= 30 : null);
  const duty = Math.max(...S.nodes.map((n) => n.duty_pct));
  add(duty.toFixed(2) + " %", "Highest node duty cycle (limit 1 %)", duty <= 1);
  const lost = M.lost_collision + M.lost_fading;
  add(M.uplinks ? (100 * lost / M.uplinks).toFixed(1) + " %" : "n/a", "Uplinks lost (" + lost + " of " + M.uplinks + ")", null);
  const au = S.nodes.map((n) => n.autonomy_days).filter((x) => x !== null);
  add(au.length ? Math.min(...au).toFixed(1) + " days" : "n/a", "Shortest node autonomy, no sun (target 7 days in Normal mode)", null);
  add(M.rejected_packets, "Forged or replayed frames rejected", null);
  return k.join("");
}

/* ---------- log ---------- */
let lastLogId = 0;
function renderLog() {
  const last = S.log.length ? S.log[S.log.length - 1].id : 0;
  if (last === lastLogId && S.log.length === cache.logn) return;
  lastLogId = last; cache.logn = S.log.length;
  $("#log").innerHTML = S.log.slice().reverse().map((e) => '<div class="s-' + e.src + " l-" + e.lvl + '"><span class="src">' + e.clock + " " + e.src + "</span> " + esc(e.text) + "</div>").join("");
}

/* ---------- map ---------- */
const cv = $("#map"), ctx = cv.getContext("2d");
const PAD = 34;
const geo = { w: 600, h: 500 };
const sc = () => Math.min((cv.width - 2 * PAD) / geo.w, (cv.height - 2 * PAD) / geo.h);
const X = (x) => PAD + x * sc();
const Y = (y) => cv.height - PAD - y * sc();
cv.addEventListener("click", (e) => {
  if (!armed) return;
  const r = cv.getBoundingClientRect();
  const px = ((e.clientX - r.left) / r.width) * cv.width, py = ((e.clientY - r.top) / r.height) * cv.height;
  const x = Math.max(0, Math.min(geo.w, (px - PAD) / sc())), y = Math.max(0, Math.min(geo.h, (cv.height - PAD - py) / sc()));
  post("ignite", { x: Math.round(x), y: Math.round(y) });
  armed = false; updateArm();
});
function rng(seed) { let s = seed; return () => ((s = (s * 1664525 + 1013904223) % 4294967296) / 4294967296); }
const trees = (() => { const r = rng(11); const a = []; for (let i = 0; i < 520; i++) a.push([r() * 600, r() * 500, 2.5 + r() * 3.5, r()]); return a; })();

function drawBackground() {
  ctx.fillStyle = "#e4eadf"; ctx.fillRect(0, 0, cv.width, cv.height);
  ctx.strokeStyle = "rgba(90,115,100,.20)"; ctx.lineWidth = 1;
  for (let k = 0; k < 11; k++) {
    ctx.beginPath();
    for (let x = 0; x <= 600; x += 12) {
      const y = 40 + k * 44 + 26 * Math.sin(x / 90 + k * 0.9) + 14 * Math.sin(x / 37 + k);
      x === 0 ? ctx.moveTo(X(x), Y(y)) : ctx.lineTo(X(x), Y(y));
    }
    ctx.stroke();
  }
  // cleared fields around the village (south-east), forest elsewhere
  ctx.fillStyle = "rgba(236,232,200,.85)";
  ctx.beginPath(); ctx.ellipse(X(500), Y(70), 150 * sc(), 110 * sc(), -0.3, 0, 7); ctx.fill();
  for (const [x, y, r, v] of trees) {
    if (Math.hypot(x - 500, (y - 70) * 1.3) < 105) continue;
    ctx.fillStyle = v > 0.5 ? "rgba(46,94,78,.38)" : "rgba(60,120,86,.30)";
    ctx.beginPath(); ctx.arc(X(x), Y(y), r * sc() * 0.9, 0, 7); ctx.fill();
  }
}
function arrow(x0, y0, x1, y1, color, w) {
  ctx.strokeStyle = color; ctx.fillStyle = color; ctx.lineWidth = w; ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
  const a = Math.atan2(y1 - y0, x1 - x0);
  ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x1 - 12 * Math.cos(a - 0.4), y1 - 12 * Math.sin(a - 0.4)); ctx.lineTo(x1 - 12 * Math.cos(a + 0.4), y1 - 12 * Math.sin(a + 0.4)); ctx.closePath(); ctx.fill();
}
const bvec = (deg) => [Math.sin((deg * Math.PI) / 180), Math.cos((deg * Math.PI) / 180)];
function label(t, x, y, o = {}) {
  ctx.font = (o.bold ? "600 " : "") + (o.size || 15) + "px system-ui, sans-serif"; ctx.textAlign = o.align || "center";
  ctx.lineWidth = 4; ctx.strokeStyle = "rgba(228,234,223,.95)"; ctx.strokeText(t, x, y);
  ctx.fillStyle = o.color || "#17241f"; ctx.fillText(t, x, y);
}

function drawMap(now) {
  if (!S) return requestAnimationFrame(drawMap);
  geo.w = S.geometry.w; geo.h = S.geometry.h;
  drawBackground();
  const G = S.gateway, W = S.world, s = sc();
  // exploratory risk overlay
  if (G.risk) {
    const c = G.risk.cell;
    for (const [cx, cy, eta] of G.risk.cells) {
      ctx.fillStyle = eta < 10 ? "rgba(198,40,40,.34)" : eta < 30 ? "rgba(224,123,0,.28)" : eta < 60 ? "rgba(201,162,39,.22)" : "rgba(201,162,39,.09)";
      ctx.fillRect(X(cx * c), Y((cy + 1) * c), c * s + 0.6, c * s + 0.6);
    }
  }
  // smoke plume
  const wv = bvec((W.wind_from + 180) % 360);
  for (const f of W.fires) {
    for (let k = 1; k <= 9; k++) {
      const d = k * 26 * (0.6 + f.intensity * 0.3), r = (9 + k * 7) * (0.5 + f.intensity * 0.25);
      ctx.fillStyle = "rgba(70,75,72," + Math.max(0.03, 0.2 - k * 0.018) * Math.min(1, f.intensity + 0.3) + ")";
      ctx.beginPath(); ctx.arc(X(f.x + wv[0] * d), Y(f.y + wv[1] * d), r * s, 0, 7); ctx.fill();
    }
  }
  // links between neighbours and to the gateway
  const N = Object.fromEntries(S.nodes.map((n) => [n.id, n]));
  ctx.setLineDash([6, 6]); ctx.lineWidth = 1.5; ctx.strokeStyle = "rgba(46,94,78,.55)";
  for (const [a, list] of Object.entries(G.neighbours)) for (const b of list) if (+a < b) {
    ctx.beginPath(); ctx.moveTo(X(N[a].x), Y(N[a].y)); ctx.lineTo(X(N[b].x), Y(N[b].y)); ctx.stroke();
    const d = Math.round(Math.hypot(N[a].x - N[b].x, N[a].y - N[b].y));
    label(d + " m", (X(N[a].x) + X(N[b].x)) / 2, (Y(N[a].y) + Y(N[b].y)) / 2 - 5, { size: 12, color: "#4b5d54" });
  }
  ctx.setLineDash([2, 6]); ctx.strokeStyle = "rgba(37,99,235,.30)";
  const gw = S.geometry.gateway;
  for (const n of S.nodes) { ctx.beginPath(); ctx.moveTo(X(n.x), Y(n.y)); ctx.lineTo(X(gw[0]), Y(gw[1])); ctx.stroke(); }
  ctx.setLineDash([]);
  // village
  const v = S.geometry.village;
  ctx.fillStyle = "#8b6f5a";
  [[-26, 14], [-8, 20], [12, 12], [26, 24], [-18, -6], [6, -2], [24, -4]].forEach(([dx, dy]) => { ctx.fillRect(X(v[0] + dx) - 7, Y(v[1] + dy) - 6, 14, 12); });
  label(S.geometry.village_name, X(v[0]) - 10, Y(v[1] + 42), { size: 13, color: "#5a4636", bold: true });
  // gateway
  const gx = X(gw[0]), gy = Y(gw[1]);
  if (G.siren) { const ph = (now / 600) % 1; ctx.strokeStyle = "rgba(198,40,40," + (1 - ph) + ")"; ctx.lineWidth = 3; ctx.beginPath(); ctx.arc(gx, gy, 18 + ph * 46, 0, 7); ctx.stroke(); }
  ctx.fillStyle = G.board_alive ? "#17241f" : "#8a948e"; ctx.fillRect(gx - 12, gy - 12, 24, 24);
  ctx.fillStyle = G.beacon === "red" ? "#c62828" : G.beacon === "amber" ? "#e07b00" : "#f6f8f3"; ctx.beginPath(); ctx.arc(gx, gy, 5, 0, 7); ctx.fill();
  label("Gateway", gx, gy + 30, { bold: true });
  // incident estimate
  const inc = G.incident;
  if (inc && inc.centroid) {
    const cx = X(inc.centroid.x), cy = Y(inc.centroid.y);
    ctx.strokeStyle = "#c62828"; ctx.lineWidth = 2; ctx.setLineDash([5, 4]); ctx.beginPath(); ctx.arc(cx, cy, inc.uncertainty_m * s, 0, 7); ctx.stroke(); ctx.setLineDash([]);
    ctx.beginPath(); ctx.moveTo(cx - 9, cy); ctx.lineTo(cx + 9, cy); ctx.moveTo(cx, cy - 9); ctx.lineTo(cx, cy + 9); ctx.stroke();
    if (inc.direction) { const dv = bvec(inc.direction.bearing); arrow(cx, cy, cx + dv[0] * 90, cy - dv[1] * 90, "#c62828", 3.5); label("provisional direction " + inc.direction.compass, cx + dv[0] * 90, cy - dv[1] * 90 - 10, { size: 13, color: "#8f1d1d", bold: true }); }
    label("centre of reporting nodes ± " + inc.uncertainty_m + " m", cx, cy + inc.uncertainty_m * s + 17, { size: 12, color: "#8f1d1d" });
  }
  // fire
  for (const f of W.fires) {
    const r = (7 + 7 * f.intensity) * s * 0.7;
    for (let k = 0; k < 5; k++) {
      const j = Math.sin(now / 130 + k * 2.1) * 3;
      ctx.fillStyle = ["rgba(198,40,40,.7)", "rgba(224,123,0,.75)", "rgba(240,180,30,.8)", "rgba(255,230,120,.85)", "rgba(255,250,210,.9)"][k];
      ctx.beginPath(); ctx.arc(X(f.x) + j * (k % 2 ? 1 : -1), Y(f.y) - k * 2.5, Math.max(2, r * (1 - k * 0.17)), 0, 7); ctx.fill();
    }
    label("fire", X(f.x), Y(f.y) + r + 16, { size: 12, color: "#8f1d1d", bold: true });
  }
  // false-alarm sources
  for (const so of W.sources) { const n = N[so.node]; label(so.kind, X(n.x) + 30, Y(n.y) - 22, { size: 12, color: "#8a4a00", bold: true }); }
  // nodes
  for (const n of S.nodes) {
    const x = X(n.x), y = Y(n.y), view = G.views[n.id], sil = view && view.silent;
    if (n.alive && n.level > 0) { const ph = (now / 900 + n.id) % 1; ctx.strokeStyle = LVCOL[n.level] + "aa"; ctx.lineWidth = 2; ctx.beginPath(); ctx.arc(x, y, 16 + ph * 24, 0, 7); ctx.stroke(); }
    ctx.fillStyle = n.alive ? LVCOL[n.level] : "#8a948e"; ctx.strokeStyle = "#17241f"; ctx.lineWidth = n.mode === 2 ? 5 : n.mode === 1 ? 3 : 1.5;
    if (sil) ctx.setLineDash([4, 3]);
    ctx.beginPath(); ctx.arc(x, y, 15, 0, 7); ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = "#fff"; ctx.font = "600 14px system-ui"; ctx.textAlign = "center"; ctx.fillText(n.alive ? "N" + n.id : "×", x, y + 5);
    label(n.alive ? "score " + n.score : "down", x, y + 33, { size: 12 });
    if (n.degraded.length) label("sensor degraded", x, y + 48, { size: 11, color: "#8a4a00" });
  }
  // radio pulses
  const pos = (k) => k === "GW" ? [gx, gy] : k === "ATK" ? [X(60), Y(40)] : [X(N[+k.slice(1)].x), Y(N[+k.slice(1)].y)];
  for (let i = anim.length - 1; i >= 0; i--) {
    const p = anim[i], t = (now - p.t0) / 1300;
    if (t > 1) { anim.splice(i, 1); continue; }
    if (p.kind === "siren") continue;
    const a = pos(p.src), b = pos(p.dst);
    const col = p.label === "attack" ? "#7a1fa2" : p.kind === "down" ? "#0f766e" : p.label === "alert" ? "#c62828" : "#2563eb";
    if (p.label === "attack") label("attacker", a[0], a[1] + 22, { size: 12, color: col, bold: true });
    ctx.strokeStyle = col; ctx.globalAlpha = 1 - t; ctx.lineWidth = p.label === "alert" ? 3 : 2; ctx.beginPath(); ctx.moveTo(a[0], a[1]); ctx.lineTo(b[0], b[1]); ctx.stroke();
    ctx.fillStyle = col; ctx.beginPath(); ctx.arc(a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, p.label === "alert" ? 7 : 5, 0, 7); ctx.fill(); ctx.globalAlpha = 1;
  }
  // wind and scale
  const wf = W.wind_from, wd = bvec((wf + 180) % 360), ox = 70, oy = 70;
  ctx.fillStyle = "rgba(246,248,243,.9)"; ctx.fillRect(14, 14, 190, 100);
  arrow(ox, oy + 6, ox + wd[0] * 46, oy + 6 - wd[1] * 46, "#17241f", 3);
  label("Wind " + W.wind_speed.toFixed(1) + " m/s", 108, 36, { size: 13, align: "left", bold: true });
  label("from " + ["N", "NE", "E", "SE", "S", "SW", "W", "NW"][Math.round(wf / 45) % 8] + " (" + Math.round(wf) + "°)", 108, 56, { size: 13, align: "left" });
  label(S.clock.slice(0, 5) + (W.cloudy ? " cloudy" : ""), 108, 76, { size: 13, align: "left", color: "#5d6c64" });
  ctx.fillStyle = "#17241f"; ctx.fillRect(X(20), cv.height - 18, 100 * s, 4); label("100 m", X(20) + 50 * s, cv.height - 24, { size: 12 });
  if (G.risk) { label("Exploratory risk map: time for fire to reach each cell", cv.width - 20, cv.height - 40, { size: 12, align: "right", color: "#8f1d1d" });
    [["< 10 min", "rgba(198,40,40,.5)"], ["< 30 min", "rgba(224,123,0,.5)"], ["< 60 min", "rgba(201,162,39,.5)"]].forEach(([t, c], i) => { ctx.fillStyle = c; ctx.fillRect(cv.width - 330 + i * 105, cv.height - 30, 14, 14); label(t, cv.width - 312 + i * 105, cv.height - 18, { size: 12, align: "left" }); }); }
  requestAnimationFrame(drawMap);
}
requestAnimationFrame(drawMap);
poll();
