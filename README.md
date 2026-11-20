# net-monitor

Home internet health monitor meant to run 24/7 on a Raspberry Pi. Every cycle it pings the router and
a few public hosts, queries several DNS resolvers, and makes HTTP requests; every hour it runs a
speedtest. Results go to SQLite and a LAN-only dashboard shows latency, loss, DNS/HTTP times,
speedtests and incidents.

Pure Python 3.11+ standard library, no dependencies. The chart library (uPlot) is vendored so the
dashboard keeps working while the internet is down.

## Run

```bash
cp config.example.toml config.toml
python3 -m netmon -c config.toml
```

Dashboard on `http://<host>:8080`. `?hours=1` in the URL picks the range.

## Cycle states

| State | Meaning |
|---|---|
| `ok` | everything answered within thresholds |
| `degraded` | loss or median latency above thresholds, a target failing, or every HTTP check failing |
| `dns_down` | pings work but every DNS server failed |
| `internet_down` | router answers, no external host does |
| `lan_down` | router and external hosts unreachable |
| `no_data` | gap in the data (monitor or the Pi itself was off) |

Pings taken while a speedtest runs are flagged and never count as `degraded`.

## Speedtest

Downloads from / uploads to `speed.cloudflare.com` with parallel streams for a fixed duration. On a
gigabit link a Pi 3 (100 Mbit Ethernet) caps the result; a Pi 4/5 on Ethernet is fine.

## Roadmap

1. ~~Local MVP: checks, SQLite, dashboard~~
2. Docker image (`python:3.12-slim` + `iputils-ping`), `docker-compose.yml` with `network_mode: host`,
   a volume for `data/`, `restart: unless-stopped`, multi-arch build (arm64) for the Pi
3. Deploy on the Pi; reserve its IP on the router
4. Alerts on incidents (Telegram / ntfy) once there is a week of data to tune thresholds
5. Public IP tracking, daily/weekly report, CSV export
