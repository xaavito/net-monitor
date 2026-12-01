const REFRESH_MS = 30000;
const STATE_LABELS = {
  ok: "Online", degraded: "Degraded", dns_down: "DNS down", internet_down: "Internet down",
  lan_down: "Router unreachable", no_data: "No data", stale: "Monitor not reporting",
  modem_reboot: "Modem reboot",
};

const LAMPS = { ok: "green", degraded: "yellow", dns_down: "yellow", internet_down: "red", lan_down: "red", stale: "red" };
const LAMP_TOKENS = { red: "--critical", yellow: "--warning", green: "--good" };
const HEADLINES = {
  ok: "Everything works", degraded: "Internet works, but poorly", dns_down: "Internet works, DNS doesn't",
  internet_down: "No internet", lan_down: "Router unreachable", no_data: "No data yet",
  stale: "The monitor stopped reporting",
};

let hours = Number(new URLSearchParams(location.search).get("hours") || localStorageGet("hours") || 24);
const charts = {};

function localStorageGet(key) { try { return localStorage.getItem(key); } catch { return null; } }
function localStorageSet(key, value) { try { localStorage.setItem(key, value); } catch { } }

const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const fmt = (v, digits = 0) => (v == null ? "–" : Number(v).toFixed(digits));
const time = (ts) => new Date(ts * 1000).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

function duration(seconds) {
  if (seconds < 90) return `${Math.round(seconds)}s`;
  if (seconds < 5400) return `${Math.round(seconds / 60)}m`;
  return `${(seconds / 3600).toFixed(1)}h`;
}

async function api(path) {
  const res = await fetch(path);
  if (!res.ok) throw new Error(`${path}: ${res.status}`);
  return res.json();
}

const seriesColor = (index) => css(`--series-${(index % 5) + 1}`);
const LOCAL = ["Gateway", "Modem"];

// Gateway and modem first so they keep their slots; the rest are sorted so colors stay stable
function orderTargets(targets) {
  const rank = (t) => (LOCAL.includes(t) ? LOCAL.indexOf(t) : LOCAL.length);
  return [...targets].sort((a, b) => rank(a) - rank(b) || a.localeCompare(b));
}

function drawChart(id, x, seriesList, { min = 0, max } = {}) {
  const el = document.getElementById(id);
  charts[id]?.destroy();
  delete charts[id];
  if (!x.length) {
    el.innerHTML = '<div class="empty">No data in this range yet</div>';
    return;
  }
  el.innerHTML = "";
  const axis = { stroke: css("--muted"), grid: { stroke: css("--grid"), width: 1 }, ticks: { stroke: css("--axis"), width: 1 } };
  const opts = {
    width: el.clientWidth,
    height: 220,
    cursor: { points: { size: 8 } },
    scales: { x: { time: true, range: () => [Date.now() / 1000 - hours * 3600, Date.now() / 1000] }, y: { range: (u, lo, hi) => [min, max ?? Math.max(hi * 1.1, 1)] } },
    axes: [axis, { ...axis, size: 48 }],
    series: [{}, ...seriesList.map((s) => ({
      label: s.label, stroke: s.color, width: 2, spanGaps: false,
      points: { show: s.points ?? false, size: 8, fill: s.color },
      value: (u, v) => (v == null ? "–" : v.toFixed(1)),
    }))],
  };
  charts[id] = new uPlot(opts, [x, ...seriesList.map((s) => s.data)], el);
}

function drawTargets(id, data, metric, options) {
  const targets = orderTargets(data.targets);
  drawChart(id, data.x, targets.map((t, i) => ({ label: t, color: seriesColor(i), data: data[metric][t] })), options);
}

async function loadCharts() {
  const [ping, dns, http, speed] = await Promise.all([
    api(`/api/series?kind=ping&hours=${hours}`),
    api(`/api/series?kind=dns&hours=${hours}`),
    api(`/api/series?kind=http&hours=${hours}`),
    api(`/api/speedtests?hours=${hours}`),
  ]);
  drawTargets("c-ping-latency", ping, "latency");
  drawTargets("c-ping-loss", ping, "loss", { max: 100 });
  drawTargets("c-dns", dns, "latency");
  drawTargets("c-http", http, "latency");
  const ok = speed.filter((s) => s.ok);
  drawChart("c-speed", ok.map((s) => s.ts), [
    { label: "Download", color: css("--series-1"), data: ok.map((s) => s.down_mbps), points: true },
    { label: "Upload", color: css("--series-2"), data: ok.map((s) => s.up_mbps), points: true },
  ]);
  const loaded = ok.filter((s) => s.idle_ms != null);
  drawChart("c-loaded", loaded.map((s) => s.ts), [
    { label: "Idle", color: css("--series-3"), data: loaded.map((s) => s.idle_ms), points: true },
    { label: "During download", color: css("--series-1"), data: loaded.map((s) => s.down_loaded_ms), points: true },
    { label: "During upload", color: css("--series-2"), data: loaded.map((s) => s.up_loaded_ms), points: true },
  ]);
}

