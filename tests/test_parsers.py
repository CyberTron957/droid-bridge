"""Parser tests that run without a phone: python -m pytest tests/ (or python tests/test_parsers.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bridge import adb as adbmod
from bridge import phone as phonemod

NOTIF_DUMP = """
  NotificationRecord(0x0a1b2c3d: pkg=com.whatsapp user=UserHandle{0} opPkg=com.whatsapp userId=0 uid=10321)
    uid=10321 userId=0
    Notification(channel=messages pri=0 contentView=null vibrate=null sound=null defaults=0x0 flags=0x10 color=0x00000000 vis=PRIVATE)
      extras={
        android.title=String (Amma)
        android.text=String (Call me when free)
        android.subText=null
      }
      when=1766000000000
  NotificationRecord(0x0b2c3d4e: pkg=com.android.systemui user=UserHandle{0} opPkg=com.android.systemui userId=0 uid=1000)
    Notification(channel=CHARGING pri=1 flags=0x2 color=0x00000000 vis=PRIVATE)
      extras={
        android.title=String (Charging)
        android.text=String (84% - 1 hr to full)
      }
      when=1766000001000
  NotificationRecord(0x0c3d4e5f: pkg=com.google.android.gm user=UserHandle{0} opPkg=com.google.android.gm userId=0 uid=10345)
    Notification(channel=email pri=0 flags=0x200 color=0x00000000 vis=PRIVATE)
      extras={
        android.title=String (1 new message)
        android.text=String (Digest)
      }
      when=1766000002000
  NotificationRecord(0x0d4e5f60: pkg=org.telegram.messenger user=UserHandle{0} opPkg=org.telegram.messenger userId=0 uid=10350)
    Notification(channel=default pri=0 flags=0x0 color=0x00000000 vis=PRIVATE)
      extras={
        android.title=String (Sriram)
        android.bigText=String (Sent the files, check once)
        android.text=null
      }
      when=1766000003000
"""

BATTERY_DUMP = """Current Battery Service state:
  AC powered: false
  USB powered: true
  status: 2
  health: 2
  present: true
  level: 84
  temperature: 301
"""

MEDIA_DUMP = """
  MediaSessionRecord{ id=12, package=com.spotify.music, uid=10360 }
    active=true
    metadata: size=128, description=Kun Faya Kun, A. R. Rahman, Rockstar, null
    state=PlaybackState {state=3(PLAYING), position=42000, buffered=0, speed=1.0, updated=123}
"""

IPV6_DUMP = """2: wlan0: <BROADCAST,MULTICAST,UP,LOWER_UP> mtu 1500 state UP qlen 3000
    inet6 2001:db8:1:2:3:4:5:6/64 scope global
    inet6 fe80::1a2b:3c4d:5e6f:7080/64 scope link
3: rmnet_data0: <UP> mtu 1500
    inet6 2001:db8:7:8:9:a:b:c/64 scope global
    inet6 fe80::abcd:ef01:2345:6789/64 scope link
"""


def test_notifications():
    notes = phonemod.parse_notifications(NOTIF_DUMP)
    assert len(notes) == 2
    assert notes[0]["pkg"] == "org.telegram.messenger"
    assert notes[0]["app"] == "Telegram"
    assert notes[0]["title"] == "Sriram"
    assert notes[0]["text"] == "Sent the files, check once"
    assert notes[1]["app"] == "WhatsApp"
    assert notes[1]["text"] == "Call me when free"
    assert notes[1]["when"] == 1766000000000


def test_samsung_name_flags():
    dump = """
    NotificationRecord(0x1: pkg=android user=UserHandle{-1} id=62 importance=4)
      Notification(channel=DEVELOPER_IMPORTANT flags=ONGOING_EVENT|CAN_COLORIZE)
        extras={
          android.title=String (Wireless debugging connected)
          android.text=String (Tap to turn off)
        }
        when=0/0
    NotificationRecord(0x2: pkg=com.whatsapp user=UserHandle{0} id=1 importance=3)
      Notification(channel=messages flags=ONLY_ALERT_ONCE|AUTO_CANCEL)
        extras={
          android.title=String (Amma)
          android.text=String (Hi)
        }
        when=1797605219456/1797605219456
