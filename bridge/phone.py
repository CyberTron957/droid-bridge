"""Phone-side features built on adb: clipboard daemon, notification mirroring, battery, media,
files, links and SMS. All parsing lives in pure functions so it can be tested without a phone."""

import base64
import re
import shlex
import subprocess
import time
from pathlib import Path

DEX_LOCAL = Path(__file__).resolve().parent.parent / "android" / "clipboard.dex"
DEX_REMOTE = "/data/local/tmp/droidclipboard.dex"

# One adb round-trip for battery + media + screen state + notifications. The dumps are filtered
# on the phone: the raw notification dump is ~700 KB per poll (~10 GB/day over Wi-Fi), the
# filtered one is ~2 KB and parses to the same result.
META_MEDIA = "@@MEDIA@@"
META_POWER = "@@POWER@@"
META_NOTIF = "@@NOTIF@@"
META_COMMAND = (
    "dumpsys battery | grep -E '^  (level|status):'; "
    f"echo {META_MEDIA}; "
    "dumpsys media_session | grep -E 'MediaSessionRecord|package=|metadata:|state=PlaybackState'; "
    f"echo {META_POWER}; "
    "dumpsys power 2>/dev/null | grep -m1 mWakefulness=; "
    f"echo {META_NOTIF}; "
    "dumpsys notification --noredact | "
    "grep -E 'NotificationRecord\\(|[[:space:]]*(android\\.title=|android\\.text=|android\\.bigText=|"
    "android\\.summaryText=|android\\.subText=|tickerText=|when=|mUpdateTimeMs=|mCreationTimeMs=)' | "
    "grep -v NotificationChannel"
)

APP_NAMES = {
    "com.whatsapp": "WhatsApp",
    "com.whatsapp.w4b": "WhatsApp Business",
    "org.telegram.messenger": "Telegram",
    "com.instagram.android": "Instagram",
    "com.google.android.gm": "Gmail",
    "com.google.android.apps.messages.business.msg": "Messages",
    "com.samsung.android.messaging": "Messages",
    "com.google.android.apps.messaging": "Messages",
    "com.android.mms": "Messages",
    "com.google.android.youtube": "YouTube",
    "com.google.android.apps.photos": "Photos",
    "com.android.chrome": "Chrome",
    "com.spotify.music": "Spotify",
    "com.google.android.apps.maps": "Maps",
    "com.samsung.android.dialer": "Phone",
    "com.google.android.dialer": "Phone",
    "com.google.android.apps.docs": "Drive",
    "com.google.android.calendar": "Calendar",
    "com.samsung.android.calendar": "Calendar",
    "com.linkedin.android": "LinkedIn",
    "com.twitter.android": "X",
    "com.phonepe.app": "PhonePe",
    "com.google.android.apps.nbu.paisa.user": "GPay",
    "com.paytm.paytm": "Paytm",
    "com.amazon.mShop.android.shopping": "Amazon",
    "com.flipkart.android": "Flipkart",
    "com.google.android.googlequicksearchbox": "Google",
    "com.google.android.apps.googlevoice": "Voice",
    "com.microsoft.teams": "Teams",
    "com.slack": "Slack",
    "com.discord": "Discord",
    "com.google.android.gmail": "Gmail",
    "com.truecaller": "Truecaller",
    "com.samsung.android.app.notes": "Samsung Notes",
    "com.google.android.apps.youtube.music": "YT Music",
    "com.netflix.mediaclient": "Netflix",
    "com.android.vending": "Play Store",
    "com.samsung.android.app.reminder": "Reminder",
    "com.google.android.deskclock": "Clock",
    "com.sec.spb.clock": "Clock",
    "com.samsung.android.clock": "Clock",
    "com.google.android.apps.messaging": "Messages",
    "com.samsung.android.app.smartcapture": "Screenshot",
    "com.wssyncmldm": "Software update",
}


def app_name(pkg: str) -> str:
    if pkg in APP_NAMES:
        return APP_NAMES[pkg]
    last = pkg.split(".")[-1]
    return last[:1].upper() + last[1:]


# ---------------- clipboard daemon ----------------

