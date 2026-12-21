# Droid Bridge

A lightweight macOS menu-bar app that brings Apple Continuity-style features to a **Mac + Android**
pair. Everything goes over adb plus a small optional helper app on the phone — no cloud account, no
server, no internet traffic.

<p align="center"><img src="docs/screenshots/menu.png" alt="Droid Bridge menu" width="280"></p>

| Apple feature | Droid Bridge |
|---|---|
| Universal Clipboard | "Copy Mac Clipboard → Phone" / "Paste Phone Clipboard → Mac" on click |
| Notification check | "Check Phone Now" fetches battery, media and notifications in one request; recent ones are listed in the menu (click to copy the text) and new ones alert when "Alert on New Notifications" is on |
| Messages | "Messages (SMS)…" opens a local two-pane SMS viewer (threads, contact names, unread counts, auto-refresh) at `http://127.0.0.1:8766/`; shows the 5 newest conversations and the last 5 messages by default, with "Show all" / "Show earlier" buttons |
| AirDrop | "Send File to Phone…" → saved to the phone's `Download` folder |
| Photos | "Save Latest Photo to Mac" → pulls the newest camera photo to `~/Downloads/FromPhone` |
| Handoff | "Open Link on Phone…" (uses the Mac clipboard URL) / "Open Phone Link on Mac" |
| Now Playing | Shows the phone's current track; Play/Pause, Next, Previous from the menu |
| Screen Mirroring | "Mirror Screen (scrcpy)" (unlocks the phone first if needed) |
| Unlock | "Unlock Phone" wakes the phone and swipes past the lock screen; "Set Phone PIN…" stores the screen-lock PIN locally so unlock and mirror can enter it |
| Personal Hotspot | "Turn On Phone Hotspot & Connect" / "Turn Off Hotspot & Rejoin Wi-Fi" |
| Status | Last checked battery % (and charging bolt) in the menu bar, device name, time of last check |
| On-click only | Nothing talks to the phone in the background: each menu action connects on demand and disconnects when done, so the phone can sleep. An idle wireless adb link keeps the phone awake almost 100% of the time, so there is no background worker, clipboard daemon or polling |

## Requirements

- macOS (tested on macOS 15, Apple Silicon) with `python3` (3.12) and `adb` (`brew install android-platform-tools`)
- An Android phone (Android 11+; developed against Android 15) with **USB debugging** and/or
  **Wireless debugging** enabled, paired with the Mac
- `scrcpy` for screen mirroring (`brew install scrcpy`) — optional
- Only if you want to rebuild the on-phone helpers: JDK 17+ and the Android SDK
  (`platforms;android-33`+ and `build-tools` with `d8`, `aapt2`, `zipalign`, `apksigner`)

## Setup

```sh
git clone https://github.com/CyberTron957/droid-bridge.git && cd droid-bridge
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Build the on-phone helpers (prebuilt copies are not committed):
python android/build.py     # -> android/clipboard.dex  (clipboard, tether)
python helper/build.py      # -> helper/droidbridgehelper.apk

# Connect the phone once over USB or wireless adb, then:
python tools/check.py       # diagnostic: finds the phone, tests clipboard/battery/notifications
python app.py               # or: python tools/make_app.py && open ~/Applications/DroidBridge.app
```

Install the phone helper from the menu (**Install Helper on Phone**) or manually:

```sh
adb -s <phone> install -r helper/droidbridgehelper.apk
adb -s <phone> shell pm grant com.droidbridge.helper android.permission.WRITE_SECURE_SETTINGS
adb -s <phone> shell pm grant com.droidbridge.helper android.permission.BLUETOOTH_CONNECT
adb -s <phone> shell pm grant com.droidbridge.helper android.permission.POST_NOTIFICATIONS
adb -s <phone> shell dumpsys deviceidle whitelist +com.droidbridge.helper
adb -s <phone> shell am start -n com.droidbridge.helper/.MainActivity
```

