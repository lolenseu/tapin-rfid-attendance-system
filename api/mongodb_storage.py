"""
MongoDB storage layer for Tapin RFID Attendance System.

Replaces:
  * JSON file storage in storage/database/ and storage/feed/  (not persistent on Vercel)
  * PostgreSQL / psycopg  (get_db_connection, get_cursor, _mysql_sync_*, run_postgres_storage_sync)

Designed for Vercel Python serverless (@vercel/python) using a singleton pymongo
MongoClient that is reused across invocations (connection pooling).

Collections map 1:1 to the logical JSON files / PostgreSQL tables:

    users             -> employees (one doc per user, keyed by rfid/uid)
    attendance        -> one doc per user per month (uid + month)
    work_status       -> one doc per RFID (requests / approved / rejected arrays)
    daily_stats       -> one doc per calendar date
    calendar_events   -> one doc per calendar date
    scans             -> one doc per RFID scan event
    scan_events       -> one doc per raw scan event
    activities        -> one doc per activity log entry
    notifications     -> one doc per RFID (notifications array)
    employee_settings -> one doc per RFID (settings object)
    system_settings   -> one doc per setting key (key/value)
    scan_sessions     -> one doc per RFID for in-memory cooldown tracking
    profiles          -> profile image metadata (actual bytes NOT stored in MongoDB)

Usage:
    from mongodb_storage import get_db, load_employee_database, save_attendance_data, ...
"""

from __future__ import annotations

import os
import calendar
from datetime import datetime, date, timedelta
from typing import Optional, Dict, Any, List

from bson import ObjectId
from pymongo import MongoClient, ASCENDING, DESCENDING
from pymongo.errors import ConnectionFailure, DuplicateKeyError


# ---------------------------------------------------------------------------
# Connection management (singleton, safe for serverless reuse)
# ---------------------------------------------------------------------------

MONGODB_URI = os.getenv("MONGODB_URI")
MONGODB_DB_NAME = os.getenv("MONGODB_DB", "tapin_attendance")

_client: Optional[MongoClient] = None
_db = None


def get_client() -> MongoClient:
    """Return a singleton MongoClient (lazy, connection-pooled)."""
    global _client
    if _client is None:
        if not MONGODB_URI:
            raise ValueError(
                "MONGODB_URI environment variable is not set. "
                "Set it in your Vercel project settings (or .env locally)."
            )
        _client = MongoClient(
            MONGODB_URI,
            serverSelectionTimeoutMS=5000,
            connectTimeoutMS=10000,
            socketTimeoutMS=20000,
            maxPoolSize=10,
            minPoolSize=1,
        )
        # Verify connectivity immediately so we fail fast on cold start.
        _client.admin.command("ping")
    return _client


def get_db():
    """Return the database handle, ensuring indexes exist."""
    global _db
    if _db is None:
        _db = get_client()[MONGODB_DB_NAME]
        _ensure_indexes(_db)
    return _db


def close_db():
    """Close the client (mostly for tests / cleanup)."""
    global _client, _db
    if _client is not None:
        _client.close()
        _client = None
        _db = None


def _ensure_indexes(db):
    """Create indexes for query performance. Safe to run on every cold start."""
    db.users.create_index("rfid", unique=True, sparse=True)
    db.users.create_index("uid", unique=True, sparse=True)
    db.attendance.create_index(
        [("uid", ASCENDING), ("month", ASCENDING)], unique=True
    )
    db.work_status.create_index("rfid", unique=True)
    db.daily_stats.create_index("date", unique=True)
    db.calendar_events.create_index("date", unique=True)
    db.scans.create_index([("rfid", ASCENDING), ("scanned_at", DESCENDING)])
    db.scan_events.create_index([("rfid", ASCENDING), ("scanned_at", DESCENDING)])
    db.activities.create_index("created_at")
    db.notifications.create_index("rfid")
    db.employee_settings.create_index("rfid", unique=True)
    db.system_settings.create_index("setting_key", unique=True)
    db.scan_sessions.create_index("rfid", unique=True)


