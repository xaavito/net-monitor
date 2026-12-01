import itertools
import logging
import statistics
import threading
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from . import checks, modem as modem_cli, providers
from .alerts import SlackAlerts

log = logging.getLogger("netmon")

GATEWAY = "Gateway"
MODEM = "Modem"
LOCAL = (GATEWAY, MODEM)
REBOOT_CONFIRM_SECONDS = 60
# A laptop can move between networks; re-check which ISP it is on this often
ISP_RESOLVE_SECONDS = 6 * 3600
# A bad cycle re-reads the status pages right away, but not more often than this
PROVIDER_RECHECK_SECONDS = 300


class Monitor:
    def __init__(self, config, db):
        self.config = config
        self.db = db
        self.speedtest_running = threading.Event()
        self.stop = threading.Event()
        self.domains = itertools.cycle(config["dns"]["domains"])
        # Cycles are buffered and written in batches to spare the disk
        self.pending = []
        self.pending_lock = threading.Lock()
        self.latest = None
        self.isp_checked = None
        self.isp_error = None
        # asn = "auto" follows the network this host is on; resolved by the ISP loop
        isp = config["isp"]
        self.isp_auto = isp["asn"] == "auto"
        self.isp_asn = None if self.isp_auto else (int(isp["asn"]) or None)
        self.isp_name = isp["name"] or (f"AS{self.isp_asn}" if self.isp_asn else "ISP")
        self.isp_resolved = 0
        gateway = config["ping"]["gateway"]
        self.gateway = checks.default_gateway() if gateway == "auto" else gateway or None
        log.info("gateway: %s", self.gateway or "none")
        # None until detected: the 2nd hop is only known once the internet answers; "" means no modem
        modem = config["ping"]["modem"]
        self.modem = None if modem == "auto" else modem
        self.modem_bad_since = None
        self.modem_rebooting = threading.Lock()
        # The router's resolver counts once it has answered: many routers don't run one
        self.gateway_dns_seen = False
        self.gateway_dns_names = {s["name"] for s in config["dns"]["servers"] if s["host"] == "gateway"}
        self.last_nightly = None
        self.alerts = SlackAlerts(config["slack"], db)
        # Latest status-page reading per provider, and when the last round started
        self.providers = {}
        self.providers_checked = 0
        self.providers_running = threading.Lock()

    def start(self):
        threading.Thread(target=self._loop, name="checks", daemon=True).start()
        if self.config["speedtest"]["enabled"]:
            threading.Thread(target=self._speedtest_loop, name="speedtest", daemon=True).start()
        if self.isp_auto or self.isp_asn:
            threading.Thread(target=self._isp_loop, name="isp", daemon=True).start()
        if self.config["providers"]["pages"]:
            threading.Thread(target=self._providers_loop, name="providers", daemon=True).start()

    def _loop(self):
        interval = self.config["monitor"]["interval_seconds"]
        last_prune = 0
        # 0 writes the first cycle right away, so a fresh install shows data from the start
        last_flush = 0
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
        # Let a few check cycles land first so a fresh start shows data quickly
        self.stop.wait(60)
        while not self.stop.is_set():
            last = self.db.last_speedtest()
            if last is None or time.time() - last >= self.speedtest_interval() * 60:
                self.run_speedtest()
            self.stop.wait(60)

    def speedtest_interval(self, now=None):
        """Minutes between speedtests right now: longer inside [speedtest] night_hours ("HH:MM-HH:MM")."""
        cfg = self.config["speedtest"]
        if cfg["night_hours"] and in_hours(cfg["night_hours"], time.localtime(now)):
            return cfg["night_interval_minutes"]
        return cfg["interval_minutes"]

    def _isp_loop(self):
        while not self.stop.is_set():
            self.run_isp_check()
            self.stop.wait(self.config["isp"]["interval_minutes"] * 60)

    def resolve_isp(self):
        if not self.isp_auto or time.time() - self.isp_resolved < ISP_RESOLVE_SECONDS and self.isp_asn:
            return
        try:
            asn, name = checks.lookup_isp()
        except Exception as e:
            log.warning("ISP lookup failed: %s", e)
            return
        if asn != self.isp_asn:
            log.info("ISP: %s (AS%d)", name, asn)
            self.isp_checked = None
        # The configured name only fits a fixed ASN: here the network may have changed under it
        self.isp_asn, self.isp_name = asn, name
        self.isp_resolved = time.time()

    def run_isp_check(self):
        now = time.time()
        self.resolve_isp()
        if not self.isp_asn:
            return
        try:
            # Alerts are deduplicated on insert, and IODA publishes them late, so re-read a whole week
            self.db.save_isp_alerts(self.isp_asn, checks.ioda_alerts(self.isp_asn, now - 7 * 86400, now))
            self.isp_checked, self.isp_error = now, None
        except Exception as e:
            log.warning("IODA check failed: %s", e)
            self.isp_error = str(e)[:200]

    def _providers_loop(self):
        while not self.stop.is_set():
            self.run_provider_checks()
            self.stop.wait(self.config["providers"]["interval_minutes"] * 60)

    def run_provider_checks(self):
        if not self.providers_running.acquire(blocking=False):
            return
        try:
            self.providers_checked = time.time()
            for page in self.config["providers"]["pages"]:
                self.providers[page["name"]] = self._check_provider(page)
        finally:
            self.providers_running.release()

    def _check_provider(self, page):
        now, colo, summary, errors = time.time(), None, None, []
        if page.get("trace_url"):
            try:
                colo = checks.cloudflare_colo(page["trace_url"])
            except Exception as e:
                errors.append(f"data center lookup failed: {e}")
        try:
            summary = checks.fetch_json(page["url"].rstrip("/") + "/api/v2/summary.json")
        except Exception as e:
            errors.append(f"status page unreachable: {e}")
        usual = self.db.usual_colo(page["name"], now - 7 * 86400) if page.get("trace_url") else None
        found = providers.notices(summary, [c for c in (colo, usual) if c], bool(page.get("trace_url"))) if summary else []
        error = "; ".join(errors)[:300] or None
        self.db.save_provider_check(now, page["name"], colo, usual, found, error)
        if found or (colo and usual and colo != usual):
            log.warning("%s: via %s (usually %s); %s", page["name"], colo, usual,
                        "; ".join(n["name"] for n in found) or "nothing reported")
        names = providers.pop_names(summary) if summary else {}
        return {"name": page["name"], "url": page["url"], "colo": colo, "colo_name": names.get(colo),
                "usual": usual, "usual_name": names.get(usual), "notices": found, "checked": now, "error": error}

    def _drop_silent_gateway_dns(self, samples):
        if self.gateway_dns_seen or not self.gateway_dns_names:
            return samples
        is_gateway_dns = lambda s: s.kind == "dns" and s.target in self.gateway_dns_names
        if any(s.ok for s in samples if is_gateway_dns(s)):
            self.gateway_dns_seen = True
            log.info("router answers DNS; monitoring it")
            return samples
        return [s for s in samples if not is_gateway_dns(s)]

    def run_cycle(self):
        cfg = self.config
        ts = time.time()
        during_speedtest = self.speedtest_running.is_set()
        domain = next(self.domains)
        if self.modem is None:
            self.modem = checks.private_hop(2)
            if self.modem and not checks.ping(MODEM, self.modem, 2).ok:
                # Without double NAT the 2nd hop is usually an ISP router that drops pings
                log.info("2nd hop %s is private but ignores ping; not monitoring a modem", self.modem)
                self.modem = ""
            elif self.modem is not None:
                log.info("modem: %s", self.modem or "none")
        jobs = []
        with ThreadPoolExecutor(max_workers=16) as pool:
            if self.gateway:
                jobs.append(pool.submit(checks.ping, GATEWAY, self.gateway, cfg["ping"]["count"]))
            if self.modem:
                jobs.append(pool.submit(checks.ping, MODEM, self.modem, cfg["ping"]["count"]))
            for t in cfg["ping"]["targets"]:
                jobs.append(pool.submit(checks.ping, t["name"], t["host"], cfg["ping"]["count"]))
            for s in cfg["dns"]["servers"]:
                host = self.gateway if s["host"] == "gateway" else s["host"]
                if host:
                    jobs.append(pool.submit(checks.dns, s["name"], host, domain, cfg["dns"]["timeout_seconds"]))
            for t in cfg["http"]["targets"]:
                jobs.append(pool.submit(checks.http, t["name"], t["url"], cfg["http"]["timeout_seconds"]))
            samples = [j.result() for j in jobs]
        samples = self._drop_silent_gateway_dns(samples)
        state, reason = classify(samples, cfg["thresholds"], during_speedtest)
        cycle = (ts, state, reason, during_speedtest, samples)
        with self.pending_lock:
            self.pending.append(cycle)
        self.latest = cycle
        if state != "ok":
            log.warning("%s: %s", state, reason)
        if state != "ok" and self.config["providers"]["pages"] and time.time() - self.providers_checked > PROVIDER_RECHECK_SECONDS:
            self.providers_checked = time.time()
            threading.Thread(target=self.run_provider_checks, name="providers-now", daemon=True).start()
        self._maybe_reboot_modem(samples, during_speedtest)
        self.alerts.observe(ts, state, reason)

    def _maybe_reboot_modem(self, samples, during_speedtest):
        cfg = self.config["modem_reboot"]
        if not cfg["enabled"] or not self.modem:
            return
        now = time.time()
        if cfg["nightly_at"] and time.strftime("%H:%M") == cfg["nightly_at"] and self.last_nightly != time.strftime("%F"):
            self.last_nightly = time.strftime("%F")
            self._reboot_modem_async("nightly")
            return
        gateway = next((s for s in samples if s.target == GATEWAY), None)
        hop = next((s for s in samples if s.target == MODEM), None)
        # Only a modem fault counts: with the gateway down the modem's state can't be seen
        if during_speedtest or not gateway or not gateway.ok or not hop:
            return
        thresholds = self.config["thresholds"]
        bad = not hop.ok or hop.loss_pct >= thresholds["degraded_loss_pct"] \
            or hop.latency_ms >= thresholds["degraded_lan_latency_ms"]
        if not bad:
            self.modem_bad_since = None
            return
        self.modem_bad_since = self.modem_bad_since or now
        if now - self.modem_bad_since < cfg["degraded_minutes"] * 60:
            return
        last = self.db.last_modem_reboot()
        if last and now - last < cfg["min_hours_between"] * 3600:
            return
        minutes = (now - self.modem_bad_since) / 60
        self.modem_bad_since = None
        self._reboot_modem_async(f"modem degraded for {minutes:.0f} min")

    def _reboot_modem_async(self, trigger):
        # Confirming the reboot takes up to two minutes; the check cycle keeps running meanwhile
        threading.Thread(target=self.reboot_modem, args=(trigger,), name="modem-reboot", daemon=True).start()

    def reboot_modem(self, trigger):
        """Returns (ok, detail); runs one reboot at a time."""
        cfg = self.config["modem_reboot"]
        if not cfg["enabled"] or not self.modem or not cfg["password"]:
            return False, "modem reboot disabled, or modem address or password not configured"
        if not self.modem_rebooting.acquire(blocking=False):
            return False, "a reboot is already running"
        try:
            known_hosts = Path(self.config["monitor"]["db_path"]).parent / "modem_known_hosts"
            ok, detail = False, ""
            for attempt in (1, 2):
                modem_cli.reboot(self.modem, cfg["user"], cfg["password"], known_hosts)
                down_after = self._wait_modem_down(REBOOT_CONFIRM_SECONDS)
                if down_after is not None:
                    ok, detail = True, f"modem went down {down_after:.0f}s after the command (attempt {attempt})"
                    break
                # The CLI sometimes accepts the command and keeps running
                detail = f"command accepted but the modem kept answering for {REBOOT_CONFIRM_SECONDS}s, twice"
        except Exception as e:
            ok, detail = False, str(e)[:300]
        finally:
            self.modem_rebooting.release()
        self.db.save_modem_reboot(time.time(), trigger, ok, detail[-300:])
        log.warning("modem reboot (%s): %s", trigger, "sent" if ok else detail)
        return ok, detail

    def _wait_modem_down(self, seconds):
        """Seconds until the modem stopped answering ping, or None if it kept answering."""
        started = time.monotonic()
        while time.monotonic() - started < seconds:
            if not checks.ping(MODEM, self.modem, 2).ok:
                return time.monotonic() - started
            time.sleep(2)
        return None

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
            self.db.save_speedtest(ts, ok, None, **result)
            log.info("speedtest: %.1f down / %.1f up Mbps, latency %s idle / %s down / %s up ms",
                     result["down_mbps"], result["up_mbps"],
                     result["idle_ms"], result["down_loaded_ms"], result["up_loaded_ms"])
        except Exception as e:
            log.exception("speedtest failed")
            self.db.save_speedtest(ts, False, str(e)[:200])
        finally:
            self.speedtest_running.clear()


