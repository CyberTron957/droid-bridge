#!/usr/bin/env python3
"""Diagnose the phone connection without the GUI: finds the phone, checks the clipboard helper,
and prints battery / media / notifications as the app would parse them."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridge import adb as adbmod
from bridge import phone as phonemod


def main():
    adb = adbmod.Adb()
    print("online adb devices:", adb.online() or "(none)")
    print("mdns on this network:", adbmod.parse_mdns(adb._host("mdns", "services", timeout=5)) or "(none)")
    print("remembered endpoints:", adb.endpoints or "(none)")
    he = adbmod.helper_adb_endpoints()
    print("helper app (mDNS -> /status):", he or "(not found)")
    for ip, port in he:
        print("  helper status:", adbmod.helper_status(ip))
    peers = adbmod.tailscale_peers()
    print("tailscale peers:", [f"{p['name']}={p['ip']}" for p in peers] or "(none / not running)")
    dev = adb.ensure(wait=8)
    if not dev:
        print("RESULT: no phone found. Check USB debugging or Wireless debugging, or use "
              "'Set Device Address...' in the menu.")
        sys.exit(1)
    print(f"RESULT: connected to {dev} via {adb.via}")
    try:
        phonemod.push_dex(adb)
        out = adb.shell(f"CLASSPATH={phonemod.DEX_REMOTE}", "app_process", "/", "Clipboard", "get", timeout=20)
        print("clipboard helper:", out.strip()[:80])
    except Exception as e:
        print("clipboard helper FAILED:", e)
    try:
        print("battery:", phonemod.parse_battery(adb.shell("dumpsys", "battery", timeout=8)))
    except Exception as e:
        print("battery failed:", e)
    try:
        print("media:", phonemod.parse_media(adb.shell("dumpsys", "media_session", timeout=8)))
    except Exception as e:
        print("media failed:", e)
    try:
        notes = phonemod.parse_notifications(adb.shell("dumpsys", "notification", "--noredact", timeout=10))
        print(f"notifications: {len(notes)} active")
        for n in notes[:5]:
            print("  -", n["app"], "|", n["title"], "|", n["text"])
    except Exception as e:
        print("notifications failed:", e)


if __name__ == "__main__":
    main()