def initialize_mongodb() -> Dict[str, Any]:
    """
    Initialize the MongoDB connection and ensure all indexes exist.

    This is the serverless-safe equivalent of "creating folders" — MongoDB
    collections are created automatically on first write, and this function
    ensures the connection is established and all indexes are in place.

    Call this once at application startup (e.g., in a route handler or
    during cold start) to verify MongoDB is reachable before serving traffic.

    Returns a status dict with connection info and per-collection document counts.
    """
    db = get_db()  # This also calls get_client() and _ensure_indexes()

    collections = [
        "users", "attendance", "work_status", "daily_stats", "calendar_events",
        "scans", "scan_events", "activities", "notifications", "employee_settings",
        "system_settings", "scan_sessions", "profiles",
    ]

    stats: Dict[str, Any] = {}
    for coll_name in collections:
        try:
            count = db[coll_name].count_documents({})
            stats[coll_name] = count
        except Exception:
            stats[coll_name] = None

    return {
        "connected": True,
        "database": MONGODB_DB_NAME,
        "uri_configured": bool(MONGODB_URI),
        "collections": stats,
    }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _now_iso() -> str:
    return datetime.now().isoformat()


def _today_str() -> str:
    return date.today().strftime("%Y-%m-%d")


def _month_key() -> str:
    return date.today().strftime("%Y-%m")


