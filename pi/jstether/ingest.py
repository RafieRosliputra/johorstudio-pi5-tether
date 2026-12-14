"""Camera -> Pi. python-gphoto2 event loop (A), gphoto2 CLI fallback (B),
fake watch-folder for tests (JST_FAKE_CAMERA_DIR)."""
import hashlib
import logging
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import config

log = logging.getLogger("ingest")
RAW_EXT = {".arw", ".srf", ".sr2", ".dng"}
JPG_EXT = {".jpg", ".jpeg"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def free_gb(path):
    try:
        st = os.statvfs(path)
        return st.f_bavail * st.f_frsize / 1e9
    except OSError:
        return 0.0


class Ingest:
    def __init__(self, store, state, wake):
        self.store = store
        self.state = state          # shared dict-like status object
        self.wake = wake            # threading.Event for encoder
        self._last = None           # (base, seq, day, t) for RAW+JPEG pairing

    # ------------------------------------------------------------- accept
    def day_folder(self):
        cfg = config.load()
        day = time.strftime("%Y%m%d")
        ev = "".join(c for c in (cfg.get("event") or "") if c.isalnum() or c in "-_")[:40]
        return f"{day}-{ev}" if ev else day

    def accept(self, src, cam_name):
        """Never raises: one bad file must not stop the ingest thread."""
        try:
            return self._accept(src, cam_name)
        except Exception as e:
            log.exception("accept %s failed: %s", cam_name, e)
            self.state.set(error=f"gagal simpan {cam_name}: {e}")
            return None

    def _accept(self, src, cam_name):
        """Move a finished file from the camera into /data/<day>/orig and queue it."""
        src = Path(src)
        cfg = config.load()
        ext = Path(cam_name).suffix.lower() or src.suffix.lower()
        kind = "jpg" if ext in JPG_EXT else ("raw" if ext in RAW_EXT else "other")
        day = self.day_folder()
        if free_gb(config.DATA) < float(cfg.get("min_free_gb", 2)):
            self.state.set(error="DISK PENUH - gambar tak disimpan di Pi")
            log.error("disk full, dropping %s (copy still on camera card)", cam_name)
            src.unlink(missing_ok=True)
            return None
        base = Path(cam_name).stem.lower()
        now = time.time()
        if (self._last and self._last[0] == base and self._last[2] == day
                and now - self._last[3] < 5 and self._last[4] != kind):
            seq = self._last[1]                       # second half of RAW+JPEG pair
        else:
            seq = self.store.next_seq(day)
        self._last = (base, seq, day, now, kind)
        if base.startswith("capt"):
            name = f"JST_{day[:8]}_{seq:04d}{ext.upper()}"
        else:
            name = Path(cam_name).name
        dest_dir = config.DATA / day / "orig"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / name
        n = 1
        while dest.exists():
            dest = dest_dir / f"{Path(name).stem}-{n}{Path(name).suffix}"
            n += 1
        shutil.move(str(src), dest)
        with open(dest, "rb") as f:
            os.fsync(f.fileno())
        digest = sha256(dest)
        pid = self.store.add_photo(dest.name, day, dest, kind, digest, dest.stat().st_size)
        mode = config.get_mode()
        if mode in config.SENDER_MODES:
            if kind == "jpg" or (kind == "raw" and cfg.get("send_raw")):
                for d in config.dests_for(mode, cfg):
                    self.store.enqueue(pid, d)
        self.state.set(last_file=dest.name, last_time=now, error=None)
        self.state.bump("shots")
        log.info("saved %s (%s, %.1f MB)", dest, kind, dest.stat().st_size / 1e6)
        self.wake.set()
        return pid

    # --------------------------------------------------------------- loops
    def run(self):
        incoming = config.STATE / "incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        fake = os.environ.get("JST_FAKE_CAMERA_DIR")
        if fake:
            return self._run_fake(Path(fake))
        try:
            import gphoto2  # noqa: F401
            return self._run_gp(incoming)
        except ImportError:
            log.warning("python-gphoto2 missing, using gphoto2 CLI")
            return self._run_cli(incoming)

    def _run_fake(self, watch):
        watch.mkdir(parents=True, exist_ok=True)
        self.state.set(camera="FAKE CAMERA (test)")
        sizes = {}
        while not self.state.stopping:
            for p in sorted(watch.iterdir()):
                if not p.is_file() or p.name.startswith("."):
                    continue
                s = p.stat().st_size
                if sizes.get(p) == s and s > 0:
                    sizes.pop(p)
                    self.accept(p, p.name)
                else:
                    sizes[p] = s
            time.sleep(0.3)

    def _run_gp(self, incoming):
        import gphoto2 as gp
        while not self.state.stopping:
            cam = None
            try:
                cam = gp.Camera()
                cam.init()
                model = self._summary_model(cam)
                self.state.set(camera=model, error=None)
                log.info("camera connected: %s", model)
                last_batt = 0
                while not self.state.stopping:
                    etype, edata = cam.wait_for_event(1000)
                    if etype == gp.GP_EVENT_FILE_ADDED:
                        tmp = incoming / f".{edata.name}.{int(time.time()*1000)}.part"
                        cf = cam.file_get(edata.folder, edata.name, gp.GP_FILE_TYPE_NORMAL)
                        cf.save(str(tmp))
                        self.accept(tmp, edata.name)
                    if time.time() - last_batt > 30:
                        last_batt = time.time()
                        self.state.set(battery=self._battery(cam))
            except gp.GPhoto2Error as e:
                if self.state.get("camera"):
                    log.warning("camera lost: %s", e)
                self.state.set(camera=None, battery=None)
            except Exception as e:  # never die: log and retry
                log.exception("ingest error: %s", e)
                self.state.set(camera=None)
            finally:
                if cam is not None:
                    try:
                        cam.exit()
                    except Exception:
                        pass
            # A7R III needs time to release USB, else "Could not claim the USB device"
            time.sleep(4)

    @staticmethod
    def _summary_model(cam):
        try:
            ab = cam.get_abilities()
            return ab.model
        except Exception:
            return "camera"

    @staticmethod
    def _battery(cam):
        try:
            import gphoto2 as gp
            cfg = cam.get_config()
            for key in ("batterylevel", "d218"):
                try:
                    return str(cfg.get_child_by_name(key).get_value())
                except gp.GPhoto2Error:
                    continue
        except Exception:
            pass
        return None

    def _run_cli(self, incoming):
        gphoto2 = shutil.which("gphoto2") or "gphoto2"
        while not self.state.stopping:
            out = subprocess.run([gphoto2, "--auto-detect"], capture_output=True, text=True).stdout
            model = next((l.split("usb:")[0].strip() for l in out.splitlines() if "usb:" in l), None)
            if not model:
                self.state.set(camera=None)
                time.sleep(2)
                continue
            self.state.set(camera=model, error=None)
            proc = subprocess.Popen([gphoto2, "--capture-tethered", "--keep", "--force-overwrite",
                                     "--filename", str(incoming / "%f.%C")],
                                    cwd=str(incoming), stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, bufsize=1)
            for line in proc.stdout:
                if "Saving file as" in line:
                    path = Path(line.split("Saving file as", 1)[1].strip())
                    if not path.is_absolute():
                        path = incoming / path
                    if path.exists():
                        self.accept(path, path.name)
            proc.wait()
            self.state.set(camera=None)
            time.sleep(4)
