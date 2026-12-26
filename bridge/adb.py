"""Find the phone and run adb commands on it, whatever network it is on.

The phone is looked for in this order:
  1. an address saved in the config (menu: "Set Device Address...")
  2. any device already visible to adb (USB serial, or a previous wireless connection)
  3. Wireless debugging on the local network (adb mDNS) - same Wi-Fi or the phone's hotspot
  4. remembered endpoints from the last session: the phone's IPv6 address (works from any
     network when both sides have IPv6) and its previous ip:port, on every network it had
  5. Tailscale peers, but only if Tailscale is already running on the Mac (no phone setup needed
     for the other paths; Tailscale on the phone is optional and off by default)

When a connection succeeds the app learns the phone's IPv6 addresses and saves them, so the
next connection can happen from a different network with no user action.
"""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

BT_LOCAL_PORT = 15555
_bt_proc = None


def bt_port_open(port: int = BT_LOCAL_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def stop_bt_bridge() -> None:
    """Stop the Bluetooth bridge process (including any stale copies from earlier runs) and
    drop the adb connection that went through it."""
    global _bt_proc
    if _bt_proc is not None:
        try:
            _bt_proc.terminate()
        except Exception:
            pass
        _bt_proc = None
    try:
        subprocess.run(["pkill", "-f", f"bridge.bt --port {BT_LOCAL_PORT}"], capture_output=True, timeout=5)
    except Exception:
        pass


def ensure_bt_bridge(wait: float = 8.0, port: int = BT_LOCAL_PORT) -> bool:
    """Start the Bluetooth RFCOMM bridge process if it isn't running; wait until it listens."""
    global _bt_proc
    if _bt_proc is not None and _bt_proc.poll() is not None:
        _bt_proc = None
    if _bt_proc is None and not bt_port_open(port):
        root = Path(__file__).resolve().parent.parent
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            logf = open(CONFIG_DIR / "bt.log", "a")
        except Exception:
            logf = subprocess.DEVNULL
        _bt_proc = subprocess.Popen([sys.executable, "-m", "bridge.bt", "--port", str(port)], cwd=str(root),
                                    stdout=logf, stderr=logf)
    end = time.time() + wait
    while time.time() < end:
        if bt_port_open(port):
            return True
        time.sleep(0.25)
    return bt_port_open(port)

CONFIG_DIR = Path.home() / "Library" / "Application Support" / "DroidBridge"
CONFIG_FILE = CONFIG_DIR / "config.json"

_TRANSIENT = ("connect failed", "closed", "offline", "not found", "no devices", "protocol fault",
              "connection reset", "broken pipe", "timed out", "device still connecting")


class AdbError(RuntimeError):
    pass


def release(adb: "Adb") -> None:
    """Drop the adb transport so the phone can go back to sleep.

    An idle wireless adb connection keeps the phone awake almost 100% of the time (the Wi-Fi
    chip keeps transmitting and suspend is aborted), so on-demand actions disconnect when done.
    A USB device stays plugged in — USB doesn't keep Wi-Fi awake."""
    sel = adb.selected
    if not sel:
        return
    if sel.startswith("127.0.0.1:"):
        adb._host("disconnect", sel, timeout=3)
        stop_bt_bridge()
    elif ":" in sel:
        adb._host("disconnect", sel, timeout=3)
    adb.selected = ""
    adb.via = ""


def load_config() -> dict:
    try:
        return json.loads(CONFIG_FILE.read_text())
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_FILE.write_text(json.dumps(cfg, indent=2))


def _tailscale_exe() -> str:
    for c in (shutil.which("tailscale"), "/opt/homebrew/bin/tailscale",
              "/Applications/Tailscale.app/Contents/MacOS/Tailscale", "/usr/local/bin/tailscale"):
        if c and Path(c).exists():
            return c
    return ""


def tailscale_peers() -> list[dict]:
    """Online Tailscale peers: [{'name': ..., 'ip': '100.x.y.z'}]."""
    exe = _tailscale_exe()
    if not exe:
        return []
    try:
        r = subprocess.run([exe, "status", "--json"], capture_output=True, text=True, timeout=6)
        data = json.loads(r.stdout or "{}")
    except Exception:
        return []
    peers = []
    for p in (data.get("Peer") or {}).values():
        if not p.get("Online"):
            continue
        ips = p.get("TailscaleIPs") or []
        ip = next((i for i in ips if ":" not in i), ips[0] if ips else "")
        if ip:
            name = p.get("HostName") or (p.get("DNSName") or "").split(".")[0] or ip
            peers.append({"name": name, "ip": ip})
    return peers


def parse_devices(text: str) -> list[str]:
    rows = [l.split() for l in text.splitlines()[1:]]
    return [r[0] for r in rows if len(r) > 1 and r[1] == "device"]


def parse_devices_detailed(text: str) -> list[dict]:
    """[{'serial':..., 'model':..., 'product':..., 'device':...}] for `adb devices -l`."""
    out = []
    for line in text.splitlines()[1:]:
        parts = line.split()
        if len(parts) < 2 or parts[1] != "device":
            continue
        d = {"serial": parts[0], "model": "", "product": "", "device": ""}
        for p in parts[2:]:
            if ":" in p:
                k, v = p.split(":", 1)
                if k in d:
                    d[k] = v
        out.append(d)
    return out


def _is_phone(d: dict, known_model: str = "") -> bool:
    """A device that looks like a phone: the model we connected to before, or anything that
    isn't obviously a TV (adb can also see Android TVs on the same network)."""
    # `adb devices -l` reports the model with underscores (SM_A546B) while `getprop
    # ro.product.model` uses hyphens (SM-A546B), so compare them normalized.
    model = d.get("model", "").replace("_", "-").upper()
    if known_model:
        return model == known_model.replace("_", "-").upper()
    low = (model + " " + d.get("device", "")).lower()
    return "tv" not in low


def helper_status(host: str, port: int = 27185, timeout: float = 1.5) -> dict | None:
    """Query the Droid Bridge Helper app on the phone (HTTP JSON status, includes the adb port)."""
    import urllib.request
    h = f"[{host}]" if ":" in host else host
    try:
        with urllib.request.urlopen(f"http://{h}:{port}/status", timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", errors="replace"))
    except Exception:
        return None


def helper_adb_endpoints(timeout: float = 1.5) -> list[tuple[str, int]]:
    """Find the phone via the helper app's mDNS service (_droidbridge._tcp) and ask it for the
    current adb port. This works even though adb's own mDNS discovery is unreliable on macOS."""
    try:
        from zeroconf import Zeroconf, ServiceBrowser, ServiceListener
    except Exception:
        return []
    found: list[tuple[str, int]] = []

    class Listener(ServiceListener):
        def add_service(self, zc, type_, name):
            try:
                info = zc.get_service_info(type_, name, timeout=1200)
                if info and info.parsed_addresses():
                    found.append((info.parsed_addresses()[0], info.port))
            except Exception:
                pass

        def update_service(self, *a):
            pass

        def remove_service(self, *a):
            pass

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, "_droidbridge._tcp.local.", Listener())
        end = time.time() + timeout
        while time.time() < end and not found:
            time.sleep(0.1)
    except Exception:
        return []
    finally:
        try:
            zc.close()
        except Exception:
            pass
    out = []
    for ip, port in found:
        st = helper_status(ip, port)
        if not st:
            continue
        if st.get("tcpip_mode"):
            out.append((ip, 5555))  # adbd runs in `adb tcpip 5555` mode (prepared for Bluetooth fallback)
        elif st.get("adb_port"):
            out.append((ip, int(st["adb_port"])))
    return out


def parse_mdns(text: str) -> list[str]:
    """ip:port addresses from `adb mdns services` (the _adb-tls-connect._tcp entries)."""
    out = []
    for line in text.splitlines():
        if "_adb-tls-connect._tcp" in line and line.split():
            addr = line.split()[-1]
            if re.fullmatch(r"[\w.\-]+:\d+", addr):
                out.append(addr)
    return out


def parse_ipv6(text: str) -> list[str]:
    """Global IPv6 addresses from `ip -6 addr` output (skip link-local fe80:: and loopback)."""
    out = []
    for m in re.finditer(r"inet6?\s+([0-9a-fA-F:]+)/\d+", text):
        ip = m.group(1)
        if ip.startswith("fe80") or ip == "::1" or ip.startswith("::1"):
            continue
        if ":" in ip and ip not in out:
            out.append(ip)
    return out


def format_endpoint(ip: str, port: int) -> str:
    return f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"


class Adb:
    def __init__(self, address: str = ""):
        cfg = load_config()
        self.address = address or os.environ.get("DROID_BRIDGE_DEVICE") or cfg.get("address", "")
        self.ports = cfg.get("ports") or [5555]
        self.endpoints = cfg.get("endpoints") or []  # remembered ip:port / [ipv6]:port from earlier sessions
        self.use_tailscale = bool(cfg.get("tailscale", False))
        self.bt_enabled = cfg.get("bluetooth", True)
        self.phone_model = cfg.get("phone_model", "")
        self.selected = ""
        self.via = ""

    # ---- host-side commands (not pinned to a device) ----
    def _host(self, *args: str, timeout: float = 8) -> str:
        try:
            r = subprocess.run(["adb", *args], capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return ""
        return r.stdout

    def online(self) -> list[str]:
        return parse_devices(self._host("devices", timeout=5))

    def drop_offline(self) -> None:
        """Disconnect every adb entry that is listed as offline (stale wireless connections)."""
        for line in self._host("devices", timeout=5).splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "offline":
                self._host("disconnect", parts[0], timeout=3)

    def _alive(self, serial: str, timeout: float = 4.0) -> bool:
        try:
            r = subprocess.run(["adb", "-s", serial, "shell", "echo", "ok"], capture_output=True,
                               text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, FileNotFoundError):
            return False
        return r.returncode == 0 and "ok" in r.stdout

    def _try_connect(self, addr: str, timeout: float = 4.0) -> bool:
        # drop a stale offline entry first (adb connect then says "already connected" and does nothing)
        for line in self._host("devices", timeout=5).splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[0] == addr and parts[1] == "offline":
                self._host("disconnect", addr, timeout=3)
                break
        out = self._host("connect", addr, timeout=timeout)
        if "connected to" in out or "already connected" in out:
            return addr in self.online()
        return False

    def ensure(self, wait: float = 2.0) -> str | None:
        """Pick the phone and pin later commands to it. Returns its adb serial, or None."""
        end = time.time() + wait
        first = True
        while True:
            details = parse_devices_detailed(self._host("devices", "-l", timeout=5))
            serials = [d["serial"] for d in details]
            if self.selected and self.selected not in serials:
                self.selected = ""  # the old connection is gone
            if details:
                chosen, via = self._choose(details)
                if chosen and ":" in chosen and not chosen.startswith("127.0.0.1:") \
                        and not self._alive(chosen):
                    # adb still lists the endpoint as "device" but it no longer answers
                    # (e.g. the phone left that Wi-Fi): drop it so another path can be tried
                    self._host("disconnect", chosen, timeout=3)
                    self.selected = ""
                    chosen = ""
                if chosen:
                    self.selected, self.via = chosen, via
                    self.learn()
                    return chosen
            if first or time.time() < end:
                first = False
                if self.address and self._try_connect(self.address):
                    continue
                # 1. the helper app on the phone (mDNS + HTTP status gives the current adb port)
                lan_seen = False
                connected = False
                for ip, port in helper_adb_endpoints():
                    lan_seen = True
                    if self._try_connect(format_endpoint(ip, port)):
                        connected = True
                        break
                # 2. adb's own mDNS discovery (same Wi-Fi / phone hotspot)
                if not connected:
                    for addr in parse_mdns(self._host("mdns", "services", timeout=5)):
                        lan_seen = True
                        if self._try_connect(addr):
                            connected = True
                            break
                # 3. remembered endpoints (IPv6 works from other networks). Stop at the first
                #    one that answers: extra connections would keep the phone awake.
                if not connected:
                    for addr in self.endpoints[:4]:
                        if self._try_connect(addr, timeout=1.5):
                            connected = True
                            break
                # 4. Bluetooth fallback — only when the phone is not visible on the local Wi-Fi
                #    (it is on mobile data or on a different Wi-Fi network)
                if not connected and self.bt_enabled and not lan_seen and ensure_bt_bridge():
                    connected = self._try_connect(f"127.0.0.1:{BT_LOCAL_PORT}", timeout=3)
                if not connected and self.use_tailscale:
                    for peer in tailscale_peers():
                        for port in self.ports:
                            if self._try_connect(format_endpoint(peer["ip"], port)):
                                connected = True
                                break
                        if connected:
                            break
            # re-check after connecting: the device list read above may predate the connection
            details = parse_devices_detailed(self._host("devices", "-l", timeout=5))
            if details:
                chosen, via = self._choose(details)
                if chosen:
                    self.selected, self.via = chosen, via
                    self.learn()
                    return chosen
            if time.time() >= end:
                return None
            time.sleep(0.5)

    def learn(self) -> None:
        """Remember where the phone can be reached and what model it is, so the next connection
        works from any network and never picks another adb device (e.g. a TV)."""
        cfg = load_config()
        changed = False
        try:
            model = self.shell("getprop", "ro.product.model", timeout=5).strip()
            if model and model != self.phone_model:
                self.phone_model = model
                cfg["phone_model"] = model
                changed = True
        except AdbError:
            pass
        if self.selected and ":" in self.selected and not self.selected.startswith("127.0.0.1:"):
            port = int(self.selected.rsplit(":", 1)[-1].strip("]"))
            found = [self.selected]
            try:
                ip6 = parse_ipv6(self.shell("ip", "-6", "addr", timeout=5))
            except AdbError:
                ip6 = []
            for ip in ip6:
                found.append(format_endpoint(ip, port))
            try:  # private IPv4 address on the current Wi-Fi, useful if the Mac joins the same hotspot later
                ip4 = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", self.shell("ip", "-4", "addr", "show", "wlan0", timeout=5))
                if ip4 and not ip4.group(1).startswith("127."):
                    found.append(format_endpoint(ip4.group(1), port))
            except AdbError:
                pass
            merged = []
            for e in found + self.endpoints:
                if e not in merged:
                    merged.append(e)
            merged = merged[:12]
            if merged != self.endpoints:
                self.endpoints = merged
                cfg["endpoints"] = merged
                cfg["ports"] = sorted(set(self.ports) | {port})
                changed = True
        if changed:
            save_config(cfg)

    def _choose(self, devices: list[dict]) -> tuple[str, str]:
        online = [d["serial"] for d in devices]
        if self.address and self.address in online:
            return self.address, "address"
        # only consider real phones (a TV or other adb device on the LAN must not be picked)
        phones = [d for d in devices if _is_phone(d, self.phone_model)]
        if not phones:
            return "", ""
        plain = [d for d in phones if "_adb-tls" not in d["serial"]]
        usb = [d for d in plain if ":" not in d["serial"]]
        net = [d for d in plain if ":" in d["serial"] and not d["serial"].startswith("127.0.0.1:")]
        bt = [d for d in plain if d["serial"].startswith("127.0.0.1:")]
        if usb:
            return usb[0]["serial"], "usb"
        if net:
            return net[0]["serial"], "network"
        if bt:
            return bt[0]["serial"], "bluetooth"
        return phones[0]["serial"], "network"

    # ---- device commands ----
    def run(self, *args: str, timeout: float = 15, retry: bool = True) -> str:
        cmd = ["adb", "-s", self.selected, *args] if self.selected else ["adb", *args]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            raise AdbError(f"adb {' '.join(args[:2])} timed out")
        if r.returncode != 0:
            msg = (r.stderr or r.stdout or "").strip()
            if retry and any(t in msg.lower() for t in _TRANSIENT):
                time.sleep(0.4)
                if self.ensure(wait=3):
                    return self.run(*args, timeout=timeout, retry=False)
            raise AdbError(msg or f"adb exited {r.returncode}")
        return r.stdout

    def shell(self, *args: str, timeout: float = 15, retry: bool = True) -> str:
        return self.run("shell", *args, timeout=timeout, retry=retry)

    def popen(self, *args: str, timeout: float = 15):
        """Start a long-running adb command (e.g. the clipboard daemon) and return the Popen."""
        cmd = ["adb", "-s", self.selected, *args] if self.selected else ["adb", *args]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace", bufsize=1)
