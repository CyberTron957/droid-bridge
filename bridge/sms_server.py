"""Local web viewer for the phone's SMS: serves web/sms.html and a small JSON API on 127.0.0.1.

Run standalone:  python -m bridge.sms_server [--port 8766] [--open]
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import adb as adbmod
from . import sms as smsmod

WEB = Path(__file__).resolve().parent.parent / "web" / "sms.html"
DEFAULT_PORT = 8766

_lock = threading.Lock()
_adb: adbmod.Adb | None = None
_contacts: dict = {}
_contacts_at = 0.0
_threads_cache = {"at": 0.0, "data": None}


def _get_adb() -> adbmod.Adb:
    global _adb
    if _adb is None:
        _adb = adbmod.Adb()
    return _adb


def _contacts_cached(adb) -> dict:
    global _contacts, _contacts_at
    if time.time() - _contacts_at > 600 or not _contacts:
        _contacts = smsmod.fetch_contacts(adb)
        _contacts_at = time.time()
    return _contacts


DEFAULT_LIMIT = 5


def api_threads(limit: int = DEFAULT_LIMIT) -> dict:
    """Top conversations (newest first). limit=0 returns all of them."""
    with _lock:
        if _threads_cache["data"] is None or time.time() - _threads_cache["at"] >= 5:
            adb = _get_adb()
            if not adb.ensure(wait=2):
                raise ConnectionError("Phone not connected")
            try:
                contacts = _contacts_cached(adb)
                msgs = smsmod.fetch_messages(adb, since_ms=smsmod.now_ms() - 180 * 86400_000)
            finally:
                adbmod.release(adb)
            threads = smsmod.build_threads(msgs, contacts)
            for t in threads:
                t["display"] = t["name"] or smsmod.pretty_number(t["address"])
            data = {"threads": threads, "fetched_at": smsmod.now_ms()}
            _threads_cache.update(at=time.time(), data=data)
        all_threads = _threads_cache["data"]["threads"]
        out = all_threads if limit <= 0 else all_threads[:limit]
        return {"threads": out, "total_threads": len(all_threads),
                "fetched_at": _threads_cache["data"]["fetched_at"]}


def api_messages(thread_id: int, limit: int = DEFAULT_LIMIT) -> dict:
    """Messages in a conversation, oldest first. By default only the latest `limit`; limit=0 = all."""
    with _lock:
        adb = _get_adb()
        if not adb.ensure(wait=2):
            raise ConnectionError("Phone not connected")
        try:
            contacts = _contacts_cached(adb)
            msgs = smsmod.fetch_messages(adb, thread_id=thread_id)
        finally:
            adbmod.release(adb)
        total = len(msgs)
        if limit > 0:
            msgs = msgs[:limit]  # fetch is date DESC, so the first rows are the newest
        msgs.reverse()  # oldest first for display
        name = smsmod.contact_name(msgs[0]["address"], contacts) if msgs else ""
        return {"thread_id": thread_id, "messages": msgs, "total": total, "name": name,
                "address": smsmod.pretty_number(msgs[0]["address"]) if msgs else ""}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path in ("/", "/index.html"):
                self._send(200, WEB.read_bytes(), "text/html; charset=utf-8")
            elif u.path == "/api/threads":
                q = parse_qs(u.query)
                limit = int(q.get("limit", [str(DEFAULT_LIMIT)])[0])
                self._json(api_threads(limit))
            elif u.path == "/api/messages":
                q = parse_qs(u.query)
                tid = int(q.get("thread_id", ["0"])[0])
                limit = int(q.get("limit", [str(DEFAULT_LIMIT)])[0])
                self._json(api_messages(tid, limit))
            else:
                self._json({"error": "not found"}, 404)
        except ConnectionError as e:
            self._json({"error": str(e)}, 503)
        except Exception as e:
            self._json({"error": f"{type(e).__name__}: {e}"}, 500)


def serve(port: int = DEFAULT_PORT):
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    srv.daemon_threads = True
    return srv


def start_in_background(port: int = DEFAULT_PORT):
    """Start the viewer once (idempotent per process). Returns the port."""
    if getattr(start_in_background, "_srv", None) is not None:
        return port
    try:
        srv = serve(port)
    except OSError:
        return port  # already running (e.g. started standalone)
    threading.Thread(target=srv.serve_forever, daemon=True, name="sms-server").start()
    start_in_background._srv = srv
    return port


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=DEFAULT_PORT)
    ap.add_argument("--open", action="store_true")
    a = ap.parse_args()
    srv = serve(a.port)
    url = f"http://127.0.0.1:{a.port}/"
    print(f"SMS viewer on {url}  (Ctrl+C to stop)")
    if a.open:
        import subprocess
        subprocess.Popen(["open", url])
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
