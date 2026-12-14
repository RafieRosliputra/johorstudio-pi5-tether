"""Web UI + JSON API on :80 (stdlib only). Same app in every mode.
In SETUP every unknown URL redirects to /setup so phones pop the captive page."""
import json
import logging
import mimetypes
import shutil
import subprocess
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__, config, modectl

log = logging.getLogger("webui")
STATIC = Path(__file__).parent / "static"
CAPTIVE_PATHS = {"/generate_204", "/gen_204", "/hotspot-detect.html", "/ncsi.txt",
                 "/connecttest.txt", "/canonical.html", "/success.txt", "/library/test/success.html"}


def make_handler(ctx):
    state, store = ctx["state"], ctx["store"]
    mode = ctx["mode"]

    class H(BaseHTTPRequestHandler):
        server_version = f"jstether/{__version__}"

        def log_message(self, fmt, *a):
            log.debug("%s " + fmt, self.client_address[0], *a)

        # ---------------------------------------------------------- helpers
        def _send(self, code, body=b"", ctype="text/plain; charset=utf-8", headers=None):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, obj, code=200):
            self._send(code, json.dumps(obj), "application/json")

        def _redirect(self, to):
            self._send(302, "", headers={"Location": to})

        def _body(self):
            n = int(self.headers.get("Content-Length") or 0)
            if n > 1_000_000:
                return {}
            raw = self.rfile.read(n) if n else b""
            try:
                return json.loads(raw or b"{}")
            except ValueError:
                return {}

        def _pin_ok(self, body):
            pin = config.load().get("ui_pin") or ""
            return not pin or body.get("pin") == pin or self.headers.get("X-PIN") == pin

        # ------------------------------------------------------------- GET
        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            u = urllib.parse.urlparse(self.path)
            p = u.path
            host = (self.headers.get("Host") or "").split(":")[0]
            if mode == "setup":
                if p in CAPTIVE_PATHS or (host and host not in ("10.42.0.1", "tether.local", "tether",
                                                                 "jstether.local", "127.0.0.1", "localhost")):
                    return self._redirect("http://10.42.0.1/setup")
                if p == "/":
                    return self._redirect("/setup")
            if p in ("/setup", "/setup/"):
                return self._file(STATIC / "setup.html")
            if p in ("/", "/index.html", "/gallery"):
                return self._file(STATIC / "app.html")
            if p == "/api/status":
                return self._json(status())
            if p == "/api/config":
                return self._json(config.public(config.load()))
            if p == "/api/recent":
                return self._json(recent())
            if p == "/api/days":
                out = []
                for d in store.days():
                    folder = config.DATA / d["day"]
                    du = lambda sub: sum(f.stat().st_size for f in (folder / sub).glob("*") if f.is_file()) \
                        if (folder / sub).is_dir() else 0
                    out.append({"day": d["day"], "photos": d["n"], "orig_mb": round(du("orig") / 1e6, 1),
                                "webp_mb": round(du("webp") / 1e6, 1), "pending": store.pending_in_day(d["day"])})
                return self._json(out)
            if p == "/api/log":
                out = subprocess.run(["journalctl", "-u", "jstether", "-n", "200", "--no-pager"],
                                     capture_output=True, text=True).stdout if shutil.which("journalctl") else ""
                return self._send(200, out or "(tiada log)")
            if p.startswith("/files/"):
                return self._data_file(urllib.parse.unquote(p[len("/files/"):]))
            if p in CAPTIVE_PATHS:
                return self._send(204) if "204" in p else self._send(200, "Success")
            return self._send(404, "not found")

        def _file(self, path):
            try:
                data = path.read_bytes()
            except OSError:
                return self._send(404, "missing " + path.name)
            self._send(200, data, mimetypes.guess_type(path.name)[0] or "text/html")

        def _data_file(self, rel):
            root = config.DATA.resolve()
            f = (root / rel).resolve()
            if root not in f.parents or not f.is_file():
                return self._send(404, "not found")
            ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
            if f.suffix.lower() == ".webp":
                ctype = "image/webp"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(f.stat().st_size))
            self.end_headers()
            with open(f, "rb") as fh:
                shutil.copyfileobj(fh, self.wfile)

        # ------------------------------------------------------------ POST
        def do_POST(self):
            p = urllib.parse.urlparse(self.path).path
            body = self._body()
            if not self._pin_ok(body):
                return self._json({"ok": False, "error": "PIN salah"}, 403)
            if p == "/api/config":
                patch = config.strip_masked(body.get("config") or {})
                err = validate(patch)
                if err:
                    return self._json({"ok": False, "error": err}, 400)
                config.update(patch)
                if mode in config.CLIENT_MODES and any(k in patch for k in ("hotspot", "rescue_ap_after_s")):
                    threading.Thread(target=reapply_net, daemon=True).start()
                return self._json({"ok": True})
            if p == "/api/mode":
                m = body.get("mode")
                if m not in config.MODES:
                    return self._json({"ok": False, "error": "mode?"}, 400)
                if body.get("config"):
                    patch = config.strip_masked(body["config"])
                    err = validate(patch)
                    if err:
                        return self._json({"ok": False, "error": err}, 400)
                    config.update(patch)
                self._json({"ok": True, "mode": m, "reboot": True})
                threading.Timer(1.5, lambda: modectl.set_mode(m, reboot=True)).start()
                return
            if p == "/api/reboot":
                self._json({"ok": True})
                threading.Timer(1.0, lambda: modectl._sh("systemctl", "reboot")).start()
                return
            if p == "/api/shutdown":
                self._json({"ok": True})
                threading.Timer(1.0, lambda: modectl._sh("systemctl", "poweroff")).start()
                return
            if p == "/api/time":
                return self._json(set_time(body.get("epoch_ms")))
            if p == "/api/backlog":
                if mode not in config.SENDER_MODES:
                    return self._json({"ok": False, "error": "SETUP tiada destinasi"}, 400)
                cfg = config.load()
                n = sum(store.enqueue_backlog(d, cfg.get("send_raw")) for d in config.dests_for(mode, cfg))
                ctx["send_wake"].set()
                return self._json({"ok": True, "queued": n})
            if p == "/api/delete":
                return self._json(delete(body))
            if p == "/api/notify/test":
                from .findme import notify, topic
                from .senders import local_ip
                ok = notify(local_ip(), mode)
                return self._json({"ok": ok, "topic": topic()})
            if p == "/api/tablets":
                tab = ctx.get("tablet")
                if not tab:
                    from .senders import TabletSender
                    tab = TabletSender(state)
                found = tab.discover(deep=bool(body.get("deep", True)))
                known = tab.known()
                targets = config.load()["tablet"].get("targets") or []
                out = []
                for sn in sorted(set(known) | set(found) | set(targets)):
                    k = dict(known.get(sn, {}), **found.get(sn, {}))
                    out.append({"serial": sn, "model": k.get("model", "?"), "ip": k.get("ip", ""),
                                "online": sn in found, "selected": sn in targets,
                                "seen": k.get("seen")})
                return self._json({"ok": True, "tablets": out})
            if p == "/api/tablet/pair":
                tab = ctx.get("tablet")
                if not tab:
                    from .senders import TabletSender
                    tab = TabletSender(state)
                ok, out = tab.pair(body.get("ip", ""), body.get("port", ""), body.get("code", ""))
                return self._json({"ok": ok, "out": out[-400:]})
            return self._json({"ok": False, "error": "not found"}, 404)

    def status():
        s = state.snapshot()
        s.update(version=__version__, mode=mode, total=store.total(), uptime_s=int(time.time() - state.started))
        try:
            from .senders import local_ip
            s["ip"] = local_ip()
        except Exception:
            pass
        if mode in config.SENDER_MODES:
            s["last_error"] = store.last_error(mode)
        n = config.load().get("notify") or {}
        if n.get("topic"):
            s["ntfy"] = (n.get("url") or "https://ntfy.sh").rstrip("/") + "/" + n["topic"]
        try:
            s["ssh_pub"] = (config.STATE / "id_ed25519.pub").read_text().strip()
        except OSError:
            pass
        return s

    def delete(body):
        """what: all (orig+webp+record) | webp (keep originals) ; scope: day or ids.
        Files under /data only. Camera card still has its own copy (PC+Camera)."""
        what = body.get("what", "all")
        day, ids = body.get("day"), body.get("ids")
        if what not in ("all", "webp") or not (day or ids or body.get("everything")):
            return {"ok": False, "error": "pilih hari / gambar"}
        rows = store.photos(day=day, ids=ids) if (day or ids) else store.photos()
        root = config.DATA.resolve()
        n = freed = 0
        for r in rows:
            paths = [r.get("webp")] if what == "webp" else [r.get("orig"), r.get("webp")]
            for pth in paths:
                if not pth:
                    continue
                f = Path(pth).resolve()
                if root in f.parents and f.is_file():
                    freed += f.stat().st_size
                    f.unlink()
            if what == "webp":
                store.clear_webp(r["id"])
            else:
                store.forget(r["id"])
            n += 1
        if what == "all":                       # tidy empty day folders
            for d in {r["day"] for r in rows}:
                folder = config.DATA / d
                for sub in ("webp", "orig", ""):
                    try:
                        (folder / sub).rmdir() if sub else folder.rmdir()
                    except OSError:
                        pass
        log.info("delete %s: %d photos, %.1f MB", what, n, freed / 1e6)
        return {"ok": True, "deleted": n, "freed_mb": round(freed / 1e6, 1)}

    def recent():
        out = []
        for r in store.recent(50):
            if r.get("webp"):
                rel = Path(r["webp"]).resolve()
                try:
                    rel = rel.relative_to(config.DATA.resolve())
                except ValueError:
                    continue
                out.append({"id": r["id"], "name": r["name"], "url": "/files/" + urllib.parse.quote(str(rel)),
                            "created": r["created"], "encode_s": r["encode_s"]})
        return out

    def reapply_net():
        from . import net
        net.apply(mode)
        if ctx.get("netwatch"):
            ctx["netwatch"].reset()

    return H


