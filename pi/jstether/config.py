"""Paths, defaults and the persistent config (config.json) + mode file."""
import copy
import json
import os
import threading
from pathlib import Path

DATA = Path(os.environ.get("JST_DATA", "/data"))
STATE = Path(os.environ.get("JST_STATE", "/var/lib/jstether"))
BOOT = Path(os.environ.get("JST_BOOT", "/boot/firmware"))
DRYRUN = os.environ.get("JST_DRYRUN") == "1"     # tests: never touch the system

CONFIG_FILE = STATE / "config.json"
DB_FILE = STATE / "queue.db"
MODE_FILE = BOOT / "jstether" / "mode"
BOOTCOUNT_FILE = BOOT / "jstether" / "bootcount"
TXT_FILE = BOOT / "jstether.txt"

MODES = ("setup", "server", "tablet", "mac", "hotspot")
SENDER_MODES = ("server", "tablet", "mac", "hotspot")
CLIENT_MODES = ("server", "hotspot")       # Pi joins the phone hotspot

DEFAULTS = {
    "ap": {"ssid": "tether.local", "psk": "21212121", "band": "a", "channel": 36},   # WPA2 min 8 aksara
    "setup_ap": {"ssid": "tether.setup", "psk": "21212121"},
    "hotspot": [{"ssid": "merak10", "psk": ""}, {"ssid": "", "psk": ""}],
    "rescue_ap_after_s": 120,
    "server": {
        "type": "webdav",            # webdav | sftp | none
        "url": "",                   # webdav: https://cloud.johorstudio.com/remote.php/dav/files/<user>
        "user": "",
        "password": "",
        "vendor": "nextcloud",
        "host": "",                  # sftp host (tailscale name / ip)
        "port": 22,
        "folder": "JSTether",
        "beacon_url": "",            # optional: POST {"ip":..} here every 30 s
    },
    "tablet": {"ip": "", "port": 5555, "folder": "/sdcard/Download", "by_day": False, "scan": True,
               "targets": []},          # serials ticked in UI; empty = first paired tablet
    "mac": {"manual": ""},           # "ip:port" when Bonjour is blocked
    "webp": {"q": 50, "max_px": 0, "effort": 2},
    "send_raw": False,
    "keep_days": 0,
    "min_free_gb": 2,
    "notify": {"enabled": True, "url": "https://ntfy.sh", "topic": ""},   # link to phone (findme.py)
    "event": "",                     # optional folder suffix: 20261214-<event>
    "ui_pin": "",
}

_lock = threading.Lock()


def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load():
    with _lock:
        try:
            raw = json.loads(CONFIG_FILE.read_text())
        except (OSError, ValueError):
            raw = {}
        cfg = _merge(DEFAULTS, raw)
        # hotspot list always has 2 slots
        # hotspot: always 2 slots, each merged over its default (slot 1 = merak10)
        hs = list(cfg.get("hotspot") or [])
        cfg["hotspot"] = [_merge(DEFAULTS["hotspot"][i], hs[i] if i < len(hs) else {}) for i in range(2)]
        return cfg


def save(cfg):
    with _lock:
        STATE.mkdir(parents=True, exist_ok=True)
        tmp = CONFIG_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cfg, indent=2))
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_FILE)


def update(patch):
    cur = load()
    patch = dict(patch)
    if isinstance(patch.get("hotspot"), list):
        hs = []
        for i, old in enumerate(cur["hotspot"]):
            new = patch["hotspot"][i] if i < len(patch["hotspot"]) else {}
            hs.append(_merge(old, new or {}))
        patch["hotspot"] = hs
    cfg = _merge(cur, patch)
    save(cfg)
    return cfg


def public(cfg):
    """Config for the UI: secrets masked."""
    c = copy.deepcopy(cfg)
    for path in (("ap", "psk"), ("setup_ap", "psk"), ("server", "password")):
        d = c
        for p in path[:-1]:
            d = d[p]
        d[path[-1]] = "<set>" if d.get(path[-1]) else ""
    for h in c["hotspot"]:
        h["psk"] = "<set>" if h.get("psk") else ""
    return c


def strip_masked(patch):
    """UI sends '<set>' back for untouched secrets: drop those keys."""
    if isinstance(patch, dict):
        return {k: strip_masked(v) for k, v in patch.items() if v != "<set>"}
    if isinstance(patch, list):
        return [strip_masked(v) for v in patch]
    return patch


def dests_for(mode, cfg=None):
    """Queue destinations for a new photo: one per ticked tablet in TABLET/HOTSPOT."""
    if mode in ("tablet", "hotspot"):
        cfg = cfg or load()
        t = [x for x in (cfg["tablet"].get("targets") or []) if x]
        if t:
            return [f"{mode}#{x}" for x in t]
    return [mode]


def get_mode():
    try:
        m = MODE_FILE.read_text().strip().lower()
    except OSError:
        m = ""
    return m if m in MODES else "setup"


def set_mode_file(mode):
    if mode not in MODES:
        raise ValueError(mode)
    MODE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = MODE_FILE.with_suffix(".tmp")
    tmp.write_text(mode + "\n")
    os.replace(tmp, MODE_FILE)
    try:
        os.sync()
    except AttributeError:
        pass


def read_txt():
    """KEY=VALUE pairs from jstether.txt on the boot partition (v1 format)."""
    out = {}
    try:
        for line in TXT_FILE.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            v = v.strip().strip('"').strip("'")
            out[k.strip()] = v
    except OSError:
        pass
    return out
