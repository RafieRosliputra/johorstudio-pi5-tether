"""Mode switching ("bootloader").

Mode file on the FAT boot partition is the single source of truth:
    /boot/firmware/jstether/mode  = setup | server | tablet | mac | hotspot
default.target mirrors it (jstether-<mode>.target) so `systemctl get-default`
shows the mode too. Usage:  jstether-mode [get|set <mode>|setup] [--no-reboot]
"""
import subprocess
import sys

from . import config


def _sh(*cmd):
    if config.DRYRUN:
        print("DRYRUN:", " ".join(cmd))
        return 0
    return subprocess.call(list(cmd))


def set_mode(mode, reboot=True):
    if mode not in config.MODES:
        raise SystemExit(f"mode must be one of {config.MODES}")
    config.set_mode_file(mode)
    target = f"jstether-{mode}.target"
    cur = "" if config.DRYRUN else subprocess.run(["systemctl", "get-default"], capture_output=True,
                                                    text=True).stdout.strip()
    if cur != target:                     # avoid a daemon-reload when nothing changes
        _sh("systemctl", "set-default", target)
    if reboot:
        _sh("systemctl", "--no-block", "reboot")
    return mode


def main(argv=None):
    a = list(sys.argv[1:] if argv is None else argv)
    reboot = "--no-reboot" not in a
    a = [x for x in a if x != "--no-reboot"]
    if not a or a[0] == "get":
        print(config.get_mode())
        return 0
    if a[0] == "setup":
        set_mode("setup", reboot)
    elif a[0] == "set" and len(a) > 1:
        set_mode(a[1], reboot)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