def _serialize_doc(doc: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Convert ObjectId -> str so the doc is JSON-serializable for Flask."""
    if doc is None:
        return None
    doc = dict(doc)
    if "_id" in doc:
        doc["_id"] = str(doc["_id"])
    return doc


# ---------------------------------------------------------------------------
# USERS  (replaces users.json + PostgreSQL users table)
# ---------------------------------------------------------------------------

def load_employee_database() -> Dict[str, Dict[str, Any]]:
    """
    Load all employees into a dict keyed by RFID (uppercase).
    Mirrors the old `employee_database` in-memory dict used by route handlers.
    """
    db = get_db()
    result: Dict[str, Dict[str, Any]] = {}
    for doc in db.users.find({}):
        rfid = (doc.get("rfid") or "").strip().upper()
        if rfid:
            result[rfid] = _serialize_doc(doc)
    return result


def get_employee_by_rfid(rfid: str) -> Optional[Dict[str, Any]]:
    db = get_db()
    return _serialize_doc(db.users.find_one({"rfid": rfid.strip().upper()}))


def get_employee_by_uid(uid: str) -> Optional[Dict[str, Any]]:
    db = get_db()
    return _serialize_doc(db.users.find_one({"uid": str(uid).zfill(3)}))


def upsert_employee(employee: Dict[str, Any]) -> str:
    """Insert or update a single employee record. Returns the _id."""
    db = get_db()
    rfid = (employee.get("rfid") or "").strip().upper()
    uid = str(employee.get("uid", "")).zfill(3)
    doc = dict(employee)
    doc["rfid"] = rfid
    doc["uid"] = uid
    doc["updated_at"] = _now_iso()
    result = db.users.update_one(
        {"rfid": rfid},
        {"$set": doc},
        upsert=True,
    )
    if result.upserted_id is not None:
        return str(result.upserted_id)
    existing = db.users.find_one({"rfid": rfid}, {"_id": 1})
    return str(existing["_id"])


# ---------------------------------------------------------------------------
# ATTENDANCE  (replaces attendance.json + PostgreSQL attendance_records/dtr_days)
# ---------------------------------------------------------------------------

def load_attendance_data() -> Dict[str, Any]:
    """Return all attendance records (mirrors old attendance.json structure)."""
    db = get_db()
    records = list(db.attendance.find({}))
    return {"records": [_serialize_doc(r) for r in records]}


def save_attendance_data(records: Optional[List[Dict[str, Any]]] = None):
    """
    Bulk-persist attendance records to MongoDB.

    Parameters:
        records — list of attendance record dicts. If None, loads all current
                  records from MongoDB and re-writes them (no-op safety net).

    Note: app.py callers previously called save_attendance_data() with no args,
    relying on the module-level attendance_records list. Change those call sites
    to save_attendance_data(attendance_records).
    """
    db = get_db()
    if records is None:
        records = [r for r in db.attendance.find({})]
    for rec in records:
        doc = dict(rec)
        doc["uid"] = str(doc.get("uid", "")).zfill(3)
        doc["month"] = doc.get("month", "")
        doc["updated_at"] = _now_iso()
        # Remove _id so $set doesn't try to overwrite the immutable _id field
        doc.pop("_id", None)
        db.attendance.update_one(
            {"uid": doc["uid"], "month": doc["month"]},
            {"$set": doc},
            upsert=True,
        )


def get_attendance_record(employee: Dict[str, Any], scan_date: datetime) -> Dict[str, Any]:
    """
    Get or create the attendance record for an employee and month.
    Returns a dict matching the old JSON record shape:
        {"uid": ..., "month": ..., "month_display": ..., "dtr": {...}, ...}
    """
    db = get_db()
    uid = str(employee.get("uid", "")).zfill(3)
    month = scan_date.strftime("%Y-%m")
    month_display = scan_date.strftime("%B %Y")

    doc = db.attendance.find_one({"uid": uid, "month": month})
    if doc:
        return _serialize_doc(doc)

    # Create a new empty record (mirrors old initialize_attendance_records behavior)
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
    db.attendance.insert_one(new_record)
    return _serialize_doc(new_record)


def update_attendance_record(uid: str, month: str, record: Dict[str, Any]):
    """Upsert a full attendance record (used by record_attendance_scan flow)."""
    db = get_db()
    doc = dict(record)
    doc["uid"] = str(uid).zfill(3)
    doc["month"] = month
    doc["updated_at"] = _now_iso()
    db.attendance.update_one(
        {"uid": doc["uid"], "month": doc["month"]},
        {"$set": doc},
        upsert=True,
    )


# ---------------------------------------------------------------------------
# DAILY STATS  (replaces daily_stats.json + PostgreSQL daily_stats/daily_present)
# ---------------------------------------------------------------------------

def load_daily_stats(date_str: Optional[str] = None) -> Dict[str, Any]:
    target = date_str or _today_str()
    db = get_db()
    doc = db.daily_stats.find_one({"date": target})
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
    db = get_db()
    doc = dict(stats)
    doc["date"] = doc.get("date") or _today_str()
    doc["updated_at"] = _now_iso()
    db.daily_stats.update_one(
        {"date": doc["date"]},
        {"$set": doc},
        upsert=True,
    )


def record_daily_scan(uid=None, source="rfid", count_scan=True, mark_rfid_present=False):
    """
    Increment daily counters. Mirrors the old file-based record_daily_scan.
    Atomic $inc operations avoid race conditions in concurrent serverless invocations.
    """
    db = get_db()
    today = _today_str()
    updates: Dict[str, Any] = {"last_updated": _now_iso()}

    if count_scan:
        updates["scan_count"] = 1  # $inc below
        if source == "rfid":
            updates["rfid_scan_count"] = 1
        elif source == "face":
            updates["face_scan_count"] = 1

    inc_ops = {k: v for k, v in updates.items() if k in ("scan_count", "rfid_scan_count", "face_scan_count")}
    set_ops = {k: v for k, v in updates.items() if k not in ("scan_count", "rfid_scan_count", "face_scan_count")}

    pipeline_update: Dict[str, Any] = {}
    if inc_ops:
        pipeline_update["$inc"] = inc_ops
    if set_ops:
        pipeline_update["$set"] = set_ops

    db.daily_stats.update_one(
        {"date": today},
        pipeline_update if pipeline_update else {"$set": set_ops},
        upsert=True,
    )

    if mark_rfid_present and uid:
        uid = str(uid).zfill(3)
        # Add uid to present arrays atomically (avoid duplicates via $addToSet)
        db.daily_stats.update_one(
            {"date": today},
            {
                "$addToSet": {
                    "present_uids": uid,
                    "rfid_present_uids": uid,
                },
                "$set": {"last_updated": _now_iso()},
            },
            upsert=True,
        )
        # Recompute present_count from array size
        doc = db.daily_stats.find_one({"date": today}, {"present_uids": 1})
        if doc:
            db.daily_stats.update_one(
                {"date": today},
                {"$set": {"present_count": len(doc.get("present_uids", []))}},
            )


def reset_daily_stats_if_needed():
    """
    Lazily reset daily stats at midnight. Called on first request after midnight.
    MongoDB version: compare stored date vs today; if different, reset counters.
    """
    db = get_db()
    today = _today_str()
    doc = db.daily_stats.find_one({"date": today})
    if doc:
        return  # already initialized for today

    # Archive yesterday's doc implicitly by leaving it; create a fresh today doc.
    db.daily_stats.update_one(
        {"date": today},
        {
            "$set": {
                "present_uids": [],
                "rfid_present_uids": [],
                "present_count": 0,
                "scan_count": 0,
                "rfid_scan_count": 0,
                "face_scan_count": 0,
                "last_updated": _now_iso(),
            }
        },
        upsert=True,
    )


# ---------------------------------------------------------------------------
# WORK STATUS  (replaces work-status.json + PostgreSQL work_status_requests/days)
# ---------------------------------------------------------------------------

def load_work_status_data() -> Dict[str, Any]:
    """Return merged work-status data for all RFIDs."""
    db = get_db()
    result = {"requests": [], "approved": [], "rejected": []}
    for doc in db.work_status.find({}):
        for bucket in ("requests", "approved", "rejected"):
            result[bucket].extend(doc.get(bucket, []))
    return result


def save_work_status_data(work_status_data: Dict[str, Any]):
    """Legacy bulk-save: replace all work_status docs (not recommended for production)."""
    db = get_db()
    db.work_status.delete_many({})
    # Group by rfid for storage
    by_rfid: Dict[str, Dict[str, List]] = {}
    for bucket in ("requests", "approved", "rejected"):
        for item in work_status_data.get(bucket, []):
            rfid = str(item.get("rfid", "")).strip().upper()
            by_rfid.setdefault(rfid, {"requests": [], "approved": [], "rejected": []})
            by_rfid[rfid][bucket].append(item)
    for rfid, buckets in by_rfid.items():
        buckets["rfid"] = rfid
        buckets["updated_at"] = _now_iso()
        db.work_status.update_one(
            {"rfid": rfid}, {"$set": buckets}, upsert=True
        )


def load_work_status_for_rfid(rfid: str) -> Dict[str, Any]:
    """Load work-status buckets for a specific RFID."""
    db = get_db()
    rfid = rfid.strip().upper()
    doc = db.work_status.find_one({"rfid": rfid})
    if not doc:
        return {"requests": [], "approved": [], "rejected": []}
    return {k: doc.get(k, []) for k in ("requests", "approved", "rejected")}


def save_work_status_for_rfid(rfid: str, buckets: Dict[str, List]):
    db = get_db()
    rfid = rfid.strip().upper()
    doc = {"rfid": rfid}
    for k in ("requests", "approved", "rejected"):
        doc[k] = buckets.get(k, [])
    doc["updated_at"] = _now_iso()
    db.work_status.update_one({"rfid": rfid}, {"$set": doc}, upsert=True)


# ---------------------------------------------------------------------------
# ACTIVITY FEED  (replaces activity_feed.json + PostgreSQL activities)
# ---------------------------------------------------------------------------

def load_activity_feed() -> Dict[str, Any]:
    db = get_db()
    activities = list(db.activities.find({}).sort("created_at", DESCENDING))
    return {"activities": [_serialize_doc(a) for a in activities]}


def save_activity_feed(activity_data: Dict[str, Any]):
    db = get_db()
    db.activities.delete_many({})
    for a in activity_data.get("activities", []):
        doc = dict(a)
        doc["created_at"] = doc.get("created_at") or _now_iso()
        db.activities.insert_one(doc)


def add_activity(action: str, details: str, user=None, activity_type: str = "system"):
    """Append a single activity entry."""
    db = get_db()
    doc = {
        "action": action or "",
        "details": details or "",
        "type": activity_type or "system",
        "user_name": (user or {}).get("name") if isinstance(user, dict) else None,
        "user_uid": (user or {}).get("uid") if isinstance(user, dict) else None,
        "created_at": _now_iso(),
    }
    db.activities.insert_one(doc)


# ---------------------------------------------------------------------------
# SCAN EVENTS  (replaces scan_events.json + PostgreSQL scan_events)
# ---------------------------------------------------------------------------

def load_scan_events() -> Dict[str, Any]:
    db = get_db()
    events = list(db.scan_events.find({}).sort("scanned_at", DESCENDING))
    return {"scan_events": [_serialize_doc(e) for e in events]}


def save_scan_events(scan_events_data: Dict[str, Any]):
    db = get_db()
    db.scan_events.delete_many({})
    for e in scan_events_data.get("scan_events", []):
        doc = dict(e)
        doc["scanned_at"] = doc.get("scanned_at") or _now_iso()
        db.scan_events.insert_one(doc)


# ---------------------------------------------------------------------------
# SCAN FEED  (replaces scan_feed.json + PostgreSQL scans)
# ---------------------------------------------------------------------------

def load_scan_feed() -> Dict[str, Any]:
    db = get_db()
    scans = list(db.scans.find({}).sort("scanned_at", DESCENDING))
    total = db.scans.count_documents({})
    return {
        "scans": [_serialize_doc(s) for s in scans],
        "total_scans": total,
        "last_cleanup": _now_iso(),
    }


def save_scan_feed(scan_data: Dict[str, Any]):
    db = get_db()
    db.scans.delete_many({})
    for s in scan_data.get("scans", []):
        doc = dict(s)
        doc["scanned_at"] = doc.get("scanned_at") or _now_iso()
        doc["scanned_on"] = doc.get("scanned_on") or date.today().isoformat()
        db.scans.insert_one(doc)


def _parse_scan_time(scanned_at):
    try:
        return datetime.strptime(scanned_at, "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return datetime.now()


def add_scan_to_feed(rfid, scanned_at, employee=None, found=False, scan_type="unknown", source="rfid"):
    """
    Append a single scan record to the scans collection, with deduplication.

    Deduplicates on (rfid, scanned_at). If the same physical tap is written
    twice — once by receive_rfid with scan_type="unknown" and again by
    record_attendance_scan with scan_type="am_in"/"pm_in"/etc. — the second
    call updates the existing entry in place instead of appending a new one.
    """
    db = get_db()
    scan_time = _parse_scan_time(scanned_at)
    rfid = (rfid or "").strip().upper()

    # Look for an existing scan with the same rfid + scanned_at
    existing = db.scans.find_one({"rfid": rfid, "scanned_at": scanned_at or _now_iso()})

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

    if existing:
        # Merge: prefer the more informative scan_type, fill in missing employee
        prev_type = str(existing.get("scan_type", "unknown")).lower()
        new_type = str(scan_type or "unknown").lower()
        if prev_type in ("unknown", "") and new_type not in ("unknown", ""):
            doc["scan_type"] = scan_type
        if not existing.get("employee") and employee_snapshot:
            doc["employee"] = employee_snapshot
            doc["found"] = 1
        db.scans.update_one(
            {"_id": existing["_id"]},
            {"$set": doc},
        )
        return doc

    db.scans.insert_one(doc)
    return doc


# ---------------------------------------------------------------------------
# NOTIFICATIONS  (replaces storage/notification/*.json + PostgreSQL notifications)
# ---------------------------------------------------------------------------

def load_notifications(rfid, uid=None, fullname=None, role=None) -> Dict[str, Any]:
    db = get_db()
    rfid = (rfid or "").strip().upper()
    doc = db.notifications.find_one({"rfid": rfid})
    if not doc:
        return _empty_notification_doc(rfid, uid, fullname, role)
    return _serialize_doc(doc)


def save_notifications(rfid, doc: Dict[str, Any], backup=True):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    doc["rfid"] = rfid
    doc["updated_at"] = _now_iso()
    db.notifications.update_one({"rfid": rfid}, {"$set": doc}, upsert=True)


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
    db = get_db()
    rfid = (rfid or "").strip().upper()
    notif = {
        "id": str(ObjectId()),
        "type": notif_type,
        "title": title or "",
        "message": message or "",
        "is_read": False,
        "created_at": _now_iso(),
        "uid": uid,
        "fullname": fullname,
        "role": role,
    }
    db.notifications.update_one(
        {"rfid": rfid},
        {
            "$push": {"notifications": notif},
            "$setOnInsert": {"rfid": rfid, "created_at": _now_iso()},
            "$set": {"updated_at": _now_iso(), "uid": uid, "fullname": fullname, "role": role},
        },
        upsert=True,
    )


def clear_notifications(rfid):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    db.notifications.update_one(
        {"rfid": rfid},
        {"$set": {"notifications": [], "updated_at": _now_iso()}},
        upsert=True,
    )


def mark_notification_read(rfid, notification_id):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    db.notifications.update_one(
        {"rfid": rfid, "notifications.id": notification_id},
        {"$set": {"notifications.$.is_read": True, "updated_at": _now_iso()}},
    )


def mark_all_notifications_read(rfid):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    db.notifications.update_one(
        {"rfid": rfid},
        {"$set": {"notifications.$[].is_read": True, "updated_at": _now_iso()}},
    )


def delete_notification(rfid, notification_id):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    db.notifications.update_one(
        {"rfid": rfid},
        {"$pull": {"notifications": {"id": notification_id}}, "$set": {"updated_at": _now_iso()}},
    )


# ---------------------------------------------------------------------------
# EMPLOYEE SETTINGS  (replaces storage/database/<rfid>_settings.json)
# ---------------------------------------------------------------------------

def load_employee_settings(rfid, uid=None, fullname=None, role=None) -> Dict[str, Any]:
    db = get_db()
    rfid = (rfid or "").strip().upper()
    doc = db.employee_settings.find_one({"rfid": rfid})
    if not doc:
        return _empty_employee_settings_doc(rfid, uid, fullname, role)
    return _serialize_doc(doc)


def save_employee_settings(rfid, doc: Dict[str, Any], backup=True):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    doc["rfid"] = rfid
    doc["updated_at"] = _now_iso()
    db.employee_settings.update_one({"rfid": rfid}, {"$set": doc}, upsert=True)


def update_employee_setting(rfid, setting_key, setting_value, uid=None, fullname=None, role=None):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    db.employee_settings.update_one(
        {"rfid": rfid},
        {
            "$set": {f"settings.{setting_key}": setting_value, "updated_at": _now_iso()},
            "$setOnInsert": {"rfid": rfid, "created_at": _now_iso()},
        },
        upsert=True,
    )


def get_employee_setting(rfid, setting_key, default=None):
    db = get_db()
    rfid = (rfid or "").strip().upper()
    doc = db.employee_settings.find_one({"rfid": rfid})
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
# CALENDAR EVENTS  (replaces calendar-events.json)
# ---------------------------------------------------------------------------

def load_calendar_events() -> List[Dict[str, Any]]:
    db = get_db()
    docs = list(db.calendar_events.find({}))
    events = []
    for d in docs:
        for ev in d.get("events", []):
            ev_copy = dict(ev)
            ev_copy["_id"] = str(d["_id"])
            events.append(ev_copy)
    return events


def save_calendar_events(events: List[Dict[str, Any]]):
    """Group events by date and upsert one doc per date."""
    db = get_db()
    by_date: Dict[str, List] = {}
    for ev in events:
        d = ev.get("date") or _today_str()
        by_date.setdefault(d, []).append(ev)
    for d, evs in by_date.items():
        db.calendar_events.update_one(
            {"date": d},
            {"$set": {"events": evs, "updated_at": _now_iso()}},
            upsert=True,
        )


# ---------------------------------------------------------------------------
# SYSTEM SETTINGS  (replaces settings.json + PostgreSQL system_settings)
# ---------------------------------------------------------------------------

def load_settings() -> Dict[str, Any]:
    db = get_db()
    settings: Dict[str, Any] = {}
    for doc in db.system_settings.find({}):
        key = doc.get("setting_key", "")
        val = doc.get("setting_val", "")
        # Reconstruct nested dict from dotted keys
        parts = key.split(".")
        cursor = settings
        for p in parts[:-1]:
            cursor = cursor.setdefault(p, {})
        cursor[parts[-1]] = val
    return settings


def save_settings(settings_data: Dict[str, Any]):
    db = get_db()
    # Flatten nested dict into dotted keys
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
        db.system_settings.update_one(
            {"setting_key": key},
            {"$set": {"setting_val": val}, "$setOnInsert": {"setting_key": key}},
            upsert=True,
        )


# ---------------------------------------------------------------------------
# SCAN SESSIONS  (replaces in-memory last_scan_tracking for cooldown)
# ---------------------------------------------------------------------------

def get_scan_session(rfid: str) -> Optional[Dict[str, Any]]:
    db = get_db()
    return _serialize_doc(db.scan_sessions.find_one({"rfid": rfid.strip().upper()}))


def update_scan_session(rfid: str, last_scan_time, last_scan_type: str):
    db = get_db()
    rfid = rfid.strip().upper()
    db.scan_sessions.update_one(
        {"rfid": rfid},
        {
            "$set": {
                "last_scan_time": last_scan_time.isoformat() if hasattr(last_scan_time, "isoformat") else str(last_scan_time),
                "last_scan_type": last_scan_type,
                "updated_at": _now_iso(),
            }
        },
        upsert=True,
    )


# ---------------------------------------------------------------------------
# PROFILES  (profile image metadata — actual image bytes stored elsewhere)
# ---------------------------------------------------------------------------

def save_profile_metadata(rfid: str, image_path: str, content_type: str = "image/jpeg"):
    db = get_db()
    rfid = rfid.strip().upper()
    db.profiles.update_one(
        {"rfid": rfid},
        {
            "$set": {
                "rfid": rfid,
                "image_path": image_path,
                "content_type": content_type,
                "updated_at": _now_iso(),
            }
        },
        upsert=True,
    )


def get_profile_metadata(rfid: str) -> Optional[Dict[str, Any]]:
    db = get_db()
    return _serialize_doc(db.profiles.find_one({"rfid": rfid.strip().upper()}))


# ---------------------------------------------------------------------------
# Health / info
# ---------------------------------------------------------------------------

def mongodb_ping() -> bool:
    try:
        get_client().admin.command("ping")
        return True
    except Exception:
        return False


def mongodb_info() -> Dict[str, Any]:
    return {
        "database": MONGODB_DB_NAME,
        "uri_configured": bool(MONGODB_URI),
        "connected": mongodb_ping(),
    }