def push_dex(adb) -> None:
    if not DEX_LOCAL.exists():
        raise FileNotFoundError(f"{DEX_LOCAL} missing; run python android/build.py")
    adb.run("push", str(DEX_LOCAL), DEX_REMOTE, timeout=20)


def start_clipboard_daemon(adb):
    """Start `Clipboard watch` on the phone. Returns the Popen (stdout lines: READY, CLIP <b64>, OK, PONG, ERR)."""
    return adb.popen("shell", f"CLASSPATH={DEX_REMOTE}", "app_process", "/", "Clipboard", "watch")


def clip_b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def unb64(text: str) -> str:
    return base64.b64decode(text.encode("ascii")).decode("utf-8", errors="replace")


def parse_clip_line(line: str):
    """('clip', text) for a CLIP line (text None for empty), else (line_word, rest)."""
    line = line.strip()
    if line.startswith("CLIP "):
        payload = line[5:].strip()
        if payload == "-":
            return "clip", None
        try:
            return "clip", unb64(payload)
        except Exception:
            return "clip", None
    word, _, rest = line.partition(" ")
    return word, rest


# ---------------- notifications ----------------

def _clean_value(v: str):
    v = v.strip()
    if v == "null" or v == "":
        return None
    m = re.match(r"^String \((.*)\)$", v)
    if m:
        v = m.group(1)
    elif v.startswith("SpannableString(") or v.startswith("SpannableStringBuilder("):
        m = re.search(r"\"(.*)\"", v)
        v = m.group(1) if m else v
    return v


def parse_notifications(dumpsys: str) -> list[dict]:
    """Parse `dumpsys notification --noredact` into notification dicts (newest first)."""
    out = []
    blocks = re.split(r"\n(?=\s*NotificationRecord\()", dumpsys)
    for b in blocks:
        if "NotificationRecord(" not in b:
            continue
        m = re.search(r"NotificationRecord\([^)]*?\bpkg=(\S+)", b)
        if not m:
            continue
        pkg = m.group(1)
        flags_m = re.search(r"\bflags=(0x[0-9a-fA-F]+|[A-Z_|]+)", b)
        flags_s = flags_m.group(1) if flags_m else ""
        if flags_s.startswith("0x"):
            flags = int(flags_s, 16)
            if flags & 0x2 or flags & 0x200:  # ongoing (e.g. charging) or group summary
                continue
        elif "ONGOING_EVENT" in flags_s or "GROUP_SUMMARY" in flags_s:
            continue

        def extra(name):
            mm = re.search(rf"^\s*{re.escape(name)}=(.*)$", b, re.M)
            return _clean_value(mm.group(1)) if mm else None

        title = extra("android.title") or extra("android.subText") or extra("tickerText")
        text = extra("android.text") or extra("android.bigText") or extra("android.summaryText")
        title = _clean_value(title) if title else None
        text = _clean_value(text) if text else None
        if not title and not text:
            continue

        tm = re.search(r"^\s*(?:when|mUpdateTimeMs|mCreationTimeMs)=(\d+)", b, re.M)
        when = int(tm.group(1)) if tm else 0
        out.append({
            "key": f"{pkg}|{when}|{title}|{text}",
            "pkg": pkg,
            "app": app_name(pkg),
            "title": title or "",
            "text": text or "",
            "when": when,
        })
    out.sort(key=lambda n: n["when"], reverse=True)
    return out


# ---------------- battery / device ----------------

def parse_battery(dumpsys: str) -> dict:
    def num(key):
        m = re.search(rf"^\s*{key}: (\d+)", dumpsys, re.M)
        return int(m.group(1)) if m else None

    level = num("level")
    status = num("status")
    return {"level": level, "charging": status in (2, 5)}


# ---------------- media ----------------

