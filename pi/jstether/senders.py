"""Pi -> destination. One sender per mode: server (rclone), tablet (adb), mac (HTTP)."""
import concurrent.futures as cf
import hashlib
import json
import logging
import os
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from . import config

log = logging.getLogger("send")


def run(cmd, timeout=120):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, "timeout"
    except OSError as e:
        return 127, str(e)


def file_for(row, cfg):
    """WebP for JPEGs; the RAW itself when send_raw is on."""
    if row["kind"] == "jpg":
        return Path(row["webp"])
    return Path(row["orig"])


# ======================================================================= SERVER
class ServerSender:
    name = "server"

    def __init__(self, state):
        self.state = state
        self.rclone = os.environ.get("JST_RCLONE") or shutil.which("rclone") or "rclone"
        self.conf = config.STATE / "rclone.conf"
        self._sig = None

    def _write_conf(self, s):
        sig = json.dumps(s, sort_keys=True)
        if sig == self._sig and self.conf.exists():
            return
        lines = ["[jst]"]
        if s["type"] == "webdav":
            rc, pw = run([self.rclone, "obscure", s["password"]], 20) if s["password"] else (0, "")
            if rc != 0:
                raise RuntimeError("rclone obscure failed: " + pw)
            lines += ["type = webdav", f"url = {s['url']}", f"vendor = {s['vendor'] or 'other'}",
                      f"user = {s['user']}", f"pass = {pw}"]
        elif s["type"] == "sftp":
            lines += ["type = sftp", f"host = {s['host']}", f"user = {s['user']}",
                      f"port = {s['port']}", "key_file = /var/lib/jstether/id_ed25519",
                      "shell_type = unix", "md5sum_command = none", "sha1sum_command = none"]
        elif s["type"] == "local":          # tests
            lines += ["type = local"]
        self.conf.write_text("\n".join(lines) + "\n")
        os.chmod(self.conf, 0o600)
        self._sig = sig

    def ready(self):
        s = config.load()["server"]
        if s["type"] == "none":
            return False, "server tak diset"
        if s["type"] == "webdav" and not s["url"]:
            return False, "isi URL WebDAV dalam Setting → Server"
        if s["type"] == "sftp" and not s["host"]:
            return False, "isi host SFTP"
        return True, s["type"]

    def send(self, row):
        s = config.load()["server"]
        self._write_conf(s)
        src = file_for(row, s)
        folder = s["folder"].strip("/")
        dst = f"jst:{folder}/{row['day']}/{src.name}" if folder else f"jst:{row['day']}/{src.name}"
        rc, out = run([self.rclone, "--config", str(self.conf), "copyto", str(src), dst,
                       "--retries", "1", "--low-level-retries", "3", "--timeout", "60s",
                       "--contimeout", "15s"], timeout=600)
        return rc == 0, out[-300:]


class Beacon(threading.Thread):
    """Mode SERVER: tell a URL our LAN IP so the phone can find the UI."""
    daemon = True

    def __init__(self, state):
        super().__init__(name="beacon")
        self.state = state

    def run(self):
        while not self.state.stopping:
            url = config.load()["server"].get("beacon_url")
            if url and config.get_mode() in ("server", "hotspot"):
                body = json.dumps({"host": socket.gethostname(), "ip": local_ip(), "t": int(time.time())}).encode()
                try:
                    urllib.request.urlopen(urllib.request.Request(
                        url, data=body, method="POST", headers={"Content-Type": "application/json"}), timeout=8)
                except Exception as e:
                    log.debug("beacon: %s", e)
            time.sleep(30)


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "-"
    finally:
        s.close()


# ======================================================================= TABLET
LEASES = [Path("/var/lib/NetworkManager/dnsmasq-wlan0.leases")]


def lease_ips():
    files = [Path(p) for p in os.environ.get("JST_LEASES", "").split(":") if p] or LEASES
    ips = []
    for f in files:
        try:
            for line in f.read_text().splitlines():
                parts = line.split()
                if len(parts) >= 3:
                    ips.append(parts[2])
        except OSError:
            pass
    return ips


