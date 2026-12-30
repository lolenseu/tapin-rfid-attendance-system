"""
Turso (libsql) storage layer for Tapin RFID Attendance System.
Replaces mongodb_storage.py.

Designed for Vercel Python serverless (@vercel/python) using libsql-client
to connect to Turso remote database via HTTP.

Tables map 1:1 to the logical MongoDB collections / JSON files:

    employees         -> employees table
    attendance        -> attendance table
    work_status       -> work_status table
    daily_stats       -> daily_stats table
    calendar_events   -> calendar_events table
    scans             -> scans table
    scan_events       -> scan_events table
    activities        -> activities table
    notifications     -> notifications table
    employee_settings -> employee_settings table
    system_settings   -> system_settings table
    scan_sessions     -> scan_sessions table
    profiles          -> profiles table

JSON arrays/objects are stored as TEXT columns (json.dumps/json.loads).

Requirements:
    pip install libsql-client

Environment variables (never hardcode):
    TURSO_DATABASE_URL  - e.g. libsql://db-name.turso.io
    TURSO_AUTH_TOKEN    - Turso authentication token
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import date, datetime
from typing import Any, Dict, List, Optional

try:
    from libsql_client.http import HttpClient
    LIBSQL_AVAILABLE = True
except ImportError:  # pragma: no cover
    LIBSQL_AVAILABLE = False


# ---------------------------------------------------------------------------
# Connection configuration
# ---------------------------------------------------------------------------

TURSO_DATABASE_URL = os.getenv("TURSO_DATABASE_URL")
TURSO_AUTH_TOKEN = os.getenv("TURSO_AUTH_TOKEN")

_client = None


class _SyncHttpClient:
    """Sync wrapper around async HttpClient so existing code keeps using
    client.execute(stmt, args) synchronously while connecting over HTTPS
    instead of WebSocket (libsql:///wss:// is rejected with 400 from local
    networks on some Turso instances)."""
    def __init__(self, url: str, auth_token: Optional[str]):
        self._url = url.replace("libsql://", "https://")
        self._auth_token = auth_token
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client: Optional[HttpClient] = None

    def _get_client(self) -> HttpClient:
        if self._client is None:
            self._loop = asyncio.new_event_loop()

            async def _create() -> HttpClient:
                return HttpClient(url=self._url, auth_token=self._auth_token)

            self._client = self._loop.run_until_complete(_create())
        return self._client

    def execute(self, stmt, args=None):
        client = self._get_client()  # initializes self._client
        # Create a fresh event loop for each call to avoid
        # "This event loop is already running" under Flask/async contexts.
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(client.execute(stmt, args or []))
        finally:
            loop.close()

    def close(self):
        if self._client is not None and self._loop is not None:
            self._loop.run_until_complete(self._client.close())
            self._client = None


def get_client():
    """Return a Turso/libsql sync client (lazy, reused across invocations).

    Uses HttpClient over HTTPS instead of create_client_sync over WebSocket
    because libsql:// (wss://) connections fail with HTTP 400 from local
    networks on some Turso instances.
    """
    global _client
    if _client is None:
        if not LIBSQL_AVAILABLE:
            raise ValueError(
                "libsql-client is not installed. Run: pip install libsql-client"
            )
        if not TURSO_DATABASE_URL:
            raise ValueError(
                "TURSO_DATABASE_URL environment variable is not set. "
                "Set it in your Vercel project settings (or .env locally)."
            )
        _client = _SyncHttpClient(
            url=TURSO_DATABASE_URL,
            auth_token=TURSO_AUTH_TOKEN,
        )
        _init_tables(_client)
    return _client


def get_db():
    """Return the database client."""
    return get_client()


def close_db():
    """Close the client (mostly for tests / cleanup)."""
    global _client
    if _client is not None:
        _client.close()
    _client = None


# ---------------------------------------------------------------------------
# Schema initialization
# ---------------------------------------------------------------------------

def _init_tables(client=None):
    """Create all tables if they don't exist. Safe to run on every cold start."""
    if client is None:
        client = get_client()

    statements = [
        """
        CREATE TABLE IF NOT EXISTS employees (
            uid TEXT PRIMARY KEY,
            rfid TEXT UNIQUE,
            employeeid TEXT,
            lastname TEXT,
            firstname TEXT,
            address TEXT,
            bdate TEXT,
            cpnumber TEXT,
            email TEXT,
            username TEXT,
            password_hash TEXT,
            role TEXT,
            department TEXT,
            position TEXT,
            employment_type TEXT,
            functional_role TEXT,
            gender TEXT,
            image TEXT,
            timestamp_creation TEXT,
            timestamp_modified TEXT,
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS attendance (
            uid TEXT,
            month TEXT,
            month_display TEXT,
            total_hours TEXT DEFAULT '0.00',
            total_ut TEXT DEFAULT '0.00',
            total_ot TEXT DEFAULT '0.00',
            dtr TEXT DEFAULT '{}',
            created_at TEXT,
            updated_at TEXT,
            PRIMARY KEY (uid, month)
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS work_status (
            rfid TEXT PRIMARY KEY,
            requests TEXT DEFAULT '[]',
            approved TEXT DEFAULT '[]',
            rejected TEXT DEFAULT '[]',
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS daily_stats (
            date TEXT PRIMARY KEY,
            present_uids TEXT DEFAULT '[]',
            rfid_present_uids TEXT DEFAULT '[]',
            present_count INTEGER DEFAULT 0,
            scan_count INTEGER DEFAULT 0,
            rfid_scan_count INTEGER DEFAULT 0,
            face_scan_count INTEGER DEFAULT 0,
            last_updated TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS calendar_events (
            date TEXT PRIMARY KEY,
            events TEXT DEFAULT '[]',
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS scans (
            id TEXT PRIMARY KEY,
            rfid TEXT,
            scanned_at TEXT,
            scanned_on TEXT,
            scan_type TEXT DEFAULT 'unknown',
            found INTEGER DEFAULT 0,
            user_id TEXT,
            source TEXT DEFAULT 'rfid',
            timestamp TEXT,
            employee TEXT DEFAULT '{}'
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS scan_events (
            id TEXT PRIMARY KEY,
            rfid TEXT,
            scanned_at TEXT,
            scanned_on TEXT,
            scan_type TEXT DEFAULT 'unknown',
            found INTEGER DEFAULT 0,
            user_id TEXT,
            source TEXT DEFAULT 'rfid',
            timestamp TEXT,
            employee TEXT DEFAULT '{}'
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS activities (
            id TEXT PRIMARY KEY,
            action TEXT DEFAULT '',
            details TEXT DEFAULT '',
            type TEXT DEFAULT 'system',
            user_name TEXT,
            user_uid TEXT,
            created_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS notifications (
            rfid TEXT PRIMARY KEY,
            notifications TEXT DEFAULT '[]',
            uid TEXT,
            fullname TEXT,
            role TEXT,
            created_at TEXT,
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS employee_settings (
            rfid TEXT PRIMARY KEY,
            settings TEXT DEFAULT '{}',
            uid TEXT,
            fullname TEXT,
            role TEXT,
            created_at TEXT,
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS system_settings (
            setting_key TEXT PRIMARY KEY,
            setting_val TEXT DEFAULT ''
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS scan_sessions (
            rfid TEXT PRIMARY KEY,
            last_scan_time TEXT,
            last_scan_type TEXT,
            updated_at TEXT
        )
        """,
        """
        CREATE TABLE IF NOT EXISTS profiles (
            rfid TEXT PRIMARY KEY,
            image_path TEXT,
            content_type TEXT DEFAULT 'image/jpeg',
            updated_at TEXT
        )
        """,
    ]

    for stmt in statements:
        client.execute(stmt)

    index_statements = [
        "CREATE INDEX IF NOT EXISTS idx_employees_rfid ON employees(rfid)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_uid ON attendance(uid)",
        "CREATE INDEX IF NOT EXISTS idx_attendance_month ON attendance(month)",
        "CREATE INDEX IF NOT EXISTS idx_scans_rfid_scanned_at ON scans(rfid, scanned_at)",
        "CREATE INDEX IF NOT EXISTS idx_scan_events_rfid_scanned_at ON scan_events(rfid, scanned_at)",
        "CREATE INDEX IF NOT EXISTS idx_activities_created_at ON activities(created_at)",
        "CREATE INDEX IF NOT EXISTS idx_notifications_rfid ON notifications(rfid)",
    ]

    for stmt in index_statements:
        client.execute(stmt)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now().isoformat()


