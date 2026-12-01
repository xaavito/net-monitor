import tomllib
from pathlib import Path

DEFAULTS = {
    "monitor": {"interval_seconds": 30, "retention_days": 60, "flush_seconds": 60, "db_path": "data/netmon.db"},
    "web": {"host": "0.0.0.0", "port": 8080, "pin_file": ""},
    "ping": {"count": 5, "gateway": "auto", "modem": "auto", "targets": []},
    "dns": {"timeout_seconds": 2, "domains": ["google.com"], "servers": []},
    "http": {"timeout_seconds": 5, "targets": []},
    "speedtest": {"enabled": True, "interval_minutes": 60, "duration_seconds": 8, "streams": 4,
                  "night_hours": "", "night_interval_minutes": 240},
    "modem_reboot": {"enabled": False, "user": "admin", "password": "", "degraded_minutes": 15,
                     "min_hours_between": 6, "nightly_at": ""},
    "slack": {"enabled": False, "bot_token": "", "user": "", "degraded_minutes": 10, "recovery_minutes": 2,
              "notify_recovery": True},
    "providers": {"interval_minutes": 15, "pages": [
        {"name": "Cloudflare", "url": "https://www.cloudflarestatus.com", "trace_url": "https://1.1.1.1/cdn-cgi/trace"},
    ]},
    "isp": {"name": "", "asn": 0, "interval_minutes": 10, "max_outage_hours": 12},
    # db_path "" disables it; names maps IP or MAC address -> device name
    "pihole": {"db_path": "", "window_minutes": 15, "names": {}, "signatures": {}},
    "thresholds": {"degraded_loss_pct": 5, "degraded_latency_ms": 150, "degraded_lan_latency_ms": 30},
}


def load(path):
    path = Path(path)
    data = tomllib.loads(path.read_text()) if path.exists() else {}
    config = {section: {**values, **data.get(section, {})} for section, values in DEFAULTS.items()}
    db_path = Path(config["monitor"]["db_path"])
    if not db_path.is_absolute():
        config["monitor"]["db_path"] = str(path.parent.resolve() / db_path)
    return config
