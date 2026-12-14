"""WiFi per mode (NetworkManager / nmcli).

setup  : AP JSTETHER-SETUP + captive DNS (every name -> 10.42.0.1)
tablet : AP JSTETHER (tether.local -> 10.42.0.1)
mac    : AP JSTETHER
server  : client of phone hotspot (jst-hs1/jst-hs2 + v1 jstether-wifi1/2);
         phone USB-tethering (usb0) also works and then the AP runs too;
         rescue AP JSTETHER-RESCUE if no uplink after N s (mode unchanged).
hotspot: same WiFi as server (Pi joins phone hotspot); tablet joins it too.
"""
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

from . import config

log = logging.getLogger("net")
AP_IP = "10.42.0.1"
DNSMASQ_DIR = Path(os.environ.get("JST_DNSMASQ_DIR", "/etc/NetworkManager/dnsmasq-shared.d"))
OURS = ("jst-ap", "jst-hs1", "jst-hs2")


def nm(*args, check=False, timeout=60):
    cmd = ["nmcli", *args]
    if config.DRYRUN:
        shown = ["<set>" if i and cmd[i - 1] == "wifi-sec.psk" else a for i, a in enumerate(cmd)]
        print("DRYRUN:", " ".join(shown))
        return 0, ""
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)
    if p.returncode and check:
        log.warning("nmcli %s -> %s", " ".join(args[:3]), (p.stdout + p.stderr).strip())
    return p.returncode, (p.stdout + p.stderr).strip()


def wifi_profiles():
    rc, out = nm("-t", "-f", "NAME,TYPE", "con", "show")
    names = []
    for line in out.splitlines():
        name, _, typ = line.rpartition(":")
        if typ.endswith("wireless") or typ == "wifi":
            names.append(name.replace("\\:", ":"))
    return names


def write_dns(captive):
    DNSMASQ_DIR.mkdir(parents=True, exist_ok=True)
    if captive:
        body = (f"address=/#/{AP_IP}\n"
                f"dhcp-option-force=114,http://{AP_IP}/setup\n")
    else:
        body = (f"address=/tether.local/{AP_IP}\naddress=/tether/{AP_IP}\n"
                f"address=/jstether.local/{AP_IP}\n")
    (DNSMASQ_DIR / "jstether.conf").write_text(body)


def make_ap(name, ssid, psk, band="a", channel=36):
    nm("con", "delete", name)
    args = ["con", "add", "type", "wifi", "ifname", "wlan0", "con-name", name,
            "autoconnect", "no", "ssid", ssid,
            "802-11-wireless.mode", "ap",
            "ipv4.method", "shared", "ipv4.addresses", f"{AP_IP}/24", "ipv6.method", "disabled"]
    if band == "a":
        args += ["802-11-wireless.band", "a", "802-11-wireless.channel", str(channel)]
    else:
        args += ["802-11-wireless.band", "bg", "802-11-wireless.channel", "6"]
    if psk and len(psk) >= 8:
        args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", psk, "wifi-sec.pmf", "disable",
                 "wifi-sec.proto", "rsn", "wifi-sec.pairwise", "ccmp", "wifi-sec.group", "ccmp"]
    nm(*args, check=True)


def up_ap(name, ssid, psk, band="a", channel=36):
    make_ap(name, ssid, psk, band, channel)
    rc, out = nm("con", "up", name, check=True)
    if rc and band == "a":
        log.warning("5 GHz AP failed (%s), falling back to 2.4 GHz", out)
        make_ap(name, ssid, psk, "bg")
        rc, out = nm("con", "up", name, check=True)
    return rc == 0


def make_client(name, ssid, psk, prio):
    nm("con", "delete", name)
    if not ssid:
        return
    args = ["con", "add", "type", "wifi", "ifname", "wlan0", "con-name", name,
            "autoconnect", "yes", "connection.autoconnect-priority", str(prio), "ssid", ssid]
    if psk:
        args += ["wifi-sec.key-mgmt", "wpa-psk", "wifi-sec.psk", psk]
    nm(*args, check=True)


def set_autoconnect(names, on):
    for n in names:
        nm("con", "modify", n, "connection.autoconnect", "yes" if on else "no")


def wlan_connected():
    rc, out = nm("-t", "-f", "DEVICE,STATE,CONNECTION", "dev")
    for line in out.splitlines():
        p = line.split(":")
        if len(p) >= 3 and p[0] == "wlan0" and p[1] == "connected" and p[2] != "jst-ap":
            return p[2]
    return None


def usb_uplink():
    rc, out = nm("-t", "-f", "DEVICE,TYPE,STATE", "dev")
    for line in out.splitlines():
        p = line.split(":")
        if len(p) >= 3 and p[1] == "ethernet" and p[2] == "connected" and p[0] != "eth0":
            return p[0]
    return None


def apply(mode=None):
    mode = mode or config.get_mode()
    cfg = config.load()
    if not config.DRYRUN:
        subprocess.call(["iw", "reg", "set", "MY"], stderr=subprocess.DEVNULL)
    others = [n for n in wifi_profiles() if n not in OURS]
    if mode == "setup":
        set_autoconnect(others, False)
        write_dns(captive=True)
        s = cfg["setup_ap"]
        # setup uses 2.4 GHz: every phone can see it
        return up_ap("jst-ap", s["ssid"], s["psk"], "bg")
    if mode in ("tablet", "mac"):
        set_autoconnect(others, False)
        write_dns(captive=False)
        a = cfg["ap"]
        return up_ap("jst-ap", a["ssid"], a["psk"], a.get("band", "a"), a.get("channel", 36))
    # server / hotspot: Pi is a client of the phone hotspot
    write_dns(captive=False)
    nm("con", "down", "jst-ap")
    for i, h in enumerate(cfg["hotspot"]):
        make_client(f"jst-hs{i+1}", h.get("ssid", ""), h.get("psk", ""), 20 - i * 5)
    set_autoconnect([n for n in others if n.startswith("jstether-wifi")], True)
    nm("dev", "wifi", "rescan")
    return True


class NetWatch:
    """Mode SERVER: rescue AP when no uplink; AP alongside USB-tethering."""

    def __init__(self, state):
        self.state = state
        self.t0 = time.time()
        self.rescue = False

    def reset(self):
        """Settings saved: try the hotspot again."""
        self.t0 = time.time()
        self.rescue = False

    def run(self):
        if config.get_mode() not in config.CLIENT_MODES:
            return
        while not self.state.stopping:
            t0, rescue = self.t0, self.rescue
            cfg = config.load()
            wl, usb = wlan_connected(), usb_uplink()
            self.state.set(uplink=wl or usb, rescue=rescue)
            if usb and not wl and not rescue:
                # phone USB-tethering: WiFi is free -> run AP so settings stay reachable
                a = cfg["ap"]
                up_ap("jst-ap", a["ssid"], a["psk"], a.get("band", "a"), a.get("channel", 36))
                self.rescue = True
            limit = int(cfg.get("rescue_ap_after_s") or 0)
            if not (wl or usb) and not rescue and limit and time.time() - t0 > limit:
                log.warning("no hotspot after %ss -> rescue AP", limit)
                write_dns(captive=False)
                a = cfg["ap"]
                up_ap("jst-ap", "JSTETHER-RESCUE", a["psk"], "bg")
                self.rescue = True
            time.sleep(5)


def main():
    logging.basicConfig(level="INFO", format="jstether-net: %(message)s")
    mode = sys.argv[2] if len(sys.argv) > 2 else None
    ok = apply(mode)
    log.info("mode %s network %s", mode or config.get_mode(), "ok" if ok else "FAILED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
