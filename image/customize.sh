#!/bin/bash
# JohorStudio Tether v2 — runs INSIDE the Raspberry Pi OS Lite arm64 image (chroot via
# GitHub Actions arm-runner). Boot partition is mounted at /boot (or /boot/firmware).
set -euxo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
BOOT=/boot
[ -f /boot/firmware/config.txt ] && BOOT=/boot/firmware
test -f "$BOOT/config.txt"

export DEBIAN_FRONTEND=noninteractive
apt-get update

# required
apt-get install -y --no-install-recommends \
    gphoto2 python3-zeroconf python3-pil python3-pip python3-cffi \
    libvips-tools webp adb rclone avahi-daemon avahi-utils dnsmasq-base iw rfkill i2c-tools \
    openssh-client network-manager ca-certificates curl
# libvips runtime name differs between releases
apt-get install -y --no-install-recommends libvips42t64 || apt-get install -y --no-install-recommends libvips42

pip3 install --break-system-packages --no-cache-dir pyvips luma.oled
# python-gphoto2 binary wheel from PyPI (not piwheels): bundles libgphoto2 2.5.34,
# newer than Debian trixie's 2.5.31 and the version sonyTether runs on the A7R III.
pip3 install --break-system-packages --no-cache-dir --only-binary :all: \
    --index-url https://pypi.org/simple gphoto2==2.6.4

# optional: Tailscale (remote access in mode SERVER). Never fail the build on it.
if curl -fsSL https://tailscale.com/install.sh -o /tmp/ts.sh; then
    sh /tmp/ts.sh || echo "tailscale install skipped"
fi

# --- v2 code -----------------------------------------------------------------
rm -rf /opt/jstether
install -d /opt/jstether
cp -r "$SRC/pi/jstether" /opt/jstether/jstether
find /opt/jstether -name __pycache__ -prune -exec rm -rf {} +
install -m 755 "$SRC/pi/bin/jstether-mode" /usr/local/bin/jstether-mode
for u in "$SRC"/pi/systemd/*; do install -m 644 "$u" /etc/systemd/system/; done
PYTHONPATH=/opt/jstether python3 -c "import jstether.main, jstether.webui, jstether.senders, jstether.net, jstether.early, gphoto2, pyvips, zeroconf; print('v2 imports ok', pyvips.version(0), pyvips.version(1))"
python3 -c "import gphoto2 as gp; v = gp.gp_library_version(gp.GP_VERSION_SHORT)[0]; print('python-gphoto2', gp.__version__, 'libgphoto2', v); assert v == '2.5.34', v"
gphoto2 --version | head -3
rclone version | head -1
adb version | head -1

systemctl enable jstether-early.service jstether-net.service jstether.service
systemctl set-default jstether-setup.target
install -d "$BOOT/jstether"
echo setup > "$BOOT/jstether/mode"
echo 0 > "$BOOT/jstether/bootcount"
install -d -m 755 /data

# --- settings-from-SD (v1, kept: user/password/hostname/backup WiFi) ----------
install -m 755 "$SRC/image/jstether-config" /usr/local/sbin/jstether-config
install -m 644 "$SRC/image/jstether-config.service" /etc/systemd/system/jstether-config.service
systemctl enable jstether-config.service
[ -f "$BOOT/jstether.txt" ] || install -m 644 "$SRC/image/jstether.txt" "$BOOT/jstether.txt"

# --- I2C for the OLED -----------------------------------------------------------
# append under an explicit [all] (config.txt may end inside a [cm4]/[cm5] section)
add_all() { grep -q "^$1\$" "$BOOT/config.txt" || printf '\n[all]\n%s\n' "$1" >> "$BOOT/config.txt"; }
add_all 'dtparam=i2c_arm=on'
grep -q '^i2c-dev' /etc/modules || echo 'i2c-dev' >> /etc/modules

# --- SSH on, no first-boot wizard (jstether-config creates the user) ------------
systemctl enable ssh || true
rm -f /etc/ssh/sshd_config.d/rename_user.conf
systemctl mask userconfig.service 2>/dev/null || true
if [ -d /etc/cloud ]; then touch /etc/cloud/cloud-init.disabled; fi
[ -f "$BOOT/user-data" ] && mv "$BOOT/user-data" "$BOOT/user-data.unused" || true

# --- faster boot: nothing waits for "online", no apt timers at events -------------
systemctl disable NetworkManager-wait-online.service 2>/dev/null || true
systemctl mask apt-daily.timer apt-daily-upgrade.timer man-db.timer 2>/dev/null || true

# --- WiFi: never ship soft-blocked (rafi 2026-12-14: tether.setup not visible) -----
install -d /var/lib/systemd/rfkill
for f in /var/lib/systemd/rfkill/*wlan; do [ -f "$f" ] && echo 0 > "$f"; done
raspi-config nonint do_wifi_country MY 2>/dev/null || true      # best effort in chroot; repeated at runtime

# --- keyboard US (UK default types ~ for |) ------------------------------------------
raspi-config nonint do_configure_keyboard us 2>/dev/null || true
# raspi-config may need a running console; make sure the file says us either way
if [ -f /etc/default/keyboard ]; then
    sed -i 's/^XKBLAYOUT=.*/XKBLAYOUT="us"/' /etc/default/keyboard
else
    printf 'XKBMODEL="pc105"\nXKBLAYOUT="us"\nXKBVARIANT=""\nXKBOPTIONS=""\n' > /etc/default/keyboard
fi
grep -q '^XKBLAYOUT="us"' /etc/default/keyboard

# --- power: rafi uses a normal PD charger, wants full USB current (risk: undervoltage) ---
add_all 'usb_max_current_enable=1'

# --- defaults ---------------------------------------------------------------------
echo tether > /etc/hostname
sed -i 's/^127\.0\.1\.1.*/127.0.1.1\ttether/' /etc/hosts
echo "JohorStudio Tether v2 image built $(date -u +%Y-%m-%d)" > /etc/jstether-release
systemctl --global mask gvfs-gphoto2-volume-monitor.service 2>/dev/null || true

apt-get clean
rm -rf /var/lib/apt/lists/*
echo "customize v2 done"