class TabletSender:
    """ADB push to one or more paired tablets.

    Which tablet? Only tablets paired with this Pi accept `adb connect` (others answer
    'unauthorized'). Rafi ticks the tablets he wants in UI -> Tablet ("Cari tablet");
    they are stored by their Android serial (ro.serialno), so a changing IP doesn't matter.
    No tablet ticked -> the first paired tablet found (old behaviour)."""
    name = "tablet"

    def __init__(self, state):
        self.state = state
        self.adb = os.environ.get("JST_ADB") or shutil.which("adb") or "adb"
        self._last_scan = 0
        self._sn = {}                       # adb address -> serialno (cache)

    # ---------------------------------------------------------------- adb basics
    def _devices(self):
        rc, out = run([self.adb, "devices"], 15)
        return [l.split()[0] for l in out.splitlines()[1:] if l.strip().endswith("device")]

    def _try(self, ip, port):
        addr = f"{ip}:{port}"
        run([self.adb, "connect", addr], 10)
        return addr if addr in self._devices() else None

    def _prop(self, addr, key):
        rc, out = run([self.adb, "-s", addr, "shell", "getprop", key], 10)
        return out.strip().splitlines()[-1].strip() if rc == 0 and out.strip() else ""

    def serial_of(self, addr):
        if addr not in self._sn:
            sn = self._prop(addr, "ro.serialno") or addr
            self._sn[addr] = sn
        return self._sn[addr]

    def _pin(self, addr, ip, port):
        """Move wireless debugging from its random port to a fixed one (5555)."""
        run([self.adb, "-s", addr, "tcpip", str(port)], 15)
        time.sleep(2)
        return self._try(ip, port) or addr

    # ------------------------------------------------------------ known tablets
    @staticmethod
    def known():
        try:
            return json.loads((config.STATE / "tablets.json").read_text())
        except (OSError, ValueError):
            return {}

    def _remember(self, addr):
        sn = self.serial_of(addr)
        k = self.known()
        prev = k.get(sn, {})
        k[sn] = {"addr": addr, "ip": addr.split(":")[0] if ":" in addr else "",
                 "model": prev.get("model") or self._prop(addr, "ro.product.model") or "Android",
                 "seen": int(time.time())}
        try:
            config.STATE.mkdir(parents=True, exist_ok=True)
            (config.STATE / "tablets.json").write_text(json.dumps(k, indent=1))
            if ":" in addr:
                (config.STATE / "tablet_last_ip").write_text(addr.split(":")[0])
        except OSError:
            pass
        return sn

    @staticmethod
    def _last_ip():
        try:
            return (config.STATE / "tablet_last_ip").read_text().strip() or None
        except OSError:
            return None

    # ------------------------------------------------------------------ discovery
    def discover(self, deep=True):
        """Connect every paired tablet we can find. Returns {serial: info}."""
        t = config.load()["tablet"]
        port = int(t.get("port") or 5555)
        ips = [t["ip"]] if t.get("ip") else []
        for info in self.known().values():
            if info.get("ip") and info["ip"] not in ips:
                ips.append(info["ip"])
        last = self._last_ip()
        if last and last not in ips:
            ips.append(last)
        ips += [ip for ip in lease_ips() if ip not in ips]
        for ip in ips:
            self._try(ip, port)
        if deep and t.get("scan", True):
            self._last_scan = time.time()
            for ip, p in mdns_adb():                          # wireless debugging adverts
                addr = self._try(ip, p)
                if addr:
                    self._pin(addr, ip, port)
            if config.get_mode() == "hotspot":                # Pi + tablets on phone hotspot
                for ip in sweep_subnet(port):
                    self._try(ip, port)
        found = {}
        for addr in self._devices():
            sn = self._remember(addr)
            found[sn] = dict(self.known().get(sn, {}), serial=sn, online=True)
        return found

    def connect(self, serial=None):
        """adb address for `serial` (or the first paired tablet when serial is None)."""
        devs = self._devices()
        for addr in devs:
            if serial is None or self.serial_of(addr) == serial:
                return addr
        if serial and serial in self.known():
            info = self.known()[serial]
            if info.get("ip"):
                addr = self._try(info["ip"], int(config.load()["tablet"].get("port") or 5555))
                if addr and self.serial_of(addr) == serial:
                    return addr
        deep = time.time() - self._last_scan > 60
        found = self.discover(deep=deep)
        if serial is None:
            return next((v["addr"] for v in found.values()), None)
        return found.get(serial, {}).get("addr")

    def ready(self):
        targets = config.load()["tablet"].get("targets") or []
        if targets:
            online = [s for s in targets if self.connect(s)]
            return (len(online) == len(targets),
                    f"{len(online)}/{len(targets)} tablet online")
        addr = self.connect()
        if addr:
            return True, addr
        net = "hotspot sama dengan Pi" if config.get_mode() == "hotspot" else "WiFi tether.local"
        return False, f"tablet tak dijumpai (join {net} + Wireless debugging ON)"

    def send(self, row, serial=None):
        addr = self.connect(serial)
        if not addr:
            return False, f"tablet {serial or ''} tak disambung".replace("  ", " ")
        t = config.load()["tablet"]
        src = file_for(row, t)
        folder = t['folder'].rstrip('/') or "/sdcard/Download"
        if t.get("by_day"):
            folder = f"{folder}/{row['day']}"
        run([self.adb, "-s", addr, "shell", "mkdir", "-p", folder], 20)
        remote = f"{folder}/{src.name}"
        rc, out = run([self.adb, "-s", addr, "push", str(src), remote], 300)
        if rc != 0 or "error" in out.lower():
            return False, out[-300:]
        self.media_scan(addr, remote)
        return True, out[-120:]

    def media_scan(self, serial, remote):
        """Make the file show in Gallery. MediaStore provider method 'scan_file'
        (what scrcpy uses since 2026); old broadcast only as fallback."""
        rc, out = run([self.adb, "-s", serial, "shell", "content", "call", "--uri", "content://media",
                       "--method", "scan_file", "--arg", remote], 20)
        if rc == 0 and "error" not in out.lower() and "exception" not in out.lower():
            return "scan_file"
        run([self.adb, "-s", serial, "shell", "am", "broadcast", "-a",
             "android.intent.action.MEDIA_SCANNER_SCAN_FILE", "-d", f"file://{remote}"], 20)
        return "broadcast"

    def pair(self, ip, port, code):
        rc, out = run([self.adb, "pair", f"{ip}:{port}", str(code)], 30)
        ok = rc == 0 and "success" in out.lower()
        if ok:
            config.update({"tablet": {"ip": ip}})
        return ok, out


