# net-monitor

Home internet health monitor meant to run 24/7 on an always-on machine in the LAN (a Raspberry Pi, a
home server or a Mac). Every cycle it pings the router and
a few public hosts, queries several DNS resolvers, and makes HTTP requests; every hour it runs a speedtest. Results go to SQLite and a LAN-only dashboard shows latency, loss, DNS/HTTP times,
speedtests and incidents.

Pure Python 3.11+ standard library, no dependencies. The chart library (uPlot) is vendored so the
dashboard keeps working while the internet is down.

![Overview: traffic light and per-layer status](docs/overview.png)

![Latency and packet loss charts](docs/dashboard.png)

Screenshots are from the first days of the project; the current dashboard also has the modem hop, the ISP light and the incident list.

## Requirements

- **Python 3.11 or newer** (it uses `tomllib`). Nothing to `pip install`.
- The system `ping`, run as a regular user. Linux and macOS are supported.
- Optional: a Pi-hole on the same host (names the LAN clients active before each incident) and an ISP
  modem with an SSH CLI (automatic modem reboot, see below).

Check your version with `python3 --version`. On **macOS** the `python3` that ships with the system is 3.9,
so install a newer one:

```bash
brew install python@3.12        # then run netmon with python3.12
```

Avoid the python.org installer, or run its `Install Certificates.command` afterwards: without it some
HTTPS checks fail with `CERTIFICATE_VERIFY_FAILED`. On **Debian/Ubuntu/Raspberry Pi OS**, bookworm (12)
and later already ship Python 3.11+.

## Run

```bash
git clone https://github.com/xaavito/net-monitor.git
cd net-monitor
cp config.example.toml config.toml   # then edit it, see Configuration
python3 -m netmon -c config.toml
```

Dashboard on `http://<host>:8080`. `?hours=1` in the URL picks the range. Data goes to `data/netmon.db`.

## Configuration

Everything lives in `config.toml`; `config.example.toml` documents every option. The defaults work on
most networks. The ones worth a look:

| Option | What to set |
|---|---|
| `[ping] gateway` | `"auto"` detects the default gateway; set an IP to override it |
| `[ping] modem` | `"auto"` monitors the 2nd hop when it is a private address that answers ping (double NAT: a mesh or router behind the ISP modem). Set `""` if you have no double NAT and the monitor still picks an ISP router |
| `[dns] servers` | the `"gateway"` entry queries your router's resolver; it only counts once the router has answered, so routers without DNS are fine |
| `[isp]` | off by default; set your ISP's `asn` and `name` to get the ISP outage light (how to find it is in the example) |
| `[speedtest] interval_minutes` | how often to measure; each run moves some data |
| `[modem_reboot]` | off by default, see below |
| `[pihole]` | path to Pi-hole's `pihole-FTL.db` (`""` disables it), plus optional device names and domain signatures |

Keep the dashboard on the LAN: it has no authentication. Never port-forward it on the router.

## Run it as a service

### Linux (systemd)

`deploy/netmon.service` is a unit template: it runs `/usr/bin/python3 -m netmon -c config.toml` as your
user, starts on boot and restarts after a crash. That `python3` must be 3.11 or newer.

**On the machine itself**, from the cloned folder:

```bash
cp config.example.toml config.toml   # once; edit it
sed -e "s|__USER__|$(whoami)|" -e "s|__DIR__|$(pwd)|" deploy/netmon.service \
  | sudo tee /etc/systemd/system/netmon.service > /dev/null
sudo systemctl daemon-reload
sudo systemctl enable --now netmon
systemctl status netmon
```

After a `git pull`, apply the update with `sudo systemctl restart netmon`. To remove it:
`sudo systemctl disable --now netmon && sudo rm /etc/systemd/system/netmon.service`.

**From another machine**, `deploy/deploy.sh` does the same over SSH:

```bash
deploy/deploy.sh my-server          # ssh host, "server" by default
```

It copies the app with rsync to `~/net-monitor` on that host, creates `config.toml` from the example the
first time only (never overwritten afterwards), and installs and restarts the service. The SSH user needs
`sudo`.

Either way, logs are in `journalctl -u netmon -f`.

If the host runs a firewall, open the dashboard port to the LAN only, e.g. with ufw:

```bash
sudo ufw allow proto tcp from 192.168.1.0/24 to any port 8080 comment "netmon dashboard (LAN only)"
```

### macOS (launchd)

Save as `~/Library/LaunchAgents/com.example.netmon.plist`, fixing the two paths:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.example.netmon</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/homebrew/bin/python3.12</string>
    <string>-m</string><string>netmon</string>
    <string>-c</string><string>config.toml</string>
  </array>
  <key>WorkingDirectory</key><string>/Users/you/net-monitor</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardErrorPath</key><string>/Users/you/net-monitor/data/netmon.log</string>
</dict>
</plist>
```

```bash
launchctl load ~/Library/LaunchAgents/com.example.netmon.plist     # unload to stop it
```

The Mac must stay awake for the monitor to run; while it sleeps the dashboard shows `no_data`.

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

Off by default. With `[modem_reboot] enabled = true` and the modem's password set, the monitor reboots the
ISP modem over SSH when the modem hop stays slow or unreachable for `degraded_minutes`, at most once every
`min_hours_between`. The dashboard also gets a "Reboot modem" button. Keep the password only in
`config.toml` on the host running the monitor.

It only works with the **Movistar Askey RTF8115VW** (Movistar Argentina), whose SSH CLI reboots with
`set reboot on`. Other modems need their own command in `netmon/modem.py`; on one without SSH the reboot
just fails and is recorded as failed.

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
