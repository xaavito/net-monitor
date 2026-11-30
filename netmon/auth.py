"""PIN check for state-changing requests, plus the cross-site protections that make it meaningful.

Same module as in server-status, which writes the shared PIN hash file. `python3 -m netmon.auth` hashes a PIN from stdin.
"""
import hashlib
import hmac
import ipaddress
import secrets
import sys
import threading
import time
from pathlib import Path

ITERATIONS = 300_000
CLIENT_HEADER = "X-Requested-By"


def hash_pin(pin):
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), ITERATIONS).hex()
    return f"pbkdf2_sha256${ITERATIONS}${salt}${digest}"


def verify_pin(pin, stored):
    try:
        _, iterations, salt, digest = stored.split("$")
        candidate = hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(salt), int(iterations)).hex()
    except ValueError:
        return False
    return hmac.compare_digest(candidate, digest)


def _hostname(host_header):
    host = (host_header or "").strip().lower()
    if host.startswith("["):
        return host[1:].split("]", 1)[0]
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def lan_only_host(host_header):
    """True for names a public DNS server can't hand out (IP literals, localhost, single-label or .lan names):
    a page on the internet can't reach the app under them, which defeats DNS rebinding."""
    host = _hostname(host_header)
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return bool(host) and (host == "localhost" or "." not in host or host.endswith(".lan"))


class Guard:
    """Accepts a request only from the app's own page (same origin, LAN-only name, custom header) with the right PIN.
    The custom header forces a CORS preflight that the app never answers, so other sites can't send it."""

    def __init__(self, pin_file, client_name, max_failures=5, lockout_seconds=300):
        self.pin_file = Path(pin_file) if pin_file else None
        self.client_name = client_name
        self.max_failures = max_failures
        self.lockout_seconds = lockout_seconds
        self.failures = []
        self.lock = threading.Lock()

    def pin_hash(self):
        try:
            return self.pin_file.read_text().strip() if self.pin_file else ""
        except OSError:
            return ""

    def pin_required(self):
        return bool(self.pin_file)

    def check_origin(self, headers):
        """None when the request comes from the app's own page, otherwise the reason."""
        host = headers.get("Host", "")
        if not lan_only_host(host):
            return "unknown host name"
        if headers.get(CLIENT_HEADER) != self.client_name:
            return "missing client header"
        origin = headers.get("Origin")
        if origin and origin.split("://", 1)[-1].lower() != host.lower():
            return "cross-site request"
        return None

    def check(self, headers, pin):
        """(ok, http_status, error)."""
        reason = self.check_origin(headers)
        if reason:
            return False, 403, reason
        if not self.pin_required():
            return True, 200, None
        stored = self.pin_hash()
        if not stored:
            return False, 503, "no PIN set on the server"
        with self.lock:
            now = time.time()
            self.failures = [t for t in self.failures if now - t < self.lockout_seconds]
            if len(self.failures) >= self.max_failures:
                return False, 429, f"too many wrong PINs, try again in {self.lockout_seconds // 60} minutes"
            if verify_pin(str(pin or ""), stored):
                self.failures.clear()
                return True, 200, None
            self.failures.append(now)
            time.sleep(1)
            return False, 401, "wrong PIN"


if __name__ == "__main__":
    pin = sys.stdin.readline().rstrip("\n")
    if len(pin) < 4:
        sys.exit("PIN too short (4 characters minimum)")
    print(hash_pin(pin))