def mdns_adb(wait=3.0):
    """(ip, port) of Android devices advertising wireless debugging."""
    if os.environ.get("JST_NO_MDNS"):
        return []
    try:
        from zeroconf import ServiceBrowser, Zeroconf
    except ImportError:
        return []
    found = []
    try:
        zc = Zeroconf()
    except Exception:
        return []

    class L:
        def add_service(self, z, typ, name):
            info = z.get_service_info(typ, name, timeout=2000)
            if info:
                for a in info.parsed_addresses():
                    if ":" not in a:
                        found.append((a, info.port))

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass
    try:
        ServiceBrowser(zc, ["_adb-tls-connect._tcp.local.", "_adb._tcp.local."], L())
        time.sleep(wait)
    finally:
        zc.close()
    return list(dict.fromkeys(found))


def sweep_subnet(port=5555, workers=128, timeout=0.4):
    """IPs in our /24 with `port` open (tablet on the same phone hotspot)."""
    me = local_ip()
    if me.count(".") != 3:
        return []
    base = me.rsplit(".", 1)[0]
    hosts = [f"{base}.{i}" for i in range(1, 255) if f"{base}.{i}" != me]

    def probe(ip):
        try:
            with socket.create_connection((ip, port), timeout=timeout):
                return ip
        except OSError:
            return None
    with cf.ThreadPoolExecutor(workers) as ex:
        return [ip for ip in ex.map(probe, hosts) if ip]


def scan_ports(ip, lo=30000, hi=50000, workers=256, timeout=0.25):
    def probe(p):
        try:
            with socket.create_connection((ip, p), timeout=timeout):
                return p
        except OSError:
            return None
    with cf.ThreadPoolExecutor(workers) as ex:
        return [p for p in ex.map(probe, range(lo, hi)) if p]


# ========================================================================== MAC
SERVICE = "_jstether._tcp.local."


