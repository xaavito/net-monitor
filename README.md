# net-monitor

Home internet health monitor meant to run 24/7 on an always-on machine in the LAN (a Raspberry Pi, a
home server or a Mac). Every 30 s it pings the router, the ISP modem and
a few public hosts, queries several DNS resolvers, and makes HTTP requests; every hour (every 4 at night) it runs a speedtest. Results go to SQLite and a LAN-only dashboard shows latency, loss, DNS/HTTP times,
speedtests and incidents.

Pure Python 3.11+ standard library, no dependencies. The chart library (uPlot) is vendored so the
dashboard keeps working while the internet is down.

![Overview: traffic light and per-layer status](docs/overview.png)

![Latency and packet loss charts](docs/dashboard.png)

Screenshots are from the first days of the project; the current dashboard also has the modem hop, the ISP and provider lights, the incident list and the
speedtest history.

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
It also works on a phone: below 600 px the range buttons and actions take full rows.

## Configuration

Everything lives in `config.toml`; `config.example.toml` documents every option. The defaults work on
most networks. The ones worth a look:

| Option | What to set |
|---|---|
| `[ping] gateway` | `"auto"` detects the default gateway; set an IP to override it |
| `[ping] modem` | `"auto"` monitors the 2nd hop when it is a private address that answers ping (double NAT: a mesh or router behind the ISP modem). Set `""` if you have no double NAT and the monitor still picks an ISP router |
| `[dns] servers` | the `"gateway"` entry queries your router's resolver; it only counts once the router has answered, so routers without DNS are fine |
| `[isp]` | `asn = "auto"` detects the ISP of the current connection; a number fixes it, `0` turns the ISP light off |
| `[speedtest] interval_minutes` | how often to measure; each run moves some data |
| `[modem_reboot]` | off by default, see below |
| `[slack]` | off by default; direct message to one person when the connection stays bad, see below |
| `[providers]` | status pages read next to incidents (Cloudflare by default), see below |
| `[web] pin_file` | PIN for the dashboard's "Reboot modem" button, see below |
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
alerts on the ISP's network (free API, no key). The dashboard shows a light for
the ISP, and incidents that overlap an ISP outage are marked, which tells a local problem (modem, line)
apart from one affecting the whole ISP. IODA publishes with 10-30 minutes of delay, so the light and the
marks catch up after the fact.