def _today_str() -> str:
    return date.today().strftime("%Y-%m-%d")


def _month_key() -> str:
    return date.today().strftime("%Y-%m")


def _rows_to_dicts(result) -> List[Dict[str, Any]]:
    """Convert libsql-client result rows to list of dicts."""
    rows: List[Dict[str, Any]] = []
    result_rows = getattr(result, "rows", None)
    if result_rows is None:
        return rows

    columns = getattr(result, "columns", None)
    if columns is None:
        if result_rows:
            first = result_rows[0]
            if isinstance(first, dict):
                columns = list(first.keys())
            elif hasattr(first, "_fields"):
                columns = list(first._fields)
            else:
                try:
                    columns = [f"col_{i}" for i in range(len(first))]
                except Exception:
                    return rows
        else:
            return rows

    for row in result_rows:
        row_dict: Dict[str, Any] = {}
        for i, col in enumerate(columns):
            col_name = str(col)
            try:
                if isinstance(row, dict):
                    val = row.get(col_name)
                elif hasattr(row, "__getitem__"):
                    val = row[i]
                elif hasattr(row, col_name):
                    val = getattr(row, col_name)
                else:
                    val = None
            except Exception:
                val = None
            # Parse JSON strings back to objects for JSON columns
            if isinstance(val, str) and col_name in (
                "dtr", "present_uids", "rfid_present_uids",
                "requests", "approved", "rejected", "events",
                "notifications", "settings", "employee",
            ):
                try:
                    val = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    pass
            row_dict[col_name] = val
        rows.append(row_dict)

    return rows


def _row_to_dict(result) -> Optional[Dict[str, Any]]:
    """Convert a single row to a dict."""
    rows = _rows_to_dicts(result)
    return rows[0] if rows else None


