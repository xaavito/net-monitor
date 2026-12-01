import gzip
import ipaddress
import json
import random
import re
import os
import socket
import ssl
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from urllib.parse import urlencode
from dataclasses import dataclass

USER_AGENT = "netmon/0.1"
IODA_ALERTS_URL = "https://api.ioda.inetintel.cc.gatech.edu/v2/outages/alerts"
LOSS_RE = re.compile(r"([\d.]+)% packet loss")
RTT_RE = re.compile(r"= ([\d.]+)/([\d.]+)/([\d.]+)(?:/([\d.]+))? ms")

SSL_CONTEXT = ssl.create_default_context()
# python.org builds on macOS ship without a CA bundle
if not SSL_CONTEXT.get_ca_certs() and os.path.exists("/etc/ssl/cert.pem"):
    SSL_CONTEXT.load_verify_locations("/etc/ssl/cert.pem")


def _open(request, timeout):
    return urllib.request.urlopen(request, timeout=timeout, context=SSL_CONTEXT)


@dataclass
class Sample:
    kind: str
    target: str
    ok: bool
    latency_ms: float | None = None
    loss_pct: float | None = None
    jitter_ms: float | None = None
    detail: str | None = None


def default_gateway():
    if sys.platform == "darwin":
        out = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True).stdout
        match = re.search(r"gateway: (\S+)", out)
        return match.group(1) if match else None
    try:
        with open("/proc/net/route") as f:
            for line in f.readlines()[1:]:
                fields = line.split()
                if fields[1] == "00000000":
                    return socket.inet_ntoa(struct.pack("<L", int(fields[2], 16)))
    except OSError:
        pass
    return None


def private_hop(ttl, probe_host="1.1.1.1"):
    """Address of the router `ttl` hops away, if it is a private one (a modem behind the gateway)."""
    ttl_flag = "-m" if sys.platform == "darwin" else "-t"
    wait = "1000" if sys.platform == "darwin" else "1"
    try:
        out = subprocess.run(["ping", "-n", "-c", "1", "-W", wait, ttl_flag, str(ttl), probe_host],
                             capture_output=True, text=True, timeout=5).stdout
    except subprocess.TimeoutExpired:
        return None
    match = re.search(r"[Ff]rom (\d+\.\d+\.\d+\.\d+)", out)
    if not match:
        return None
    return match.group(1) if ipaddress.ip_address(match.group(1)).is_private else ""


def ping(name, host, count):
    # -W is milliseconds on macOS and seconds on Linux
    wait = "1000" if sys.platform == "darwin" else "1"
    cmd = ["ping", "-n", "-c", str(count), "-i", "0.2", "-W", wait, host]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=count + 5).stdout
    except subprocess.TimeoutExpired:
        return Sample("ping", name, False, loss_pct=100.0, detail="timeout")
    loss = LOSS_RE.search(out)
    rtt = RTT_RE.search(out)
    loss_pct = float(loss.group(1)) if loss else 100.0
    if not rtt:
        return Sample("ping", name, False, loss_pct=loss_pct, detail=host)
    jitter = float(rtt.group(4)) if rtt.group(4) else None
    return Sample("ping", name, loss_pct < 100, float(rtt.group(2)), loss_pct, jitter, host)


def _dns_packet(query_id, domain):
    header = struct.pack(">HHHHHH", query_id, 0x0100, 1, 0, 0, 0)
    qname = b"".join(bytes([len(part)]) + part.encode() for part in domain.split(".")) + b"\0"
    return header + qname + struct.pack(">HH", 1, 1)


def dns(name, server, domain, timeout):
    query_id = random.randint(0, 0xFFFF)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(timeout)
        start = time.perf_counter()
        try:
            sock.sendto(_dns_packet(query_id, domain), (server, 53))
            while True:
                data, _ = sock.recvfrom(4096)
                if len(data) >= 12 and struct.unpack(">H", data[:2])[0] == query_id:
                    break
        except OSError as e:
            return Sample("dns", name, False, detail=f"{domain}: {e or 'timeout'}")
    elapsed = (time.perf_counter() - start) * 1000
    flags, _, answers = struct.unpack(">HHH", data[2:8])
    rcode = flags & 0x0F
    ok = rcode == 0 and answers > 0
    return Sample("dns", name, ok, elapsed, detail=domain if ok else f"{domain}: rcode={rcode}")


