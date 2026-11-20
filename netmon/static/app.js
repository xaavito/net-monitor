const REFRESH_MS = 30000;
const STATE_LABELS = {
  ok: "Online", degraded: "Degraded", dns_down: "DNS down", internet_down: "Internet down",
  lan_down: "Router unreachable", no_data: "No data", stale: "Monitor not reporting",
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

const seriesColor = (index) => css(`--series-${(index % 4) + 1}`);

// Gateway first so the router keeps slot 1; the rest are sorted so colors stay stable
function orderTargets(targets) {
  return [...targets].sort((a, b) => (a === "Gateway" ? -1 : b === "Gateway" ? 1 : a.localeCompare(b)));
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

  const pings = s.samples.filter((x) => x.kind === "ping");
  const gw = pings.find((x) => x.target === "Gateway");
  const ext = pings.filter((x) => x.target !== "Gateway" && x.ok).map((x) => x.latency_ms).sort((a, b) => a - b);
  document.getElementById("t-uptime").textContent = s.uptime_24h == null ? "–" : `${s.uptime_24h.toFixed(2)}%`;
  document.getElementById("t-gateway").textContent = gw?.ok ? `${fmt(gw.latency_ms, 1)} ms` : gw ? "down" : "–";
  document.getElementById("t-internet").textContent = ext.length ? `${fmt(ext[Math.floor(ext.length / 2)])} ms` : "down";
  document.getElementById("t-internet-sub").textContent = "median across ping targets";
  document.getElementById("t-speed").textContent = s.speedtest ? `${fmt(s.speedtest.down_mbps)} ↓ ${fmt(s.speedtest.up_mbps)} ↑` : "–";
  document.getElementById("t-speed-sub").textContent = s.speedtest ? `Mbps · ${time(s.speedtest.ts)}` : "";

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

async function loadIncidents() {
  const list = await api(`/api/incidents?hours=${hours}`);
  document.getElementById("incidents").innerHTML = list.length
    ? list.slice(0, 100).map((i) => `
      <tr>
        <td>${time(i.start)}</td>
        <td>${duration(i.duration)}</td>
        <td><span class="state s-${i.state}">${STATE_LABELS[i.state] ?? i.state}</span></td>
        <td class="muted">${i.reasons.map(escape).join("<br>")}</td>
      </tr>`).join("")
    : '<tr><td colspan="4" class="muted">No incidents in this range</td></tr>';
}

function escape(text) {
  return String(text).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
}

async function refresh() {
  try {
    await Promise.all([loadStatus(), loadCharts(), loadIncidents()]);
  } catch (e) {
    const stateEl = document.getElementById("state");
    stateEl.className = "state s-stale";
    stateEl.textContent = "Dashboard can't reach the monitor";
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

document.getElementById("speedtest-btn").addEventListener("click", async () => {
  await fetch("/api/speedtest", { method: "POST" });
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
