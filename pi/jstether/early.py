"""jstether-early: runs before network + daemon on every boot.

Escape hatches into SETUP (rafi: 'macam ELRS'):
  1. button GPIO17 -> GND held >= 3 s while powering on
  2. 3 power-cycles in a row, each < 15 s uptime (counter on FAT partition,
     cleared by the daemon once uptime passes 15 s)
"""
import logging
import os
import shutil
import subprocess
import sys
import time

from . import config, modectl

log = logging.getLogger("early")
GPIO = 17
HOLD_S = 3.0
CYCLES = 3


def gpio_low():
    pc = shutil.which("pinctrl")
    if not pc or config.DRYRUN:
        return False
    subprocess.call([pc, "set", str(GPIO), "ip", "pu"])
    time.sleep(0.05)
    out = subprocess.run([pc, "get", str(GPIO)], capture_output=True, text=True).stdout
    # "17: ip    pu | lo // GPIO17 = input"
    return "| lo" in out


def button_held():
    if not gpio_low():
        return False
    t0 = time.time()
    while time.time() - t0 < HOLD_S:
        if not gpio_low():
            return False
        time.sleep(0.2)
    return True


def bump_bootcount():
    f = config.BOOTCOUNT_FILE
    try:
        n = int(f.read_text().strip() or 0)
    except (OSError, ValueError):
        n = 0
    n += 1
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(f"{n}\n")
    return n


def clear_bootcount():
    try:
        config.BOOTCOUNT_FILE.write_text("0\n")
    except OSError:
        pass


def ensure_key():
    """SSH key for SFTP upload (server mode B). Public half shown in the UI."""
    key = config.STATE / "id_ed25519"
    if key.exists() or config.DRYRUN or not shutil.which("ssh-keygen"):
        return
    config.STATE.mkdir(parents=True, exist_ok=True)
    subprocess.call(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "jstether", "-f", str(key)])


def ensure_psu_5a():
    """rafi 2026-12-14: run from a normal PD charger without the 5V/5A warning/limit.
    config.txt gets usb_max_current_enable=1 (image); the EEPROM needs PSU_MAX_CURRENT=5000.
    Keeps every other EEPROM setting, staged with rpi-eeprom-config --apply (active after
    the next reboot). Risk accepted by rafi: undervoltage -> reboot / SD corruption."""
    cmd = os.environ.get("JST_EEPROM_CMD") or shutil.which("rpi-eeprom-config")
    if not cmd or (config.DRYRUN and not os.environ.get("JST_EEPROM_CMD")):
        return "skip"
    marker = config.STATE / "psu-5a-applied"
    if marker.exists():
        return "done"
    cur = subprocess.run([cmd], capture_output=True, text=True).stdout
    if not cur.strip():
        log.warning("rpi-eeprom-config gave no config, PSU_MAX_CURRENT not set")
        return "fail"
    if "PSU_MAX_CURRENT=5000" in cur.replace(" ", ""):
        config.STATE.mkdir(parents=True, exist_ok=True)
        marker.write_text("already\n")
        return "already"
    lines = [l for l in cur.splitlines() if not l.strip().upper().startswith("PSU_MAX_CURRENT")]
    if not any(l.strip().lower() == "[all]" for l in lines):
        lines.insert(0, "[all]")
    lines.append("PSU_MAX_CURRENT=5000")
    tmp = config.STATE / "eeprom-psu.conf"
    config.STATE.mkdir(parents=True, exist_ok=True)
    tmp.write_text("\n".join(lines) + "\n")
    rc = subprocess.call([cmd, "--apply", str(tmp)])
    if rc == 0:
        marker.write_text("applied\n")
        log.info("EEPROM PSU_MAX_CURRENT=5000 staged -> reboot now to apply")
        return "applied"
    log.error("rpi-eeprom-config --apply failed rc=%s", rc)
    return "fail"


def main():
    logging.basicConfig(level="INFO", format="jstether-early: %(message)s")
    ensure_key()
    try:
        if ensure_psu_5a() == "applied":
            clear_bootcount()           # this reboot must not count toward the 3x SETUP escape
            modectl._sh("systemctl", "--no-block", "reboot")
            return 0
    except Exception as e:          # never block boot on this
        log.error("psu 5A: %s", e)
    n = bump_bootcount()
    reason = None
    if n >= CYCLES:
        reason = f"{n} quick power-cycles"
    elif button_held():
        reason = f"GPIO{GPIO} held {HOLD_S:.0f}s"
    if reason:
        clear_bootcount()
        log.info("-> SETUP (%s)", reason)
        modectl.set_mode("setup", reboot=False)
    else:
        mode = config.get_mode()
        # keep default.target in step with the mode file (file may be edited on a Mac)
        modectl.set_mode(mode, reboot=False)
        log.info("mode %s (bootcount %d)", mode, n)
    return 0


if __name__ == "__main__":
    sys.exit(main())