def http(name, url, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    start = time.perf_counter()
    try:
        with _open(request, timeout) as response:
            response.read()
            status = response.status
    except Exception as e:
        return Sample("http", name, False, detail=str(e)[:200])
    return Sample("http", name, status < 400, (time.perf_counter() - start) * 1000, detail=str(status))


def _ripestat(path, timeout):
    request = urllib.request.Request(f"https://stat.ripe.net/data/{path}", headers={"User-Agent": USER_AGENT})
    with _open(request, timeout) as response:
        return json.load(response)["data"]


def lookup_isp(timeout=15):
    """(asn, name) of the network this host reaches the internet through, from RIPEstat (free, no key)."""
    ip = _ripestat("whats-my-ip/data.json", timeout)["ip"]
    asn = int(_ripestat(f"network-info/data.json?resource={ip}", timeout)["asns"][0])
    holder = _ripestat(f"as-overview/data.json?resource=AS{asn}", timeout).get("holder") or f"AS{asn}"
    # "AS27747 - Telecentro S.A." -> "Telecentro S.A."
    return asn, re.sub(r"^AS\d+\s*-\s*", "", holder)


def ioda_alerts(asn, since, until, timeout=20):
    """IODA outage alerts for an ISP: a non-normal level opens an outage, the next normal one closes it."""
    query = urlencode({"entityType": "asn", "entityCode": asn, "from": int(since), "until": int(until)})
    request = urllib.request.Request(f"{IODA_ALERTS_URL}?{query}", headers={"User-Agent": USER_AGENT})
    with _open(request, timeout) as response:
        data = json.load(response)["data"]
    return [(a["time"], a["datasource"], a["level"], a["value"], a["historyValue"]) for a in data]


def fetch_json(url, timeout=15):
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept-Encoding": "gzip"})
    with _open(request, timeout) as response:
        body = response.read()
        if response.headers.get("Content-Encoding") == "gzip":
            body = gzip.decompress(body)
    return json.loads(body)


def cloudflare_colo(trace_url, timeout=10):
    """The Cloudflare data center (IATA code, e.g. "EZE") this connection reaches, from /cdn-cgi/trace."""
    request = urllib.request.Request(trace_url, headers={"User-Agent": USER_AGENT})
    with _open(request, timeout) as response:
        fields = dict(line.split("=", 1) for line in response.read().decode().splitlines() if "=" in line)
    return fields.get("colo")


def _download(make_request, deadline, totals, index, errors):
    while time.perf_counter() < deadline:
        try:
            with _open(make_request(), 10) as response:
                while time.perf_counter() < deadline:
                    chunk = response.read(64 * 1024)
                    if not chunk:
                        break
                    totals[index] += len(chunk)
        except Exception as e:
            errors.append(e)
            return


def _upload(make_request, deadline, totals, index, errors):
    # Counted per completed POST, so payloads stay small to limit the error at the deadline
    while time.perf_counter() < deadline:
        request = make_request()
        try:
            with _open(request, 10) as response:
                response.read()
        except Exception as e:
            errors.append(e)
            return
        totals[index] += len(request.data)


def _measure(worker, make_request, duration, streams, direction):
    totals, errors = [0] * streams, []
    start = time.perf_counter()
    deadline = start + duration
    threads = [threading.Thread(target=worker, args=(make_request, deadline, totals, i, errors)) for i in range(streams)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(duration + 15)
    # Nothing moved: a rate limit (Cloudflare answers 429) or an outage, not a 0 Mbps connection
    if not sum(totals):
        raise RuntimeError(f"{direction} failed: {errors[0] if errors else 'no data transferred'}")
    return sum(totals) * 8 / (time.perf_counter() - start) / 1e6


def _loaded_ping(host, duration, measure):
    """Runs `measure` while pinging `host`; returns its result and the average ping latency meanwhile."""
    result = {}
    pinger = threading.Thread(target=lambda: result.update(sample=ping("load", host, max(1, int(duration / 0.2) - 5))))
    pinger.start()
    value = measure()
    pinger.join(duration + 10)
    sample = result.get("sample")
    return value, sample.latency_ms if sample else None


def speedtest(duration, streams, latency_host="1.1.1.1"):
    """Throughput in Mbps against speed.cloudflare.com, with parallel streams, plus latency idle and under load."""
    payload = random.randbytes(2_000_000)

    def down_request():
        return urllib.request.Request("https://speed.cloudflare.com/__down?bytes=50000000",
                                      headers={"User-Agent": USER_AGENT})

    def up_request():
        return urllib.request.Request("https://speed.cloudflare.com/__up", data=payload, method="POST",
                                      headers={"User-Agent": USER_AGENT, "Content-Type": "application/octet-stream"})

    idle = ping("idle", latency_host, 10).latency_ms
    down, down_ms = _loaded_ping(latency_host, duration, lambda: _measure(_download, down_request, duration, streams, "download"))
    up, up_ms = _loaded_ping(latency_host, duration, lambda: _measure(_upload, up_request, duration, streams, "upload"))
    return {"down_mbps": round(down, 2), "up_mbps": round(up, 2),
            "idle_ms": idle, "down_loaded_ms": down_ms, "up_loaded_ms": up_ms}
