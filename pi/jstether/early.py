"""jstether-early: runs before network + daemon on every boot.

Escape hatches into SETUP (rafi: 'macam ELRS'):
  1. button GPIO17 -> GND held >= 3 s while powering on
  2. 3 power-cycles in a row, each < 15 s uptime (counter on FAT partition,
     cleared by the daemon once uptime passes 15 s)
"""
import logging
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


def main():
    logging.basicConfig(level="INFO", format="jstether-early: %(message)s")
    ensure_key()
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