def parse_media(dumpsys: str) -> dict | None:
    """Best-effort parse of `dumpsys media_session`: the first active session with metadata."""
    sessions = re.split(r"\n(?=\s*MediaSessionRecord)", dumpsys)
    best = None
    for s in sessions:
        if "MediaSessionRecord" not in s:
            continue
        if "active=true" not in s and "active: true" not in s:
            continue
        pm = re.search(r"\bpackage=(\S+)", s)
        pkg = pm.group(1).rstrip(",") if pm else ""
        dm = re.search(r"metadata:.*?description=([^\n]*)", s)
        desc = dm.group(1) if dm else ""
        parts = [p.strip() for p in desc.split(",")]
        title = parts[0] if parts else ""
        artist = parts[1] if len(parts) > 1 else ""
        if title in ("", "null"):
            title = artist if artist not in ("", "null") else ""
            artist = ""
        if not title:
            continue
        sm = re.search(r"state=PlaybackState \{state=(\d+)", s)
        state = int(sm.group(1)) if sm else 0
        if state == 0:
            continue
        best = {"title": title, "artist": "" if artist == "null" else artist,
                "playing": state == 3, "pkg": pkg, "app": app_name(pkg) if pkg else ""}
        if state == 3:
            break
    return best


# ---------------- actions ----------------

def q(s: str) -> str:
    """Quote a string for `adb shell` (the phone's sh parses it again)."""
    return shlex.quote(s)


def send_file(adb, path: str) -> str:
    p = Path(path)
    dest = f"/sdcard/Download/{p.name}"
    adb.run("push", str(p), dest, timeout=300)
    return dest


def open_url(adb, url: str) -> None:
    adb.shell("am", "start", "-a", "android.intent.action.VIEW", "-d", q(url))


def list_photos(adb, folder: str = "/sdcard/DCIM/Camera", limit: int = 20) -> list[str]:
    out = adb.shell("ls", "-t", folder)
    names = [l.strip() for l in out.splitlines() if l.strip() and not l.startswith("ls:")]
    return [f"{folder}/{n}" for n in names[:limit]]


def pull_file(adb, remote: str, local_dir: Path) -> Path:
    local_dir.mkdir(parents=True, exist_ok=True)
    name = remote.rsplit("/", 1)[-1]
    adb.run("pull", remote, str(local_dir / name), timeout=300)
    return local_dir / name


def mirror(adb, scrcpy: str = "scrcpy", log_path=None):
    cmd = [scrcpy, "-s", adb.selected, "--window-title", "Phone"] if adb.selected else [scrcpy]
    if log_path:
        with open(log_path, "wb") as logf:
            return subprocess.Popen(cmd, stdout=logf, stderr=logf)
    return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def is_locked(adb) -> bool:
    try:
        out = adb.shell("dumpsys", "window", timeout=8)
    except Exception:
        return False
    return "mDreamingLockscreen=true" in out or "mShowingLockscreen=true" in out


def unlock(adb, pin: str = "") -> bool:
    """Wake the phone and get past the lock screen: swipe up, then enter `pin` if one is set."""
    adb.shell("input", "keyevent", "224", timeout=8)  # KEYCODE_WAKEUP
    time.sleep(0.4)
    try:
        pwr = adb.shell("dumpsys", "power", timeout=5)
        if "mWakefulness=Dozing" in pwr or "mWakefulness=Asleep" in pwr:
            adb.shell("input", "keyevent", "26", timeout=8)  # POWER
            time.sleep(0.5)
    except Exception:
        pass
    adb.shell("wm", "dismiss-keyguard", timeout=8)
    time.sleep(0.3)
    if is_locked(adb):
        adb.shell("input", "swipe", "540", "1900", "540", "400", "150", timeout=8)
        time.sleep(0.5)
    if pin and is_locked(adb):
        adb.shell("input", "text", pin, timeout=8)
        time.sleep(0.3)
        adb.shell("input", "keyevent", "66", timeout=8)  # ENTER
        time.sleep(0.8)
    return not is_locked(adb)


# ---------------- bluetooth link ----------------

def helper_mode(host: str, tcpip: bool, port: int = 27185, timeout: float = 3.0) -> bool:
    """Tell the helper app whether to manage wireless debugging (tcpip=False) or leave adbd in
    `adb tcpip 5555` mode (tcpip=True)."""
    import urllib.request
    h = f"[{host}]" if ":" in host else host
    try:
        with urllib.request.urlopen(f"http://{h}:{port}/mode?tcpip={'1' if tcpip else '0'}", timeout=timeout) as r:
            return r.status == 200
    except Exception:
        return False


