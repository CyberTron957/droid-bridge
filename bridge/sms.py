"""Read SMS from the phone over adb (content://sms) and resolve contact names.

Bodies are fetched as hex() so multi-line messages survive the `content query` text output.
"""

import re
import time

PROJECTION = "_id:thread_id:address:date:hex(body):type:read"

# content://sms type values
TYPE_INBOX, TYPE_SENT, TYPE_DRAFT, TYPE_OUTBOX, TYPE_FAILED, TYPE_QUEUED = 1, 2, 3, 4, 5, 6


def _parse_row(line: str) -> dict:
    """Parse one `Row: N key=value, key=value...` line from `content query`."""
    body = line.split("Row: ", 1)[1]
    body = body.split(" ", 1)[1] if " " in body else body
    keys = list(re.finditer(r"(?:^|, )([A-Za-z_][A-Za-z0-9_]*(?:\(body\))?)=", body))
    out = {}
    for i, m in enumerate(keys):
        start = m.end()
        end = keys[i + 1].start() if i + 1 < len(keys) else len(body)
        key = m.group(1).rstrip("=")
        out[key] = body[start:end].strip().rstrip(",").strip()
    return out


def parse_rows(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines():
        if not line.startswith("Row: "):
            continue
        r = _parse_row(line)
        try:
            hex_body = r.get("hex(body)", "")
            msg_body = bytes.fromhex(hex_body).decode("utf-8", errors="replace") if hex_body else ""
        except ValueError:
            msg_body = ""
        rows.append({
            "id": int(r.get("_id", 0) or 0),
            "thread_id": int(r.get("thread_id", 0) or 0),
            "address": r.get("address", ""),
            "date": int(r.get("date", 0) or 0),
            "body": msg_body,
            "type": int(r.get("type", 0) or 0),
            "read": r.get("read", "1") == "1",
        })
    return rows


def fetch_messages(adb, since_ms: int | None = None, thread_id: int | None = None) -> list[dict]:
    cmd = f"content query --uri content://sms --projection '{PROJECTION}'"
    where = []
    if since_ms:
        where.append(f"date > {int(since_ms)}")
    if thread_id is not None:
        where.append(f"thread_id = {int(thread_id)}")
    if where:
        cmd += " --where \"" + " AND ".join(where) + "\""
    cmd += " --sort 'date DESC'"
    return parse_rows(adb.shell(cmd, timeout=30))


def fetch_contacts(adb) -> dict:
    """{'last10digits': 'Name'} from the phone's contacts."""
    try:
        out = adb.shell("content query --uri content://com.android.contacts/data "
                        "--projection display_name:data1 "
                        "--where \"mimetype='vnd.android.cursor.item/phone_v2'\"", timeout=20)
    except Exception:
        return {}
    contacts = {}
    for line in out.splitlines():
        if not line.startswith("Row: "):
            continue
        r = _parse_row(line)
        name = r.get("display_name", "").strip()
        digits = re.sub(r"\D", "", r.get("data1", ""))
        if name and len(digits) >= 7:
            contacts[digits[-10:]] = name
    return contacts


def contact_name(address: str, contacts: dict) -> str:
    digits = re.sub(r"\D", "", address or "")
    if len(digits) >= 10:
        return contacts.get(digits[-10:], "")
    return ""


def pretty_number(address: str) -> str:
    a = address or ""
    if re.fullmatch(r"\+91\d{10}", a):
        return f"+91 {a[3:8]} {a[8:]}"
    return a


def build_threads(messages: list[dict], contacts: dict) -> list[dict]:
    """Collapse a date-desc list of messages into thread summaries (newest first)."""
    threads: dict[int, dict] = {}
    for m in messages:
        tid = m["thread_id"]
        t = threads.get(tid)
        if t is None:
            t = threads[tid] = {
                "thread_id": tid,
                "address": m["address"],
                "name": contact_name(m["address"], contacts),
                "last_body": m["body"],
                "last_date": m["date"],
                "last_type": m["type"],
                "count": 0,
                "unread": 0,
            }
        t["count"] += 1
        if m["type"] == TYPE_INBOX and not m["read"]:
            t["unread"] += 1
    out = list(threads.values())
    out.sort(key=lambda t: t["last_date"], reverse=True)
    return out


def now_ms() -> int:
    return int(time.time() * 1000)