class MacSender:
    name = "mac"

    def __init__(self, state):
        self.state = state
        self.macs = {}
        self.zc = None
        self._hb = 0
        self._zc_try = 0
        self._start_discovery()

    def _start_discovery(self):
        """Bonjour browse for the Mac app. Network may not be up yet at boot:
        failures are retried every 15 s from target(), never fatal."""
        if self.zc is not None or time.time() - self._zc_try < 15:
            return
        self._zc_try = time.time()
        try:
            from zeroconf import ServiceBrowser, ServiceStateChange, Zeroconf
        except ImportError:
            log.warning("python3-zeroconf missing: Mac must be set manually")
            self._zc_try = float("inf")
            return
        try:
            zc = Zeroconf()
        except Exception as e:
            log.warning("Bonjour not ready (%s), retry in 15 s", e)
            return
        self.zc = zc

        def on_change(zeroconf, service_type, name, state_change):
            short = name.replace("." + SERVICE, "")
            if state_change is ServiceStateChange.Removed:
                self.macs.pop(short, None)
                return
            info = zeroconf.get_service_info(service_type, name, timeout=3000)
            if info:
                v4 = [a for a in info.parsed_addresses() if ":" not in a]
                if v4:
                    self.macs[short] = (v4[0], info.port, time.time())
                    log.info("Mac found: %s %s:%s", short, v4[0], info.port)

        try:
            ServiceBrowser(self.zc, SERVICE, handlers=[on_change])
        except Exception as e:
            log.warning("Bonjour browse failed (%s), retry in 15 s", e)
            try:
                self.zc.close()
            except Exception:
                pass
            self.zc = None

    def target(self):
        self._start_discovery()
        man = (config.load()["mac"].get("manual") or "").strip()
        if man:
            host, _, port = man.rpartition(":") if ":" in man else (man, "", "47800")
            return ("manual", host or man, int(port or 47800))
        if not self.macs:
            return None
        name, (h, p, _) = max(self.macs.items(), key=lambda kv: kv[1][2])
        return (name, h, p)

    def ready(self):
        t = self.target()
        return (True, t[0]) if t else (False, "Mac tak dijumpai (buka app JohorStudio Tether)")

    def _post(self, host, port, path, data, headers, timeout):
        req = urllib.request.Request(f"http://{host}:{port}{path}", data=data, method="POST",
                                     headers={**headers, "Connection": "close"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status

    def heartbeat(self):
        t = self.target()
        if not t or time.time() - self._hb < 2:
            return
        self._hb = time.time()
        body = json.dumps({"host": socket.gethostname(), "ip": local_ip(),
                           "camera": self.state.get("camera"), "queue": self.state.get("pending", 0),
                           "sent": self.state.get("sent", 0)}).encode()
        try:
            self._post(t[1], t[2], "/status", body, {"Content-Type": "application/json"}, 3)
        except Exception:
            pass

    def send(self, row):
        t = self.target()
        if not t:
            return False, "Mac tak dijumpai"
        src = file_for(row, None)
        data = src.read_bytes()
        q = urllib.parse.urlencode({"name": src.name})
        ctype = "image/webp" if src.suffix.lower() == ".webp" else "application/octet-stream"
        try:
            st = self._post(t[1], t[2], f"/upload?{q}", data,
                            {"Content-Type": ctype, "X-SHA256": hashlib.sha256(data).hexdigest()}, 120)
        except Exception as e:
            return False, str(e)[:300]
        return st == 200, f"HTTP {st}"


SENDERS = {"server": ServerSender, "tablet": TabletSender, "mac": MacSender,
           "hotspot": TabletSender}     # mode 4: same as TABLET, Pi + tablet on phone hotspot


class SenderLoop:
    """One loop per mode. Destinations: 'server' | 'mac' | 'tablet' | 'hotspot', or one
    'tablet#<serial>' per ticked tablet. A destination that fails is paused (backoff)
    without holding up the others."""

    def __init__(self, store, state, wake, mode):
        self.store, self.state, self.wake, self.mode = store, state, wake, mode
        self.sender = SENDERS[mode](state)
        self.pause = {}                      # dest -> (until, backoff)

    def run(self):
        last_ready = 0
        while not self.state.stopping:
            if hasattr(self.sender, "heartbeat"):
                self.sender.heartbeat()
            self._counts()
            now = time.time()
            skip = [d for d, (until, _) in self.pause.items() if until > now]
            row = self.store.next_pending(self.mode, exclude=skip)
            if not row:
                self.wake.wait(1.0)
                self.wake.clear()
                if time.time() - last_ready > 10:
                    last_ready = time.time()
                    ok, info = self.sender.ready()
                    self.state.set(dest_ok=ok, dest_info=info)
                continue
            dest = row["dest"]
            serial = dest.split("#", 1)[1] if "#" in dest else None
            ok, info = self.sender.send(row, serial) if serial else self.sender.send(row)
            self.store.mark(row["id"], dest, ok, None if ok else info)
            if ok:
                self.pause.pop(dest, None)
                self.state.bump("sent")
                self.state.set(dest_ok=True, last_sent=row["name"], error=None)
                log.info("sent %s -> %s", row["name"], dest)
            else:
                _, back = self.pause.get(dest, (0, 0.5))
                back = min(back * 2, 30)
                self.pause[dest] = (time.time() + back, back)
                self.state.set(dest_ok=False, dest_info=info)
                log.warning("send %s -> %s failed: %s", row["name"], dest, info)

    def _counts(self):
        c = self.store.counts(self.mode)
        self.state.set(pending=c.get("pending", 0), done=c.get("done", 0))
