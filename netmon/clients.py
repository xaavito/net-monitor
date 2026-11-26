import logging
import re
import sqlite3
import threading

log = logging.getLogger("netmon")

TORRENT = re.compile(r"tracker|torrent|demonii|(^|\.)(bt\d*|dht)\.")


class PiholeClients:
    """What each LAN client was doing just before an incident, from Pi-hole's query log."""

    def __init__(self, cfg):
        self.db_path = cfg["db_path"]
        self.names = {key.lower(): name for key, name in cfg["names"].items()}
        self.signatures = [(name, re.compile(pattern)) for name, pattern in cfg["signatures"].items()]
        self.window = cfg["window_minutes"] * 60
        self.cache = {}
        self.lock = threading.Lock()

    def before(self, ts):
        """Top clients in the window before ts, compared with their average over the previous hour."""
        if not self.db_path:
            return None
        with self.lock:
            if ts in self.cache:
                return self.cache[ts]
        try:
            result = self._before(ts)
        except sqlite3.Error as e:
            log.warning("pihole query failed: %s", e)
            return None
        with self.lock:
            if len(self.cache) > 500:
                self.cache.clear()
            self.cache[ts] = result
        return result

    def _before(self, ts):
        start, base_start = ts - self.window, ts - self.window - 3600
        conn = sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True, timeout=5)
        try:
            rows = conn.execute(
                "SELECT client, domain, timestamp >= ? FROM queries WHERE timestamp BETWEEN ? AND ?",
                (start, base_start, ts),
            ).fetchall()
            macs = dict(conn.execute(
                "SELECT a.ip, n.hwaddr FROM network_addresses a JOIN network n ON n.id = a.network_id"
            ).fetchall())
            top_ips = [r[0] for r in conn.execute(
                "SELECT client FROM queries WHERE timestamp BETWEEN ? AND ? GROUP BY client ORDER BY count(*) DESC LIMIT 5",
                (start, ts),
            )]
            day = conn.execute(
                f"SELECT DISTINCT client, domain FROM queries WHERE timestamp BETWEEN ? AND ? "
                f"AND client IN ({','.join('?' * len(top_ips))})",
                (ts - 86400, ts, *top_ips),
            ).fetchall() if top_ips and self.signatures else []
        finally:
            conn.close()
        # IPs move between devices, so a device is also recognized by what it queried in the last day
        guessed = {}
        for ip, domain in day:
            for name, pattern in self.signatures:
                if ip not in guessed and pattern.search(domain):
                    guessed[ip] = name
        clients = {}
        for client, domain, recent in rows:
            c = clients.setdefault(client, {"recent": 0, "base": 0, "torrent": 0, "domains": {}})
            if recent:
                c["recent"] += 1
                c["domains"][domain] = c["domains"].get(domain, 0) + 1
                if TORRENT.search(domain):
                    c["torrent"] += 1
            else:
                c["base"] += 1
        top = sorted(clients.items(), key=lambda kv: kv[1]["recent"], reverse=True)[:5]
        result = []
        for ip, c in top:
            if not c["recent"]:
                continue
            # The mesh rewrites client MACs (and so vendors) behind its nodes: IP names are the reliable ones
            mac = (macs.get(ip) or "").lower()
            # The window itself beats the last day: an IP may have changed hands in between
            recent_guess = next((name for name, pattern in self.signatures
                                 for domain in c["domains"] if pattern.search(domain)), None)
            result.append({
                "ip": ip,
                "name": self.names.get(ip) or self.names.get(mac) or recent_guess or guessed.get(ip),
                "queries": c["recent"],
                # Average of the same window length over the previous hour
                "usual": round(c["base"] * self.window / 3600),
                "torrent": c["torrent"],
                "domains": sorted(c["domains"], key=c["domains"].get, reverse=True)[:3],
            })
        return result
