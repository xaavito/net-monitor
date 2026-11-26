import os
import subprocess
import time
from pathlib import Path

ASKPASS = Path(__file__).parent / "askpass.sh"


def reboot(host, user, password, known_hosts):
    """Asks the modem to reboot through its reduced SSH CLI (Askey RTF8115VW: `set reboot on`). Returns the CLI output."""
    # The CLI only answers on an interactive session, and its dropbear only offers ssh-rsa host keys
    cmd = [
        "ssh", "-tt",
        "-o", "HostKeyAlgorithms=+ssh-rsa", "-o", "PubkeyAcceptedAlgorithms=+ssh-rsa",
        "-o", f"UserKnownHostsFile={known_hosts}", "-o", "StrictHostKeyChecking=accept-new",
        "-o", "PubkeyAuthentication=no", "-o", "PreferredAuthentications=password,keyboard-interactive",
        "-o", "NumberOfPasswordPrompts=1", "-o", "ConnectTimeout=15",
        f"{user}@{host}",
    ]
    env = {**os.environ, "SSH_ASKPASS": str(ASKPASS), "SSH_ASKPASS_REQUIRE": "force", "NETMON_MODEM_PASSWORD": password}
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, start_new_session=True)
    try:
        time.sleep(5)
        # Only `on` is accepted (1/true/yes/now answer "Invalid input value")
        proc.stdin.write(b"set reboot on\r\n")
        proc.stdin.flush()
        time.sleep(5)
        proc.stdin.write(b"exit\r\n")
        proc.stdin.flush()
        out, _ = proc.communicate(timeout=20)
    except (subprocess.TimeoutExpired, BrokenPipeError):
        # A reboot drops the session before `exit`
        proc.kill()
        out, _ = proc.communicate()
    text = out.decode(errors="replace").replace("\r", "")
    # No CLI prompt means the session never opened (timeout, refused, bad password)
    if " > " not in text or "Invalid" in text:
        raise RuntimeError(text.strip()[-300:] or "no output from ssh")
    return text.strip()
