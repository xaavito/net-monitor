import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples (
    ts REAL NOT NULL,
    kind TEXT NOT NULL,
    target TEXT NOT NULL,
    ok INTEGER NOT NULL,
    latency_ms REAL,
    loss_pct REAL,
    jitter_ms REAL,
    detail TEXT
);
CREATE INDEX IF NOT EXISTS samples_kind_ts ON samples (kind, ts);

CREATE TABLE IF NOT EXISTS cycles (
    ts REAL PRIMARY KEY,
    state TEXT NOT NULL,
    reason TEXT,
    during_speedtest INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS speedtests (
    ts REAL PRIMARY KEY,
    ok INTEGER NOT NULL,
    down_mbps REAL,
    up_mbps REAL,
    detail TEXT,
    idle_ms REAL,
    down_loaded_ms REAL,
    up_loaded_ms REAL
);

CREATE TABLE IF NOT EXISTS modem_reboots (
    ts REAL PRIMARY KEY,
    trigger TEXT NOT NULL,
    ok INTEGER NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS isp_alerts (
    ts REAL NOT NULL,
    datasource TEXT NOT NULL,
    level TEXT NOT NULL,
    value REAL,
    history_value REAL,
    PRIMARY KEY (ts, datasource)
);

CREATE TABLE IF NOT EXISTS provider_checks (
    ts REAL NOT NULL,
    provider TEXT NOT NULL,
    colo TEXT,
    usual TEXT,
    notices TEXT NOT NULL,
    error TEXT,
    PRIMARY KEY (ts, provider)
);

CREATE TABLE IF NOT EXISTS hidden_incidents (
    state TEXT NOT NULL,
    start REAL NOT NULL,
    "end" REAL NOT NULL,
    hidden_at REAL NOT NULL,
    PRIMARY KEY (state, start)
);
"""


class Database:
    def __init__(self, path):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)
            columns = {r["name"] for r in conn.execute("PRAGMA table_info(speedtests)")}
            for column in ("idle_ms", "down_loaded_ms", "up_loaded_ms"):
                if column not in columns:
                    conn.execute(f"ALTER TABLE speedtests ADD COLUMN {column} REAL")
            if "asn" not in {r["name"] for r in conn.execute("PRAGMA table_info(isp_alerts)")}:
                conn.execute("ALTER TABLE isp_alerts ADD COLUMN asn INTEGER")
            if "dry_run" in {r["name"] for r in conn.execute("PRAGMA table_info(modem_reboots)")}:
                conn.execute("DELETE FROM modem_reboots WHERE dry_run = 1")
                conn.execute("ALTER TABLE modem_reboots DROP COLUMN dry_run")

    @contextmanager
    def connect(self):
        conn = sqlite3.connect(self.path, timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA synchronous=NORMAL")
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def save_cycles(self, cycles):
        with self.connect() as conn:
            conn.executemany(
                "INSERT INTO cycles VALUES (?, ?, ?, ?)",
                [(ts, state, reason, int(during_speedtest)) for ts, state, reason, during_speedtest, _ in cycles],
            )
            conn.executemany(
                "INSERT INTO samples VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [(ts, s.kind, s.target, int(s.ok), s.latency_ms, s.loss_pct, s.jitter_ms, s.detail)
                 for ts, *_, samples in cycles for s in samples],
            )

    def save_speedtest(self, ts, ok, detail, down_mbps=None, up_mbps=None,
                       idle_ms=None, down_loaded_ms=None, up_loaded_ms=None):
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO speedtests (ts, ok, detail, down_mbps, up_mbps, idle_ms, down_loaded_ms, up_loaded_ms)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (ts, int(ok), detail, down_mbps, up_mbps, idle_ms, down_loaded_ms, up_loaded_ms),
            )

    def save_isp_alerts(self, asn, alerts):
        with self.connect() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO isp_alerts (ts, datasource, level, value, history_value, asn) VALUES (?, ?, ?, ?, ?, ?)",
                [(*a, asn) for a in alerts],
            )

    def save_provider_check(self, ts, provider, colo, usual, notices, error):
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO provider_checks VALUES (?, ?, ?, ?, ?, ?)",
                         (ts, provider, colo, usual, json.dumps(notices), error))

    def usual_colo(self, provider, since):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT colo FROM provider_checks WHERE provider = ? AND ts >= ? AND colo IS NOT NULL"
                " GROUP BY colo ORDER BY COUNT(*) DESC LIMIT 1", (provider, since)).fetchone()
        return row[0] if row else None

    def provider_checks(self, since, until):
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM provider_checks WHERE ts >= ? AND ts <= ? ORDER BY ts", (since, until)).fetchall()
        return [{**dict(r), "notices": json.loads(r["notices"])} for r in rows]

    def save_modem_reboot(self, ts, trigger, ok, detail):
        with self.connect() as conn:
            conn.execute("INSERT INTO modem_reboots (ts, trigger, ok, detail) VALUES (?, ?, ?, ?)", (ts, trigger, int(ok), detail))

    def last_speedtest(self):
        with self.connect() as conn:
            return conn.execute("SELECT MAX(ts) FROM speedtests").fetchone()[0]

    def last_modem_reboot(self):
        with self.connect() as conn:
            row = conn.execute("SELECT MAX(ts) FROM modem_reboots WHERE ok = 1").fetchone()
        return row[0]

    def hide_incident(self, state, start, end, now):
        with self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO hidden_incidents VALUES (?, ?, ?, ?)", (state, start, end, now))

    def hidden_incidents(self, since, until):
        with self.connect() as conn:
            return conn.execute(
                'SELECT state, start, "end" FROM hidden_incidents WHERE "end" >= ? AND start <= ?', (since, until)
            ).fetchall()

    def prune(self, before_ts):
        with self.connect() as conn:
            for table in ("samples", "cycles", "speedtests", "isp_alerts", "modem_reboots", "provider_checks"):
                conn.execute(f"DELETE FROM {table} WHERE ts < ?", (before_ts,))
            conn.execute('DELETE FROM hidden_incidents WHERE "end" < ?', (before_ts,))
