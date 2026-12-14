"""Optional SSD1306 128x64 OLED on I2C 0x3C (same wiring as v1). No OLED -> no-op."""
import logging
import os
import time

from . import config

log = logging.getLogger("oled")

LABEL = {"setup": "SETUP", "server": "SERVER", "tablet": "TABLET", "mac": "MAC", "hotspot": "HS-TAB"}


def lines(state):
    from .senders import local_ip
    s = state.snapshot()
    mode = s.get("mode", "setup")
    if mode == "setup":
        cfg = config.load()["setup_ap"]
        return ["JST v2  SETUP", f"WiFi {cfg['ssid'][:15]}", f"pass {cfg['psk'][:15]}",
                "buka 10.42.0.1", "pilih mode", ""]
    cam = (s.get("camera") or "TIADA KAMERA").replace("Sony ", "")[:18]
    dest = ("OK " if s.get("dest_ok") else "-- ") + str(s.get("dest_info") or "")[:15]
    return [f"JST v2  {LABEL.get(mode, mode)}", f"CAM {cam}", dest[:21],
            f"Q:{s.get('pending', 0)} OK:{s.get('done', 0)}",
            (s.get("error") or s.get("last_file") or "-")[:21], f"IP {local_ip()}"]


def run(state):
    try:
        from luma.core.interface.serial import i2c
        from luma.core.render import canvas
        from luma.oled.device import ssd1306
        dev = ssd1306(i2c(port=int(os.environ.get("JST_I2C_PORT", "1")),
                          address=int(os.environ.get("JST_OLED_ADDR", "0x3C"), 16)))
    except Exception as e:
        log.info("OLED not used: %s", e)
        return
    while not state.stopping:
        try:
            with canvas(dev) as draw:
                for i, t in enumerate(lines(state)):
                    draw.text((0, i * 10 + (1 if i else 0)), t, fill="white")
                draw.line((0, 10, 127, 10), fill="white")
        except OSError as e:
            log.warning("OLED write failed: %s", e)
            time.sleep(5)
        time.sleep(1)
