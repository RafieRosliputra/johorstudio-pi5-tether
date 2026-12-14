"""End-to-end tests for pi-tether v2 without a Pi, camera, tablet or Mac.

Fakes: camera = watch folder, adb = shell script, Mac = tiny HTTP receiver,
server = rclone 'local' backend. Run:  python3 -m pytest -q tests/
"""
import hashlib
import http.server
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PI = ROOT / "pi"


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def make_jpeg(path, w=1200, h=800, orientation=None):
    import pyvips
    img = pyvips.Image.xyz(w, h).extract_band(0).cast("uchar")
    img = img.bandjoin([img, img])
    if orientation:
        img = img.copy()
        img.set_type(pyvips.GValue.gint_type, "orientation", orientation)
    img.jpegsave(str(path), Q=90)


@pytest.fixture
def env(tmp_path):
    e = dict(os.environ)
    e.update(JST_DATA=str(tmp_path / "data"), JST_STATE=str(tmp_path / "state"),
             JST_BOOT=str(tmp_path / "boot"), JST_DRYRUN="1",
             JST_FAKE_CAMERA_DIR=str(tmp_path / "cam"), JST_PORT=str(free_port()),
             PYTHONPATH=str(PI), JST_LOG="INFO")
    (tmp_path / "boot" / "jstether").mkdir(parents=True)
    (tmp_path / "cam").mkdir()
    return e, tmp_path


def write_cfg(tmp, cfg):
    (tmp / "state").mkdir(exist_ok=True)
    (tmp / "state" / "config.json").write_text(json.dumps(cfg))


def set_mode(tmp, mode):
    (tmp / "boot" / "jstether" / "mode").write_text(mode + "\n")


def start_daemon(e, tmp):
    log = open(tmp / "daemon.log", "w")
    p = subprocess.Popen([sys.executable, "-m", "jstether.main"], env=e, cwd=tmp,
                         stdout=log, stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{e['JST_PORT']}"
    for _ in range(50):
        try:
            urllib.request.urlopen(url + "/api/status", timeout=1)
            return p, url
        except Exception:
            time.sleep(0.2)
    p.kill()
    raise RuntimeError((tmp / "daemon.log").read_text())


def api(url, path, body=None, host=None):
    req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                 method="GET" if body is None else "POST")
    if host:
        req.add_header("Host", host)
    with urllib.request.urlopen(req, timeout=10) as r:
        raw = r.read()
        return json.loads(raw) if r.headers.get("Content-Type", "").startswith("application/json") else raw


def wait(cond, timeout=30, every=0.3):
    t0 = time.time()
    while time.time() - t0 < timeout:
        v = cond()
        if v:
            return v
        time.sleep(every)
    return None


def shoot(tmp, name="capt0000.jpg", **kw):
    p = tmp / f".shot{time.time_ns()}"
    make_jpeg(p, **kw)
    os.replace(p, tmp / "cam" / name)


# ------------------------------------------------------------------ unit
def test_config_masking_and_hotspot_merge(env, monkeypatch):
    e, tmp = env
    for k in ("JST_DATA", "JST_STATE", "JST_BOOT", "JST_DRYRUN"):
        monkeypatch.setenv(k, e[k])
    sys.path.insert(0, str(PI))
    import importlib
    import jstether.config as config
    importlib.reload(config)
    config.update({"hotspot": [{"ssid": "Rafi", "psk": "secret123"}, {}]})
    pub = config.public(config.load())
    assert pub["hotspot"][0] == {"ssid": "Rafi", "psk": "<set>"}
    # UI sends masked value back + renames SSID: psk must survive
    config.update(config.strip_masked({"hotspot": [{"ssid": "Rafi2", "psk": "<set>"}]}))
    c = config.load()
    assert c["hotspot"][0] == {"ssid": "Rafi2", "psk": "secret123"}
    assert config.get_mode() == "setup"          # no mode file -> setup


def test_early_three_power_cycles_goes_setup(env):
    e, tmp = env
    set_mode(tmp, "tablet")
    for i in range(2):
        subprocess.run([sys.executable, "-m", "jstether.early"], env=e, check=True, capture_output=True)
    assert (tmp / "boot/jstether/mode").read_text().strip() == "tablet"
    out = subprocess.run([sys.executable, "-m", "jstether.early"], env=e, check=True,
                         capture_output=True, text=True)
    assert "SETUP" in out.stderr + out.stdout
    assert (tmp / "boot/jstether/mode").read_text().strip() == "setup"
    assert (tmp / "boot/jstether/bootcount").read_text().strip() == "0"


