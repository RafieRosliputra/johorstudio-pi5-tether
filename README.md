# JohorStudio Tether v2 — "CamFi 3" guna Raspberry Pi 5

Sony A7R III → USB → **Pi 5** (simpan original) → **WebP Q50** → satu daripada 3 mode:

| Mode | Pi jadi | Gambar pergi ke |
|---|---|---|
| **SERVER** | client hotspot phone (ada internet) | TrueNAS / Nextcloud (WebDAV) atau SFTP |
| **TABLET** | WiFi AP `tether.local` (tiada internet) | tablet Android, `adb push` → `/sdcard/Download/` |
| **MAC** | WiFi AP `tether.local` (tiada internet) | app menu bar **JohorStudio Tether** → `~/Desktop/LIVEFOLDER` |
| **HOTSPOT TABLET** (mode 4) | client hotspot phone (`merak10`) | tablet Android yang join hotspot sama, `adb push` |

Mode **SETUP** = "bootloader": pilih mode sekali, Pi ingat walaupun reboot.
v1 (A7R II → Mac sahaja) ada dalam `legacy/v1/`.

---

## 1. Flash SD card
1. Muat turun `johorstudio-tether-v2-pi5-*.img.xz` dari **Releases** (`v2-build-*`).
2. Raspberry Pi Imager → Device **Raspberry Pi 5** → OS **Use custom** → pilih fail → SD card.
3. Bila Imager tanya *apply OS customisation?* → **NO**.
4. (Pilihan) buka cakera `bootfs` → edit `jstether.txt` (password SSH). Biasanya tak perlu.
5. Masukkan SD ke Pi, cucuk kuasa (PSU rasmi 27 W).

## Login & WiFi default (boleh tukar dalam setting)
| | SSID / user | Password |
|---|---|---|
| WiFi lepas flash (SETUP) | `tether.setup` | `21212121` |
| WiFi Pi (mode TABLET / MAC) | `tether.local` | `21212121` |
| Login SSH Pi | `tether` | `2121` |

- WiFi WPA2 wajib **8 aksara minimum**, jadi `2121` tak boleh → guna `21212121`.
- Buka setting: **http://tether.local** (atau http://jstether.local, atau http://10.42.0.1 bila join WiFi Pi).
- Mode SERVER / HOTSPOT TABLET: Pi hantar link IP ke phone melalui app **ntfy** (topic dalam Setting → Network).
- Tablet: gambar masuk terus ke `/sdcard/Download/` (pilihan: folder ikut tarikh).

## Padam gambar dalam Pi
- Setting → **Storage**: senarai ikut hari → "Padam WebP" (original kekal) / "Padam semua" / "Padam SEMUA gambar dalam Pi".
- Setting → **Galeri** → "Pilih" → tekan gambar → "Padam dipilih".
- Gambar yang belum dihantar akan dibatalkan dari giliran. Salinan asal masih dalam SD kamera.

## 2. Kamera (sekali sahaja)
- MENU → Network → **Ctrl w/ Smartphone → Off** (Sony: matikan sebelum PC Remote)
- MENU → Setup → **USB Connection → PC Remote**
- MENU → Setup → PC Remote Settings → **Still Img. Save Dest. → PC+Camera** (salinan kekal dalam SD kamera)
- MENU → Setup → PC Remote Settings → **RAW+J PC Save Img → JPEG Only** (jika shoot RAW+JPEG)
- MENU → Setup → **USB Power Supply → Off**
- Kabel USB-C kamera → port USB **biru** Pi

## 3. Boot pertama → SETUP
1. Phone join WiFi **`tether.setup`**, password **`21212121`**.
2. Page setting terbuka sendiri (kalau tak: buka `http://10.42.0.1`).
3. Pilih **SERVER / TABLET / MAC / HOTSPOT TABLET** (SERVER & HOTSPOT TABLET: isi nama + password hotspot phone; SSID default `merak10`) → **SIMPAN & REBOOT**.

## 4. Guna setiap mode
**Setting semua mode:** `http://tether.local` atau `http://10.42.0.1` (bila join `tether.local`, password `21212121`).

### SERVER
- Hidupkan hotspot phone (nama/password sama seperti di SETUP). Pi join sendiri.
- Setting → **Server**: isi URL WebDAV Nextcloud, contoh `https://cloud.johorstudio.com/remote.php/dav/files/<user>`, user + app password, folder.
  - SFTP (Tailscale) pun boleh: pilih SFTP, isi host + user, salin kunci yang ditunjuk ke `authorized_keys` server.
- Masuk UI dari phone: IP Pi (lihat senarai device hotspot / OLED), atau Tailscale (`sudo tailscale up` sekali melalui SSH → `http://tether`).
- Hotspot tiada > 120 s → Pi buka WiFi **`tether.rescue`** supaya Rafi boleh masuk setting (mode tak berubah).
- Phone **USB tethering** ke Pi pun jalan: Pi terus buka WiFi `tether.local` untuk setting.

