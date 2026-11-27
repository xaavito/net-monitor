# net-monitor

Home internet health monitor meant to run 24/7 on the home server. Every cycle it pings the router and
a few public hosts, queries several DNS resolvers, and makes HTTP requests; every hour it runs a
speedtest. Results go to SQLite and a LAN-only dashboard shows latency, loss, DNS/HTTP times,
speedtests and incidents.

Pure Python 3.11+ standard library, no dependencies. The chart library (uPlot) is vendored so the
dashboard keeps working while the internet is down.

![Overview: traffic light and per-layer status](docs/overview.png)

![Latency and packet loss charts](docs/dashboard.png)

Screenshots are from the first days of the project; the current dashboard also has the modem hop, the ISP light and the incident list.

## Run

```bash
cp config.example.toml config.toml
python3 -m netmon -c config.toml
```

Dashboard on `http://<host>:8080`. `?hours=1` in the URL picks the range.

## Deploy to the server

```bash
deploy/deploy.sh          # ssh host "server" by default
```

Copies the app with rsync and installs/restarts the `netmon` systemd service. `config.toml` is created on
the server only the first time (speedtest every 3 h) and never overwritten. The server runs ufw, so the dashboard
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
| `no_data` | gap in the data (the monitor or its host was off) |

Pings taken while a speedtest runs are flagged and never count as `degraded`.

## ISP outages

Every 10 minutes the monitor asks [IODA](https://ioda.inetintel.cc.gatech.edu/) (Georgia Tech) for outage
alerts on the ISP's network (`[isp] asn` in the config; free API, no key). The dashboard shows a light for
the ISP, and incidents that overlap an ISP outage are marked, which tells a local problem (modem, line)
apart from one affecting the whole ISP. IODA publishes with 10-30 minutes of delay, so the light and the
marks catch up after the fact.

## Speedtest

Downloads from / uploads to `speed.cloudflare.com` with parallel streams for a fixed duration, and
measures latency idle and under load (bufferbloat).

## Modem reboot

With `[modem_reboot] enabled = true`, the monitor reboots the ISP modem over its SSH CLI (`set reboot on`
on the Movistar Askey RTF8115VW) when the modem hop stays slow or unreachable for `degraded_minutes`,
at most once every `min_hours_between`. The dashboard also gets a "Reboot modem" button. The password
lives only in `config.toml` on the server.

The modem sometimes accepts the command and keeps running, so a reboot only counts once the modem
stops answering ping within 60 s; otherwise the command is sent once more, and a second miss is
recorded as failed. A real reboot takes about 3.5 minutes until internet is back.

## Roadmap

1. ~~Local MVP: checks, SQLite, dashboard~~
2. ~~Deploy as a systemd service (first on a Pi 3, now on the home server)~~
3. Alerts on incidents (Telegram / ntfy) once there is a week of data to tune thresholds
4. Public IP tracking, daily/weekly report, CSV export

## License

MIT. The vendored [uPlot](https://github.com/leeoniya/uPlot) is MIT as well.