## How it connects

<img src="docs/architecture.svg" alt="Architecture diagram" width="860">

`bridge/adb.py` looks for the phone in this order:

1. The address set in **Set Device Address…** (menu)
2. Anything adb already sees — **USB**, or a wireless connection
3. The **helper app** on the same Wi-Fi: mDNS service `_droidbridge._tcp` → `GET http://<phone>:27185/status`
   gives the current adb port (the helper advertises `adb tcpip 5555` mode as port 5555)
4. adb's own mDNS discovery (`_adb-tls-connect._tcp`)
5. Remembered endpoints from earlier sessions (Wi-Fi IPv4/IPv6)
6. **Bluetooth fallback** — works with no Wi-Fi at all

### Helper app (keeps the connection alive)

Android's `AdbDebuggingManager` sets `adb_wifi_enabled=0` on every Wi-Fi disconnect, which is why
wireless debugging "turns itself off". `helper/` is a ~20 KB app, **Droid Bridge Helper**
(`com.droidbridge.helper`), that fixes this:

- A foreground service (auto-starts on boot) watches `adb_wifi_enabled`; when Wi-Fi is connected and
  it is 0, it writes 1. Android's `AdbService` observes that setting and turns wireless debugging back
  on (works on Wi-Fi networks you have trusted once — tap "Always allow" the first time). It backs off
  and shows a hint if the current network is not trusted.
- It serves `GET http://<phone>:27185/status` and advertises `_droidbridge._tcp` via mDNS with the
  current adb port, so the Mac finds the phone and its new port even though adb's own mDNS discovery
  can be unreliable on macOS.
- It hosts the Bluetooth RFCOMM bridge (see below).
- Battery: one low-priority persistent notification, a 3 s poll, Doze-whitelisted at install. No
  location, no internet use beyond the LAN.

Rebuild the APK after changing `helper/src` with `python helper/build.py` (no Gradle needed).

### Same Wi-Fi, then Bluetooth fallback

The app is on-click only: each menu action finds the phone, runs its request and disconnects the
adb link when done, so the phone goes back to sleep (an idle wireless adb connection keeps it
awake). **Use Bluetooth Link (any network)** switches the phone to `adb tcpip 5555` + helper tcpip
mode so adb works over Wi-Fi on port 5555 and Bluetooth can take over when the phone is not
visible on the local network (mobile data or another network). On Wi-Fi/USB the app stops the
Bluetooth bridge and refuses to use Bluetooth while the phone is still visible on the local
network. Actions are logged in `~/Library/Application Support/DroidBridge/app.log`
(the bridge's own log is `bt.log`).

### Bluetooth link (works with no Wi-Fi / any network)

1. Menu → **Use Bluetooth Link (any network)**:
   - tells the helper (HTTP `/mode?tcpip=1`) to stop managing wireless debugging,
   - runs `adb tcpip 5555` so adbd listens on `127.0.0.1:5555` even with Wi-Fi off,
   - starts `bridge/bt.py`, which opens the helper's RFCOMM service ("Droid Bridge") over Bluetooth
     and exposes it as `127.0.0.1:15555`; the Mac then runs `adb connect 127.0.0.1:15555`.
2. The helper's `BtBridge` forwards each RFCOMM connection to adbd on the phone's loopback. The Mac
   probes candidate RFCOMM channels with `PING`/`PONG` to find the helper's (macOS has no Bluetooth
   PAN UI, and its SDP cache doesn't list the new record).
3. **Back to Wi-Fi Link** reverses it: the helper manages wireless debugging again, the bridge stops,
   and the Mac reconnects over the network.

Bluetooth is slower (~0.5 s per shell command; metadata polling slows to 20 s on it) — fine for
clipboard, SMS and notifications. `adb tcpip` does not survive a phone reboot; the helper resets
tcpip mode on boot and goes back to wireless debugging, so reconnect on Wi-Fi/USB once after a
reboot. Don't reinstall the helper over the Bluetooth link itself — replacing the helper kills the
bridge mid-install.

### Phone hotspot

**Turn On Phone Hotspot & Connect** reads the phone's hotspot name/password (`Tether config` via
`app_process` as the shell user, using `TetheringManager` with `TETHER_PRIVILEGED`), starts the
hotspot, joins it from the Mac (`networksetup`) and reconnects adb on the hotspot gateway `:5555`.
**Turn Off Hotspot & Rejoin Wi-Fi** stops it and rejoins the Wi-Fi the Mac was on before. Starting
the hotspot turns the phone's Wi-Fi off, so the phone shares mobile data while the Mac is on the
hotspot.

