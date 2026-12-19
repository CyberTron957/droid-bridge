"""Bluetooth transport: bridges a local TCP port to the phone over Bluetooth RFCOMM.

The helper app on the phone listens on an RFCOMM service ("Droid Bridge") and forwards it to
adbd on 127.0.0.1:5555 (after `adb tcpip 5555`). This module opens that RFCOMM channel from the
Mac and exposes it as 127.0.0.1:<port>, so `adb connect 127.0.0.1:<port>` works over Bluetooth
with no Wi-Fi or shared network at all.

Run standalone for a quick test:  python -m bridge.bt
"""

import socket
import threading
import time
import os
import uuid

from . import adb as adbmod

DEBUG = bool(os.environ.get("DROID_BRIDGE_DEBUG"))

LOCAL_PORT = 15555
SERVICE_UUID = uuid.UUID("6d726f69-642d-6272-6964-676500000001")
SERVICE_NAME = "Droid Bridge"


_delegate_cls = None


def _delegate_class():
    global _delegate_cls
    if _delegate_cls is None:
        from Foundation import NSObject

        class BtDelegate(NSObject):
            def rfcommChannelData_data_length_(self, ch, data, length):
                try:
                    self.on_data(bytes(data[:length]))
                except Exception:
                    pass

            def rfcommChannelClosed_(self, ch):
                try:
                    self.on_closed()
                except Exception:
                    pass

            def rfcommChannelOpenComplete_status_(self, ch, status):
                pass

        _delegate_cls = BtDelegate
    return _delegate_cls


def _make_delegate(on_data, on_closed):
    d = _delegate_class().alloc().init()
    d.on_data = on_data
    d.on_closed = on_closed
    return d


def _candidate_devices(name_hint: str = ""):
    """Paired Bluetooth devices, most likely phone first: saved address, saved/hinted name, rest."""
    import IOBluetooth
    cfg = adbmod.load_config()
    devs = [d for d in IOBluetooth.IOBluetoothDevice.pairedDevices() if d.getName()]
    ordered = []
    addr = cfg.get("bt_address", "").replace("-", ":").lower()
    if addr:
        ordered += [d for d in devs if (d.getAddressString() or "").lower() == addr]
    for hint in (name_hint, cfg.get("bt_name", "")):
        if hint:
            ordered += [d for d in devs if hint.lower() in d.getName().lower() and d not in ordered]
    ordered += [d for d in devs if d not in ordered]
    return ordered


def _channel_from_record(rec) -> int:
    attrs = rec.getAttributes() or {}
    # key 4: protocol descriptor list -> { { uuid32(00 00 01 00), uint32(N) }, ... }
    import re
    s = str(attrs.get(4, ""))
    m = re.findall(r"uint32\((\d+)\)", s)
    if len(m) >= 2:
        return int(m[1])
    return 0


def find_channel(dev, name_hint: str = "") -> int:
    """RFCOMM channel of the helper's service: SDP lookup, then saved channel, then a scan."""
    import IOBluetooth
    from Foundation import NSRunLoop, NSDate

    def spin(sec):
        NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(sec))

    try:
        dev.performSDPQuery_(None)
        spin(1.5)
    except Exception:
        pass
    for s in (dev.getServices() or []):
        nm = (s.getServiceName() or "")
        attrs = str(s.getAttributes() or {})
        if nm == SERVICE_NAME or "6d 72 6f 69" in attrs:
            cid = _channel_from_record(s)
            if cid:
                return cid
    # SDP on macOS sometimes doesn't list a newly registered record; ask for the UUID directly
    try:
        u = IOBluetooth.IOBluetoothSDPUUID.uuidWithBytes_length_(SERVICE_UUID.bytes, 16)
        rec = dev.getServiceRecordForUUID_(u)
        if rec:
            cid = _channel_from_record(rec)
            if cid:
                return cid
    except Exception:
        pass
    cfg = adbmod.load_config()
    if cfg.get("bt_channel"):
        return int(cfg["bt_channel"])
    return 0