def test_modectl_and_net_dryrun(env):
    e, tmp = env
    out = subprocess.run([sys.executable, "-m", "jstether.modectl", "set", "mac"], env=e,
                         capture_output=True, text=True, check=True).stdout
    assert "set-default jstether-mac.target" in out and "reboot" in out
    assert (tmp / "boot/jstether/mode").read_text().strip() == "mac"
    e2 = dict(e, JST_DNSMASQ_DIR=str(tmp / "dnsmasq"))
    for mode, needle in (("setup", "tether.setup"), ("tablet", "802-11-wireless.mode ap"),
                         ("server", "con down jst-ap")):
        write_cfg(tmp, {"hotspot": [{"ssid": "RafiPhone", "psk": "abcdefgh"}]})
        out = subprocess.run([sys.executable, "-m", "jstether.net", "apply", mode], env=e2,
                             capture_output=True, text=True, check=True).stdout
        assert needle in out, out
        assert "rfkill unblock wifi" in out and "radio wifi on" in out, out   # rafi 2026-12-14 fix
        assert "abcdefgh" not in out and "21212121" not in out     # psk masked in logs
    dns = (tmp / "dnsmasq/jstether.conf").read_text()
    assert "tether.local" in dns


def test_webp_orientation_and_size(tmp_path):
    sys.path.insert(0, str(PI))
    from jstether.encoder import encode
    src = tmp_path / "o.jpg"
    make_jpeg(src, 1200, 800, orientation=6)          # camera held portrait
    encode(src, tmp_path / "o.webp", 50, 0, 2)
    import pyvips
    im = pyvips.Image.new_from_file(str(tmp_path / "o.webp"))
    assert (im.width, im.height) == (800, 1200)
    assert not im.get_typeof("orientation") or im.get("orientation") == 1
    encode(src, tmp_path / "s.webp", 50, 400, 2)
    im = pyvips.Image.new_from_file(str(tmp_path / "s.webp"))
    assert max(im.width, im.height) == 400


# ------------------------------------------------------------------ e2e
def test_setup_mode_captive(env):
    e, tmp = env
    set_mode(tmp, "setup")
    p, url = start_daemon(e, tmp)
    try:
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        op = urllib.request.build_opener(NoRedirect)
        for path, host in (("/generate_204", "connectivitycheck.gstatic.com"), ("/", "10.42.0.1"), ("/x", "example.com"),
                           ("/hotspot-detect.html", "captive.apple.com")):
            req = urllib.request.Request(url + path, headers={"Host": host})
            with pytest.raises(urllib.error.HTTPError) as ei:
                op.open(req)
            assert ei.value.code == 302
            assert "/setup" in ei.value.headers["Location"]
        html = api(url, "/setup", host="10.42.0.1")
        assert b"Pilih mode" in html
        s = api(url, "/api/status", host="10.42.0.1")
        assert s["mode"] == "setup" and "camera" not in s       # light: camera not loaded
        r = api(url, "/api/mode", {"mode": "server", "config": {"hotspot": [{"ssid": "Rafi", "psk": "12345678"}]}},
                host="10.42.0.1")
        assert r["ok"]
        assert wait(lambda: (tmp / "boot/jstether/mode").read_text().strip() == "server", 5)
        cfg = json.loads((tmp / "state/config.json").read_text())
        assert cfg["hotspot"][0]["ssid"] == "Rafi"
        bad = urllib.request.Request(url + "/api/config", data=json.dumps({"config": {"ap": {"psk": "123"}}}).encode(),
                                     method="POST", headers={"Host": "10.42.0.1"})
        with pytest.raises(urllib.error.HTTPError) as ei:
            urllib.request.urlopen(bad)
        assert ei.value.code == 400
    finally:
        p.terminate()