### TABLET
1. Tablet join WiFi `tether.local` → "kekal sambung tanpa internet".
2. Tablet: Developer options → **Wireless debugging** ON → "Pair device with pairing code".
3. UI Pi → **Tablet** → isi IP, port pairing, kod 6 digit → **Pair** (sekali sahaja).
4. Pi cari port wireless debugging sendiri dan kunci ke **5555**. Lepas tablet reboot: ON semula Wireless debugging (atau pasang app *adb-auto-enable*, Android 14+).
- **Pilih tablet:** Setting → Tablet → **Cari tablet** → tick satu atau lebih → **Simpan pilihan**. Pi kenal tablet ikut serial Android (bukan IP), jadi IP berubah tak apa. Tablet yang belum pair tak akan muncul "online". Tiada tick = tablet pertama dijumpai. Tablet yang offline tak halang yang lain; gambar untuknya menunggu sampai ia online.
- Kabel USB tablet → Pi pun jalan (tiada pairing).
- **App Android tak perlu.** Galeri web: `http://tether.local/gallery`.

### HOTSPOT TABLET (mode 4)
1. Hidupkan hotspot phone `merak10`. Pi join sendiri (password diisi masa SETUP; tukar di Setting → Network).
2. Tablet join hotspot **yang sama**. Buka `http://tether.local` di tablet (Android 12+).
3. Pair tablet sekali (Setting → Tablet, sama macam mode TABLET). Pi cari tablet sendiri: IP tetap → IP terakhir → mDNS wireless debugging → sweep subnet port 5555.
4. Gambar terus ke `/sdcard/Download/` dalam tablet.
- Phone dengan "client isolation" pada hotspot akan halang Pi ↔ tablet. Biasanya hotspot Android benarkan.

### MAC
1. Muat turun `JohorStudio-Tether-mac.zip` dari Releases → unzip → ke Applications.
2. Buka kali pertama: klik kanan → Open (atau `xattr -dr com.apple.quarantine "/Applications/JohorStudio Tether.app"`). Allow **Local Network**.
3. Mac join WiFi `tether.local`. Pi jumpa Mac sendiri (Bonjour). Kalau tak: UI → Mac → isi `IP-Mac:47800`.

## 5. Tukar mode
- UI → **Mode** → **Tukar mode (bootloader)** → Pi reboot ke SETUP.
- Kecemasan: cabut-pasang kuasa **3×** (setiap kali < 15 s) → SETUP.
- Atau butang GPIO17↔GND tekan ≥3 s masa hidupkan Pi.
- Atau dari Mac: edit fail `bootfs/jstether/mode` → `setup | server | tablet | mac | hotspot`.
- SSH: `ssh tether@tether.local` → `sudo jstether-mode set tablet`.

## 6. Fail dalam Pi
| Path | Isi |
|---|---|
| `/data/<YYYYMMDD>[-event]/orig/` | original (JPG / ARW) — tak dipadam (keep_days = 0) |
| `/data/<…>/webp/` | WebP yang dihantar |
| `/var/lib/jstether/config.json` | semua setting |
| `/var/lib/jstether/queue.db` | status hantar setiap destinasi (tukar mode tak hilang; butang **Hantar baki**) |
| `/boot/firmware/jstether/mode` | mode semasa |

Nama fail: Sony hantar `capt0000.jpg` setiap kali, jadi Pi namakan `JST_<tarikh>_<0001>.JPG` (RAW+JPEG dapat nombor sama).

## 7. Log & masalah
- UI → System → **Lihat log**, atau `journalctl -u jstether -f`
- `TIADA KAMERA`: semak PC Remote + kabel + port biru; tunggu 4 s selepas cabut-cucuk.
- WiFi AP gagal 5 GHz → Pi cuba 2.4 GHz sendiri. Paksa 2.4: UI → Network → Band.
- Had 5V/5A dibypass (Rafi guna charger PD biasa): image set `usb_max_current_enable=1` dalam config.txt, dan boot pertama set EEPROM `PSU_MAX_CURRENT=5000` (setting EEPROM lain dikekalkan; aktif selepas reboot kedua). Risiko: undervoltage → Pi reboot / SD rosak bila beban USB tinggi. Kamera tetap *USB Power Supply Off*.

## 8. Dev
```
pi/jstether/      daemon (ingest, encoder, senders, webui, net, early, modectl)
pi/systemd/       jstether.service, -early, -net, 4 × jstether-<mode>.target
image/            customize.sh (dijalankan oleh GitHub Actions dalam image Pi OS)
mac/              app penerima (Swift)
tests/            ujian tanpa hardware: python3 -m pytest -q tests/
```
Build: push ke `v2-3mode` → Actions: test → image Pi + app Mac → Release `v2-build-N`.