const median = (values) => values.sort((a, b) => a - b)[Math.floor(values.length / 2)];

function evaluateLayer(name, list, thresholds) {
  if (!list.length) return { level: "unknown", detail: "not checked" };
  const up = list.filter((x) => x.ok);
  if (!up.length) return { level: "bad", detail: list.length > 1 ? "all failing" : "down" };
  const failing = list.filter((x) => !x.ok).map((x) => x.target);
  if (failing.length) return { level: "warn", detail: `${failing.join(", ")} failing` };
  const losses = list.map((x) => x.loss_pct).filter((v) => v != null);
  const loss = losses.length ? losses.reduce((a, b) => a + b, 0) / losses.length : 0;
  if (loss >= thresholds.degraded_loss_pct) return { level: "warn", detail: `${fmt(loss)}% loss` };
  const latency = median(up.map((x) => x.latency_ms));
  // HTTP includes the TLS handshake, so only pings are held to the latency threshold
  if (name === "Internet" && latency >= thresholds.degraded_latency_ms) return { level: "warn", detail: `${fmt(latency)} ms` };
  if (["Router", "Modem"].includes(name) && latency >= thresholds.degraded_lan_latency_ms) return { level: "warn", detail: `${fmt(latency)} ms` };
  return { level: "good", detail: `${fmt(latency, latency < 10 ? 1 : 0)} ms` };
}

const IODA_SOURCES = { bgp: "BGP", "ping-slash24": "active probing", "merit-nt": "darknet traffic", gtr: "Google traffic" };

function evaluateIsp(isp) {
  if (isp.level === "unknown") return { level: "unknown", detail: isp.error ? "IODA unreachable" : "checking…" };
  if (isp.level === "normal") return { level: "good", detail: "no outage reported" };
  const since = Math.min(...isp.outages.map((o) => o.start));
  const sources = isp.outages.map((o) => IODA_SOURCES[o.datasource] ?? o.datasource).join(", ");
  return { level: isp.level === "critical" ? "bad" : "warn", detail: `outage since ${time(since)} (${sources})` };
}

const popLabel = (code, name) => (name ? `${name.split(",")[0]} (${code})` : code);

function noticeText(n) {
  if (n.kind === "maintenance") return `${n.name} maintenance${n.until ? ` until ${time(Date.parse(n.until) / 1000)}` : ""}`;
  if (n.kind === "component") return `${n.name}: ${n.status.replace("_", " ")}`;
  return `${n.name} (${n.status})`;
}

function evaluateProvider(p) {
  if (!p.notices.length && p.error && !p.colo) return { level: "unknown", detail: "status page unreachable" };
  const rerouted = p.colo && p.usual && p.colo !== p.usual;
  const via = p.colo ? `via ${popLabel(p.colo, p.colo_name)}${rerouted ? `, usually ${popLabel(p.usual, p.usual_name)}` : ""}` : "";
  const serious = p.notices.some((n) => n.kind === "incident" && ["major", "critical"].includes(n.impact));
  const level = serious ? "bad" : p.notices.length || rerouted ? "warn" : "good";
  const notes = p.notices.length ? p.notices.map(noticeText) : ["nothing reported"];
  return { level, detail: [via, ...notes].filter(Boolean).join(" · ") };
}

// Status-page notices that were up around an incident
function providerBadges(list) {
  return (list ?? []).map((p) => {
    const parts = [
      p.rerouted.length ? `via ${p.rerouted.join(", ")} instead of ${p.usual}` : "",
      ...p.notices.map((n) => (n.kind === "component" ? `${n.name}: ${n.status.replace("_", " ")}` : n.name)),
    ].filter(Boolean);
    return `<span class="badge">${escape(p.name)}: ${escape(parts.join(" · "))}</span> `;
  }).join("");
}

