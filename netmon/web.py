import json
import logging
import mimetypes
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .auth import Guard

STATIC = Path(__file__).parent / "static"
MAX_POINTS = 600

log = logging.getLogger("netmon.web")


def serve(config, db, monitor, clients):
    interval = config["monitor"]["interval_seconds"]
    guard = Guard(config["web"]["pin_file"], "netmon")

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            params = {k: v[0] for k, v in parse_qs(url.query).items()}
            routes = {
                "/api/status": lambda: {**status(db, monitor), "modem_reboot_pin": guard.pin_required()},
                "/api/series": lambda: series(db, params.get("kind", "ping"), hours(params), interval),
                "/api/speedtests": lambda: speedtests(db, *window(params)),
                "/api/incidents": lambda: incidents(db, *window(params), interval, isp_info(monitor), clients,
                                                    config["ping"]["count"], config["providers"]["interval_minutes"]),
            }
            if url.path in routes:
                return self._json(routes[url.path]())
            self._static(url.path)

        def do_POST(self):
            # Only the dashboard itself may trigger actions; the modem reboot also needs the PIN when one is set
            refused = guard.check_origin(self.headers)
            if refused:
                return self._json({"error": refused, "detail": refused}, 403)
            if urlparse(self.path).path == "/api/incidents/hide":
                return self._hide_incident()
            if urlparse(self.path).path == "/api/modem/reboot":
                try:
                    body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 4096)) or b"{}")
                except ValueError:
                    body = {}
                allowed, code, error = guard.check(self.headers, body.get("pin"))
                if not allowed:
                    log.warning("modem reboot refused from %s: %s", self.headers.get("X-Real-IP") or self.client_address[0], error)
                    return self._json({"ok": False, "detail": error}, code)
                ok, detail = monitor.reboot_modem("manual, from the dashboard")
                return self._json({"ok": ok, "detail": detail}, 200 if ok else 409)
            if urlparse(self.path).path != "/api/speedtest":
                return self._json({"error": "not found"}, 404)
            if monitor.speedtest_running.is_set():
                return self._json({"started": False, "reason": "already running"}, 409)
            threading.Thread(target=monitor.run_speedtest, daemon=True).start()
            self._json({"started": True})

        def _hide_incident(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                state, start, end = str(body["state"]), float(body["start"]), float(body["end"])
            except (ValueError, KeyError, TypeError):
                return self._json({"error": "expected state, start and end"}, 400)
            db.hide_incident(state, start, end, time.time())
            self._json({"hidden": True})

        def _json(self, payload, code=200):
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _static(self, path):
            file = (STATIC / (path.lstrip("/") or "index.html")).resolve()
            if not file.is_relative_to(STATIC.resolve()) or not file.is_file():
                return self._json({"error": "not found"}, 404)
            body = file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", mimetypes.guess_type(file.name)[0] or "application/octet-stream")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((config["web"]["host"], config["web"]["port"]), Handler)
    log.info("dashboard on http://%s:%d", config["web"]["host"], config["web"]["port"])
    server.serve_forever()


def hours(params):
    return min(max(float(params.get("hours", 24)), 0.25), 24 * 365)


def window(params):
    """(since, until) from `from`/`to` epoch seconds, or the last `hours`."""
    now = time.time()
    if "from" in params:
        since = float(params["from"])
        return since, max(since, min(float(params.get("to", now)), now))
    return now - hours(params) * 3600, now


def status(db, monitor):
    with db.connect() as conn:
        if monitor.latest:
            ts, state, reason, during_speedtest, latest = monitor.latest
            cycle = {"ts": ts, "state": state, "reason": reason, "during_speedtest": int(during_speedtest)}
            samples = [{"ts": ts, **vars(s), "ok": int(s.ok)} for s in latest]
        else:
            cycle = conn.execute("SELECT * FROM cycles ORDER BY ts DESC LIMIT 1").fetchone()
            samples = conn.execute("SELECT * FROM samples WHERE ts = ?", (cycle["ts"],)).fetchall() if cycle else []
        speed = conn.execute("SELECT * FROM speedtests WHERE ok = 1 ORDER BY ts DESC LIMIT 1").fetchone()
        day = conn.execute(
            "SELECT COUNT(*) AS total, SUM(state = 'ok') AS ok FROM cycles WHERE ts >= ?", (time.time() - 86400,)
        ).fetchone()
    return {
        "now": time.time(),
        "gateway": monitor.gateway,
        "thresholds": monitor.config["thresholds"],
        "speedtest_running": monitor.speedtest_running.is_set(),
        "cycle": dict(cycle) if cycle else None,
        "samples": [dict(s) for s in samples],
        "speedtest": dict(speed) if speed else None,
        "uptime_24h": (day["ok"] / day["total"] * 100) if day["total"] else None,
        "isp": isp_status(db, monitor),
        "providers": list(monitor.providers.values()),
        "modem_reboot": bool(monitor.config["modem_reboot"]["enabled"] and monitor.modem),
    }


def isp_info(monitor):
    if not monitor.isp_asn:
        return None
    return {"asn": monitor.isp_asn, "name": monitor.isp_name, **{
        k: monitor.config["isp"][k] for k in ("interval_minutes", "max_outage_hours")}}


def isp_outages(db, since, cfg):
    """Folds IODA alerts into outages per datasource; `end` is None while one is ongoing."""
    with db.connect() as conn:
        # Rows from before alerts carried an ASN belong to the configured one
        rows = conn.execute(
            "SELECT ts, datasource, level FROM isp_alerts WHERE ts >= ? AND (asn = ? OR asn IS NULL) ORDER BY ts",
            (since - 7 * 86400, cfg["asn"]),
        ).fetchall()
    now = time.time()
    max_seconds = cfg["max_outage_hours"] * 3600
    ongoing, result = {}, []
    for r in rows:
        current = ongoing.get(r["datasource"])
        if r["level"] == "normal":
            if current:
                current["end"] = r["ts"]
                result.append(ongoing.pop(r["datasource"]))
        elif current:
            current["level"] = "critical" if "critical" in (current["level"], r["level"]) else r["level"]
        else:
            ongoing[r["datasource"]] = {"datasource": r["datasource"], "level": r["level"], "start": r["ts"], "end": None}
    result.extend(ongoing.values())
    # IODA re-baselines slowly, so a signal that settles lower stays "critical" for days without an outage
    return [o for o in result if (o["end"] or now) - o["start"] <= max_seconds and (o["end"] or now) >= since]


def isp_status(db, monitor):
    cfg = isp_info(monitor)
    if not cfg:
        return None
    stale = monitor.isp_checked is None or time.time() - monitor.isp_checked > cfg["interval_minutes"] * 60 * 3
    ongoing = [o for o in isp_outages(db, time.time(), cfg) if o["end"] is None]
    level = "critical" if any(o["level"] == "critical" for o in ongoing) else "warning" if ongoing else "normal"
    return {
        "name": cfg["name"],
        "asn": cfg["asn"],
        "level": "unknown" if stale else level,
        "outages": ongoing,
        "checked": monitor.isp_checked,
        "error": monitor.isp_error,
    }


def series(db, kind, hours, interval):
    since = time.time() - hours * 3600
    bucket = max(interval, hours * 3600 / MAX_POINTS)
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT CAST(ts / :b AS INTEGER) * :b AS t, target,
                      AVG(latency_ms) AS latency, AVG(loss_pct) AS loss, AVG(jitter_ms) AS jitter,
                      AVG(ok) * 100 AS success
               FROM samples WHERE kind = :kind AND ts >= :since
               GROUP BY t, target ORDER BY t""",
            {"b": bucket, "kind": kind, "since": since},
        ).fetchall()
    xs = sorted({r["t"] for r in rows})
    index = {x: i for i, x in enumerate(xs)}
    targets = sorted({r["target"] for r in rows})
    metrics = ("latency", "loss", "jitter", "success")
    out = {m: {t: [None] * len(xs) for t in targets} for m in metrics}
    for r in rows:
        for m in metrics:
            out[m][r["target"]][index[r["t"]]] = r[m]
    return {"x": xs, "targets": targets, **out}


def speedtests(db, since, until):
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM speedtests WHERE ts >= ? AND ts <= ? ORDER BY ts", (since, until)).fetchall()
    return [dict(r) for r in rows]


ONSET_QUIET_SECONDS = 600
MAX_DETAILED_INCIDENTS = 200
LAYERS = {"Gateway": "Router", "Modem": "Modem"}


def impact(db, start, end, ping_count):
    """What an incident hit: per check, how many attempts failed, packets lost and the worst latency."""
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT kind, target, COUNT(*) AS n, SUM(ok = 0) AS failed, SUM(COALESCE(loss_pct, 0)) AS loss_sum,
                      AVG(latency_ms) AS avg_ms, MAX(latency_ms) AS max_ms
               FROM samples WHERE kind IN ('ping', 'dns', 'http') AND ts >= ? AND ts < ?
               GROUP BY kind, target""",
            (start, end),
        ).fetchall()
    checks, internet = [], {"sent": 0, "lost": 0}
    for r in rows:
        entry = {"kind": r["kind"], "target": r["target"], "attempts": r["n"], "failed": r["failed"],
                 "avg_ms": r["avg_ms"], "max_ms": r["max_ms"]}
        if r["kind"] == "ping":
            entry["sent"] = r["n"] * ping_count
            entry["lost"] = round(r["loss_sum"] / 100 * ping_count)
            entry["layer"] = LAYERS.get(r["target"], "Internet")
            if entry["layer"] == "Internet":
                internet["sent"] += entry["sent"]
                internet["lost"] += entry["lost"]
        else:
            entry["layer"] = "DNS" if r["kind"] == "dns" else "Web"
        checks.append(entry)
    return {"cycles": max((r["n"] for r in rows), default=0), "internet": internet, "checks": checks}