def _serialize_doc(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Ensure doc is JSON-serializable (no special types)."""
    if doc is None:
        return None
    doc = dict(doc)
    doc.pop("rowid", None)
    return doc


# ---------------------------------------------------------------------------
# EMPLOYEES
# ---------------------------------------------------------------------------

def load_employee_database() -> Dict[str, Dict[str, Any]]:
    """Load all employees into a dict keyed by RFID (uppercase)."""
    client = get_client()
    result = client.execute("SELECT * FROM employees", [])
    result_dict: Dict[str, Dict[str, Any]] = {}
    for doc in _rows_to_dicts(result):
        rfid = (doc.get("rfid") or "").strip().upper()
        if rfid:
            result_dict[rfid] = _serialize_doc(doc)
    return result_dict


def get_employee_by_rfid(rfid: str) -> Optional[Dict[str, Any]]:
    client = get_client()
    rfid = (rfid or "").strip().upper()
    result = client.execute(
        "SELECT * FROM employees WHERE rfid = ?", [rfid]
    )
    return _serialize_doc(_row_to_dict(result))


def get_employee_by_uid(uid: str) -> Optional[Dict[str, Any]]:
    client = get_client()
    uid = str(uid).zfill(3)
    result = client.execute(
        "SELECT * FROM employees WHERE uid = ?", [uid]
    )
    return _serialize_doc(_row_to_dict(result))


def delete_employee(rfid: str) -> bool:
    """Delete an employee record by RFID. Returns True if deleted."""
    client = get_client()
    rfid = (rfid or "").strip().upper()
    result = client.execute(
        "DELETE FROM employees WHERE rfid = ?", [rfid]
    )
    # libsql-client doesn't return rowcount directly; check if record existed
    existing = client.execute(
        "SELECT * FROM employees WHERE rfid = ?", [rfid]
    )
    return _row_to_dict(existing) is None


def upsert_employee(employee: Dict[str, Any]) -> str:
    """Insert or update a single employee record. Returns the uid."""
    client = get_client()
    rfid = (employee.get("rfid") or "").strip().upper()
    uid = str(employee.get("uid", "")).zfill(3)
    doc = dict(employee)
    doc["rfid"] = rfid
    doc["uid"] = uid
    doc["updated_at"] = _now_iso()

    # Ensure uid column exists
    doc.setdefault("uid", uid)

    client.execute(
        """
        INSERT OR REPLACE INTO employees
        (uid, rfid, employeeid, lastname, firstname, address, bdate, cpnumber,
         email, username, password_hash, role, department, position,
         employment_type, functional_role, gender, image,
         timestamp_creation, timestamp_modified, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            doc.get("uid"),
            doc.get("rfid"),
            doc.get("employeeid"),
            doc.get("lastname"),
            doc.get("firstname"),
            doc.get("address"),
            doc.get("bdate"),
            doc.get("cpnumber"),
            doc.get("email"),
            doc.get("username"),
            doc.get("password_hash"),
            doc.get("role"),
            doc.get("department"),
            doc.get("position"),
            doc.get("employment_type"),
            doc.get("functional_role"),
            doc.get("gender"),
            doc.get("image"),
            doc.get("timestamp_creation"),
            doc.get("timestamp_modified"),
            doc.get("updated_at"),
        ],
    )
    return uid


# ---------------------------------------------------------------------------
# ATTENDANCE
# ---------------------------------------------------------------------------

def load_attendance_data() -> Dict[str, Any]:
    """Return all attendance records."""
    client = get_client()
    result = client.execute("SELECT * FROM attendance", [])
    return {"records": [_serialize_doc(r) for r in _rows_to_dicts(result)]}


def save_attendance_data(records: Optional[List[Dict[str, Any]]] = None):
    """Bulk-persist attendance records to Turso."""
    client = get_client()
    if records is None:
        existing = client.execute("SELECT * FROM attendance", [])
        records = _rows_to_dicts(existing)
    for rec in records:
        doc = dict(rec)
        doc["uid"] = str(doc.get("uid", "")).zfill(3)
        doc["month"] = doc.get("month", "")
        doc["updated_at"] = _now_iso()
        doc.pop("_id", None)
        client.execute(
            """
            INSERT OR REPLACE INTO attendance
            (uid, month, month_display, total_hours, total_ut, total_ot,
             dtr, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                doc.get("uid"),
                doc.get("month"),
                doc.get("month_display"),
                doc.get("total_hours", "0.00"),
                doc.get("total_ut", "0.00"),
                doc.get("total_ot", "0.00"),
                json.dumps(doc.get("dtr", {})),
                doc.get("created_at", _now_iso()),
                doc.get("updated_at"),
            ],
        )


def get_attendance_record(employee: Dict[str, Any], scan_date: datetime) -> Dict[str, Any]:
    """Get or create the attendance record for an employee and month."""
    client = get_client()
    uid = str(employee.get("uid", "")).zfill(3)
    month = scan_date.strftime("%Y-%m")
    month_display = scan_date.strftime("%B %Y")

    result = client.execute(
        "SELECT * FROM attendance WHERE uid = ? AND month = ?", [uid, month]
    )
    doc = _row_to_dict(result)
    if doc:
        return _serialize_doc(doc)

    new_record = {
        "uid": uid,
        "month": month,
        "month_display": month_display,
        "total_hours": "0.00",
        "total_ut": "0.00",
        "total_ot": "0.00",
        "dtr": {},
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }
    client.execute(
        """
        INSERT INTO attendance
        (uid, month, month_display, total_hours, total_ut, total_ot,
         dtr, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            new_record["uid"],
            new_record["month"],
            new_record["month_display"],
            new_record["total_hours"],
            new_record["total_ut"],
            new_record["total_ot"],
            json.dumps(new_record["dtr"]),
            new_record["created_at"],
            new_record["updated_at"],
        ],
    )
    return _serialize_doc(new_record)


