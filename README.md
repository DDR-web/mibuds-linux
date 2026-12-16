<div align="center">

<img src="assets/icon.png" alt="MiBuds Desktop icon" width="88">

# MiBuds Desktop (Linux & Windows)

**Unofficial open-source Linux & Windows desktop companion for Xiaomi and Redmi earbuds.**

A native desktop app inspired by the Xiaomi Earbuds mobile interface, built for **Linux** (GTK3 + WebKit2GTK, BlueZ, PipeWire/GStreamer) and **Windows 10/11** (Edge WebView2 + DWM themed titlebar, native `bthprops.cpl` + Winsock RFCOMM, `winmm.dll`) over **Bluetooth RFCOMM** with **SAFER+** mutual authentication.

> **Pre-release (`v0.2.0-beta.1`):** Hardware-tested on **REDMI Buds 8 Pro** (firmware `3.2.2.6`) on both Ubuntu/Zorin OS (BlueZ 5.72) and Windows 11. Other Xiaomi/Redmi models in the device catalog are detected dynamically, though feature compatibility may vary by model and firmware.

<br>

<img src="docs/screenshots/overview-dark.png" alt="MiBuds Desktop dark OLED interface with ANC slider and battery telemetry" width="760">

</div>

> **Disclaimer:** MiBuds Desktop is an independent, unofficial community open-source project and is **not affiliated with, endorsed by, or sponsored by Xiaomi Inc., Redmi, or Dolby Laboratories**. All product names, logos, and imagery belong to their respective owners and are used purely for hardware identification and visual familiarity.

---

## Screenshots

| Live Charging & Case Battery | Custom Theme Support |
| :---: | :---: |
| <img src="docs/screenshots/overview-charging.png" alt="Live charging indicator and case battery percentage" width="420"> | <img src="docs/screenshots/overview-custom-theme.png" alt="Custom accent, background, and card colors theme" width="420"> |

---

## Features

| Category | Capabilities |
| --- | --- |
| **Noise Control (ANC)** | Switch between **Transparency**, **Noise cancellation**, and **Off**; continuous 20-step ANC depth slider (`0–19`) + **Smart noise cancellation**; 3-step Transparency slider (*Regular*, *Enhance voice*, *Enhance ambient sound*). |
| **Immersive Commute** | Hardware Immersive Commute command (`0x004A`) paired with native stereo ambient soundscapes (*Airplane*, *Public transit*, *Train*) via **PipeWire/GStreamer** on Linux and **`winmm.dll`** on Windows, with an inline volume slider. |
| **Live Telemetry** | Real-time Left / Right / Charging Case battery levels, charging indicators, live in-ear wearing sensor state (`0x000C`), firmware version, VID/PID, and serial number. |
| **Direct Pair, Connect & Re-pair** | Fast early-stop **Scan Nearby** discovery, 1-click **Pair & Connect**, and 1-click **Re-pair** (when link keys go stale) via native **BlueZ** on Linux and native **`bthprops.cpl` + COM `IKsControl`** on Windows — zero admin privileges required. |
| **Touch Gestures** | Configure Left & Right **Single tap**, **Double tap**, **Triple tap**, **Swipe**, and **Press & hold** actions, including the Press & hold noise-control cycle bitmask (`0x000A`, minimum 2 modes). |
| **Audio Effects** | **Spatial Audio**, **Head Tracking**, **Sound Rendering Scene** (*Standard*, *Music*, *Video*, *Game*, *Audiobooks*), **Adaptive Sound**, and hardware **EQ Presets** (*Standard*, *Enhance bass*, *Enhance treble*, *Enhance voice*). |
| **Additional Settings** | **In-ear detection**, **Dual-device connection**, **Auto-answer calls**, live **Wearing sensor status**, and **Find your earphones** (ring Left, Right, or Both). |
| **Desktop & Themes** | Automatic background Bluetooth detection, responsive 2-column layout (compact & fullscreen), **Dark (OLED)**, **Light**, and **Custom** themes synced live with the native GTK3 headerbar (Linux) or Windows DWM titlebar (Windows 10/11). |

---

## Quick Start

### Windows 10 / 11

