# Droid Bridge

A lightweight macOS menu-bar app that brings the Apple Continuity features to a **Mac + Android** pair.
Everything goes over adb — no cloud service, no account, no phone app to install.

| Apple feature | Droid Bridge |
|---|---|
| Universal Clipboard | Clipboard sync both ways, automatic (toggle in the menu) |
| Notification mirroring | Phone notifications appear as Mac notifications; recent ones are listed in the menu (click to copy the text) |
| AirDrop | "Send File to Phone…" → saved to the phone's `Download` folder |
| Photos | "Save Latest Photo to Mac" → pulls the newest camera photo to `~/Downloads/FromPhone` |
| Handoff | "Open Link on Phone…" (uses the Mac clipboard URL) / "Open Phone Link on Mac" |
| Messages | "Messages (SMS)…" opens a local two-pane SMS viewer (threads, contact names, unread counts, auto-refresh) at http://127.0.0.1:8766/ ; "Turn On Phone Hotspot & Connect" shares the phone's mobile data and joins it from the Mac |
| Now Playing | Shows the phone's current track; Play/Pause, Next, Previous from the menu |
| Screen Mirroring | "Mirror Screen (scrcpy)" |
| Status | Battery % (and charging bolt) in the menu bar, device name, connection type |

## Run

```sh
source ~/Movies/myenv/bin/activate
python ~/Movies/droid-bridge/app.py        # or open ~/Applications/DroidBridge.app
python ~/Movies/droid-bridge/tools/check.py   # connection diagnostic without the GUI
```

The app bundle in `~/Applications/DroidBridge.app` is created by `tools/make_app.py` (re-run it if
the project moves). Drag it to the Dock or add it to Login Items to start automatically.

## How it connects, whatever network the phone is on

`bridge/adb.py` tries, in order:

1. The address set in **Set Device Address…** (menu)
2. Anything adb already sees — **USB** (works with no network at all) or an existing wireless link
3. **Same Wi-Fi / phone hotspot** via adb mDNS (`_adb-tls-connect._tcp`)
4. **Remembered endpoints** from the last session: the phone's **IPv6 address** and its previous
   `ip:port`, on every network it was seen on. Airtel/Jio mobile data and most home broadband give the
   phone a global IPv6 address, so this works across completely different networks with no VPN and no
   extra battery use. The Mac also needs IPv6 (most Indian ISPs provide it).
5. Tailscale peers — only if Tailscale is already running on the Mac (optional, off by default in
   the config; not needed on the phone for any other path)

When a connection succeeds the app saves the phone's IPv6/IPv4 addresses and the wireless-debugging
port to `~/Library/Application Support/DroidBridge/config.json` and retries them first next time.

Phone requirements: **Developer options → USB debugging** and/or **Wireless debugging** on.
Wireless debugging's port changes when it is toggled off or the phone reboots; if auto-discovery
can't find the phone, open Wireless debugging on the phone and use **Set Device Address…** with the
`ip:port` shown there (or connect USB once and run `adb tcpip 5555` for a fixed port 5555).

## Helper app on the phone (keeps wireless debugging on)

Android's `AdbDebuggingManager` sets `adb_wifi_enabled=0` on **every Wi-Fi disconnect** (and at boot
before Wi-Fi is up), which is why wireless debugging "turns itself off" and needs re-enabling.
`helper/` is a ~20 KB app, "Droid Bridge Helper" (`com.pradhyun.droidbridgehelper`), that fixes this:

- A foreground service (auto-starts on boot) watches `adb_wifi_enabled`; when Wi-Fi is connected and
  it is 0, it writes 1. Android's `AdbService` observes that setting and turns wireless debugging
  back on (works on any Wi-Fi network you have already trusted once — tap "Always allow" the first
  time in Developer options). It backs off and shows a hint if the current network isn't trusted.
- It serves `GET http://<phone>:27185/status` and advertises `_droidbridge._tcp` via mDNS with the
  current adb port, so the Mac finds the phone and its new port even though adb's own mDNS
  discovery doesn't work on macOS. **No re-pairing** is needed when the port changes: the Mac's adb
  key is already paired.
- Battery: one persistent low-priority notification, poll every 3 s, whitelisted from Doze at
  install. No VPN, no location, no internet.

Install once (menu: **Install Helper on Phone**, or):

```sh
adb -s <phone> install -r helper/droidbridgehelper.apk
adb -s <phone> shell pm grant com.pradhyun.droidbridgehelper android.permission.WRITE_SECURE_SETTINGS
adb -s <phone> shell pm grant com.pradhyun.droidbridgehelper android.permission.POST_NOTIFICATIONS
adb -s <phone> shell dumpsys deviceidle whitelist +com.pradhyun.droidbridgehelper
adb -s <phone> shell am start -n com.pradhyun.droidbridgehelper/.MainActivity
```