def update_attendance_record(uid: str, month: str, record: Dict[str, Any]):
    """Upsert a full attendance record."""
    client = get_client()
    doc = dict(record)
    doc["uid"] = str(uid).zfill(3)
    doc["month"] = month
    doc["updated_at"] = _now_iso()
    client.execute(
        """
        INSERT OR REPLACE INTO attendance
        (uid, month, month_display, total_hours, total_ut, total_ot,
         dtr, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            doc.get("uid"),
            doc.get("month"),
            doc.get("month_display", ""),
            doc.get("total_hours", "0.00"),
            doc.get("total_ut", "0.00"),
            doc.get("total_ot", "0.00"),
            json.dumps(doc.get("dtr", {})),
            doc.get("created_at", _now_iso()),
            doc.get("updated_at"),
        ],
    )


# ---------------------------------------------------------------------------
# DAILY STATS
# ---------------------------------------------------------------------------

def load_daily_stats(date_str: Optional[str] = None) -> Dict[str, Any]:
    target = date_str or _today_str()
    client = get_client()
    result = client.execute(
        "SELECT * FROM daily_stats WHERE date = ?", [target]
    )
    doc = _row_to_dict(result)
    if doc:
        return _serialize_doc(doc)
    return {
        "date": target,
        "present_uids": [],
        "rfid_present_uids": [],
        "present_count": 0,
        "scan_count": 0,
        "rfid_scan_count": 0,
        "face_scan_count": 0,
        "last_updated": _now_iso(),
    }


def save_daily_stats(stats: Dict[str, Any]):
    client = get_client()
    doc = dict(stats)
    doc["date"] = doc.get("date") or _today_str()
    doc["updated_at"] = _now_iso()
    client.execute(
        """
        INSERT OR REPLACE INTO daily_stats
        (date, present_uids, rfid_present_uids, present_count, scan_count,
         rfid_scan_count, face_scan_count, last_updated)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            doc.get("date"),
            json.dumps(doc.get("present_uids", [])),
            json.dumps(doc.get("rfid_present_uids", [])),
            doc.get("present_count", 0),
            doc.get("scan_count", 0),
            doc.get("rfid_scan_count", 0),
            doc.get("face_scan_count", 0),
            doc.get("updated_at"),
        ],
    )


def record_daily_scan(uid=None, source="rfid", count_scan=True, mark_rfid_present=False):
    client = get_client()
    today = _today_str()
    updates: Dict[str, Any] = {"last_updated": _now_iso()}

    if count_scan:
        updates["scan_count"] = 1
        if source == "rfid":
            updates["rfid_scan_count"] = 1
        elif source == "face":
            updates["face_scan_count"] = 1

    inc_ops = {k: v for k, v in updates.items() if k in ("scan_count", "rfid_scan_count", "face_scan_count")}
    set_ops = {k: v for k, v in updates.items() if k not in ("scan_count", "rfid_scan_count", "face_scan_count")}

    # Get current doc
    current = load_daily_stats(today)

    if inc_ops:
        new_scan = current.get("scan_count", 0) + inc_ops.get("scan_count", 0)
        new_rfid = current.get("rfid_scan_count", 0) + inc_ops.get("rfid_scan_count", 0)
        new_face = current.get("face_scan_count", 0) + inc_ops.get("face_scan_count", 0)
        set_ops["scan_count"] = new_scan
        set_ops["rfid_scan_count"] = new_rfid
        set_ops["face_scan_count"] = new_face

    save_daily_stats(set_ops)

    if mark_rfid_present and uid:
        uid = str(uid).zfill(3)
        current = load_daily_stats(today)
        present = set(current.get("present_uids", []))
        rfid_present = set(current.get("rfid_present_uids", []))
        present.add(uid)
        rfid_present.add(uid)
        save_daily_stats({
            "date": today,
            "present_uids": sorted(list(present)),
            "rfid_present_uids": sorted(list(rfid_present)),
            "present_count": len(present),
            "scan_count": current.get("scan_count", 0),
            "rfid_scan_count": current.get("rfid_scan_count", 0),
            "face_scan_count": current.get("face_scan_count", 0),
            "last_updated": _now_iso(),
        })


