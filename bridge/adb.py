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
import subprocess
import time
from pathlib import Path

CONFIG_DIR = Path.home() / "Library" / "Application Support" / "DroidBridge"
CONFIG_FILE = CONFIG_DIR / "config.json"

_TRANSIENT = ("connect failed", "closed", "offline", "not found", "no devices", "protocol fault",
              "connection reset", "broken pipe", "timed out", "device still connecting")


class AdbError(RuntimeError):
    pass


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

    def _try_connect(self, addr: str) -> bool:
        out = self._host("connect", addr, timeout=4)
        if "connected to" in out or "already connected" in out:
            # "already connected to" can be printed even for a dead link; confirm it is listed
            return addr in self.online()
        return False

    def ensure(self, wait: float = 2.0) -> str | None:
        """Pick the phone and pin later commands to it. Returns its adb serial, or None."""
        end = time.time() + wait
        first = True
        while True:
            online = self.online()
            if online:
                chosen, via = self._choose(online)
                if chosen:
                    self.selected, self.via = chosen, via
                    self.learn()
                    return chosen
            if first or time.time() < end:
                first = False
                if self.address and self._try_connect(self.address):
                    continue
                for addr in parse_mdns(self._host("mdns", "services", timeout=5)):
                    self._try_connect(addr)
                for addr in self.endpoints:
                    self._try_connect(addr)
                for peer in tailscale_peers():
                    for port in self.ports:
                        if self._try_connect(format_endpoint(peer["ip"], port)):
                            break
            if time.time() >= end:
                return None
            time.sleep(0.5)

    def learn(self) -> None:
        """Remember where the phone can be reached, so the next connection works from any network."""
        if not self.selected or ":" not in self.selected:
            return  # USB serial: nothing to remember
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
            cfg = load_config()
            cfg["endpoints"] = merged
            cfg["ports"] = sorted(set(self.ports) | {port})
            save_config(cfg)

    def _choose(self, online: list[str]) -> tuple[str, str]:
        if self.address and self.address in online:
            return self.address, "address"
        plain = [d for d in online if "_adb-tls" not in d]
        usb = [d for d in plain if ":" not in d]
        net = [d for d in plain if ":" in d]
        if usb:
            return usb[0], "usb"
        if net:
            return net[0], "network"
        if online:
            return online[0], "network"
        return "", ""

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