def test_server_mode_rclone_local(env):
    e, tmp = env
    dest = tmp / "nas"
    write_cfg(tmp, {"server": {"type": "local", "folder": str(dest).lstrip("/")}})
    set_mode(tmp, "server")
    e = dict(e)
    # rclone local paths are relative to cwd: run daemon from "/" so folder resolves absolute
    log = open(tmp / "daemon.log", "w")
    proc = subprocess.Popen([sys.executable, "-m", "jstether.main"], env=e, cwd="/", stdout=log,
                            stderr=subprocess.STDOUT)
    url = f"http://127.0.0.1:{e['JST_PORT']}"
    try:
        assert wait(lambda: _ok(url), 10)
        shoot(tmp, "capt0000.jpg")
        files = wait(lambda: list(dest.rglob("*.webp")), 30)
        assert files, (tmp / "daemon.log").read_text()
        assert files[0].name.startswith("JST_") and files[0].stat().st_size > 0
        origs = list((tmp / "data").rglob("orig/*.JPG"))
        assert len(origs) == 1
        s = api(url, "/api/status")
        assert wait(lambda: api(url, "/api/status").get("done") == 1, 10)
        rec = api(url, "/api/recent")
        assert rec and urllib.request.urlopen(url + rec[0]["url"]).read()[:4] == b"RIFF"
        # path traversal blocked
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(url + "/files/../state/config.json")
        # backlog: nothing new to queue
        assert api(url, "/api/backlog", {})["queued"] == 0
    finally:
        proc.terminate()


def _ok(url):
    try:
        urllib.request.urlopen(url + "/api/status", timeout=1)
        return True
    except Exception:
        return False


FAKE_ADB = r"""#!/bin/sh
# fake adb: records calls, 'push' copies into $FAKE_TABLET
echo "$@" >> "$FAKE_TABLET/../adb.calls"
case "$1" in
  devices) echo "List of devices attached"; [ -f "$FAKE_TABLET/../connected" ] && printf '10.42.0.23:5555\tdevice\n'; exit 0;;
  connect) [ "$2" = "10.42.0.23:5555" ] && touch "$FAKE_TABLET/../connected" && echo "connected to $2"; exit 0;;
  -s) shift 2
      case "$1" in
        push) mkdir -p "$FAKE_TABLET$(dirname "$3")"; cp "$2" "$FAKE_TABLET$3" && echo "1 file pushed"; exit $?;;
        shell) exit 0;;
        tcpip) exit 0;;
      esac;;
  pair) echo "Successfully paired to $2"; exit 0;;
esac
exit 0
"""


def test_tablet_mode_adb(env):
    e, tmp = env
    tab = tmp / "tablet"
    tab.mkdir()
    adb = tmp / "adb"
    adb.write_text(FAKE_ADB)
    adb.chmod(0o755)
    leases = tmp / "leases"
    leases.write_text("1765700000 aa:bb:cc:dd:ee:ff 10.42.0.23 tab *\n")
    write_cfg(tmp, {"tablet": {"scan": False}})
    set_mode(tmp, "tablet")
    e = dict(e, JST_ADB=str(adb), JST_LEASES=str(leases), FAKE_TABLET=str(tab))
    p, url = start_daemon(e, tmp)
    try:
        shoot(tmp, "capt0000.jpg")
        got = wait(lambda: list(tab.rglob("*.webp")), 30)
        assert got, (tmp / "daemon.log").read_text()
        assert "/sdcard/Download/" in str(got[0])
        calls = (tmp / "adb.calls").read_text()
        assert "content call --uri content://media --method scan_file --arg /sdcard/Download/" in calls
        assert "MEDIA_SCANNER_SCAN_FILE" not in calls          # fallback not needed
        r = api(url, "/api/tablet/pair", {"ip": "10.42.0.23", "port": "41234", "code": "123456"})
        assert r["ok"]
    finally:
        p.terminate()


