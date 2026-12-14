#!/usr/bin/env bash
# JohorStudio Tether v2 — manual install on Raspberry Pi OS Lite 64-bit (trixie) on a Pi 5.
# Usage (on the Pi):  sudo bash pi/install.sh      (run from the repo root or pi/)
# Same steps as image/customize.sh, so the result matches the flashed image.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $EUID -eq 0 ]] || { echo "Run with sudo"; exit 1; }
BOOT=/boot/firmware; [ -d $BOOT ] || BOOT=/boot
mkdir -p "$BOOT/jstether"
[ -f "$BOOT/jstether.txt" ] || cp image/jstether.txt "$BOOT/jstether.txt"
bash image/customize.sh
echo "Done. Reboot: Pi starts in SETUP -> join WiFi JSTETHER-SETUP (password johorstudio)."