class BtBridge:
    def __init__(self, local_port: int = LOCAL_PORT, name_hint: str = ""):
        self.local_port = local_port
        self.name_hint = name_hint
        self.stop_flag = False
        self.connected = False
        self.error = ""
        self.device_name = ""
        self.channel = None
        self._srv = None
        self._thread = None
        self._client = None
        self._client_lock = threading.Lock()
        self._closed = False

    def run_forever(self):
        """Run the bridge on the calling thread (must be the main thread: IOBluetooth delivers
        its callbacks on the main run loop)."""
        self._run()

    def stop(self):
        self.stop_flag = True

    def _on_data(self, data: bytes):
        if DEBUG:
            print(f"DBG bt->client {len(data)} bytes client={'yes' if self._client else 'no'}", flush=True)
        with self._client_lock:
            c = self._client
            if c is None:
                return
            try:
                c.sendall(data)
            except Exception:
                pass

    def _on_closed(self):
        self._closed = True
        if DEBUG:
            print("DBG channel closed callback", flush=True)

    def _open_channel(self):
        from Foundation import NSRunLoop, NSDate
        devices = _candidate_devices(self.name_hint)
        if not devices:
            raise RuntimeError("no paired Bluetooth device (pair the phone with the Mac first)")
        last_err = None
        for dev in devices:
            try:
                ch, cid = self._open_on_device(dev, NSRunLoop, NSDate)
                if ch is not None:
                    cfg = adbmod.load_config()
                    cfg["bt_address"] = dev.getAddressString()
                    cfg["bt_name"] = dev.getName() or ""
                    cfg["bt_channel"] = cid
                    adbmod.save_config(cfg)
                    self.device_name = dev.getName() or ""
                    return ch
            except Exception as e:
                last_err = str(e)
        raise RuntimeError(f"could not open the helper's RFCOMM channel (last: {last_err})")

    def _open_on_device(self, dev, NSRunLoop, NSDate):
        cid = find_channel(dev)
        candidates = [cid] if cid else []
        candidates += [c for c in range(1, 31) if c not in candidates]
        for c in candidates:
            probe = {"buf": b"", "done": False, "closed": False}

            def on_data(d, probe=probe):
                if not probe["done"]:
                    probe["buf"] += d
                else:
                    self._on_data(d)

            def on_closed(probe=probe):
                if not probe["done"]:
                    probe["closed"] = True
                else:
                    self._on_closed()

            delegate = _make_delegate(on_data, on_closed)
            res = dev.openRFCOMMChannelSync_withChannelID_delegate_(None, c, delegate)
            status, ch = res if isinstance(res, tuple) else (res, None)
            if status != 0 or ch is None:
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.25))
                continue
            try:
                ch.writeSync_length_(b"PING\n", 5)
            except Exception:
                try:
                    ch.closeChannel()
                except Exception:
                    pass
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.3))
                continue
            deadline = time.time() + 0.7
            while time.time() < deadline and b"PONG" not in probe["buf"] and not probe["closed"]:
                NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.05))
            if b"PONG" in probe["buf"]:
                probe["done"] = True
                self._closed = False
                self._delegate = delegate  # the channel does not retain its delegate
                return ch, c
            try:
                ch.closeChannel()
            except Exception:
                pass
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.3))
        return None, 0

    def _run(self):
        while not self.stop_flag:
            try:
                ch = self._open_channel()
            except Exception as e:
                if str(e) != self.error:
                    print(f"{time.strftime('%H:%M:%S')} {e}", flush=True)
                self.error = str(e)
                self.connected = False
                time.sleep(3)
                continue
            self.error = ""
            self.connected = True
            self.channel = ch
            self._closed = False
            print(f"{time.strftime('%H:%M:%S')} bluetooth channel open ({self.device_name})", flush=True)
            try:
                self._serve(ch)
            except Exception as e:
                self.error = str(e)
            finally:
                self.connected = False
                print(f"{time.strftime('%H:%M:%S')} bluetooth channel closed", flush=True)
                try:
                    ch.closeChannel()
                except Exception:
                    pass
                self.channel = None
            time.sleep(1)

    def _serve(self, ch):
        from Foundation import NSRunLoop, NSDate
        if self._srv is None:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("127.0.0.1", self.local_port))
            s.listen(4)
            s.setblocking(False)
            self._srv = s
        while not self.stop_flag and not self._closed:
            NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(0.02))
            try:
                conn, _ = self._srv.accept()
            except BlockingIOError:
                conn = None
            except Exception:
                conn = None
            if conn is not None:
                conn.settimeout(0.5)
                with self._client_lock:
                    old, self._client = self._client, conn
                if old is not None:
                    try:
                        old.close()
                    except Exception:
                        pass
            with self._client_lock:
                c = self._client
            if c is None:
                continue
            try:
                data = c.recv(4096)
            except socket.timeout:
                continue
            except Exception:
                data = b""
            if not data:
                with self._client_lock:
                    if self._client is c:
                        self._client = None
                try:
                    c.close()
                except Exception:
                    pass
                continue
            for i in range(0, len(data), 900):
                chunk = data[i:i + 900]
                r = ch.writeSync_length_(chunk, len(chunk))
                if DEBUG:
                    print(f"DBG client->bt {len(chunk)} bytes rc={r}", flush=True)
                if r != 0:
                    self._closed = True
                    break


if __name__ == "__main__":
    import sys
    port = LOCAL_PORT
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    b = BtBridge(local_port=port)
    print(f"Bluetooth bridge on 127.0.0.1:{b.local_port} — run: adb connect 127.0.0.1:{b.local_port}", flush=True)
    b.run_forever()