Which ISP: with `asn = "auto"` (the example's default) the monitor asks [RIPEstat](https://stat.ripe.net/)
for the public IP of the connection and the network (ASN) it belongs to, and takes the ISP's registered
name. It re-checks every 6 hours, so a laptop that moves from home to the office follows along; alerts
are stored per ASN, so two ISPs never mix. A number in `asn` fixes the ISP; `0` turns the light off.

## Provider status pages

The public hosts the checks go through have their own outages and maintenance. Every 15 minutes, and
right away when a cycle goes bad (at most every 5 minutes), the monitor reads their status pages
(any [Statuspage.io](https://www.atlassian.com/software/statuspage) page, through its
`/api/v2/summary.json`). Each provider gets a light in the dashboard, and each incident lists what the
providers reported around it.

Cloudflare is on by default. Its page always lists a dozen data centers (PoPs) in maintenance somewhere,
so the monitor first asks `https://1.1.1.1/cdn-cgi/trace` which one this connection reaches (`colo`,
e.g. `EZE`) and keeps that history: only notices about the current data center, or about the one it
usually reaches (the most frequent in the last 7 days), count, plus major or critical incidents. When the
connection lands on another data center than usual, that shows too. This is what explained a day of
~100 ms and 5-8% loss to 1.1.1.1 while Google stayed at 8 ms: São Paulo and Santiago were under
maintenance, and the traffic went to Rio de Janeiro.

Cloudflare marks a data center in maintenance on its component, often without a maintenance event, so
the component status is what counts. Google Public DNS and Quad9 have no Statuspage-style page, so
they are not covered. Add other pages under `[providers]`; `pages = []` turns this off.

## Incidents

Consecutive bad cycles are grouped into incidents (degraded, DNS down, internet down, router unreachable),
plus gaps in the data (`no_data`) and modem reboots. The list in the dashboard:

- **Range:** by default it follows the chart buttons (1h to 30d). The selector next to the title switches
  it to the **last N days** or to **between two dates** (both days included, in the browser's time zone).
  The choice is remembered in the browser. Data older than `retention_days` (60 by default) is gone.
- **What happened:** under the reason, each incident has a one-line summary of what it hit
  ("Lost 63 of 300 packets to the internet (21%)", "DNS: 16 of 16 queries failed", "Nothing lost;
  internet pings up to 260 ms"). Clicking it lists every check during the incident: per router, modem
  and internet target the packets lost out of those sent, per DNS server and web check the failed
  attempts, and the average and worst latency of each. While an incident is ongoing the last few minutes
  may be missing, since checks are written to disk every `flush_seconds`.
- **Providers:** a badge with what a provider's status page reported around the incident, e.g.
  "Cloudflare: via GIG instead of GRU · São Paulo, Brazil - (GRU): under maintenance". Only readings
  from the last `interval_minutes` before the incident and up to 5 minutes after it count.
- **Delete:** the ✕ on a row removes that incident from the list, after a confirmation. It is hidden,
  not erased: the charts and the "OK cycles" figure keep the underlying data. A hidden incident that is
  still ongoing stays hidden while it lasts.

The API behind it: `GET /api/incidents?hours=N` or `?from=<epoch>&to=<epoch>`, and
`POST /api/incidents/hide` with `{"state", "start", "end"}` from a listed incident.

## API

All JSON, LAN only: `GET /api/status` (current state and lights), `GET /api/series?kind=ping&hours=N`
(chart data), `GET /api/speedtests` (history, same range parameters as incidents), `GET /api/incidents`
(see above), and from the dashboard only `POST /api/speedtest` (run one now) and `POST /api/modem/reboot`.

## Slack alerts

With a `[slack]` section enabled, the monitor sends a direct message to one person:

- **When a problem lasts** `degraded_minutes` (10 by default). Shorter ones send nothing. A problem that
  flaps (bad, briefly ok, bad again) counts as one until the connection stays ok for `recovery_minutes`.
- **When it recovers**, with how long it lasted and any modem reboot in between (`notify_recovery`).
- **While the internet is down** nothing can reach Slack: the alert waits and, once the connection is
  back and stable, goes out as a single summary ("Connection was internet down from 14:02 to 14:17").
  Messages that can't be sent within 24 h are dropped.

Setup, once per workspace (an admin may need to approve the app):

1. At [api.slack.com/apps](https://api.slack.com/apps): **Create New App → From scratch**, pick the workspace.
2. **OAuth & Permissions → Bot Token Scopes:** add `chat:write` (not under User Token Scopes). Then
   **Install to Workspace**. Name and icon of the sender: **Basic Information → Display Information**;
   `docs/slack-icon.png` (1024×1024, source in `docs/slack-icon.svg`) is ready to upload.
3. Copy the **Bot User OAuth Token** (`xoxb-...`) into `bot_token`. Not the User OAuth Token
   (`xoxp-...`) shown on the same page: that one posts as you, and the monitor refuses it.
4. In the person's Slack profile: **⋮ → Copy member ID**, into `user`. Set `enabled = true`.
5. Check it: `python3 -m netmon -c config.toml --test-slack` sends a test message and exits. Then
   restart the monitor.

Errors like `invalid_auth` or `missing_scope` mean the token or its scope is wrong; they show in the logs.

## Speedtest

Downloads from / uploads to `speed.cloudflare.com` with parallel streams for a fixed duration, and
measures latency idle and under load (bufferbloat).

Each test moves a few hundred MB, so they are spaced out: every `interval_minutes` (60) during the day
and every `night_interval_minutes` (240) inside `night_hours` ("23:00-07:00" in the example; "" turns
the night schedule off). The schedule counts from the last test, manual ones from the dashboard
included, and a restart doesn't trigger an extra one.

Cloudflare rate-limits its speed endpoints per public IP (HTTP 429), which happens sooner on a shared
office connection. A test that can't move any data is recorded as failed with the reason, instead of as
0 Mbps, so it doesn't drag the averages down.

Besides the two charts, the **Speedtest history** card lists every test (download, upload, idle latency
and latency while downloading and uploading; failed tests with their error) and sums up the range:
number of tests and failures, and the average, minimum and maximum of download, upload and idle
latency. It has the same range selector as the incidents: the charts' range, the last N days, or
between two dates.

## Modem reboot

Off by default. With `[modem_reboot] enabled = true` and the modem's password set, the monitor reboots the
ISP modem over SSH when the modem hop stays slow or unreachable for `degraded_minutes`, at most once every
`min_hours_between`. `nightly_at = "HH:MM"` adds a daily reboot. The dashboard also gets a "Reboot modem" button. Keep the password only in
`config.toml` on the host running the monitor.

It only works with the **Movistar Askey RTF8115VW** (Movistar Argentina), whose SSH CLI reboots with
`set reboot on`. Other modems need their own command in `netmon/modem.py`; on one without SSH the reboot
just fails and is recorded as failed.

Set `[web] pin_file` to a PIN hash file (one line, written by [server-status](https://github.com/xaavito/server-status)' `deploy/set-pin.sh`) so the
button asks for a PIN. Whatever the setting, the dashboard's buttons only work from the dashboard itself: requests
need a custom header (which other sites can't send without a CORS preflight that netmon never grants) and a
LAN-only host name, which blocks cross-site requests and DNS rebinding.

The modem sometimes accepts the command and keeps running, so a reboot only counts once the modem
stops answering ping within 60 s; otherwise the command is sent once more, and a second miss is
recorded as failed. A real reboot takes about 3.5 minutes until internet is back.

## Roadmap

1. ~~Local MVP: checks, SQLite, dashboard~~
2. ~~Deploy as a systemd service (first on a Pi 3, now on the home server)~~
3. ~~Alerts on incidents: Slack direct messages~~
4. ~~Incidents by date range, and deleting them from the list~~
5. ~~Provider status pages (Cloudflare) next to incidents~~
6. More alert channels (Telegram, ntfy)
7. Public IP tracking, daily/weekly report, CSV export

## License

MIT. The vendored [uPlot](https://github.com/leeoniya/uPlot) is MIT as well.