#### Option 1: Standalone Portable `.zip` (Recommended)
1. Download `MiBuds-Windows-v0.2.0-beta.1-win64.zip` from [**GitHub Releases**](https://github.com/DDR-web/mibuds-desktop/releases).
2. Extract the archive and run **`MiBuds Windows.exe`** (no Python installation required; uses built-in Microsoft Edge WebView2).
3. *(Optional)* Create Start Menu / Desktop shortcuts with `python tools\install_windows_shortcut.py`.

#### Option 2: Run from source on Windows
Requires **official CPython 3.10–3.12 (64-bit)** from [python.org](https://www.python.org/downloads/windows/) (which includes `socket.AF_BLUETOOTH` and `socket.BTPROTO_RFCOMM`) and Microsoft Edge WebView2 (preinstalled on Windows 11).

```powershell
git clone https://github.com/DDR-web/mibuds-desktop.git
cd mibuds-desktop
py -3 -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
.\run_mibuds.bat
```

---

### Linux (Ubuntu / Zorin OS / Debian / Fedora / Arch)

#### Option 1: Install the `.deb` package (Ubuntu / Zorin OS / Debian / Linux Mint)
Download `mibuds-linux_0.2.0-beta.1_all.deb` from [**GitHub Releases**](https://github.com/DDR-web/mibuds-desktop/releases) and install it:

```bash
sudo apt update
sudo apt install ./mibuds-linux_0.2.0-beta.1_all.deb
```

Launch **MiBuds Linux** from your application menu (`Super` key) or from a terminal:

```bash
mibuds-linux
```

#### Option 2: Run from source on Linux
Install system packages (no Python `venv` or `pip` required):

**Ubuntu / Zorin OS / Debian**
```bash
sudo apt update
sudo apt install python3 python3-gi gir1.2-gtk-3.0 gir1.2-webkit2-4.1 bluez gstreamer1.0-plugins-base gstreamer1.0-plugins-good
```

**Fedora**
```bash
sudo dnf install python3 python3-gobject gtk3 webkit2gtk4.1 bluez gstreamer1-plugins-base gstreamer1-plugins-good
```

**Arch Linux**
```bash
sudo pacman -S python python-gobject gtk3 webkit2gtk-4.1 bluez bluez-utils gst-plugins-base gst-plugins-good
```

Clone and launch:
```bash
git clone https://github.com/DDR-web/mibuds-desktop.git
cd mibuds-desktop
./run_mibuds.sh
```

Running `./run_mibuds.sh` automatically registers the desktop launcher (`~/.local/share/applications/io.github.mibuds_linux.desktop`) and hicolor app icons.

---

## How to Use

1. **Open your earbuds case** (or hold the case pairing button until the LED blinks white if pairing for the first time) and click **Scan & Connect**.
2. **Direct Pair & Connect:** MiBuds Desktop discovers nearby Xiaomi/Redmi earbuds in pairing mode, pairs and connects them automatically, resolves the MIUI SPP RFCOMM channel (`0000fd2d-0000-1000-8000-00805f9b34fb`), completes mutual **SAFER+** authentication, and syncs live telemetry in one click.
3. **Auto-reconnect & Diagnostics:** If your earbuds are already connected when you launch MiBuds Desktop, it binds automatically in the background. Open **Bluetooth & RCSP** to run **Scan Nearby**, pair/connect or **Re-pair** individual devices, or inspect live RCSP TX/RX hex frames.

---

## Troubleshooting & Known Limitations

- **Connection refused (`Errno 111` / `WSAECONNREFUSED 10061`) while earbuds are connected:** Xiaomi/Redmi earbuds only allow one host at a time on their MIUI SPP RFCOMM control channel (`0xFD2D`). If **Dual-device connection** is enabled and your smartphone (HyperOS / official Xiaomi Earbuds mobile app) is also connected, the phone may already hold the control channel. Close the mobile app or briefly toggle Bluetooth off on your phone, then reconnect on PC.
- **ANC / Transparency reverts to Off:** Xiaomi firmware enforces an in-ear wearing check (`anc_wear_type: 2`) before activating Noise Cancellation or Transparency. Put at least one earbud in your ear and toggle again. You can inspect live wearing status under **Additional → Wearing sensor status**.
- **Charging case battery shows `—`:** Xiaomi/Redmi charging cases have no Bluetooth radio of their own. Just like the official mobile app, case percentage is reported via the charging pins only while at least one earbud is seated inside the **open** charging case. Once read, MiBuds Desktop retains the last reported case percentage for the rest of your session.
- **Firmware updates (OTA):** Firmware flashing is intentionally disabled on desktop to avoid bricking risk. Use the official Xiaomi Earbuds mobile app for firmware upgrades.
- **Custom EQ:** Custom 10-band EQ editing (profile `0x0A`) is intentionally hidden and disabled. Built-in hardware presets (*Standard*, *Enhance bass*, *Enhance treble*, *Enhance voice*) are supported.
- **Privacy:** Only non-personal UI preferences (earbuds finish color, charging-case column preference, ambient sound volume, and theme) are stored locally in `~/.config/mibuds-linux/preferences.json` (Linux) or `%APPDATA%\MiBuds Windows\preferences.json` (Windows). MAC addresses, serial numbers, and Bluetooth logs are never written to disk and zero cloud telemetry is sent.

---

## Building Packages & Running Tests

**Run unit tests (Linux & Windows):**
```bash
python3 -m unittest discover -s tests -v
```

**Build Linux `.deb` package:**
```bash
./tools/build_deb.sh
```
Output: `dist/mibuds-linux_0.2.0-beta.1_all.deb`

**Build Windows standalone `.exe`:**
```powershell
.\.venv\Scripts\pip install -r requirements-build.txt
.\tools\build_windows.bat
```
Output: `dist\MiBuds Windows\MiBuds Windows.exe`

---

## Architecture

- **`mibuds_app.py`** — Cross-platform desktop entrypoint: dispatches to `mibuds_linux_gtk.py` (GTK3 + WebKit2GTK) on Linux, and hosts a native Edge WebView2 window with live DWM titlebar theming on Windows.
- **`mibuds_linux_gtk.py`** — Native Linux `Gtk.Application` (`io.github.mibuds_linux`) hosting a dynamically themed `Gtk.HeaderBar` and `WebKit2.WebView`.
- **`mibuds_server.py`** — Local `127.0.0.1` HTTP API bridge connecting the web UI to the Bluetooth & audio backends.
- **`controllers/bluetooth/redmi_buds_8_pro.py`** — Xiaomi MMA / RCSP packet encoder/decoder, cross-platform BlueZ / Windows Bluetooth auto-connect manager, and live notification listener.
- **`controllers/bluetooth/windows_discovery.py`** — Native Windows `bthprops.cpl` BR/EDR inquiry, Just-Works SSP pairing, service activation, Re-pair, and zero-admin COM `IKsControl` audio reconnect.
- **`controllers/bluetooth/`** — Cross-platform SDP service discovery (`sdptool` on Linux, isolated `ctypes` `ws2_32.dll` worker on Windows), RFCOMM socket transport, `SAFER+` mutual authentication, and device catalog metadata (`assets/device_catalog.json`).
- **`controllers/audio/commute_sound.py`** — Pure-Python stereo ambient soundscape synthesizer with GStreamer/`paplay`/`aplay` on Linux and `winmm.dll` (`waveOut`) on Windows.
- **`web_ui/`** — Responsive HTML5/CSS3/JS frontend supporting Dark (OLED), Light, and Custom themes.

---

## Development Note

This project was designed and developed with the assistance of AI coding agents (used for code generation, refactoring, testing, and documentation), with architecture choices, real-hardware testing (Ubuntu / Zorin OS Wayland + BlueZ 5.72, Windows 11, REDMI Buds 8 Pro), and final review directed by the repository author. Bug reports and compatibility reports on additional Xiaomi/Redmi models are very welcome via GitHub Issues!

---

## Credits & License

Licensed under the **GNU General Public License v3.0 (GPL-3.0)** — see [`LICENSE`](LICENSE).

Built upon and inspired by the open-source Xiaomi/Redmi audio community:
- [**CesurPolat/MiBudsClient**](https://github.com/CesurPolat/MiBudsClient) (GPL-3.0) — Core RFCOMM transport, SDP service discovery, `SAFER+` authentication engine, and device catalog.
- [**maniacx/BudsLink**](https://github.com/maniacx/BudsLink) — Xiaomi MMA / RCSP protocol documentation and REDMI Buds 8 Pro command references.
- [**web1n/android_packages_apps_XiaomiTWS**](https://github.com/web1n/android_packages_apps_XiaomiTWS) — Config IDs and press-and-hold noise cancellation bitmask reference.