def test_mac_mode_http_and_raw_pairing(env):
    e, tmp = env
    got = {}

    class Recv(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            n = int(self.headers["Content-Length"])
            body = self.rfile.read(n)
            if self.path.startswith("/upload"):
                name = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)["name"][0]
                assert hashlib.sha256(body).hexdigest() == self.headers["X-SHA256"]
                got[name] = (body, self.headers["Content-Type"])
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

    import urllib.parse
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Recv)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    write_cfg(tmp, {"mac": {"manual": f"127.0.0.1:{srv.server_address[1]}"}})
    set_mode(tmp, "mac")
    p, url = start_daemon(e, tmp)
    try:
        # RAW+JPEG pair: same sequence number, only JPEG (as WebP) is sent
        raw = tmp / ".raw"
        raw.write_bytes(os.urandom(200_000))
        os.replace(raw, tmp / "cam" / "capt0000.arw")
        time.sleep(1.0)
        shoot(tmp, "capt0000.jpg")
        assert wait(lambda: got, 30), (tmp / "daemon.log").read_text()
        name, (body, ctype) = next(iter(got.items()))
        assert name.endswith(".webp") and ctype == "image/webp" and body[:4] == b"RIFF"
        origs = sorted(x.name for x in (tmp / "data").rglob("orig/*"))
        assert len(origs) == 2 and origs[0][:-4] == origs[1][:-4], origs   # same JST_<day>_0001
        shoot(tmp, "capt0000.jpg")
        assert wait(lambda: len(got) == 2, 30), (tmp / "daemon.log").read_text()[-3000:]
        assert len({n for n in got}) == 2                                    # unique names
    finally:
        p.terminate()
        srv.shutdown()


def test_hotspot_mode_tablet_on_phone_hotspot(env):
    """Mode 4: Pi + tablet both on the phone hotspot (merak10). No DHCP leases on the Pi,
    tablet IP comes from manual setting / mDNS / subnet sweep; push via adb."""
    e, tmp = env
    tab = tmp / "tablet"
    tab.mkdir()
    adb = tmp / "adb"
    adb.write_text(FAKE_ADB)
    adb.chmod(0o755)
    # default hotspot SSID is merak10; password typed by Rafi in SETUP
    write_cfg(tmp, {"hotspot": [{"psk": "secret-psk"}], "tablet": {"ip": "10.42.0.23", "scan": False}})
    set_mode(tmp, "hotspot")
    e2 = dict(e, JST_DNSMASQ_DIR=str(tmp / "dnsmasq"))
    out = subprocess.run([sys.executable, "-m", "jstether.net", "apply"], env=e2,
                         capture_output=True, text=True, check=True).stdout
    assert "con-name jst-hs1" in out and "ssid merak10" in out and "con down jst-ap" in out, out
    assert "secret-psk" not in out
    e = dict(e, JST_ADB=str(adb), JST_LEASES=str(tmp / "none"), FAKE_TABLET=str(tab), JST_NO_MDNS="1")
    p, url = start_daemon(e, tmp)
    try:
        assert api(url, "/api/status")["mode"] == "hotspot"
        shoot(tmp, "capt0000.jpg")
        got = wait(lambda: list(tab.rglob("*.webp")), 30)
        assert got, (tmp / "daemon.log").read_text()
        assert (tmp / "state/tablet_last_ip").read_text().strip() == "10.42.0.23"
        assert wait(lambda: api(url, "/api/status").get("done") == 1, 10)
    finally:
        p.terminate()


def test_setup_offers_mode_4(env):
    e, tmp = env
    set_mode(tmp, "setup")
    p, url = start_daemon(e, tmp)
    try:
        html = api(url, "/setup", host="10.42.0.1")
        assert b'data-m="hotspot"' in html
        r = api(url, "/api/mode", {"mode": "hotspot", "config": {"hotspot": [{"ssid": "merak10", "psk": "abcdefgh1"}]}},
                host="10.42.0.1")
        assert r["ok"]
        assert wait(lambda: (tmp / "boot/jstether/mode").read_text().strip() == "hotspot", 5)
    finally:
        p.terminate()


def test_psu_5a_eeprom_keeps_other_settings(env):
    """rafi: bypass 5V/5A limit -> EEPROM PSU_MAX_CURRENT=5000, other keys kept, only once."""
    e, tmp = env
    fake = tmp / "rpi-eeprom-config"
    fake.write_text("""#!/bin/sh
if [ "$1" = "--apply" ]; then cp "$2" "%s/applied.conf"; echo applied; exit 0; fi
printf '[all]\\nBOOT_UART=1\\nBOOT_ORDER=0xf61\\nPSU_MAX_CURRENT=3000\\n'
""" % tmp)
    fake.chmod(0o755)
    e = dict(e, JST_EEPROM_CMD=str(fake))
    set_mode(tmp, "setup")
    subprocess.run([sys.executable, "-m", "jstether.early"], env=e, check=True, capture_output=True)
    conf = (tmp / "applied.conf").read_text()
    assert "BOOT_ORDER=0xf61" in conf and "BOOT_UART=1" in conf
    assert conf.count("PSU_MAX_CURRENT") == 1 and "PSU_MAX_CURRENT=5000" in conf
    (tmp / "applied.conf").unlink()
    subprocess.run([sys.executable, "-m", "jstether.early"], env=e, check=True, capture_output=True)
    assert not (tmp / "applied.conf").exists()          # second boot: not re-applied