def provider_notes(checks, start, end, recheck_minutes):
    """Per provider, what its status page said around an incident, if anything; checks are sorted by ts."""
    # The reading before the incident still holds until the next one
    window = [c for c in checks if start - recheck_minutes * 60 <= c["ts"] <= end + PROVIDER_LAG_SECONDS]
    result = {}
    for c in window:
        entry = result.setdefault(c["provider"], {"name": c["provider"], "rerouted": [], "usual": c["usual"], "notices": []})
        if c["colo"] and c["usual"] and c["colo"] != c["usual"] and c["colo"] not in entry["rerouted"]:
            entry["rerouted"].append(c["colo"])
        for n in c["notices"]:
            if n["name"] not in (x["name"] for x in entry["notices"]):
                entry["notices"].append(n)
    return [e for e in result.values() if e["rerouted"] or e["notices"]]


PROVIDER_LAG_SECONDS = 300


def incidents(db, since, until, interval, isp, clients=None, ping_count=5, provider_minutes=15):
    """Collapses consecutive non-ok cycles into incidents; gaps in the data become 'no_data'."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT ts, state, reason FROM cycles WHERE ts >= ? AND ts <= ? ORDER BY ts", (since, until)
        ).fetchall()
    result = []
    current = None
    prev_ts = None
    for r in rows:
        if prev_ts is not None and r["ts"] - prev_ts > interval * 3:
            current = None
            result.append({"state": "no_data", "start": prev_ts + interval, "end": r["ts"], "reasons": []})
        if r["state"] == "ok":
            if current:
                current["end"] = r["ts"]
            current = None
        elif current and current["state"] == r["state"]:
            current["end"] = r["ts"] + interval
            if r["reason"] and r["reason"] not in current["reasons"]:
                current["reasons"].append(r["reason"])
        else:
            if current:
                current["end"] = r["ts"]
            current = {"state": r["state"], "start": r["ts"], "end": r["ts"] + interval,
                       "reasons": [r["reason"]] if r["reason"] else []}
            result.append(current)
        prev_ts = r["ts"]
    # Only incidents after a quiet stretch get the clients snapshot: flapping ones share the first one's
    last_end = None
    for i in result:
        if i["state"] == "no_data":
            continue
        if clients and (last_end is None or i["start"] - last_end >= ONSET_QUIET_SECONDS):
            i["before"] = clients.before(i["start"])
        last_end = i["end"]
    with db.connect() as conn:
        reboots = conn.execute(
            "SELECT * FROM modem_reboots WHERE ts >= ? AND ts <= ? ORDER BY ts", (since, until)
        ).fetchall()
    for r in reboots:
        verdict = "sent" if r["ok"] else "failed: " + (r["detail"] or "")
        result.append({"state": "modem_reboot", "start": r["ts"], "end": r["ts"], "reasons": [f"{r['trigger']} ({verdict})"]})
    # A hidden incident stays hidden while it grows or when the range cuts it: match by overlap
    hidden = db.hidden_incidents(since, until)
    result = [i for i in result if not any(
        h["state"] == i["state"] and h["start"] <= i["end"] and h["end"] >= i["start"] for h in hidden)]
    result.sort(key=lambda i: i["start"])
    for i in result[-MAX_DETAILED_INCIDENTS:]:
        if i["state"] not in ("no_data", "modem_reboot"):
            i["impact"] = impact(db, i["start"], i["end"], ping_count)
    outages = isp_outages(db, since, isp) if isp else []
    checks = db.provider_checks(since - provider_minutes * 60, until + PROVIDER_LAG_SECONDS)
    now = time.time()
    for i in result:
        if checks and i["state"] not in ("no_data", "modem_reboot"):
            i["providers"] = provider_notes(checks, i["start"], i["end"], provider_minutes)
        i["reasons"] = i["reasons"][:5]
        i["duration"] = i["end"] - i["start"]
        # IODA bins are 5-10 minutes wide
        i["isp_outage"] = any(o["start"] <= i["end"] + 600 and (o["end"] or now) >= i["start"] - 600 for o in outages)
    return list(reversed(result))