def reset_daily_stats_if_needed():
    client = get_client()
    today = _today_str()
    doc = load_daily_stats(today)
    if doc and doc.get("date") == today:
        return
    save_daily_stats({
        "date": today,
        "present_uids": [],
        "rfid_present_uids": [],
        "present_count": 0,
        "scan_count": 0,
        "rfid_scan_count": 0,
        "face_scan_count": 0,
        "last_updated": _now_iso(),
    })


# ---------------------------------------------------------------------------
# WORK STATUS
# ---------------------------------------------------------------------------

def load_work_status_data() -> Dict[str, Any]:
    client = get_client()
    result = client.execute("SELECT * FROM work_status", [])
    result_dict = {"requests": [], "approved": [], "rejected": []}
    for doc in _rows_to_dicts(result):
        for bucket in ("requests", "approved", "rejected"):
            result_dict[bucket].extend(doc.get(bucket, []))
    return result_dict


def save_work_status_data(work_status_data: Dict[str, Any]):
    client = get_client()
    client.execute("DELETE FROM work_status", [])
    by_rfid: Dict[str, Dict[str, List]] = {}
    for bucket in ("requests", "approved", "rejected"):
        for item in work_status_data.get(bucket, []):
            rfid = str(item.get("rfid", "")).strip().upper()
            by_rfid.setdefault(rfid, {"requests": [], "approved": [], "rejected": []})
            by_rfid[rfid][bucket].append(item)
    for rfid, buckets in by_rfid.items():
        buckets["rfid"] = rfid
        buckets["updated_at"] = _now_iso()
        client.execute(
            """
            INSERT OR REPLACE INTO work_status
            (rfid, requests, approved, rejected, updated_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            [
                rfid,
                json.dumps(buckets.get("requests", [])),
                json.dumps(buckets.get("approved", [])),
                json.dumps(buckets.get("rejected", [])),
                buckets.get("updated_at"),
            ],
        )


def load_work_status_for_rfid(rfid: str) -> Dict[str, Any]:
    client = get_client()
    rfid = rfid.strip().upper()
    result = client.execute(
        "SELECT * FROM work_status WHERE rfid = ?", [rfid]
    )
    doc = _row_to_dict(result)
    if not doc:
        return {"requests": [], "approved": [], "rejected": []}
    return {k: doc.get(k, []) for k in ("requests", "approved", "rejected")}


def save_work_status_for_rfid(rfid: str, buckets: Dict[str, List]):
    client = get_client()
    rfid = rfid.strip().upper()
    doc = {"rfid": rfid}
    for k in ("requests", "approved", "rejected"):
        doc[k] = buckets.get(k, [])
    doc["updated_at"] = _now_iso()
    client.execute(
        """
        INSERT OR REPLACE INTO work_status
        (rfid, requests, approved, rejected, updated_at)
        VALUES (?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(doc.get("requests", [])),
            json.dumps(doc.get("approved", [])),
            json.dumps(doc.get("rejected", [])),
            doc.get("updated_at"),
        ],
    )


# ---------------------------------------------------------------------------
# ACTIVITY FEED
# ---------------------------------------------------------------------------

def load_activity_feed() -> Dict[str, Any]:
    client = get_client()
    result = client.execute(
        "SELECT * FROM activities ORDER BY created_at DESC", []
    )
    return {"activities": [_serialize_doc(a) for a in _rows_to_dicts(result)]}


def save_activity_feed(activity_data: Dict[str, Any]):
    client = get_client()
    client.execute("DELETE FROM activities", [])
    for a in activity_data.get("activities", []):
        doc = dict(a)
        doc["created_at"] = doc.get("created_at") or _now_iso()
        client.execute(
            """
            INSERT INTO activities
            (id, action, details, type, user_name, user_uid, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                doc.get("id", os.urandom(8).hex()),
                doc.get("action", ""),
                doc.get("details", ""),
                doc.get("type", "system"),
                doc.get("user_name"),
                doc.get("user_uid"),
                doc.get("created_at"),
            ],
        )


def add_activity(action: str, details: str, user=None, activity_type: str = "system"):
    """Append a single activity entry."""
    client = get_client()
    import uuid
    doc = {
        "id": str(uuid.uuid4()),
        "action": action or "",
        "details": details or "",
        "type": activity_type or "system",
        "user_name": (user or {}).get("name") if isinstance(user, dict) else None,
        "user_uid": (user or {}).get("uid") if isinstance(user, dict) else None,
        "created_at": _now_iso(),
    }
    client.execute(
        """
        INSERT INTO activities
        (id, action, details, type, user_name, user_uid, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            doc["id"],
            doc["action"],
            doc["details"],
            doc["type"],
            doc["user_name"],
            doc["user_uid"],
            doc["created_at"],
        ],
    )


# ---------------------------------------------------------------------------
# SCAN EVENTS
# ---------------------------------------------------------------------------

def load_scan_events() -> Dict[str, Any]:
    client = get_client()
    result = client.execute(
        "SELECT * FROM scan_events ORDER BY scanned_at DESC", []
    )
    return {"scan_events": [_serialize_doc(e) for e in _rows_to_dicts(result)]}


