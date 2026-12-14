"""JPEG -> WebP (Q50 default). pyvips (A), cwebp CLI fallback (B)."""
import logging
import shutil
import subprocess
import time
from pathlib import Path

from . import config

log = logging.getLogger("encoder")


def webp_path(orig):
    orig = Path(orig)
    return orig.parent.parent / "webp" / (orig.stem + ".webp")


def encode(src, dst, q=50, max_px=0, effort=2):
    """Write dst atomically. Returns engine name used."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name("." + dst.name + ".part")
    engine = None
    try:
        import pyvips
        # thumbnail() autorotates from EXIF and only shrinks ("down"); huge box = full size
        box = int(max_px) if max_px and int(max_px) > 0 else 100_000
        img = pyvips.Image.thumbnail(str(src), box, height=box, size="down")
        # orientation is baked into pixels; drop the tag so viewers don't rotate twice
        img = img.copy()
        if img.get_typeof("orientation"):
            img.remove("orientation")
        try:
            img.webpsave(str(tmp), Q=int(q), effort=int(effort), keep="exif")
        except pyvips.Error:            # libvips < 8.15 has no "keep"
            img.webpsave(str(tmp), Q=int(q), effort=int(effort))
        engine = "pyvips"
    except ImportError:
        cwebp = shutil.which("cwebp")
        if not cwebp:
            raise RuntimeError("no WebP encoder (install pyvips or webp)")
        args = [cwebp, "-quiet", "-q", str(q), "-m", str(min(int(effort), 6)), "-mt"]
        if max_px and int(max_px) > 0:
            args += ["-resize", str(int(max_px)), "0"]   # GUESS: landscape; cwebp has no 'fit'
        subprocess.run(args + [str(src), "-o", str(tmp)], check=True)
        engine = "cwebp"
    tmp.replace(dst)
    return engine


class Encoder:
    def __init__(self, store, state, wake, send_wake):
        self.store, self.state, self.wake, self.send_wake = store, state, wake, send_wake

    def run(self):
        while not self.state.stopping:
            self.wake.wait(1.0)
            self.wake.clear()
            for row in self.store.to_encode():
                cfg = config.load()["webp"]
                dst = webp_path(row["orig"])
                t0 = time.time()
                try:
                    eng = encode(row["orig"], dst, cfg["q"], cfg["max_px"], cfg["effort"])
                except Exception as e:
                    log.error("encode %s failed: %s", row["name"], e)
                    self.state.set(error=f"WebP gagal: {row['name']}")
                    time.sleep(2)
                    continue
                secs = time.time() - t0
                self.store.set_webp(row["id"], dst, secs)
                self.state.set(last_encode_s=round(secs, 2))
                log.info("webp %s %.2fs %.2f MB (%s)", dst.name, secs, dst.stat().st_size / 1e6, eng)
                self.send_wake.set()
