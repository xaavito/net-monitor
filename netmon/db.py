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
"""


class Database:
    def __init__(self, path):
        self.path = path
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.executescript(SCHEMA)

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

    def save_speedtest(self, ts, ok, down_mbps, up_mbps, detail):
        with self.connect() as conn:
            conn.execute("INSERT INTO speedtests VALUES (?, ?, ?, ?, ?)", (ts, int(ok), down_mbps, up_mbps, detail))

    def save_isp_alerts(self, alerts):
        with self.connect() as conn:
            conn.executemany("INSERT OR IGNORE INTO isp_alerts VALUES (?, ?, ?, ?, ?)", alerts)

    def prune(self, before_ts):
        with self.connect() as conn:
            for table in ("samples", "cycles", "speedtests", "isp_alerts"):
                conn.execute(f"DELETE FROM {table} WHERE ts < ?", (before_ts,))