FAKE_ADB_MULTI = r"""#!/bin/sh
# fake adb with 2 paired tablets (TAB-A .23, TAB-B .24) and 1 unpaired phone (.25)
D="$FAKE_TABLET"
echo "$@" >> "$D/../adb.calls"
sn() { case "$1" in 10.42.0.23:5555) echo TAB-A;; 10.42.0.24:5555) echo TAB-B;; esac; }
case "$1" in
  devices) echo "List of devices attached"
           for a in 10.42.0.23:5555 10.42.0.24:5555; do [ -f "$D/../c_$a" ] && printf '%s\tdevice\n' "$a"; done
           [ -f "$D/../c_10.42.0.25:5555" ] && printf '10.42.0.25:5555\tunauthorized\n'; exit 0;;
  connect) case "$2" in 10.42.0.23:5555|10.42.0.24:5555|10.42.0.25:5555)
             [ -f "$D/../offline_$2" ] || touch "$D/../c_$2";; esac; exit 0;;
  -s) A="$2"; shift 2
      case "$1" in
        push) S=$(sn "$A"); mkdir -p "$D/$S$(dirname "$3")"; cp "$2" "$D/$S$3" && echo "1 file pushed"; exit $?;;
        shell) [ "$2" = getprop ] && [ "$3" = ro.serialno ] && sn "$A"
               [ "$2" = getprop ] && [ "$3" = ro.product.model ] && echo "SM-T$(sn "$A")"; exit 0;;
      esac;;
esac
exit 0
"""


def test_multi_tablet_selection(env):
    """rafi: UI lists paired tablets, tick which ones get photos (by serial, not IP)."""
    e, tmp = env
    tab = tmp / "tablet"
    tab.mkdir()
    adb = tmp / "adb"
    adb.write_text(FAKE_ADB_MULTI)
    adb.chmod(0o755)
    leases = tmp / "leases"
    leases.write_text("1 a 10.42.0.23 x *\n1 b 10.42.0.24 y *\n1 c 10.42.0.25 z *\n")
    write_cfg(tmp, {"tablet": {"scan": False}})
    set_mode(tmp, "tablet")
    e = dict(e, JST_ADB=str(adb), JST_LEASES=str(leases), FAKE_TABLET=str(tab), JST_NO_MDNS="1")
    p, url = start_daemon(e, tmp)
    try:
        r = api(url, "/api/tablets", {})
        found = {t["serial"]: t for t in r["tablets"]}
        assert set(found) == {"TAB-A", "TAB-B"}, r                 # unpaired phone not listed
        assert found["TAB-A"]["model"] == "SM-TTAB-A" and found["TAB-A"]["online"]
        assert api(url, "/api/config", {"config": {"tablet": {"targets": ["TAB-A", "TAB-B"]}}})["ok"]
        shoot(tmp, "capt0000.jpg")
        assert wait(lambda: len(list(tab.rglob("*.webp"))) == 2, 30), (tmp / "daemon.log").read_text()
        assert list((tab / "TAB-A").rglob("*.webp")) and list((tab / "TAB-B").rglob("*.webp"))
        # only TAB-B ticked; TAB-A gets nothing new
        assert api(url, "/api/config", {"config": {"tablet": {"targets": ["TAB-B"]}}})["ok"]
        shoot(tmp, "capt0000.jpg")
        assert wait(lambda: len(list((tab / "TAB-B").rglob("*.webp"))) == 2, 30)
        assert len(list((tab / "TAB-A").rglob("*.webp"))) == 1
        assert wait(lambda: api(url, "/api/status").get("pending") == 0, 10)
    finally:
        p.terminate()