def in_hours(span, t):
    """Whether struct_time `t` falls in "HH:MM-HH:MM", which may wrap past midnight."""
    start, end = ([int(x) for x in part.strip().split(":")] for part in span.split("-"))
    minute, start, end = t.tm_hour * 60 + t.tm_min, start[0] * 60 + start[1], end[0] * 60 + end[1]
    return start <= minute < end if start <= end else minute >= start or minute < end


def classify(samples, thresholds, during_speedtest):
    gateway = next((s for s in samples if s.kind == "ping" and s.target == GATEWAY), None)
    modem = next((s for s in samples if s.kind == "ping" and s.target == MODEM), None)
    external = [s for s in samples if s.kind == "ping" and s.target not in LOCAL]
    dns = [s for s in samples if s.kind == "dns"]
    http = [s for s in samples if s.kind == "http"]

    if external and not any(s.ok for s in external):
        if gateway and not gateway.ok:
            return "lan_down", "gateway and every external host unreachable"
        if modem and not modem.ok:
            return "internet_down", "modem and every external host unreachable"
        return "internet_down", "every external host unreachable"
    if dns and not any(s.ok for s in dns):
        return "dns_down", "every DNS server failed"
    if http and not any(s.ok for s in http):
        return "degraded", "every HTTP check failed"
    if during_speedtest or not external:
        return "ok", None

    reasons = []
    for hop in (gateway, modem):
        if hop and hop.ok and (hop.loss_pct >= thresholds["degraded_loss_pct"]
                               or hop.latency_ms >= thresholds["degraded_lan_latency_ms"]):
            reasons.append(f"{hop.target.lower()} slow: {hop.latency_ms:.0f} ms, {hop.loss_pct:.0f}% loss")
    loss = statistics.mean(s.loss_pct for s in external)
    latency = statistics.median(s.latency_ms for s in external if s.ok)
    if loss >= thresholds["degraded_loss_pct"]:
        reasons.append(f"{loss:.0f}% packet loss")
    if latency >= thresholds["degraded_latency_ms"]:
        reasons.append(f"{latency:.0f} ms latency")
    failing = [s.target for s in samples if not s.ok and s.target not in LOCAL]
    if failing:
        reasons.append("failing: " + ", ".join(sorted(set(failing))))
    return ("degraded", "; ".join(reasons)) if reasons else ("ok", None)