"""
    notes = phonemod.parse_notifications(dump)
    assert len(notes) == 1 and notes[0]["app"] == "WhatsApp" and notes[0]["when"] == 1797605219456


def test_battery():
    b = phonemod.parse_battery(BATTERY_DUMP)
    assert b == {"level": 84, "charging": True}


def test_media():
    m = phonemod.parse_media(MEDIA_DUMP)
    assert m["title"] == "Kun Faya Kun"
    assert m["artist"] == "A. R. Rahman"
    assert m["playing"] is True


def test_clip_line():
    assert phonemod.parse_clip_line("CLIP -") == ("clip", None)
    assert phonemod.parse_clip_line("CLIP " + phonemod.clip_b64("hello\nworld")) == ("clip", "hello\nworld")
    assert phonemod.parse_clip_line("READY") == ("READY", "")
    assert phonemod.parse_clip_line("PONG") == ("PONG", "")


def test_devices_and_mdns():
    assert adbmod.parse_devices("List of devices attached\nR58M123\tdevice\n192.168.1.5:5555\tdevice\n") == \
        ["R58M123", "192.168.1.5:5555"]
    mdns = "List of discovered mdns services\nadb-R58M123-abc\t_adb-tls-connect._tcp\t192.168.1.5:37123\n"
    assert adbmod.parse_mdns(mdns) == ["192.168.1.5:37123"]


def test_choose_skips_tv():
    det = adbmod.parse_devices_detailed(
        "List of devices attached\n"
        "192.168.1.50:5555 device product:tvbox model:LivingRoomTV device:tvbox\n"
        "192.168.1.5:46783 device product:pixel model:Pixel_9 device:pixel\n")
    a = adbmod.Adb()
    a.address = ""
    a.phone_model = ""  # ignore any local config
    assert a._choose(det) == ("192.168.1.5:46783", "network")


def test_known_model_matches_underscore_form():
    # getprop ro.product.model uses hyphens, `adb devices -l` uses underscores
    det = adbmod.parse_devices_detailed(
        "List of devices attached\n"
        "192.168.1.5:5555 device product:m14xnnxx model:SM_M146B device:m14x\n")
    a = adbmod.Adb()
    a.address = ""
    a.phone_model = "SM-M146B"
    assert a._choose(det) == ("192.168.1.5:5555", "network")


def test_ipv6_and_endpoint():
    ips = adbmod.parse_ipv6(IPV6_DUMP)
    assert ips == ["2001:db8:1:2:3:4:5:6", "2001:db8:7:8:9:a:b:c"]
    assert adbmod.format_endpoint(ips[0], 5555) == f"[{ips[0]}]:5555"
    assert adbmod.format_endpoint("192.168.1.5", 5555) == "192.168.1.5:5555"




def test_sms_parse_and_threads():
    from bridge import sms
    dump = (
        "Row: 0 _id=3273, thread_id=552, address=+919876543210, date=1797606881595, hex(body)=6869, type=1, read=0\n"
        "Row: 1 _id=3269, thread_id=398, address=VM-HDFCBK-T, date=1797600139688, hex(body)="
        + "Sent Rs.123.00\nFrom HDFC Bank".encode().hex() + ", type=1, read=1\n"
        "Row: 2 _id=3268, thread_id=552, address=+919876543210, date=1797600000000, hex(body)="
        + "ok".encode().hex() + ", type=2, read=1\n"
    )
    msgs = sms.parse_rows(dump)
    assert len(msgs) == 3
    assert msgs[0]["body"] == "hi" and msgs[0]["thread_id"] == 552 and msgs[0]["type"] == 1
    assert msgs[1]["body"] == "Sent Rs.123.00\nFrom HDFC Bank"
    contacts = {"9876543210": "Asha"}
    threads = sms.build_threads(msgs, contacts)
    assert [t["thread_id"] for t in threads] == [552, 398]
    assert threads[0]["name"] == "Asha" and threads[0]["count"] == 2 and threads[0]["unread"] == 1
    assert sms.pretty_number("+919876543210") == "+91 98765 43210"


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
