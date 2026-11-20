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

## Deploy to the Pi

```bash
deploy/deploy.sh          # ssh host "pi" by default
```

Copies the app with rsync and installs/restarts the `netmon` systemd service. `config.toml` is created on
the Pi only the first time (speedtest every 3 h) and never overwritten. The Pi runs ufw, so the dashboard
port needs a LAN-only rule:

```bash
sudo ufw allow proto tcp from 192.168.68.0/24 to any port 8080 comment "netmon dashboard (LAN only)"
```

Logs: `journalctl -u netmon -f`.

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

## ISP outages

Every 10 minutes the monitor asks [IODA](https://ioda.inetintel.cc.gatech.edu/) (Georgia Tech) for outage
alerts on the ISP's network (`[isp] asn` in the config; free API, no key). The dashboard shows a light for
the ISP, and incidents that overlap an ISP outage are marked, which tells a local problem (modem, line)
apart from one affecting the whole ISP. IODA publishes with 10-30 minutes of delay, so the light and the
marks catch up after the fact.

## Speedtest

Downloads from / uploads to `speed.cloudflare.com` with parallel streams for a fixed duration. The Pi 3
Model B has 10/100 Ethernet, so it measures at most ~92 down / ~84 up; it detects degradation below that,
not the full plan speed.

## Roadmap

1. ~~Local MVP: checks, SQLite, dashboard~~
2. ~~Deploy on the Pi 3 as a systemd service (lighter than Docker on 1 GB of RAM)~~
3. Alerts on incidents (Telegram / ntfy) once there is a week of data to tune thresholds
4. Public IP tracking, daily/weekly report, CSV export
