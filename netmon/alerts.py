import json
import logging
import threading
import time
import urllib.request

from . import checks

SLACK_POST_URL = "https://slack.com/api/chat.postMessage"
# Retrying can't fix these: the token, scope or recipient is wrong
FATAL_SLACK_ERRORS = {"invalid_auth", "not_authed", "account_inactive", "token_revoked", "missing_scope",
                      "channel_not_found", "user_not_found", "not_allowed_token_type"}
RETRY_SECONDS = 30
MAX_QUEUE_AGE = 86400
SEVERITY = {"degraded": 1, "dns_down": 2, "internet_down": 3, "lan_down": 4}
LABELS = {"degraded": "degraded", "dns_down": "DNS down", "internet_down": "internet down", "lan_down": "router unreachable"}

log = logging.getLogger("netmon.alerts")


def slack_configured(cfg):
    return bool(cfg["enabled"] and cfg["bot_token"] and cfg["user"])


def slack_token_problem(cfg):
    """Why the token can't be used, or None. Only bot tokens: a user token (xoxp-) posts as that person."""
    if not cfg["bot_token"].startswith("xoxb-"):
        return "bot_token must be the Bot User OAuth Token (xoxb-...); a user token would post as a person"
    return None


def post_to_slack(cfg, text, timeout=10):
    """Sends `text` to the configured user. Raises on failure; RuntimeError with the Slack error code if Slack refused it."""
    body = json.dumps({"channel": cfg["user"], "text": text, "unfurl_links": False}).encode()
    request = urllib.request.Request(SLACK_POST_URL, data=body, headers={
        "Content-Type": "application/json; charset=utf-8", "Authorization": f"Bearer {cfg['bot_token']}",
    })
    with checks._open(request, timeout) as response:
        result = json.load(response)
    if not result.get("ok"):
        raise RuntimeError(result.get("error", "unknown Slack error"))


def clock(ts):
    same_day = time.strftime("%F", time.localtime(ts)) == time.strftime("%F")
    return time.strftime("%H:%M" if same_day else "%b %d %H:%M", time.localtime(ts))


def minutes(seconds):
    return f"{max(1, round(seconds / 60))} min"


class SlackAlerts:
    """Messages one Slack user when the connection stays bad, and again when it recovers.

    Problems shorter than `degraded_minutes` send nothing. Messages that can't go out (the internet is down)
    wait in a queue; if the problem ended before its alert went out, both are sent as one summary.
    """

    def __init__(self, cfg, db):
        self.cfg = cfg
        self.db = db
        self.enabled = slack_configured(cfg)
        if self.enabled and slack_token_problem(cfg):
            log.error("slack alerts disabled: %s", slack_token_problem(cfg))
            self.enabled = False
        self.bad_since = None
        self.ok_since = None
        self.worst = None
        self.reasons = []
        self.alerted = False
        self.queue = []  # [ts, kind, text]; kind "alert" or "recovery"
        self.lock = threading.Lock()
        self.wake = threading.Event()
        if self.enabled:
            threading.Thread(target=self._sender, name="slack", daemon=True).start()

    def observe(self, ts, state, reason):
        if not self.enabled:
            return
        if state in SEVERITY:
            self.ok_since = None
            if self.bad_since is None:
                self.bad_since, self.worst, self.reasons, self.alerted = ts, state, [], False
            if SEVERITY[state] > SEVERITY[self.worst]:
                self.worst = state
            if reason and reason not in self.reasons and len(self.reasons) < 3:
                self.reasons.append(reason)
            if not self.alerted and ts - self.bad_since >= self.cfg["degraded_minutes"] * 60:
                self.alerted = True
                self._enqueue(ts, "alert", self._alert_text(ts))
        elif state == "ok" and self.bad_since is not None:
            # A single good cycle inside a flapping problem doesn't end it
            self.ok_since = self.ok_since or ts
            if ts - self.ok_since < self.cfg["recovery_minutes"] * 60:
                return
            if self.alerted:
                self._recovered(self.ok_since)
            self.bad_since = self.ok_since = None

    def _alert_text(self, ts):
        detail = "; ".join(self.reasons)
        return (f":warning: Connection {LABELS[self.worst]} since {clock(self.bad_since)} "
                f"({minutes(ts - self.bad_since)} so far){': ' + detail if detail else ''}")

    def _recovered(self, ts):
        lasted = ts - self.bad_since
        text = f":white_check_mark: Connection back to normal at {clock(ts)} after {minutes(lasted)}"
        reboots = self._modem_reboots(self.bad_since, ts)
        if reboots:
            text += f". Modem rebooted at {', '.join(reboots)}"
        with self.lock:
            unsent = [m for m in self.queue if m[1] == "alert"]
            if not unsent and not self.cfg["notify_recovery"]:
                return
            if unsent:
                # The alert never went out: send one summary instead of a stale alert plus a recovery
                self.queue = [m for m in self.queue if m[1] != "alert"]
                detail = "; ".join(self.reasons)
                text = (f":warning: Connection was {LABELS[self.worst]} from {clock(self.bad_since)} to {clock(ts)} "
                        f"({minutes(lasted)}){': ' + detail if detail else ''}")
                if reboots:
                    text += f". Modem rebooted at {', '.join(reboots)}"
        self._enqueue(ts, "recovery", text)

    def _modem_reboots(self, since, until):
        with self.db.connect() as conn:
            rows = conn.execute("SELECT ts FROM modem_reboots WHERE ok = 1 AND ts BETWEEN ? AND ?", (since, until)).fetchall()
        return [clock(r["ts"]) for r in rows]

    def _enqueue(self, ts, kind, text):
        with self.lock:
            self.queue.append([ts, kind, text])
        log.info("slack %s queued: %s", kind, text)
        self.wake.set()

    def _sender(self):
        while True:
            self.wake.wait(RETRY_SECONDS)
            self.wake.clear()
            while True:
                with self.lock:
                    self.queue = [m for m in self.queue if time.time() - m[0] < MAX_QUEUE_AGE]
                    if not self.queue:
                        break
                    message = self.queue[0]
                    # Back online but not yet confirmed: hold a late alert, it may become a summary
                    if message[1] == "alert" and self.ok_since is not None:
                        break
                try:
                    post_to_slack(self.cfg, message[2])
                except RuntimeError as e:
                    if str(e) not in FATAL_SLACK_ERRORS:
                        log.warning("slack refused the message, will retry: %s", e)
                        break
                    log.error("slack refused the message, dropping it: %s", e)
                except Exception as e:
                    log.info("slack unreachable, will retry: %s", e)
                    break
                with self.lock:
                    if self.queue and self.queue[0] is message:
                        self.queue.pop(0)