function renderOverview(state, s) {
  const lamp = LAMPS[state];
  document.querySelectorAll("#light .lamp").forEach((el) => el.classList.toggle("on", el.classList.contains(lamp)));
  document.getElementById("light").setAttribute("aria-label", STATE_LABELS[state] ?? state);
  document.getElementById("headline").textContent = HEADLINES[state] ?? STATE_LABELS[state] ?? state;
  const ispDown = s?.isp && ["warning", "critical"].includes(s.isp.level);
  const reason = s?.cycle?.during_speedtest ? "speedtest running" : (s?.cycle?.reason ?? "");
  const noticed = (s?.providers ?? []).filter((p) => p.notices.length || (p.colo && p.usual && p.colo !== p.usual));
  document.getElementById("reason").textContent = state === "ok" ? reason : [
    reason,
    ...(ispDown ? [`${s.isp.name} has an outage too`] : []),
    ...noticed.map((p) => (p.notices.length ? `${p.name}: ${p.notices[0].name}` : `${p.name} via ${p.colo} instead of ${p.usual}`)),
  ].filter(Boolean).join(" · ");
  document.title = state === "ok" ? "Net Monitor" : `${STATE_LABELS[state] ?? state} · Net Monitor`;
  setFavicon(lamp);

  const samples = s?.samples ?? [];
  const pings = samples.filter((x) => x.kind === "ping");
  const layers = [
    ["Router", pings.filter((x) => x.target === "Gateway")],
    ...(pings.some((x) => x.target === "Modem") ? [["Modem", pings.filter((x) => x.target === "Modem")]] : []),
    ["Internet", pings.filter((x) => !LOCAL.includes(x.target))],
    ["DNS", samples.filter((x) => x.kind === "dns")],
    ["Web", samples.filter((x) => x.kind === "http")],
  ];
  const list = document.getElementById("layers");
  list.classList.toggle("stale", state === "stale");
  const lights = layers.map(([name, items]) => [name, evaluateLayer(name, items, s.thresholds)]);
  if (s?.isp) {
    const isp = evaluateIsp(s.isp);
    lights.push(["ISP", { ...isp, detail: `${s.isp.name} · ${isp.detail}` }]);
  }
  for (const p of s?.providers ?? []) lights.push([p.name, evaluateProvider(p)]);
  list.innerHTML = lights.map(([name, { level, detail }]) =>
    `<li class="layer l-${level}"><span class="dot"></span><span class="name">${escape(name)}</span><span class="muted">${escape(detail)}</span></li>`,
  ).join("");
}