def test_offline_tablet_does_not_block_other(env):
    e, tmp = env
    tab = tmp / "tablet"
    tab.mkdir()
    adb = tmp / "adb"
    adb.write_text(FAKE_ADB_MULTI)
    adb.chmod(0o755)
    (tmp / "offline_10.42.0.24:5555").touch()                      # TAB-B switched off
    leases = tmp / "leases"
    leases.write_text("1 a 10.42.0.23 x *\n1 b 10.42.0.24 y *\n")
    write_cfg(tmp, {"tablet": {"scan": False, "targets": ["TAB-A", "TAB-B"]}})
    set_mode(tmp, "tablet")
    e = dict(e, JST_ADB=str(adb), JST_LEASES=str(leases), FAKE_TABLET=str(tab), JST_NO_MDNS="1")
    p, url = start_daemon(e, tmp)
    try:
        for _ in range(2):
            shoot(tmp, "capt0000.jpg")
            time.sleep(1.5)
        assert wait(lambda: len(list((tab / "TAB-A").rglob("*.webp"))) == 2, 30), (tmp / "daemon.log").read_text()
        assert wait(lambda: api(url, "/api/status").get("pending") == 2, 10)      # waiting for TAB-B
        (tmp / "offline_10.42.0.24:5555").unlink()                              # TAB-B back
        assert wait(lambda: len(list((tab / "TAB-B").rglob("*.webp"))) == 2, 90), (tmp / "daemon.log").read_text()[-2000:]
    finally:
        p.terminate()


def test_delete_photos_from_dashboard(env):
    """Rafi 2026-12-14: padam gambar dalam Pi dari dashboard - dipilih / WebP sahaja / satu hari / semua."""
    e, tmp = env
    write_cfg(tmp, {"mac": {"manual": "127.0.0.1:9"}})      # nothing listens -> sends stay pending
    set_mode(tmp, "mac")
    p, url = start_daemon(e, tmp)
    try:
        for i in range(4):
            shoot(tmp, f"capt{i:04d}.jpg")
        assert wait(lambda: len([r for r in api(url, "/api/recent")]) == 4, 30), (tmp / "daemon.log").read_text()
        days = api(url, "/api/days")
        assert len(days) == 1 and days[0]["photos"] == 4 and days[0]["pending"] == 4
        day = days[0]["day"]
        rec = api(url, "/api/recent")
        assert all("id" in r for r in rec)
        # 1) selected photo: original + webp gone, its queued send cancelled
        r = api(url, "/api/delete", {"what": "all", "ids": [rec[0]["id"]]})
        assert r["ok"] and r["deleted"] == 1 and r["freed_mb"] >= 0
        assert api(url, "/api/days")[0]["photos"] == 3
        assert api(url, "/api/days")[0]["pending"] == 3
        # 2) webp only for the day: originals stay
        r = api(url, "/api/delete", {"what": "webp", "day": day})
        assert r["deleted"] == 3
        assert not list((tmp / "data" / day / "webp").glob("*"))
        assert len(list((tmp / "data" / day / "orig").glob("*"))) == 3
        # refuses with no scope
        assert not api(url, "/api/delete", {"what": "all"})["ok"]
        # 3) everything
        r = api(url, "/api/delete", {"what": "all", "everything": True})
        assert r["deleted"] == 3
        assert api(url, "/api/days") == []
        assert not (tmp / "data" / day).exists()
        assert wait(lambda: api(url, "/api/status")["pending"] == 0, 10)
        # ntfy topic created, shown masked-free in config
        assert api(url, "/api/config")["notify"]["topic"].startswith("jstether-")
    finally:
        p.terminate()


def test_dns_names_in_ap_modes(env):
    e, tmp = env
    from importlib import reload
    os.environ.update(JST_DATA=e["JST_DATA"], JST_STATE=e["JST_STATE"], JST_BOOT=e["JST_BOOT"], JST_DRYRUN="1",
                      JST_DNSMASQ_DIR=str(tmp / "dnsmasq"))
    sys.path.insert(0, str(PI))
    from jstether import config, net
    reload(config); reload(net)
    body = net.write_dns(captive=False)
    txt = (net.DNSMASQ_DIR / "jstether.conf").read_text()
    for n in ("tether.local", "jstether.local", "jstether"):
        assert f"address=/{n}/10.42.0.1" in txt
