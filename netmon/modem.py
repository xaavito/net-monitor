import os
import subprocess
import time
from pathlib import Path

ASKPASS = Path(__file__).parent / "askpass.sh"


def reboot(host, user, password, known_hosts, dry_run=False):
    """Reboots the modem through its reduced SSH CLI (Askey RTF8115VW: `set reboot`). Returns the CLI output."""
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
    command = "show device_model" if dry_run else "set reboot"
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            env=env, start_new_session=True)
    try:
        time.sleep(5)
        proc.stdin.write(f"{command}\r\n".encode())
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