### Reconnecting acknowledgement

When the connection drops, the menu-bar title becomes `Droid ⟳`, the status line reads
"Reconnecting… (Wi-Fi → hotspot → Bluetooth)", a macOS notification "Reconnecting…" appears once,
and when the link is back a "Reconnected over <network|bluetooth>" notification appears.

## Security and privacy notes

- Droid Bridge talks to your own devices only; there is no telemetry, cloud service or account.
- `adb tcpip 5555` listens on the phone's network interfaces without TLS; adb still requires an
  RSA-authorized host key, but use it on trusted networks only. `Back to Wi-Fi Link` / helper mode
  off returns the phone to wireless debugging.
- The helper's HTTP endpoint on port 27185 is unauthenticated on the local network (it exposes
  status and a `/mode` toggle). The SMS viewer binds to `127.0.0.1` only.
- The helper asks for `WRITE_SECURE_SETTINGS` (to toggle `adb_wifi_enabled`), `BLUETOOTH_CONNECT`
  (RFCOMM bridge), `POST_NOTIFICATIONS` and battery-optimization exemption.
- Settings and logs live in `~/Library/Application Support/DroidBridge/`.

## Limitations

- macOS only (the menu bar and Bluetooth parts use PyObjC / IOBluetooth).
- Clipboard sync is text-only; files/images are not synced through the clipboard. Android blocks
  clipboard access while the phone is locked, so sync only runs when the phone is unlocked.
- Notification and media parsing depend on `dumpsys` output (developed and tested on Samsung /
  Android 15); other vendors may format fields differently.
- Notification polling is every 3 s (20 s on Bluetooth); notifications that existed before the app
  started are not re-alerted.
- The hotspot and Bluetooth helpers rely on vendor/AOSP details that may differ on other phones.
- Notification banners need macOS notification permission for Droid Bridge (System Settings →
  Notifications); allow it the first time.

## Layout

- `app.py` — rumps menu-bar app; worker thread does all adb I/O, UI timer renders state
- `bridge/adb.py` — device discovery (USB, helper mDNS, adb mDNS, remembered endpoints, Bluetooth) and adb runner
- `bridge/phone.py` — pure parsers (notifications, battery, media, clipboard protocol) + phone actions (files, links, media, helper install, Bluetooth prep, hotspot)
- `bridge/bt.py` — Bluetooth transport: RFCOMM channel to the helper ↔ `127.0.0.1:15555` for adb
- `bridge/sms.py`, `bridge/sms_server.py`, `web/sms.html` — SMS reader (adb `content://sms`, bodies fetched as hex) and local web viewer (`python -m bridge.sms_server --open` also runs it standalone)
- `android/src/Clipboard.java`, `android/src/Tether.java` → `android/clipboard.dex` — on-phone helpers run via `app_process` as the shell user (clipboard read/write/watch, hotspot config/start/stop)
- `helper/` — "Droid Bridge Helper" Android app (source + `build.py` → `droidbridgehelper.apk`)
- `tools/check.py` — CLI diagnostic; `tools/make_app.py` — builds `~/Applications/DroidBridge.app`
- `tests/test_parsers.py` — parser tests, no phone needed (`python tests/test_parsers.py`)

## License

MIT — see [LICENSE](LICENSE).
