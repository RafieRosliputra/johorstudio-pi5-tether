"""Find the Pi without looking up its IP (rafi 2026-12-14: 'jstether.local tak boleh buka,
kena masuk router setting cari IP').

1. mDNS names: hostname 'tether' -> tether.local, plus alias jstether.local
   (avahi-publish, re-published whenever the IP changes). AP modes also answer both
   names (and 10.42.0.1) from the Pi's own DNS.
2. Push the link to Rafi's phone with ntfy whenever the IP changes (modes with internet:
   SERVER / HOTSPOT TABLET). Notification tap opens http://<ip>/ - no router, no IP typing.
   Phone: install the ntfy app once and subscribe to the topic shown in Setting -> Network.
"""
import logging
import secrets
import shutil
import socket
import subprocess
import time
import urllib.request

from . import config

log = logging.getLogger("findme")
ALIASES = ("jstether.local",)


def topic():
    """Random per-Pi topic (stored), so strangers can't guess it."""
    cfg = config.load()
    t = (cfg.get("notify") or {}).get("topic") or ""
    if not t:
        t = "jstether-" + secrets.token_hex(4)
        config.update({"notify": {"topic": t}})
    return t


def notify(ip, mode):
    n = config.load().get("notify") or {}
    if not n.get("enabled", True) or config.DRYRUN:
        return False
    url = (n.get("url") or "https://ntfy.sh").rstrip("/") + "/" + topic()
    body = f"tether {mode.upper()}: http://{ip}/".encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Title": "JohorStudio Tether", "Click": f"http://{ip}/", "Tags": "camera"})
    try:
        urllib.request.urlopen(req, timeout=10)
        log.info("ntfy: sent http://%s/ to %s", ip, url)
        return True
    except Exception as e:
        log.info("ntfy: %s", e)
        return False


class FindMe:
    def __init__(self, state, mode):
        self.state, self.mode = state, mode
        self.procs = []

    def _publish(self, ip):
        for p in self.procs:
            p.terminate()
        self.procs = []
        tool = shutil.which("avahi-publish") or shutil.which("avahi-publish-address")
        if not tool or config.DRYRUN:
            return
        for name in ALIASES:
            args = [tool, "-a", "-R", name, ip] if tool.endswith("avahi-publish") else [tool, "-R", name, ip]
            try:
                self.procs.append(subprocess.Popen(args, stdout=subprocess.DEVNULL,
                                                   stderr=subprocess.DEVNULL))
            except OSError as e:
                log.warning("avahi alias %s: %s", name, e)

    def run(self):
        from .senders import local_ip
        last, notified = None, None
        while not self.state.stopping:
            ip = local_ip()
            if ip not in ("-", "127.0.0.1") and ip != last:
                log.info("IP %s -> publish %s", ip, ", ".join(("tether.local",) + ALIASES))
                self._publish(ip)
                last = ip
                self.state.set(names=f"http://{socket.gethostname()}.local · http://jstether.local · http://{ip}")
            if ip != notified and self.mode in config.CLIENT_MODES and ip not in ("-", "10.42.0.1"):
                if notify(ip, self.mode):
                    notified = ip
            time.sleep(10)