def phone_wifi_ip(adb) -> str:
    """The phone's current IPv4 on Wi-Fi (for reaching the helper's HTTP endpoint)."""
    sel = adb.selected or ""
    if ":" in sel and not sel.startswith("127.0.0.1:"):
        return sel.rsplit(":", 1)[0].strip("[]")
    try:
        out = adb.shell("ip", "-4", "addr", "show", "wlan0", timeout=5)
        m = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/", out)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def prepare_bluetooth(adb, start_bridge: bool = True) -> str:
    """Switch the phone to adb tcpip 5555 + helper tcpip mode so Bluetooth can take over the
    moment Wi-Fi is gone. With start_bridge=False only the phone side is prepared (used while
    still connected on the same Wi-Fi; adb keeps working over Wi-Fi on port 5555)."""
    from . import adb as adbmod
    host = phone_wifi_ip(adb)
    # 1. adb tcpip while the current connection is still alive (restarts adbd on port 5555)
    adb.run("tcpip", "5555", timeout=15, retry=False)
    time.sleep(2.0)
    # 2. only then tell the helper to leave wireless debugging off (HTTP on the phone's IP)
    if host:
        helper_mode(host, True)
    time.sleep(0.5)
    if not start_bridge:
        return ""
    if not adbmod.ensure_bt_bridge(wait=8):
        raise RuntimeError("Bluetooth bridge did not come up (phone paired and Bluetooth on?)")
    out = adb._host("connect", f"127.0.0.1:{adbmod.BT_LOCAL_PORT}", timeout=6)
    if "connected" not in out:
        raise RuntimeError(f"adb could not connect over Bluetooth: {out.strip()}")
    return f"127.0.0.1:{adbmod.BT_LOCAL_PORT}"


def restore_wifi_mode(adb) -> None:
    """Undo prepare_bluetooth: let the helper manage wireless debugging again and drop the BT link."""
    from . import adb as adbmod
    host = phone_wifi_ip(adb)
    if host:
        helper_mode(host, False)
    try:
        adb._host("disconnect", "127.0.0.1:15555", timeout=4)
    except Exception:
        pass
    try:
        adb.shell("settings", "put", "global", "adb_wifi_enabled", "1", timeout=6)
    except Exception:
        pass
    adbmod.stop_bt_bridge()


# ---------------- phone hotspot ----------------

def tether(adb, mode: str, timeout: float = 20) -> dict:
    """Run the Tether helper on the phone (config/start/stop/status). Returns parsed lines."""
    out = adb.shell(f"CLASSPATH={DEX_REMOTE}", "app_process", "/", "Tether", mode, timeout=timeout)
    res = {"raw": out}
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("SSID="):
            res["ssid"] = line[5:]
        elif line.startswith("PASS="):
            res["pass"] = line[5:]
        elif line.startswith("IP="):
            res["ip"] = line[3:].split()[0]
        elif line in ("STARTED", "STOPPED"):
            res["state"] = line
        elif line.startswith("FAILED"):
            res["failed"] = line
        elif line.startswith("ERR"):
            res["error"] = line
    return res


def _mac_wifi_device() -> str:
    out = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True, text=True).stdout
    cur = ""
    for line in out.splitlines():
        if line.startswith("Hardware Port:"):
            cur = line.split(":", 1)[1].strip()
        elif line.startswith("Device:") and cur == "Wi-Fi":
            return line.split(":", 1)[1].strip()
    return "en0"


def mac_current_wifi() -> str:
    """Current Wi-Fi SSID (networksetup's airport query is gone on macOS 15; use system_profiler)."""
    try:
        out = subprocess.run(["system_profiler", "SPAirPortDataType"], capture_output=True, text=True, timeout=20).stdout
    except Exception:
        return ""
    m = re.search(r"Current Network Information:\s*\n\s*([^:\n]+):", out)
    return m.group(1).strip() if m else ""