Rebuild the APK after changing `helper/src` with `python helper/build.py` (needs JDK + Android SDK,
no Gradle).

## Bluetooth link (works with no Wi-Fi / any network)

When the phone is on a different Wi-Fi or on mobile data, Droid Bridge can carry adb over Bluetooth
instead (range ~10 m, ~0.5 s per shell command — fine for clipboard, SMS, notifications, slower for
big dumps):

1. Menu → **Use Bluetooth Link (any network)** (or `phone.prepare_bluetooth(adb)`):
   - tells the helper app (HTTP `/mode?tcpip=1`) to stop managing wireless debugging,
   - runs `adb tcpip 5555` so adbd listens on 127.0.0.1:5555 even with Wi-Fi off,
   - starts `bridge/bt.py`, which opens the helper's RFCOMM service ("Droid Bridge") over Bluetooth
     and exposes it as `127.0.0.1:15555`; the Mac then runs `adb connect 127.0.0.1:15555`.
2. The helper's `BtBridge` forwards each RFCOMM connection to adbd on the phone's loopback. The Mac
   probes candidate RFCOMM channels with `PING`/`PONG` to find the helper's (macOS 15 has no
   "Connect to Network" PAN UI and its SDP cache doesn't list the new record).
3. **Back to Wi-Fi Link** reverses it: helper manages wireless debugging again, the bridge stops,
   and the Mac reconnects over the network.

Automatic fallback: while connected on the same Wi-Fi the app switches the phone to `adb tcpip 5555`
+ helper tcpip mode in the background, so adb keeps working over Wi-Fi on port 5555 and Bluetooth
takes over by itself within a few seconds when the phone leaves that Wi-Fi (mobile data or another
network). When the phone is back on the same Wi-Fi, the app checks every 30 s and switches back from
Bluetooth automatically. Connection changes are logged in `~/Library/Application Support/DroidBridge/app.log`
(the bridge's own log is `bt.log`). Note:
`adb tcpip` doesn't survive a phone reboot; the helper resets tcpip mode on boot and goes back to
wireless debugging, so after a reboot reconnect on Wi-Fi/USB once. Don't reinstall the helper over
the Bluetooth link itself — replacing the helper kills the bridge mid-install.

## Phone hotspot

**Turn On Phone Hotspot & Connect** reads the phone's hotspot name/password (`Tether config` via
app_process as shell, using TetheringManager with TETHER_PRIVILEGED), starts the hotspot, joins it
from the Mac (CoreWLAN/networksetup) and reconnects adb on the hotspot gateway:5555. **Turn Off
Hotspot & Rejoin Wi-Fi** stops it and rejoins the Wi-Fi the Mac was on before. Note: starting the
hotspot turns the phone's Wi-Fi off, so the phone shares mobile data while the Mac is on the hotspot.

## Reconnecting acknowledgement

When the connection drops, the menu-bar title becomes `Droid ⟳`, the status line reads
"Reconnecting… (Wi-Fi → hotspot → Bluetooth)", a macOS notification "Reconnecting…" appears once,
and when the link is back a "Reconnected over <network|bluetooth|hotspot>" notification appears
(logged in `app.log` as `connection lost`, `toast Reconnecting…`, `reconnected via …`).

## Layout

- `app.py` — rumps menu-bar app; worker thread does all adb I/O, UI timer renders state
- `bridge/bt.py` — Bluetooth transport: RFCOMM channel to the helper ↔ `127.0.0.1:15555` for adb
- `bridge/sms.py`, `bridge/sms_server.py`, `web/sms.html` — SMS reader (adb `content://sms`, bodies fetched as hex) and local web viewer (`python -m bridge.sms_server --open` also runs it standalone)
- `bridge/adb.py` — device discovery (USB, mDNS, remembered IPv6 endpoints, optional Tailscale) and adb runner
- `bridge/phone.py` — pure parsers (notifications, battery, media, clipboard protocol) + phone actions
- `android/src/Clipboard.java` → `android/clipboard.dex` — runs on the phone via `app_process` as the
  shell user (same FakeContext trick as scrcpy) to read/write the phone clipboard and watch for changes;
  rebuild with `python android/build.py`
- `tools/check.py` — CLI diagnostic; `tools/make_app.py` — builds `~/Applications/DroidBridge.app`
- `helper/` — "Droid Bridge Helper" Android app (source + `build.py` → `droidbridgehelper.apk`)
- `tests/test_parsers.py` — parser tests, no phone needed (`python tests/test_parsers.py`)

## Notes

- Clipboard sync is text-only; files/images are not synced through the clipboard.
- Notification polling is every 3 s (`dumpsys notification --noredact`); notifications that existed
  before the app started are not re-alerted.
- Notification banners need macOS notification permission for Droid Bridge (System Settings →
  Notifications); allow it the first time.