def save_scan_events(scan_events_data: Dict[str, Any]):
    client = get_client()
    client.execute("DELETE FROM scan_events", [])
    for e in scan_events_data.get("scan_events", []):
        doc = dict(e)
        doc["scanned_at"] = doc.get("scanned_at") or _now_iso()
        client.execute(
            """
            INSERT INTO scan_events
            (id, rfid, scanned_at, scanned_on, scan_type, found, user_id, source, timestamp, employee)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                doc.get("id", os.urandom(8).hex()),
                doc.get("rfid"),
                doc.get("scanned_at"),
                doc.get("scanned_on"),
                doc.get("scan_type", "unknown"),
                doc.get("found", 0),
                doc.get("user_id"),
                doc.get("source", "rfid"),
                doc.get("timestamp", _now_iso()),
                json.dumps(doc.get("employee", {})),
            ],
        )


# ---------------------------------------------------------------------------
# SCAN FEED
# ---------------------------------------------------------------------------

def load_scan_feed() -> Dict[str, Any]:
    client = get_client()
    result = client.execute(
        "SELECT * FROM scans ORDER BY scanned_at DESC", []
    )
    scans = [_serialize_doc(s) for s in _rows_to_dicts(result)]
    total = client.execute("SELECT COUNT(*) as c FROM scans", [])
    total_rows = _rows_to_dicts(total)
    total_count = total_rows[0].get("c", 0) if total_rows else 0
    return {
        "scans": scans,
        "total_scans": total_count,
        "last_cleanup": _now_iso(),
    }


def save_scan_feed(scan_data: Dict[str, Any]):
    client = get_client()
    client.execute("DELETE FROM scans", [])
    for s in scan_data.get("scans", []):
        doc = dict(s)
        doc["scanned_at"] = doc.get("scanned_at") or _now_iso()
        doc["scanned_on"] = doc.get("scanned_on") or date.today().isoformat()
        client.execute(
            """
            INSERT INTO scans
            (id, rfid, scanned_at, scanned_on, scan_type, found, user_id, source, timestamp, employee)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                doc.get("id", os.urandom(8).hex()),
                doc.get("rfid"),
                doc.get("scanned_at"),
                doc.get("scanned_on"),
                doc.get("scan_type", "unknown"),
                doc.get("found", 0),
                doc.get("user_id"),
                doc.get("source", "rfid"),
                doc.get("timestamp", _now_iso()),
                json.dumps(doc.get("employee", {})),
            ],
        )


