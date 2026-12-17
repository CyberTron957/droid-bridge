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
| Messages | "Send SMS…" opens the phone's Messages app with the number and text filled in (you tap send) |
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

## Layout

- `app.py` — rumps menu-bar app; worker thread does all adb I/O, UI timer renders state
- `bridge/adb.py` — device discovery (USB, mDNS, remembered IPv6 endpoints, optional Tailscale) and adb runner
- `bridge/phone.py` — pure parsers (notifications, battery, media, clipboard protocol) + phone actions
- `android/src/Clipboard.java` → `android/clipboard.dex` — runs on the phone via `app_process` as the
  shell user (same FakeContext trick as scrcpy) to read/write the phone clipboard and watch for changes;
  rebuild with `python android/build.py`
- `tools/check.py` — CLI diagnostic; `tools/make_app.py` — builds `~/Applications/DroidBridge.app`
- `tests/test_parsers.py` — parser tests, no phone needed (`python tests/test_parsers.py`)

## Notes

- Clipboard sync is text-only; files/images are not synced through the clipboard.
- Notification polling is every 3 s (`dumpsys notification --noredact`); notifications that existed
  before the app started are not re-alerted.
- Notification banners need macOS notification permission for Droid Bridge (System Settings →
  Notifications); allow it the first time.