def mac_join_wifi(ssid: str, password: str = "") -> tuple[bool, str]:
    args = ["networksetup", "-setairportnetwork", _mac_wifi_device(), ssid]
    if password:
        args.append(password)
    r = subprocess.run(args, capture_output=True, text=True, timeout=30)
    txt = (r.stdout + r.stderr).strip()
    return (r.returncode == 0 and "fail" not in txt.lower()), txt


def mac_gateway() -> str:
    out = subprocess.run(["route", "-n", "get", "default"], capture_output=True, text=True).stdout
    m = re.search(r"gateway:\s*(\d+\.\d+\.\d+\.\d+)", out)
    return m.group(1) if m else ""


def hotspot_and_connect(adb) -> str:
    """Turn on the phone's Wi-Fi hotspot and join it from the Mac; adb then runs over the
    hotspot network (the phone's gateway IP on port 5555)."""
    from . import adb as adbmod
    cfg = tether(adb, "config")
    ssid, password = cfg.get("ssid", ""), cfg.get("pass", "")
    if not ssid:
        raise RuntimeError("Could not read the phone's hotspot name/password")
    prev = mac_current_wifi()
    saved = adbmod.load_config()
    if prev and prev != ssid:
        saved["wifi_before_hotspot"] = prev
        adbmod.save_config(saved)
    # Starting the hotspot turns the phone's Wi-Fi off, which kills this adb connection, so run
    # the Tether helper detached on the phone (it survives the disconnect).
    try:
        adb.shell(f"nohup sh -c 'CLASSPATH={DEX_REMOTE} app_process / Tether start' >/dev/null 2>&1 &",
                  timeout=5, retry=False)
    except Exception:
        pass
    time.sleep(6)
    ok, msg = mac_join_wifi(ssid, password)
    if not ok:
        raise RuntimeError(f"Mac could not join hotspot '{ssid}': {msg}")
    gw = ""
    for _ in range(12):
        time.sleep(1)
        gw = mac_gateway()
        if gw.startswith("192.168.") or gw.startswith("172.") or gw.startswith("10."):
            break
    if not gw:
        raise RuntimeError("Joined the hotspot but no gateway address found")
    addr = f"{gw}:5555"
    adb._host("connect", addr, timeout=6)
    # make sure the app's discovery finds the hotspot address next time
    cfg2 = adbmod.load_config()
    eps = [addr] + [e for e in (cfg2.get("endpoints") or []) if e != addr]
    cfg2["endpoints"] = eps[:12]
    adbmod.save_config(cfg2)
    return f"{ssid} ({addr})"


def hotspot_off(adb) -> None:
    """Turn the phone hotspot off and rejoin the Wi-Fi the Mac was on before."""
    from . import adb as adbmod
    try:
        tether(adb, "stop", timeout=10)
    except Exception:
        pass
    prev = adbmod.load_config().get("wifi_before_hotspot")
    if prev:
        ok, _ = mac_join_wifi(prev)
        if not ok:
            # toggle Wi-Fi so macOS re-joins its preferred known network
            dev = _mac_wifi_device()
            subprocess.run(["networksetup", "-setairportpower", dev, "off"], capture_output=True)
            time.sleep(2)
            subprocess.run(["networksetup", "-setairportpower", dev, "on"], capture_output=True)


# ---------------- helper app ----------------

HELPER_PKG = "com.droidbridge.helper"
HELPER_APK = Path(__file__).resolve().parent.parent / "helper" / "droidbridgehelper.apk"


def install_helper(adb) -> None:
    """Install the keeper app on the phone, grant its permissions and start it (needs adb once)."""
    if not HELPER_APK.exists():
        raise FileNotFoundError(f"{HELPER_APK} missing; run python helper/build.py")
    adb.run("install", "-r", str(HELPER_APK), timeout=120)
    adb.shell("pm", "grant", HELPER_PKG, "android.permission.WRITE_SECURE_SETTINGS")
    try:
        adb.shell("pm", "grant", HELPER_PKG, "android.permission.POST_NOTIFICATIONS")
    except Exception:
        pass
    try:
        adb.shell("dumpsys", "deviceidle", "whitelist", f"+{HELPER_PKG}")
    except Exception:
        pass
    adb.shell("am", "start", "-n", f"{HELPER_PKG}/.MainActivity")
