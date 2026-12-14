"""jstetherd: one daemon, behaviour follows the mode file.

setup  -> web UI only (light: no camera, no sender)
other  -> ingest + encoder + sender(mode) + web UI (+ net watch / beacon in server)
"""
import logging
import os
import shutil
import socket
import subprocess
import threading
import time

from . import config, oled
from .store import Store

log = logging.getLogger("jstetherd")


class State:
    def __init__(self):
        self._d = {"shots": 0, "sent": 0}
        self._l = threading.Lock()
        self.stopping = False
        self.started = time.time()

    def set(self, **kw):
        with self._l:
            self._d.update(kw)

    def get(self, k, default=None):
        with self._l:
            return self._d.get(k, default)

    def bump(self, k, n=1):
        with self._l:
            self._d[k] = self._d.get(k, 0) + n

    def snapshot(self):
        with self._l:
            return dict(self._d)


def uptime():
    try:
        return float(open("/proc/uptime").read().split()[0])
    except OSError:
        return 999.0


def bootcount_clear(state):
    # 3 quick power-cycles -> SETUP; a boot that survives 15 s resets the counter
    while uptime() < 15 and not state.stopping:
        time.sleep(1)
    from .early import clear_bootcount
    clear_bootcount()


def janitor(state):
    """keep_days > 0: remove day folders older than that. Never touches today."""
    while not state.stopping:
        days = int(config.load().get("keep_days") or 0)
        if days > 0 and config.DATA.exists():
            cutoff = time.strftime("%Y%m%d", time.localtime(time.time() - days * 86400))
            for d in config.DATA.iterdir():
                if d.is_dir() and d.name[:8].isdigit() and d.name[:8] < cutoff:
                    log.info("keep_days=%d: removing %s", days, d)
                    shutil.rmtree(d, ignore_errors=True)
        try:
            st = os.statvfs(config.DATA if config.DATA.exists() else "/")
            state.set(free_gb=round(st.f_bavail * st.f_frsize / 1e9, 1))
        except OSError:
            pass
        try:
            t = int(open("/sys/class/thermal/thermal_zone0/temp").read()) / 1000
            state.set(temp_c=round(t, 1))
        except (OSError, ValueError):
            pass
        time.sleep(30)


def start(fn, name):
    t = threading.Thread(target=fn, name=name, daemon=True)
    t.start()
    return t


def main():
    logging.basicConfig(level=os.environ.get("JST_LOG", "INFO"),
                        format="%(asctime)s %(name)s %(levelname)s %(message)s")
    logging.getLogger("pyvips").setLevel(logging.WARNING)
    mode = config.get_mode()
    config.DATA.mkdir(parents=True, exist_ok=True)
    state = State()
    state.set(mode=mode, host=socket.gethostname())
    store = Store()
    enc_wake, send_wake = threading.Event(), threading.Event()
    ctx = {"state": state, "store": store, "mode": mode, "send_wake": send_wake, "netwatch": None,
           "tablet": None}

    start(lambda: bootcount_clear(state), "bootcount")
    start(lambda: janitor(state), "janitor")
    start(lambda: oled.run(state), "oled")
    from .findme import FindMe, topic
    try:
        topic()                       # create the ntfy topic now so SETUP can show it
    except Exception as e:
        log.warning("ntfy topic: %s", e)
    start(FindMe(state, mode).run, "findme")

    if mode in config.SENDER_MODES:
        from .encoder import Encoder
        from .ingest import Ingest
        from .senders import Beacon, SenderLoop
        start(Ingest(store, state, enc_wake).run, "ingest")
        start(Encoder(store, state, enc_wake, send_wake).run, "encoder")
        loop = SenderLoop(store, state, send_wake, mode)
        if mode in ("tablet", "hotspot"):
            ctx["tablet"] = loop.sender
        start(loop.run, "sender")
        if mode in config.CLIENT_MODES:
            from .net import NetWatch
            nw = NetWatch(state)
            ctx["netwatch"] = nw
            start(nw.run, "netwatch")
            Beacon(state).start()
    if mode not in config.CLIENT_MODES:
        from .net import APWatch
        start(APWatch(state, mode).run, "apwatch")
    log.info("JohorStudio Tether v2 running, mode=%s", mode)

    from . import webui
    webui.serve(ctx, port=int(os.environ.get("JST_PORT", "80")))


if __name__ == "__main__":
    main()
