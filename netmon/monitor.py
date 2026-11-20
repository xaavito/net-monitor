import itertools
import logging
import statistics
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import checks

log = logging.getLogger("netmon")

GATEWAY = "Gateway"


class Monitor:
    def __init__(self, config, db):
        self.config = config
        self.db = db
        self.speedtest_running = threading.Event()
        self.stop = threading.Event()
        self.domains = itertools.cycle(config["dns"]["domains"])
        # Cycles are buffered and written in batches to spare the Pi's SD card
        self.pending = []
        self.pending_lock = threading.Lock()
        self.latest = None
        self.isp_checked = None
        self.isp_error = None
        gateway = config["ping"]["gateway"]
        self.gateway = checks.default_gateway() if gateway == "auto" else gateway or None
        log.info("gateway: %s", self.gateway or "none")

    def start(self):
        threading.Thread(target=self._loop, name="checks", daemon=True).start()
        if self.config["speedtest"]["enabled"]:
            threading.Thread(target=self._speedtest_loop, name="speedtest", daemon=True).start()
        if self.config["isp"]["asn"]:
            threading.Thread(target=self._isp_loop, name="isp", daemon=True).start()

    def _loop(self):
        interval = self.config["monitor"]["interval_seconds"]
        last_prune = 0
        last_flush = time.monotonic()
        while not self.stop.is_set():
            started = time.monotonic()
            try:
                self.run_cycle()
            except Exception:
                log.exception("check cycle failed")
            if started - last_flush >= self.config["monitor"]["flush_seconds"]:
                self.flush()
                last_flush = started
            if time.time() - last_prune > 86400:
                self.db.prune(time.time() - self.config["monitor"]["retention_days"] * 86400)
                last_prune = time.time()
            self.stop.wait(max(0, interval - (time.monotonic() - started)))

    def _speedtest_loop(self):
        cfg = self.config["speedtest"]
        # Let a few check cycles land first so a fresh start shows data quickly
        self.stop.wait(60)
        while not self.stop.is_set():
            self.run_speedtest()
            self.stop.wait(cfg["interval_minutes"] * 60)

    def _isp_loop(self):
        while not self.stop.is_set():
            self.run_isp_check()
            self.stop.wait(self.config["isp"]["interval_minutes"] * 60)

    def run_isp_check(self):
        now = time.time()
        try:
            # Alerts are deduplicated on insert, and IODA publishes them late, so re-read a whole week
            self.db.save_isp_alerts(checks.ioda_alerts(self.config["isp"]["asn"], now - 7 * 86400, now))
            self.isp_checked, self.isp_error = now, None
        except Exception as e:
            log.warning("IODA check failed: %s", e)
            self.isp_error = str(e)[:200]

    def run_cycle(self):
        cfg = self.config
        ts = time.time()
        during_speedtest = self.speedtest_running.is_set()
        domain = next(self.domains)
        jobs = []
        with ThreadPoolExecutor(max_workers=16) as pool:
            if self.gateway:
                jobs.append(pool.submit(checks.ping, GATEWAY, self.gateway, cfg["ping"]["count"]))
            for t in cfg["ping"]["targets"]:
                jobs.append(pool.submit(checks.ping, t["name"], t["host"], cfg["ping"]["count"]))
            for s in cfg["dns"]["servers"]:
                host = self.gateway if s["host"] == "gateway" else s["host"]
                if host:
                    jobs.append(pool.submit(checks.dns, s["name"], host, domain, cfg["dns"]["timeout_seconds"]))
            for t in cfg["http"]["targets"]:
                jobs.append(pool.submit(checks.http, t["name"], t["url"], cfg["http"]["timeout_seconds"]))
            samples = [j.result() for j in jobs]
        state, reason = classify(samples, cfg["thresholds"], during_speedtest)
        cycle = (ts, state, reason, during_speedtest, samples)
        with self.pending_lock:
            self.pending.append(cycle)
        self.latest = cycle
        if state != "ok":
            log.warning("%s: %s", state, reason)

    def flush(self):
        with self.pending_lock:
            batch, self.pending = self.pending, []
        if batch:
            try:
                self.db.save_cycles(batch)
            except Exception:
                log.exception("flush failed, keeping %d cycles for the next one", len(batch))
                with self.pending_lock:
                    self.pending[:0] = batch

    def run_speedtest(self):
        cfg = self.config["speedtest"]
        self.speedtest_running.set()
        ts = time.time()
        try:
            result = checks.speedtest(cfg["duration_seconds"], cfg["streams"])
            ok = result["down_mbps"] > 0
            self.db.save_speedtest(ts, ok, result["down_mbps"], result["up_mbps"], None)
            log.info("speedtest: %.1f down / %.1f up Mbps", result["down_mbps"], result["up_mbps"])
        except Exception as e:
            log.exception("speedtest failed")
            self.db.save_speedtest(ts, False, None, None, str(e)[:200])
        finally:
            self.speedtest_running.clear()


def classify(samples, thresholds, during_speedtest):
    gateway = next((s for s in samples if s.kind == "ping" and s.target == GATEWAY), None)
    external = [s for s in samples if s.kind == "ping" and s.target != GATEWAY]
    dns = [s for s in samples if s.kind == "dns"]
    http = [s for s in samples if s.kind == "http"]

    if external and not any(s.ok for s in external):
        if gateway and not gateway.ok:
            return "lan_down", "gateway and every external host unreachable"
        return "internet_down", "every external host unreachable"
    if dns and not any(s.ok for s in dns):
        return "dns_down", "every DNS server failed"
    if http and not any(s.ok for s in http):
        return "degraded", "every HTTP check failed"
    if during_speedtest or not external:
        return "ok", None

    loss = statistics.mean(s.loss_pct for s in external)
    latency = statistics.median(s.latency_ms for s in external if s.ok)
    reasons = []
    if loss >= thresholds["degraded_loss_pct"]:
        reasons.append(f"{loss:.0f}% packet loss")
    if latency >= thresholds["degraded_latency_ms"]:
        reasons.append(f"{latency:.0f} ms latency")
    failing = [s.target for s in samples if not s.ok and s.target != GATEWAY]
    if failing:
        reasons.append("failing: " + ", ".join(sorted(set(failing))))
    return ("degraded", "; ".join(reasons)) if reasons else ("ok", None)