function setFavicon(lamp) {
  const fill = (name) => (name === lamp ? css(LAMP_TOKENS[name]) : "#4a4a46");
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">
    <rect x="8" y="1" width="16" height="30" rx="5" fill="#262624"/>
    <circle cx="16" cy="7.5" r="4.5" fill="${fill("red")}"/>
    <circle cx="16" cy="16" r="4.5" fill="${fill("yellow")}"/>
    <circle cx="16" cy="24.5" r="4.5" fill="${fill("green")}"/></svg>`;
  document.getElementById("favicon").href = `data:image/svg+xml,${encodeURIComponent(svg)}`;
}

async function loadStatus() {
  const s = await api("/api/status");
  const stateEl = document.getElementById("state");
  let state = s.cycle?.state ?? "no_data";
  if (s.cycle && s.now - s.cycle.ts > 180) state = "stale";
  stateEl.className = `state s-${state}`;
  stateEl.textContent = STATE_LABELS[state] ?? state;
  stateEl.title = s.cycle?.reason ?? "";
  document.getElementById("updated").textContent = s.cycle ? `checked ${time(s.cycle.ts)}` : "";
  if (s.isp) ispName = s.isp.name;
  renderOverview(state, s);

  const pings = s.samples.filter((x) => x.kind === "ping");
  const gw = pings.find((x) => x.target === "Gateway");
  const ext = pings.filter((x) => !LOCAL.includes(x.target) && x.ok).map((x) => x.latency_ms).sort((a, b) => a - b);
  document.getElementById("t-uptime").textContent = s.uptime_24h == null ? "–" : `${s.uptime_24h.toFixed(2)}%`;
  document.getElementById("t-gateway").textContent = gw?.ok ? `${fmt(gw.latency_ms, 1)} ms` : gw ? "down" : "–";
  document.getElementById("t-internet").textContent = ext.length ? `${fmt(ext[Math.floor(ext.length / 2)])} ms` : "down";
  document.getElementById("t-internet-sub").textContent = "median across ping targets";
  document.getElementById("t-speed").textContent = s.speedtest ? `${fmt(s.speedtest.down_mbps)} ↓ ${fmt(s.speedtest.up_mbps)} ↑` : "–";
  document.getElementById("t-speed-sub").textContent = s.speedtest ? `Mbps · ${time(s.speedtest.ts)}` : "";

  const rebootBtn = document.getElementById("modem-reboot-btn");
  rebootBtn.hidden = !s.modem_reboot;
  lastStatus = s;

  const btn = document.getElementById("speedtest-btn");
  btn.disabled = s.speedtest_running;
  btn.textContent = s.speedtest_running ? "Speedtest running…" : "Run speedtest";

  document.getElementById("latest").innerHTML = s.samples.map((x) => `
    <tr>
      <td>${x.kind.toUpperCase()}</td>
      <td>${escape(x.target)} <span class="muted">${escape(x.detail ?? "")}</span></td>
      <td class="num">${fmt(x.latency_ms, 1)}</td>
      <td class="num">${x.loss_pct == null ? "" : fmt(x.loss_pct) + "%"}</td>
      <td class="${x.ok ? "" : "fail"}">${x.ok ? "✓ ok" : "✕ fail"}</td>
    </tr>`).join("");
}

let ispName = "ISP";
let lastStatus = null;
// The server only accepts actions carrying this header, which other sites can't send
const ACTION_HEADERS = { "Content-Type": "application/json", "X-Requested-By": "netmon" };

const MAX_INCIDENT_ROWS = 200;
let incidentRows = [];

// Local midnight of a yyyy-mm-dd input, in epoch seconds
const dayStart = (value) => new Date(`${value}T00:00:00`).getTime() / 1000;
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

// A range picker: the charts' range, the last N days, or between two dates. Returns a query-string builder.
function rangeFilter(id, label, onChange) {
  const el = document.getElementById(id);
  el.innerHTML = `
    <select aria-label="${label} range">
      <option value="charts">Same range as charts</option>
      <option value="days">Last days</option>
      <option value="dates">Between dates</option>
    </select>
    <input type="number" min="1" max="365" aria-label="Days" hidden>
    <span hidden><input type="date" aria-label="From"> – <input type="date" aria-label="To"></span>`;
  const mode = el.querySelector("select");
  const days = el.querySelector("input[type=number]");
  const dates = el.querySelector("span");
  const [from, to] = dates.querySelectorAll("input");
  const today = new Date();
  to.value = to.max = from.max = isoDay(today);
  from.value = isoDay(new Date(today.getTime() - 7 * 86400000));
  mode.value = localStorageGet(`${id}-mode`) || "charts";
  days.value = localStorageGet(`${id}-days`) || 7;
  const sync = () => { days.hidden = mode.value !== "days"; dates.hidden = mode.value !== "dates"; };
  sync();
  mode.addEventListener("change", () => { localStorageSet(`${id}-mode`, mode.value); sync(); onChange(); });
  days.addEventListener("change", () => { localStorageSet(`${id}-days`, days.value); onChange(); });
  from.addEventListener("change", onChange);
  to.addEventListener("change", onChange);
  return () => {
    if (mode.value === "days") return `hours=${Math.max(1, Number(days.value) || 1) * 24}`;
    if (mode.value === "dates" && from.value && to.value) return `from=${dayStart(from.value)}&to=${dayStart(to.value) + 86400}`;
    return `hours=${hours}`;
  };
}

async function loadIncidents() {
  const list = await api(`/api/incidents?${incidentsQuery()}`);
  incidentRows = list.slice(0, MAX_INCIDENT_ROWS);
  document.getElementById("inc-count").textContent = list.length > MAX_INCIDENT_ROWS
    ? `${list.length} incidents, showing the latest ${MAX_INCIDENT_ROWS}` : list.length ? `${list.length} incidents` : "";
  document.getElementById("incidents").innerHTML = incidentRows.length
    ? incidentRows.map((i, n) => `
      <tr>
        <td>${time(i.start)}</td>
        <td>${duration(i.duration)}</td>
        <td><span class="state s-${i.state}">${STATE_LABELS[i.state] ?? i.state}</span></td>
        <td class="muted">${i.isp_outage ? `<span class="badge">${escape(ispName)} outage too</span> ` : ""}${providerBadges(i.providers)}${i.reasons.map(escape).join("<br>")}${impact(i.impact)}${before(i.before)}</td>
        <td><button class="remove" data-row="${n}" title="Delete this incident" aria-label="Delete this incident">✕</button></td>
      </tr>`).join("")
    : '<tr><td colspan="5" class="muted">No incidents in this range</td></tr>';
}

document.getElementById("incidents").addEventListener("click", async (e) => {
  const btn = e.target.closest("button.remove");
  if (!btn) return;
  const i = incidentRows[Number(btn.dataset.row)];
  if (!confirm(`Delete the ${STATE_LABELS[i.state] ?? i.state} incident of ${time(i.start)} from the list?`)) return;
  btn.disabled = true;
  await fetch("/api/incidents/hide", {
    method: "POST",
    headers: ACTION_HEADERS,
    body: JSON.stringify({ state: i.state, start: i.start, end: i.end }),
  });
  loadIncidents();
});

const incidentsQuery = rangeFilter("inc-filter", "Incidents", () => loadIncidents());
const speedtestsQuery = rangeFilter("sp-filter", "Speedtests", () => loadSpeedtests());

const pct = (part, total) => (total ? `${fmt(part / total * 100, part / total < 0.1 ? 1 : 0)}%` : "–");

// What an incident hit: a one-line answer, and per check what failed
function impact(info) {
  if (!info?.checks?.length) return "";
  const net = info.internet;
  const sum = (list, key) => list.reduce((a, c) => a + (c[key] ?? 0), 0);
  const failedIn = (layer, noun) => {
    const list = info.checks.filter((c) => c.layer === layer && c.kind !== "ping");
    const failed = sum(list, "failed");
    return failed ? `${layer}: ${failed} of ${sum(list, "attempts")} ${noun} failed` : null;
  };
  const lostIn = (layer) => {
    const list = info.checks.filter((c) => c.layer === layer);
    const lost = sum(list, "lost");
    return lost ? `${layer}: lost ${lost} of ${sum(list, "sent")} packets` : null;
  };
  const pings = info.checks.filter((c) => c.layer === "Internet" && c.max_ms != null);
  const slowest = pings.length ? Math.max(...pings.map((c) => c.max_ms)) : null;
  const parts = [
    net.lost ? `Lost ${net.lost} of ${net.sent} packets to the internet (${pct(net.lost, net.sent)})` : null,
    lostIn("Router"), lostIn("Modem"), failedIn("DNS", "queries"), failedIn("Web", "requests"),
  ].filter(Boolean);
  const headline = parts.length ? parts.join(" · ")
    : `Nothing lost; internet pings up to ${fmt(slowest)} ms`;
  const order = { Router: 0, Modem: 1, Internet: 2, DNS: 3, Web: 4 };
  const rows = [...info.checks].sort((a, b) => order[a.layer] - order[b.layer] || a.target.localeCompare(b.target)).map((c) => {
    const what = c.kind === "ping"
      ? (c.lost ? `lost ${c.lost} of ${c.sent} packets (${pct(c.lost, c.sent)})` : `no loss (${c.sent} packets)`)
      : (c.failed ? `${c.failed} of ${c.attempts} ${c.kind === "dns" ? "queries" : "requests"} failed` : `${c.attempts} ok`);
    const ms = c.max_ms == null ? "" : ` · avg ${fmt(c.avg_ms)} ms, max ${fmt(c.max_ms)} ms`;
    const name = c.kind === "ping" ? c.target : `${c.kind.toUpperCase()} ${c.target}`;
    return `<li class="${c.failed || c.lost ? "hit" : ""}"><b>${c.layer}</b> ${escape(name)}: ${what}${ms}</li>`;
  });
  return `<details class="impact"><summary>${headline}</summary><ul>${rows.join("")}</ul>
    <div class="muted">${info.cycles} check cycles</div></details>`;
}

function before(clients) {
  if (!clients?.length) return "";
  const rows = clients.map((c) => {
    const who = c.name ? `${escape(c.name)} <span class="muted">${escape(c.ip)}</span>` : escape(c.ip);
    const torrent = c.torrent ? ' <span class="badge">torrent</span>' : "";
    return `<li>${who}${torrent}: ${c.queries} queries (usual ${c.usual}) · ${c.domains.map(escape).join(", ")}</li>`;
  });
  return `<details class="before"><summary>Clients before</summary><ul>${rows.join("")}</ul></details>`;
}

const stat = (values, digits = 0) => {
  if (!values.length) return "–";
  const avg = values.reduce((a, b) => a + b, 0) / values.length;
  return `${fmt(avg, digits)} <span class="muted">(${fmt(Math.min(...values), digits)}–${fmt(Math.max(...values), digits)})</span>`;
};

async function loadSpeedtests() {
  const list = (await api(`/api/speedtests?${speedtestsQuery()}`)).reverse();
  const ok = list.filter((t) => t.ok);
  const values = (key) => ok.map((t) => t[key]).filter((v) => v != null);
  document.getElementById("sp-stats").innerHTML = list.length ? `
    <div><div class="label">Tests</div><div class="value">${list.length}</div><div class="sub">${list.length - ok.length} failed</div></div>
    <div><div class="label">Download, Mbps</div><div class="value">${stat(values("down_mbps"))}</div><div class="sub">average (min–max)</div></div>
    <div><div class="label">Upload, Mbps</div><div class="value">${stat(values("up_mbps"))}</div><div class="sub">average (min–max)</div></div>
    <div><div class="label">Idle latency, ms</div><div class="value">${stat(values("idle_ms"))}</div><div class="sub">average (min–max)</div></div>` : "";
  document.getElementById("speedtests").innerHTML = list.length
    ? list.map((t) => `
      <tr>
        <td>${time(t.ts)}</td>
        <td class="num">${fmt(t.down_mbps, 1)}</td>
        <td class="num">${fmt(t.up_mbps, 1)}</td>
        <td class="num">${fmt(t.idle_ms)}</td>
        <td class="num">${fmt(t.down_loaded_ms)}</td>
        <td class="num">${fmt(t.up_loaded_ms)}</td>
        <td class="${t.ok ? "" : "fail"}">${t.ok ? "" : `✕ ${escape(t.detail ?? "failed")}`}</td>
      </tr>`).join("")
    : '<tr><td colspan="7" class="muted">No speedtests in this range</td></tr>';
}

function escape(text) {
  return String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

async function refresh() {
  try {
    await Promise.all([loadStatus(), loadCharts(), loadIncidents(), loadSpeedtests()]);
  } catch (e) {
    const stateEl = document.getElementById("state");
    stateEl.className = "state s-stale";
    stateEl.textContent = "Dashboard can't reach the monitor";
    setFavicon("red");
    document.title = "Unreachable · Net Monitor";
    console.error(e);
  }
}

document.querySelectorAll("#ranges button").forEach((btn) => {
  btn.classList.toggle("active", Number(btn.dataset.hours) === hours);
  btn.addEventListener("click", () => {
    hours = Number(btn.dataset.hours);
    localStorageSet("hours", hours);
    document.querySelectorAll("#ranges button").forEach((b) => b.classList.toggle("active", b === btn));
    refresh();
  });
});

// Asks for the PIN in a dialog; resolves to the PIN, or null when cancelled
function askPin() {
  const dialog = document.getElementById("pin-dialog");
  const input = document.getElementById("pin-input");
  input.value = "";
  dialog.showModal();
  input.focus();
  return new Promise((resolve) => {
    dialog.addEventListener("close", () => resolve(dialog.returnValue === "ok" ? input.value : null), { once: true });
  });
}

document.getElementById("modem-reboot-btn").addEventListener("click", async (e) => {
  let pin = null;
  if (lastStatus?.modem_reboot_pin) {
    pin = await askPin();
    if (pin === null) return;
  } else if (!confirm("Reboot the ISP modem? Internet drops for a few minutes.")) return;
  e.target.disabled = true;
  e.target.textContent = "Rebooting…";
  try {
    const res = await (await fetch("/api/modem/reboot", {
      method: "POST", headers: ACTION_HEADERS, body: JSON.stringify({ pin }),
    })).json();
    alert(res.ok ? `Modem is rebooting: ${res.detail}. Internet is back in about 4 minutes.` : `Reboot failed: ${res.detail}`);
  } finally {
    e.target.disabled = false;
    e.target.textContent = "Reboot modem";
    loadIncidents();
  }
});

document.getElementById("speedtest-btn").addEventListener("click", async () => {
  await fetch("/api/speedtest", { method: "POST", headers: ACTION_HEADERS });
  loadStatus();
});

let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    for (const [id, chart] of Object.entries(charts)) chart.setSize({ width: document.getElementById(id).clientWidth, height: 220 });
  }, 150);
});
matchMedia("(prefers-color-scheme: dark)").addEventListener("change", loadCharts);

refresh();
setInterval(refresh, REFRESH_MS);