def _parse_scan_time(scanned_at):
    try:
        return datetime.strptime(scanned_at, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return datetime.now()


def add_scan_to_feed(rfid, scanned_at, employee=None, found=False, scan_type="unknown", source="rfid"):
    """Append a single scan record to the scans collection, with deduplication."""
    client = get_client()
    scan_time = _parse_scan_time(scanned_at)
    rfid = (rfid or "").strip().upper()

    # Look for an existing scan with the same rfid + scanned_at
    existing = client.execute(
        "SELECT * FROM scans WHERE rfid = ? AND scanned_at = ?",
        [rfid, scanned_at or _now_iso()],
    )
    existing_row = _row_to_dict(existing)

    employee_snapshot = None
    if isinstance(employee, dict):
        employee_snapshot = {
            "uid": employee.get("uid"),
            "employeeid": employee.get("employeeid"),
            "firstname": employee.get("firstname"),
            "lastname": employee.get("lastname"),
            "role": employee.get("role"),
            "department": employee.get("department"),
        }

    now_iso = _now_iso()
    doc = {
        "id": os.urandom(8).hex(),
        "rfid": rfid,
        "scanned_at": scanned_at or now_iso,
        "scanned_on": scan_time.date().isoformat(),
        "scan_type": scan_type or "unknown",
        "found": 1 if found else 0,
        "user_id": employee_snapshot.get("uid") if employee_snapshot else None,
        "source": source,
        "timestamp": now_iso,
        "employee": employee_snapshot,
    }

    if existing_row:
        prev_type = str(existing_row.get("scan_type", "unknown")).lower()
        new_type = str(scan_type or "unknown").lower()
        if prev_type in ("unknown", "") and new_type not in ("unknown", ""):
            doc["scan_type"] = scan_type
        if not existing_row.get("employee") and employee_snapshot:
            doc["employee"] = employee_snapshot
            doc["found"] = 1
        client.execute(
            """
            UPDATE scans SET
                rfid=?, scanned_at=?, scanned_on=?, scan_type=?, found=?,
                user_id=?, source=?, timestamp=?, employee=?
            WHERE id=?
            """,
            [
                doc["rfid"],
                doc["scanned_at"],
                doc["scanned_on"],
                doc["scan_type"],
                doc["found"],
                doc["user_id"],
                doc["source"],
                doc["timestamp"],
                json.dumps(doc["employee"]),
                existing_row["id"],
            ],
        )
        return doc

    client.execute(
        """
        INSERT INTO scans
        (id, rfid, scanned_at, scanned_on, scan_type, found, user_id, source, timestamp, employee)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            doc["id"],
            doc["rfid"],
            doc["scanned_at"],
            doc["scanned_on"],
            doc["scan_type"],
            doc["found"],
            doc["user_id"],
            doc["source"],
            doc["timestamp"],
            json.dumps(doc["employee"]),
        ],
    )
    return doc


# ---------------------------------------------------------------------------
# SETTINGS
# ---------------------------------------------------------------------------

def load_settings() -> Dict[str, Any]:
    client = get_client()
    settings: Dict[str, Any] = {}
    result = client.execute("SELECT * FROM system_settings", [])
    for doc in _rows_to_dicts(result):
        key = doc.get("setting_key", "")
        val = doc.get("setting_val", "")
        parts = key.split(".")
        cursor = settings
        for p in parts[:-1]:
            cursor = cursor.setdefault(p, {})
        cursor[parts[-1]] = val
    return settings


def save_settings(settings_data: Dict[str, Any]):
    client = get_client()

    def _flatten(prefix, obj):
        items = []
        for k, v in obj.items():
            key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                items.extend(_flatten(key, v))
            else:
                items.append((key, str(v)))
        return items

    flat = _flatten("", settings_data)
    for key, val in flat:
        client.execute(
            """
            INSERT OR REPLACE INTO system_settings (setting_key, setting_val)
            VALUES (?, ?)
            """,
            [key, val],
        )


# ---------------------------------------------------------------------------
# NOTIFICATIONS
# ---------------------------------------------------------------------------

def load_notifications(rfid, uid=None, fullname=None, role=None) -> Dict[str, Any]:
    client = get_client()
    rfid = (rfid or "").strip().upper()
    result = client.execute(
        "SELECT * FROM notifications WHERE rfid = ?", [rfid]
    )
    doc = _row_to_dict(result)
    if not doc:
        return _empty_notification_doc(rfid, uid, fullname, role)
    return _serialize_doc(doc)


def save_notifications(rfid, doc: Dict[str, Any], backup=True):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    doc["rfid"] = rfid
    doc["updated_at"] = _now_iso()
    client.execute(
        """
        INSERT OR REPLACE INTO notifications
        (rfid, notifications, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(doc.get("notifications", [])),
            doc.get("uid"),
            doc.get("fullname"),
            doc.get("role"),
            doc.get("created_at", _now_iso()),
            doc.get("updated_at"),
        ],
    )


def _empty_notification_doc(rfid, uid=None, fullname=None, role=None) -> Dict[str, Any]:
    return {
        "rfid": (rfid or "").strip().upper(),
        "uid": uid,
        "fullname": fullname,
        "role": role,
        "notifications": [],
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }


def push_notification(rfid, title, message, notif_type="system", uid=None, fullname=None, role=None):
    """Append one notification to an RFID's notifications array."""
    client = get_client()
    rfid = (rfid or "").strip().upper()
    import uuid
    notif = {
        "id": str(uuid.uuid4()),
        "type": notif_type,
        "title": title or "",
        "message": message or "",
        "is_read": False,
        "created_at": _now_iso(),
        "uid": uid,
        "fullname": fullname,
        "role": role,
    }
    # Load existing, append, save
    current = load_notifications(rfid, uid=uid, fullname=fullname, role=role)
    notifications = current.get("notifications", [])
    notifications.append(notif)
    client.execute(
        """
        INSERT OR REPLACE INTO notifications
        (rfid, notifications, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(notifications),
            uid,
            fullname,
            role,
            current.get("created_at", _now_iso()),
            _now_iso(),
        ],
    )


def clear_notifications(rfid):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    client.execute(
        """
        INSERT OR REPLACE INTO notifications
        (rfid, notifications, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps([]),
            None,
            None,
            None,
            _now_iso(),
            _now_iso(),
        ],
    )


def mark_notification_read(rfid, notification_id):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    current = load_notifications(rfid)
    notifications = current.get("notifications", [])
    for n in notifications:
        if n.get("id") == notification_id:
            n["is_read"] = True
    client.execute(
        """
        INSERT OR REPLACE INTO notifications
        (rfid, notifications, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(notifications),
            current.get("uid"),
            current.get("fullname"),
            current.get("role"),
            current.get("created_at", _now_iso()),
            _now_iso(),
        ],
    )


def mark_all_notifications_read(rfid):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    current = load_notifications(rfid)
    notifications = current.get("notifications", [])
    for n in notifications:
        n["is_read"] = True
    client.execute(
        """
        INSERT OR REPLACE INTO notifications
        (rfid, notifications, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(notifications),
            current.get("uid"),
            current.get("fullname"),
            current.get("role"),
            current.get("created_at", _now_iso()),
            _now_iso(),
        ],
    )


def delete_notification(rfid, notification_id):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    current = load_notifications(rfid)
    notifications = current.get("notifications", [])
    notifications = [n for n in notifications if n.get("id") != notification_id]
    client.execute(
        """
        INSERT OR REPLACE INTO notifications
        (rfid, notifications, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(notifications),
            current.get("uid"),
            current.get("fullname"),
            current.get("role"),
            current.get("created_at", _now_iso()),
            _now_iso(),
        ],
    )


# ---------------------------------------------------------------------------
# EMPLOYEE SETTINGS
# ---------------------------------------------------------------------------

def load_employee_settings(rfid, uid=None, fullname=None, role=None) -> Dict[str, Any]:
    client = get_client()
    rfid = (rfid or "").strip().upper()
    result = client.execute(
        "SELECT * FROM employee_settings WHERE rfid = ?", [rfid]
    )
    doc = _row_to_dict(result)
    if not doc:
        return _empty_employee_settings_doc(rfid, uid, fullname, role)
    return _serialize_doc(doc)


def save_employee_settings(rfid, doc: Dict[str, Any], backup=True):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    doc["rfid"] = rfid
    doc["updated_at"] = _now_iso()
    client.execute(
        """
        INSERT OR REPLACE INTO employee_settings
        (rfid, settings, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(doc.get("settings", {})),
            doc.get("uid"),
            doc.get("fullname"),
            doc.get("role"),
            doc.get("created_at", _now_iso()),
            doc.get("updated_at"),
        ],
    )


def update_employee_setting(rfid, setting_key, setting_value, uid=None, fullname=None, role=None):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    current = load_employee_settings(rfid, uid=uid, fullname=fullname, role=role)
    settings = current.get("settings", {})
    settings[setting_key] = setting_value
    client.execute(
        """
        INSERT OR REPLACE INTO employee_settings
        (rfid, settings, uid, fullname, role, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        [
            rfid,
            json.dumps(settings),
            uid,
            fullname,
            role,
            current.get("created_at", _now_iso()),
            _now_iso(),
        ],
    )


def get_employee_setting(rfid, setting_key, default=None):
    client = get_client()
    rfid = (rfid or "").strip().upper()
    result = client.execute(
        "SELECT * FROM employee_settings WHERE rfid = ?", [rfid]
    )
    doc = _row_to_dict(result)
    if not doc:
        return default
    return doc.get("settings", {}).get(setting_key, default)


def _empty_employee_settings_doc(rfid, uid=None, fullname=None, role=None) -> Dict[str, Any]:
    return {
        "rfid": (rfid or "").strip().upper(),
        "uid": uid,
        "fullname": fullname,
        "role": role,
        "settings": {},
        "created_at": _now_iso(),
        "updated_at": _now_iso(),
    }


# ---------------------------------------------------------------------------
# CALENDAR EVENTS
# ---------------------------------------------------------------------------

def load_calendar_events() -> List[Dict[str, Any]]:
    client = get_client()
    result = client.execute("SELECT * FROM calendar_events", [])
    events = []
    for d in _rows_to_dicts(result):
        for ev in d.get("events", []):
            ev_copy = dict(ev)
            ev_copy["_id"] = str(d.get("_id", d.get("date", "")))
            events.append(ev_copy)
    return events


def save_calendar_events(events: List[Dict[str, Any]]):
    """Group events by date and upsert one doc per date."""
    client = get_client()
    by_date: Dict[str, List] = {}
    for ev in events:
        d = ev.get("date") or _today_str()
        by_date.setdefault(d, []).append(ev)
    for d, evs in by_date.items():
        client.execute(
            """
            INSERT OR REPLACE INTO calendar_events
            (date, events, updated_at)
            VALUES (?, ?, ?)
            """,
            [d, json.dumps(evs), _now_iso()],
        )


# ---------------------------------------------------------------------------
# SCAN SESSIONS
# ---------------------------------------------------------------------------

def get_scan_session(rfid: str) -> Optional[Dict[str, Any]]:
    client = get_client()
    result = client.execute(
        "SELECT * FROM scan_sessions WHERE rfid = ?", [rfid.strip().upper()]
    )
    return _serialize_doc(_row_to_dict(result))


def update_scan_session(rfid: str, last_scan_time, last_scan_type: str):
    client = get_client()
    rfid = rfid.strip().upper()
    client.execute(
        """
        INSERT OR REPLACE INTO scan_sessions
        (rfid, last_scan_time, last_scan_type, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        [
            rfid,
            last_scan_time.isoformat() if hasattr(last_scan_time, "isoformat") else str(last_scan_time),
            last_scan_type,
            _now_iso(),
        ],
    )


# ---------------------------------------------------------------------------
# PROFILES
# ---------------------------------------------------------------------------

def save_profile_metadata(rfid: str, image_path: str, content_type: str = "image/jpeg"):
    client = get_client()
    rfid = rfid.strip().upper()
    client.execute(
        """
        INSERT OR REPLACE INTO profiles
        (rfid, image_path, content_type, updated_at)
        VALUES (?, ?, ?, ?)
        """,
        [rfid, image_path, content_type, _now_iso()],
    )


def get_profile_metadata(rfid: str) -> Optional[Dict[str, Any]]:
    client = get_client()
    result = client.execute(
        "SELECT * FROM profiles WHERE rfid = ?", [rfid.strip().upper()]
    )
    return _serialize_doc(_row_to_dict(result))


# ---------------------------------------------------------------------------
# Health / info
# ---------------------------------------------------------------------------

def turso_ping() -> bool:
    try:
        get_client().execute("SELECT 1", [])
        return True
    except Exception:
        return False


def turso_info() -> Dict[str, Any]:
    return {
        "database": "turso",
        "uri_configured": bool(TURSO_DATABASE_URL),
        "connected": turso_ping(),
    }