def validate(patch):
    for key in ("ap", "setup_ap"):
        psk = (patch.get(key) or {}).get("psk")
        if psk is not None and psk != "" and len(psk) < 8:
            return "Password WiFi minimum 8 aksara"
    w = patch.get("webp") or {}
    if "q" in w and not (1 <= int(w["q"]) <= 100):
        return "WebP Q 1-100"
    if "effort" in w and not (0 <= int(w["effort"]) <= 6):
        return "effort 0-6"
    return None


def set_time(epoch_ms):
    try:
        t = float(epoch_ms) / 1000
    except (TypeError, ValueError):
        return {"ok": False}
    if abs(t - time.time()) < 60:
        return {"ok": True, "changed": False}
    if config.DRYRUN:
        return {"ok": True, "changed": "dryrun"}
    synced = subprocess.run(["timedatectl", "show", "-p", "NTPSynchronized", "--value"],
                            capture_output=True, text=True).stdout.strip() == "yes"
    if synced:
        return {"ok": True, "changed": False, "ntp": True}
    subprocess.call(["date", "-s", f"@{int(t)}"])
    subprocess.call(["hwclock", "-w"], stderr=subprocess.DEVNULL)
    return {"ok": True, "changed": True}


def serve(ctx, port=80):
    srv = ThreadingHTTPServer(("0.0.0.0", port), make_handler(ctx))
    srv.daemon_threads = True
    log.info("web UI on :%d", port)
    srv.serve_forever()
