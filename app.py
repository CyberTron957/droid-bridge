#!/usr/bin/env python3
"""Droid Bridge - a lightweight Mac <-> Android Continuity app (menu bar).

Universal clipboard, notification mirroring, AirDrop-style file send, Handoff-style links,
media controls, SMS composer, screen mirroring. Talks to the phone over adb: USB, same Wi-Fi
(mDNS), the phone's hotspot, or its remembered IPv6 address, so the network doesn't matter.
"""

import queue
import re
import subprocess
import threading
import time
from pathlib import Path

import rumps

from bridge import adb as adbmod
from bridge import phone as phonemod
from bridge import sms_server

DOWNLOADS = Path.home() / "Downloads" / "FromPhone"
URL_RE = re.compile(r"^https?://\S+$")


def pbpaste() -> str:
    try:
        return subprocess.run(["pbpaste"], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return ""


def pbcopy(text: str) -> None:
    try:
        subprocess.run(["pbcopy"], input=text, text=True, timeout=3)
    except Exception:
        pass


def _log(msg: str) -> None:
    try:
        p = adbmod.CONFIG_DIR / "app.log"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


def trunc(s: str, n: int) -> str:
    s = " ".join((s or "").split())
    return s if len(s) <= n else s[: n - 1] + "…"


class BridgeApp(rumps.App):
    def __init__(self):
        super().__init__("Droid Bridge", title="Droid ○", quit_button=None)
        self.cfg = adbmod.load_config()
        self.sync_on = self.cfg.get("clipboard_sync", True)
        self.notify_on = self.cfg.get("notifications", True)
        self.adb = adbmod.Adb()
        self.stop = False
        self.lock = threading.Lock()
        self.state = {
            "connected": False, "via": "", "name": "", "status": "Starting…",
            "battery": None, "charging": False, "media": None, "recent": [], "phone_clip": "",
            "reconnecting": False,
        }
        self.pending_alerts: list[dict] = []
        self.pending_toasts: list[tuple[str, str]] = []
        self._ever_connected = False
        self._lost_notified = False
        self.daemon = None
        self.daemon_lock = threading.Lock()

        # --- menu ---
        self.status_item = rumps.MenuItem("Starting…")
        self.clip_toggle = rumps.MenuItem("Clipboard Sync", callback=self.toggle_sync)
        self.clip_toggle.state = 1 if self.sync_on else 0
        self.notif_toggle = rumps.MenuItem("Notification Mirroring", callback=self.toggle_notify)
        self.notif_toggle.state = 1 if self.notify_on else 0
        self.media_item = rumps.MenuItem("Media: —")
        self.notif_menu = rumps.MenuItem("Recent Notifications")
        self.menu = [
            self.status_item,
            rumps.separator,
            self.clip_toggle,
            rumps.MenuItem("Copy Mac Clipboard → Phone", callback=self.act_copy_to_phone),
            rumps.MenuItem("Paste Phone Clipboard → Mac", callback=self.act_paste_from_phone),
            self.notif_toggle,
            self.notif_menu,
            rumps.separator,
            rumps.MenuItem("Send File to Phone…", callback=self.act_send_file),
            rumps.MenuItem("Save Latest Photo to Mac", callback=self.act_latest_photo),
            rumps.MenuItem("Open Link on Phone…", callback=self.act_open_link),
            rumps.MenuItem("Open Phone Link on Mac", callback=self.act_open_phone_link),
            rumps.MenuItem("Messages (SMS)…", callback=self.act_sms_view),
            rumps.separator,
            self.media_item,
            rumps.MenuItem("⏯ Play / Pause", callback=self.act_media_play),
            rumps.MenuItem("⏭ Next Track", callback=self.act_media_next),
            rumps.MenuItem("⏮ Previous Track", callback=self.act_media_prev),
            rumps.separator,
            rumps.MenuItem("Unlock Phone", callback=self.act_unlock),
            rumps.MenuItem("Set Phone PIN…", callback=self.act_set_pin),
            rumps.MenuItem("Mirror Screen (scrcpy)", callback=self.act_mirror),
            rumps.MenuItem("Install Helper on Phone", callback=self.act_install_helper),
            rumps.MenuItem("Turn On Phone Hotspot & Connect", callback=self.act_hotspot),
            rumps.MenuItem("Turn Off Hotspot & Rejoin Wi-Fi", callback=self.act_hotspot_off),
            rumps.MenuItem("Use Bluetooth Link (any network)", callback=self.act_use_bt),
            rumps.MenuItem("Back to Wi-Fi Link", callback=self.act_use_wifi),
            rumps.MenuItem("Set Device Address…", callback=self.act_set_address),
            rumps.separator,
            rumps.MenuItem("Quit Droid Bridge", callback=self.quit_app),
        ]

        threading.Thread(target=self._worker, daemon=True, name="adb-worker").start()
        self.ui_timer = rumps.Timer(self._render, 0.3)
        self.ui_timer.start()

    # ---------------- helpers ----------------
    def _set(self, **kw):
        with self.lock:
            self.state.update(kw)

    def _bg(self, fn):
        def run():
            try:
                fn()
            except Exception as e:
                rumps.alert("Droid Bridge", str(e))
        threading.Thread(target=run, daemon=True).start()

    def _need_phone(self) -> bool:
        with self.lock:
            ok = self.state["connected"]
        if not ok:
            rumps.alert("Droid Bridge", "The phone isn't connected. Make sure USB debugging or Wireless "
                                        "debugging is on, or set the device address from the menu.")
        return ok

    def _send_to_phone(self, text: str) -> None:
        with self.daemon_lock:
            d = self.daemon
        if d and d.poll() is None:
            d.stdin.write(f"SET {phonemod.clip_b64(text)}\n")
            d.stdin.flush()
        else:
            self.adb.shell(f"CLASSPATH={phonemod.DEX_REMOTE}", "app_process", "/", "Clipboard",
                           "set", phonemod.clip_b64(text), timeout=20)

    # ---------------- worker ----------------
    def _worker(self):
        while not self.stop:
            try:
                dev = self.adb.ensure(wait=2)
                if not dev:
                    self._mark_lost("phone not reachable")
                    time.sleep(2)
                    continue
                if self.adb.via == "network" and self._prepare_bt_fallback(self.adb):
                    time.sleep(2.0)
                    continue  # reconnect over Wi-Fi on port 5555, now ready for Bluetooth fallback
                self._connect_and_run()
            except Exception as e:
                self._mark_lost(trunc(str(e), 60))
                self._kill_daemon()
                time.sleep(2)

    def _toast(self, title: str, msg: str) -> None:
        with self.lock:
            self.pending_toasts.append((title, msg))

    def _mark_lost(self, reason: str) -> None:
        """Connection dropped: acknowledge it (menu title + status + one notification) and keep
        reconnecting. The first failure before any connection just shows 'waiting'."""
        with self.lock:
            was_connected = self.state["connected"]
            self.state.update(connected=False, reconnecting=self._ever_connected,
                              status="Reconnecting…")
        if not self._ever_connected:
            with self.lock:
                self.state["status"] = "Waiting for phone…"
            return
        if was_connected or not self._lost_notified:
            first = not self._lost_notified
            self._lost_notified = True
            _log(f"connection lost ({reason}) — reconnecting")
            if first:
                self._toast("Reconnecting…", f"Lost connection to phone ({reason}). Trying Wi-Fi, hotspot, Bluetooth…")

    def _prepare_bt_fallback(self, adb) -> bool:
        """While connected on the same Wi-Fi, switch the phone to `adb tcpip 5555` + helper tcpip
        mode so that Bluetooth can take over instantly if the phone leaves this Wi-Fi."""
        cfg = adbmod.load_config()
        if not cfg.get("auto_bluetooth", True):
            return False
        host = phonemod.phone_wifi_ip(adb)
        st = adbmod.helper_status(host) if host else None
        if not st or st.get("tcpip_mode"):
            return False
        try:
            _log(f"preparing bluetooth fallback (tcpip 5555) via {host}")
            phonemod.prepare_bluetooth(adb, start_bridge=False)
            return True
        except Exception as e:
            _log(f"bluetooth fallback prep failed: {e}")
            return False

    def _kill_daemon(self):
        with self.daemon_lock:
            d, self.daemon = self.daemon, None
        if d:
            try:
                d.kill()
            except Exception:
                pass

    def _connect_and_run(self):
        adb = self.adb
        if adb.via in ("network", "usb"):
            # on the same Wi-Fi (or USB): don't hold a Bluetooth link open
            adbmod.stop_bt_bridge()
            adb._host("disconnect", f"127.0.0.1:{adbmod.BT_LOCAL_PORT}", timeout=3)
        phonemod.push_dex(adb)
        d = phonemod.start_clipboard_daemon(adb)
        with self.daemon_lock:
            self.daemon = d
        lines: queue.Queue = queue.Queue()

        def reader():
            try:
                for line in d.stdout:
                    lines.put(line)
            finally:
                lines.put(None)

        threading.Thread(target=reader, daemon=True, name="clip-reader").start()

        name = ""
        for args in (("settings", "get", "global", "device_name"), ("getprop", "ro.product.model")):
            try:
                v = adb.shell(*args, timeout=5).strip()
                if v and v != "null":
                    name = v
                    break
            except adbmod.AdbError:
                pass
        was_reconnecting = self._ever_connected and self._lost_notified
        self._ever_connected = True
        self._lost_notified = False
        self._set(connected=True, reconnecting=False, via=adb.via, name=name, status=f"Connected over {adb.via}")
        _log(f"connected {adb.selected} via {adb.via}")
        if was_reconnecting:
            _log(f"reconnected via {adb.via}")
            self._toast("Reconnected", f"Back online over {adb.via}")

        last_mac = pbpaste()
        last_phone = None
        seen = None  # notification keys; first poll only takes a baseline
        next_meta = 0.0
        next_lan_check = time.time() + 20.0
        daemon_started = time.time()
        daemon_ready = False
        while not self.stop:
            if d.poll() is not None:
                raise adbmod.AdbError("clipboard daemon exited")
            # adb can list an unreachable endpoint as "device" for a while; if the daemon never
            # says READY, treat the endpoint as dead and drop it so the next attempt moves on.
            if not daemon_ready and time.time() - daemon_started > 15.0:
                if adb.selected and ":" in adb.selected and not adb.selected.startswith("127.0.0.1:"):
                    adb._host("disconnect", adb.selected, timeout=3)
                raise adbmod.AdbError("phone not responding")

            # phone -> Mac
            while True:
                try:
                    line = lines.get_nowait()
                except queue.Empty:
                    break
                if line is None:
                    raise adbmod.AdbError("adb connection closed")
                if not daemon_ready:
                    daemon_ready = True
                    daemon_started = time.time()
                kind, rest = phonemod.parse_clip_line(line)
                if kind == "clip" and rest is not None and rest != last_phone:
                    last_phone = rest
                    self._set(phone_clip=rest)
                    if self.sync_on and rest != last_mac:
                        pbcopy(rest)
                        last_mac = rest

            # Mac -> phone
            cur = pbpaste()
            if cur != last_mac:
                last_mac = cur
                if self.sync_on and cur.strip() and cur != last_phone:
                    try:
                        d.stdin.write(f"SET {phonemod.clip_b64(cur)}\n")
                        d.stdin.flush()
                        last_phone = cur
                    except Exception:
                        pass

            # on the Bluetooth fallback: if the phone is back on the same Wi-Fi, switch back to it
            if adb.via == "bluetooth" and time.time() >= next_lan_check:
                next_lan_check = time.time() + 30.0
                try:
                    for ip, port in adbmod.helper_adb_endpoints(timeout=0.8):
                        addr = adbmod.format_endpoint(ip, port)
                        if adb._try_connect(addr, timeout=2):
                            _log(f"phone reachable on Wi-Fi again at {addr}; switching back from Bluetooth")
                            adb._host("disconnect", f"127.0.0.1:{adbmod.BT_LOCAL_PORT}", timeout=3)
                            adbmod.stop_bt_bridge()
                            return
                except Exception:
                    pass

            if time.time() >= next_meta:
                awake = True
                try:
                    meta = adb.shell(phonemod.META_COMMAND, timeout=12)
                    bat_s, _, rest = meta.partition(phonemod.META_MEDIA)
                    media_s, _, rest = rest.partition(phonemod.META_POWER)
                    power_s, _, notif_s = rest.partition(phonemod.META_NOTIF)
                    awake = "mWakefulness=Awake" in power_s
                    try:
                        bat = phonemod.parse_battery(bat_s)
                        self._set(battery=bat["level"], charging=bat["charging"])
                    except Exception:
                        pass
                    try:
                        self._set(media=phonemod.parse_media(media_s))
                    except Exception:
                        pass
                    try:
                        notes = phonemod.parse_notifications(notif_s)
                        keys = {n["key"] for n in notes}
                        if seen is None:
                            seen = keys
                        else:
                            fresh = [n for n in notes if n["key"] not in seen]
                            seen = keys
                            if fresh:
                                with self.lock:
                                    self.state["recent"] = (fresh + self.state["recent"])[:10]
                                if self.notify_on:
                                    with self.lock:
                                        self.pending_alerts.extend(fresh)
                    except Exception:
                        pass
                except adbmod.AdbError:
                    pass
                if adb.via == "bluetooth":
                    next_meta = time.time() + 20.0
                else:
                    # Slow down while the phone sleeps: the poll itself wakes Wi-Fi.
                    next_meta = time.time() + (5.0 if awake else 20.0)
            time.sleep(0.2)

    # ---------------- UI ----------------
    def _render(self, _timer=None):
        with self.lock:
            st = dict(self.state)
            alerts = self.pending_alerts[:]
            self.pending_alerts.clear()
            toasts = self.pending_toasts[:]
            self.pending_toasts.clear()
        for t_title, t_msg in toasts:
            _log(f"toast {t_title}: {t_msg}")
            rumps.notification("Droid Bridge", t_title, t_msg)
        for n in alerts:
            title = n["app"]
            sub = n["title"]
            msg = trunc(f"{sub} — {n['text']}" if sub else n["text"], 200)
            _log(f"notify {title}: {msg}")
            rumps.notification("Droid Bridge", title, msg)
        self._render_menu(st)

    def _render_menu(self, st):
        if st["connected"]:
            bat = st["battery"]
            bolt = " ⚡" if st["charging"] else ""
            self.title = f"Droid {bat}%{bolt}" if bat is not None else "Droid ●"
            line = f"Connected over {st['via']}"
            if st["name"]:
                line += f" · {st['name']}"
            if bat is not None:
                line += f" · {bat}%{bolt}"
        elif st.get("reconnecting"):
            self.title = "Droid ⟳"
            line = "Reconnecting… (Wi-Fi → hotspot → Bluetooth)"
        else:
            self.title = "Droid ○"
            line = st["status"]
        if self.status_item.title != line:
            self.status_item.title = line

        m = st["media"]
        mline = "Media: —"
        if m:
            mline = f"{'▶' if m['playing'] else '⏸'} {trunc(m['title'], 30)}"
            if m["artist"]:
                mline += f" — {trunc(m['artist'], 20)}"
        if self.media_item.title != mline:
            self.media_item.title = mline

        # recent notifications submenu
        items = []
        for n in st["recent"]:
            text = f"{n['app']} · {n['title']} — {n['text']}".strip(" —")
            items.append(rumps_item(trunc(text, 70), n))
        def clear_sub():
            if self.notif_menu._menu is not None:  # rumps creates the NSMenu on first add
                self.notif_menu.clear()

        if items:
            clear_sub()
            for it in items:
                self.notif_menu.add(it)
        elif list(self.notif_menu.keys()) != ["(none)"]:
            clear_sub()
            self.notif_menu.add(rumps.MenuItem("(none)"))

    # ---------------- menu actions ----------------
    def toggle_sync(self, sender):
        self.sync_on = not self.sync_on
        sender.state = 1 if self.sync_on else 0
        cfg = adbmod.load_config()
        cfg["clipboard_sync"] = self.sync_on
        adbmod.save_config(cfg)

    def toggle_notify(self, sender):
        self.notify_on = not self.notify_on
        sender.state = 1 if self.notify_on else 0
        cfg = adbmod.load_config()
        cfg["notifications"] = self.notify_on
        adbmod.save_config(cfg)

    def act_copy_to_phone(self, _):
        if not self._need_phone():
            return
        text = pbpaste()
        if not text.strip():
            rumps.alert("Droid Bridge", "The Mac clipboard is empty.")
            return

        def go():
            self._send_to_phone(text)
            rumps.notification("Droid Bridge", "Copied to phone", trunc(text, 120))

        self._bg(go)

    def act_paste_from_phone(self, _):
        if not self._need_phone():
            return

        def go():
            out = self.adb.shell(f"CLASSPATH={phonemod.DEX_REMOTE}", "app_process", "/", "Clipboard",
                                 "get", timeout=20)
            kind, text = phonemod.parse_clip_line(out.strip().splitlines()[-1] if out.strip() else "")
            if kind == "clip" and text:
                pbcopy(text)
                self._set(phone_clip=text)
                rumps.notification("Droid Bridge", "Pasted from phone", trunc(text, 120))
            else:
                rumps.alert("Droid Bridge", "The phone clipboard has no text.")

        self._bg(go)

    def act_send_file(self, _):
        if not self._need_phone():
            return
        from AppKit import NSOpenPanel
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseFiles_(True)
        panel.setCanChooseDirectories_(False)
        panel.setAllowsMultipleSelection_(True)
        if panel.runModal() != 1:
            return
        paths = [str(u.path()) for u in panel.URLs()]

        def go():
            sent = [phonemod.send_file(self.adb, p) for p in paths]
            rumps.notification("Droid Bridge", f"Sent {len(sent)} file(s)",
                               "Saved to Downloads on the phone")

        self._bg(go)

    def act_latest_photo(self, _):
        if not self._need_phone():
            return

        def go():
            photos = phonemod.list_photos(self.adb, limit=1)
            if not photos:
                rumps.alert("Droid Bridge", "No photos found in DCIM/Camera.")
                return
            local = phonemod.pull_file(self.adb, photos[0], DOWNLOADS)
            subprocess.run(["open", "-R", str(local)])
            rumps.notification("Droid Bridge", "Photo saved", local.name)

        self._bg(go)

    def act_open_link(self, _):
        if not self._need_phone():
            return
        clip = pbpaste().strip()
        default = clip if URL_RE.match(clip) else ""
        w = rumps.Window(message="URL to open on the phone:", title="Open Link on Phone",
                         default_text=default, ok="Open", cancel="Cancel", dimensions=(420, 120))
        r = w.run()
        if not r.clicked:
            return
        url = r.text.strip()
        if not url:
            return
        if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*://", url):
            url = "https://" + url

        def go():
            phonemod.open_url(self.adb, url)
            rumps.notification("Droid Bridge", "Opened on phone", trunc(url, 100))

        self._bg(go)

    def act_open_phone_link(self, _):
        if not self._need_phone():
            return

        def go():
            out = self.adb.shell(f"CLASSPATH={phonemod.DEX_REMOTE}", "app_process", "/", "Clipboard",
                                 "get", timeout=20)
            kind, text = phonemod.parse_clip_line(out.strip().splitlines()[-1] if out.strip() else "")
            if kind == "clip" and text and URL_RE.match(text.strip()):
                subprocess.run(["open", text.strip()])
            else:
                rumps.alert("Droid Bridge", "The phone clipboard doesn't hold a link.")

        self._bg(go)

    def act_sms_view(self, _):
        def go():
            port = sms_server.start_in_background()
            subprocess.run(["open", f"http://127.0.0.1:{port}/"])

        self._bg(go)

    def _key(self, code: int):
        if not self._need_phone():
            return

        def go():
            self.adb.shell("input", "keyevent", str(code))

        self._bg(go)

    def act_media_play(self, _):
        self._key(85)

    def act_media_next(self, _):
        self._key(87)

    def act_media_prev(self, _):
        self._key(88)

    def act_unlock(self, _):
        if not self._need_phone():
            return

        def go():
            pin = adbmod.load_config().get("phone_pin", "")
            if not phonemod.unlock(self.adb, pin):
                rumps.alert("Droid Bridge", "The phone is still locked. If it has a screen-lock PIN, "
                                            "set it from the menu (Set Phone PIN…) and try again.")

        self._bg(go)

    def act_set_pin(self, _):
        script = ('display dialog "Enter the phone\'s screen-lock PIN (stored only on this Mac). '
                  'Leave empty to clear." default answer "" with hidden answer '
                  'buttons {"Cancel", "Save"} default button "Save" with title "Droid Bridge"')
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
        if r.returncode != 0:
            return
        m = re.search(r"text returned:(.*)", r.stdout, re.S)
        pin = m.group(1).strip() if m else ""
        cfg = adbmod.load_config()
        if pin:
            cfg["phone_pin"] = pin
        else:
            cfg.pop("phone_pin", None)
        adbmod.save_config(cfg)

    def act_mirror(self, _):
        if not self._need_phone():
            return

        def go():
            try:
                if phonemod.is_locked(self.adb):
                    phonemod.unlock(self.adb, adbmod.load_config().get("phone_pin", ""))
                phonemod.mirror(self.adb)
            except Exception as e:
                rumps.alert("Droid Bridge", f"Couldn't start scrcpy: {e}")

        self._bg(go)

    def act_install_helper(self, _):
        if not self._need_phone():
            return

        def go():
            phonemod.install_helper(self.adb)
            rumps.alert("Droid Bridge", "Helper installed and running on the phone. It will keep "
                                        "wireless debugging on automatically from now on.")

        self._bg(go)

    def act_hotspot(self, _):
        if not self._need_phone():
            return

        def go():
            info = phonemod.hotspot_and_connect(self.adb)
            self._set(connected=False, status="Switched to phone hotspot", reconnecting=True)
            rumps.notification("Droid Bridge", "Connected to phone hotspot", info)

        self._bg(go)

    def act_hotspot_off(self, _):
        if not self._need_phone():
            return

        def go():
            phonemod.hotspot_off(self.adb)
            self._set(connected=False, status="Hotspot off — rejoining Wi-Fi", reconnecting=True)
            rumps.notification("Droid Bridge", "Hotspot off", "Mac is back on its Wi-Fi network")

        self._bg(go)

    def act_use_bt(self, _):
        if not self._need_phone():
            return

        def go():
            phonemod.prepare_bluetooth(self.adb)
            self._set(connected=False, status="Switching to Bluetooth…", reconnecting=True)
            rumps.notification("Droid Bridge", "Bluetooth link ready", "adb now runs over Bluetooth (tcpip 5555)")

        self._bg(go)

    def act_use_wifi(self, _):
        if not self._need_phone():
            return

        def go():
            phonemod.restore_wifi_mode(self.adb)
            self._set(connected=False, status="Switching back to Wi-Fi…", reconnecting=True)
            rumps.notification("Droid Bridge", "Back to Wi-Fi", "Wireless debugging is managed by the helper again")

        self._bg(go)

    def act_set_address(self, _):
        w = rumps.Window(
            message="Phone address for adb (ip:port or [ipv6]:port). Leave empty for automatic "
                    "(USB, same Wi-Fi, phone hotspot, remembered addresses).",
            title="Set Device Address", default_text=self.adb.address or "", ok="Save", cancel="Cancel",
            dimensions=(480, 140))
        r = w.run()
        if not r.clicked:
            return
        addr = r.text.strip()
        cfg = adbmod.load_config()
        if addr:
            cfg["address"] = addr
        else:
            cfg.pop("address", None)
        adbmod.save_config(cfg)
        self.adb = adbmod.Adb(address=addr)
        self._set(connected=False, status="Reconnecting…", reconnecting=True)

    def quit_app(self, _):
        self.stop = True
        self._kill_daemon()
        rumps.quit_application()


def rumps_item(title: str, note: dict) -> rumps.MenuItem:
    def cb(_):
        text = note["text"] or note["title"]
        pbcopy(text)
        rumps.notification("Droid Bridge", "Copied notification text", trunc(text, 100))

    return rumps.MenuItem(title, callback=cb)


if __name__ == "__main__":
    BridgeApp().run()
