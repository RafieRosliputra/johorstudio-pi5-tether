"""WiFi per mode (NetworkManager / nmcli).

setup  : AP tether.setup + captive DNS (every name -> 10.42.0.1)
tablet : AP tether.local (tether.local -> 10.42.0.1)
mac    : AP tether.local
server  : client of phone hotspot (jst-hs1/jst-hs2 + v1 jstether-wifi1/2);
         phone USB-tethering (usb0) also works and then the AP runs too;
         rescue AP tether.rescue if no uplink after N s (mode unchanged).
hotspot: same WiFi as server (Pi joins phone hotspot); tablet joins it too.
"""
import logging
import os
import shutil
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


def sh(*cmd, timeout=30):
    if config.DRYRUN:
        print("DRYRUN:", " ".join(cmd))
        return 0, ""
    try:
        p = subprocess.run(list(cmd), capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, str(e)


def wlan_state():
    rc, out = nm("-t", "-f", "DEVICE,STATE", "dev")
    for line in out.splitlines():
        p = line.split(":")
        if len(p) >= 2 and p[0] == "wlan0":
            return p[1]
    return "missing"


def rfkill_soft_blocked():
    rc, out = sh("rfkill", "list", "wifi")
    return "Soft blocked: yes" in out


def radio_on(wait_s=30):
    """Pi OS keeps WiFi soft-blocked (rfkill) until a country is set. Found on Rafi's
    Pi 5 (2026-12-14): rfkill soft-blocked -> wlan0 'unavailable' -> jst-ap never came up.
    Fix every boot: persist country MY once, rfkill unblock, NM radio on, wait for wlan0."""
    marker = config.STATE / "wifi-country-MY"
    if not marker.exists() and not config.DRYRUN and shutil.which("raspi-config"):
        rc, out = sh("raspi-config", "nonint", "do_wifi_country", "MY", timeout=60)
        log.info("raspi-config do_wifi_country MY -> %s %s", rc, out[-120:])
        if rc == 0:
            config.STATE.mkdir(parents=True, exist_ok=True)
            marker.write_text("1\n")
    sh("rfkill", "unblock", "wifi")
    nm("radio", "wifi", "on")
    if config.DRYRUN:
        return True
    t0 = time.time()
    while time.time() - t0 < wait_s:
        st = wlan_state()
        if st not in ("unavailable", "missing"):
            return True
        time.sleep(1)
    log.error("wlan0 still %s after %ss (rfkill soft-blocked=%s)", wlan_state(), wait_s,
              rfkill_soft_blocked())
    return False


def ap_active():
    rc, out = nm("-t", "-f", "NAME,DEVICE", "con", "show", "--active")
    return any(l.split(":")[0] == "jst-ap" for l in out.splitlines())


def write_dns(captive):
    DNSMASQ_DIR.mkdir(parents=True, exist_ok=True)
    if captive:
        body = (f"address=/#/{AP_IP}\n"
                f"dhcp-option-force=114,http://{AP_IP}/setup\n")
    else:
        body = "".join(f"address=/{n}/{AP_IP}\n"
                       for n in ("tether.local", "tether", "jstether.local", "jstether"))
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


def up_ap(name, ssid, psk, band="a", channel=36, tries=3):
    make_ap(name, ssid, psk, band, channel)
    for i in range(tries):
        radio_on(15)
        rc, out = nm("con", "up", name, check=True)
        if rc == 0:
            return True
        if band == "a":
            log.warning("5 GHz AP failed (%s), falling back to 2.4 GHz", out)
            band = "bg"
            make_ap(name, ssid, psk, "bg")
            continue
        log.warning("AP up failed (try %d/%d): %s", i + 1, tries, out)
        time.sleep(5)
    return False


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
    radio_on()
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


class APWatch:
    """SETUP / TABLET / MAC: keep the Pi's own WiFi up. Every 15 s: if jst-ap is not
    active (rfkill, driver hiccup, boot race) bring it back and report it in the UI."""

    def __init__(self, state, mode):
        self.state, self.mode = state, mode

    def run(self):
        time.sleep(20)
        while not self.state.stopping:
            if ap_active():
                self.state.set(wifi="AP OK")
            else:
                st, blk = wlan_state(), rfkill_soft_blocked()
                self.state.set(wifi=f"AP TIADA (wlan0 {st}, rfkill block={blk}) - cuba semula")
                log.warning("jst-ap not active (wlan0 %s, rfkill %s): re-applying", st, blk)
                apply(self.mode)
            time.sleep(15)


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
            if wlan_state() in ("unavailable", "missing"):
                radio_on(10)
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
                up_ap("jst-ap", "tether.rescue", a["psk"], "bg")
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
