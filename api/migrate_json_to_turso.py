"""
Migrate PythonAnywhere JSON storage files to Turso SQLite.

Usage:
    # Download your JSON files from PythonAnywhere first, then:
    export TURSO_DATABASE_URL="libsql://your-db.turso.io"
    export TURSO_AUTH_TOKEN="your-token"
    python migrate_json_to_turso.py /path/to/json/files/

Expected files in the directory:
    users.json              -> employees table
    attendance.json         -> attendance table
    work-status.json        -> work_status table
    daily_stats.json        -> daily_stats table
    calendar-events.json    -> calendar_events table
    face-scans.json         -> scans table
    leaves.json             -> leaves table (stored as activities)
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List

from dotenv import load_dotenv

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# Load local config.env (gitignored — safe for local credentials)
_CONFIG_ENV_PATH = Path(__file__).resolve().with_name("config.env")
load_dotenv(dotenv_path=_CONFIG_ENV_PATH, override=False)

# Also load .env.development.local if pulled from Vercel via `vercel env pull`
_ENV_DEV_LOCAL = Path(__file__).resolve().with_name(".env.development.local")
if _ENV_DEV_LOCAL.exists():
    load_dotenv(dotenv_path=_ENV_DEV_LOCAL, override=True)

from turso_storage import get_client, _init_tables, _now_iso  # noqa: E402


def load_json_file(path: str) -> Any:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def migrate_users(client, data_dir: str, keep_uids: set[str] | None = None) -> int:
    """Read users.json -> employees table.

    If keep_uids is provided, only employees whose uid (zero-padded to 3 digits)
    or RFID (uppercase) is in the set are migrated. All other employees are skipped.
    """
    path = os.path.join(data_dir, "users.json")
    if not os.path.exists(path):
        print("[skip] users.json not found")
        return 0

    data = load_json_file(path)
    count = 0
    skipped = 0

    for group in ("admin", "hr", "employees"):
        records: List[Dict[str, Any]] = data.get(group, [])
        if not isinstance(records, list):
            continue
        for emp in records:
            rfid = (emp.get("rfid") or "").strip().upper()
            uid = str(emp.get("uid", "")).zfill(3)

            if keep_uids is not None and uid not in keep_uids and rfid not in keep_uids:
                skipped += 1
                continue

            now = _now_iso()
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
                    uid,
                    rfid,
                    emp.get("employeeid"),
                    emp.get("lastname"),
                    emp.get("firstname"),
                    emp.get("address"),
                    emp.get("bdate"),
                    emp.get("cpnumber"),
                    emp.get("email"),
                    emp.get("username"),
                    emp.get("password_hash"),
                    emp.get("role", group),
                    emp.get("department"),
                    emp.get("position"),
                    emp.get("employment_type"),
                    emp.get("functional_role"),
                    emp.get("gender"),
                    emp.get("image"),
                    emp.get("timestamp_creation"),
                    emp.get("timestamp_modified"),
                    now,
                ],
            )
            count += 1
    print(f"[users] {count} employees migrated, {skipped} skipped")
    return count


def migrate_attendance(client, data_dir: str) -> int:
    """Read attendance.json -> attendance table."""
    path = os.path.join(data_dir, "attendance.json")
    if not os.path.exists(path):
        print("[skip] attendance.json not found")
        return 0

    data = load_json_file(path)
    records = data.get("records", [])
    if not isinstance(records, list):
        print("[skip] attendance.json has no 'records' list")
        return 0

    count = 0
    now = _now_iso()
    for rec in records:
        uid = str(rec.get("uid", "")).zfill(3)
        month = rec.get("month", "")
        client.execute(
            """
            INSERT OR REPLACE INTO attendance
            (uid, month, month_display, total_hours, total_ut, total_ot,
             dtr, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                uid,
                month,
                rec.get("month_display", ""),
                rec.get("total_hours", "0.00"),
                rec.get("total_ut", "0.00"),
                rec.get("total_ot", "0.00"),
                json.dumps(rec.get("dtr", {})),
                rec.get("created_at", now),
                rec.get("updated_at", now),
            ],
        )
        count += 1
    print(f"[attendance] {count} records migrated")
    return count


def migrate_work_status(client, data_dir: str) -> int:
    """Read work-status.json -> work_status table."""
    path = os.path.join(data_dir, "work-status.json")
    if not os.path.exists(path):
        print("[skip] work-status.json not found")
        return 0

    data = load_json_file(path)
    count = 0
    now = _now_iso()

    # work-status.json has top-level requests/approved/rejected arrays
    # Group by rfid
    by_rfid: Dict[str, Dict[str, List]] = {}
    for bucket in ("requests", "approved", "rejected"):
        for item in data.get(bucket, []):
            rfid = str(item.get("rfid", "")).strip().upper()
            by_rfid.setdefault(rfid, {"requests": [], "approved": [], "rejected": []})
            by_rfid[rfid][bucket].append(item)

    for rfid, buckets in by_rfid.items():
        buckets["rfid"] = rfid
        buckets["updated_at"] = now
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
                now,
            ],
        )
        count += 1
    print(f"[work_status] {count} RFIDs migrated")
    return count


def migrate_daily_stats(client, data_dir: str) -> int:
    """Read daily_stats.json -> daily_stats table."""
    path = os.path.join(data_dir, "daily_stats.json")
    if not os.path.exists(path):
        print("[skip] daily_stats.json not found")
        return 0

    data = load_json_file(path)
    count = 0

    # daily_stats.json could be a single dict or a list
    if isinstance(data, list):
        items = data
    else:
        items = [data]

    for item in items:
        date_str = item.get("date", date.today().isoformat())
        client.execute(
            """
            INSERT OR REPLACE INTO daily_stats
            (date, present_uids, rfid_present_uids, present_count, scan_count,
             rfid_scan_count, face_scan_count, last_updated)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                date_str,
                json.dumps(item.get("present_uids", [])),
                json.dumps(item.get("rfid_present_uids", [])),
                item.get("present_count", 0),
                item.get("scan_count", 0),
                item.get("rfid_scan_count", 0),
                item.get("face_scan_count", 0),
                item.get("last_updated", _now_iso()),
            ],
        )
        count += 1
    print(f"[daily_stats] {count} records migrated")
    return count


def migrate_calendar_events(client, data_dir: str) -> int:
    """Read calendar-events.json -> calendar_events table."""
    path = os.path.join(data_dir, "calendar-events.json")
    if not os.path.exists(path):
        print("[skip] calendar-events.json not found")
        return 0

    data = load_json_file(path)
    count = 0

    # calendar-events.json could be a list of events or a dict grouped by date
    if isinstance(data, list):
        by_date: Dict[str, List] = {}
        for ev in data:
            d = ev.get("date", date.today().isoformat())
            by_date.setdefault(d, []).append(ev)
    elif isinstance(data, dict):
        by_date = data  # already grouped by date
    else:
        print("[skip] calendar-events.json has unexpected format")
        return 0

    for d, evs in by_date.items():
        client.execute(
            """
            INSERT OR REPLACE INTO calendar_events
            (date, events, updated_at)
            VALUES (?, ?, ?)
            """,
            [d, json.dumps(evs), _now_iso()],
        )
        count += 1
    print(f"[calendar_events] {count} dates migrated")
    return count


def migrate_face_scans(client, data_dir: str) -> int:
    """Read face-scans.json -> scans table."""
    path = os.path.join(data_dir, "face-scans.json")
    if not os.path.exists(path):
        print("[skip] face-scans.json not found")
        return 0

    data = load_json_file(path)
    count = 0

    items = data.get("scans", data) if isinstance(data, dict) else data
    if not isinstance(items, list):
        print("[skip] face-scans.json has no scan list")
        return 0

    now = _now_iso()
    for item in items:
        rfid = str(item.get("rfid", "")).strip().upper()
        scanned_at = item.get("scanned_at", now)
        client.execute(
            """
            INSERT INTO scans
            (id, rfid, scanned_at, scanned_on, scan_type, found, user_id, source, timestamp, employee)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                str(uuid.uuid4()),
                rfid,
                scanned_at,
                item.get("scanned_on", date.today().isoformat()),
                item.get("scan_type", "face"),
                item.get("found", 1),
                item.get("user_id", item.get("uid")),
                "face",
                now,
                json.dumps(item.get("employee", {})),
            ],
        )
        count += 1
    print(f"[scans/face] {count} records migrated")
    return count


def migrate_leaves(client, data_dir: str) -> int:
    """Read leaves.json -> activities table (as leave activity records)."""
    path = os.path.join(data_dir, "leaves.json")
    if not os.path.exists(path):
        print("[skip] leaves.json not found")
        return 0

    data = load_json_file(path)
    count = 0

    items = data.get("leaves", data) if isinstance(data, dict) else data
    if not isinstance(items, list):
        print("[skip] leaves.json has no leave list")
        return 0

    now = _now_iso()
    for item in items:
        client.execute(
            """
            INSERT INTO activities
            (id, action, details, type, user_name, user_uid, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            [
                str(uuid.uuid4()),
                "leave_request",
                item.get("reason", item.get("details", "")),
                "leave",
                item.get("user_name", item.get("firstname", "")),
                item.get("uid"),
                item.get("created_at", now),
            ],
        )
        count += 1
    print(f"[activities/leave] {count} records migrated")
    return count


def parse_keep_uids(raw: str) -> set[str]:
    """Parse a comma-separated list of uids/rfids into a normalized set."""
    result = set()
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        # Normalize uid-like values (3 digits) and RFID-like values (uppercase)
        if item.isdigit():
            result.add(item.zfill(3))
        else:
            result.add(item.upper())
    return result


def main() -> int:
    if len(sys.argv) < 2:
        print("Usage: python migrate_json_to_turso.py <json_directory> [--keep-uids uid1,uid2,...]")
        print("  Set TURSO_DATABASE_URL and TURSO_AUTH_TOKEN env vars first.")
        print()
        print("Example (only admin, HR, Jim-Mar, Villanueva):")
        print("  python migrate_json_to_turso.py ./json_export --keep-uids 001,010,020,021")
        return 1

    url = os.getenv("TURSO_DATABASE_URL")
    token = os.getenv("TURSO_AUTH_TOKEN")
    if not url:
        print("[fatal] TURSO_DATABASE_URL environment variable is not set.")
        return 1
    if not token:
        print("[fatal] TURSO_AUTH_TOKEN environment variable is not set.")
        return 1

    data_dir = sys.argv[1]
    keep_uids: set[str] | None = None

    # Parse optional --keep-uids flag
    args = sys.argv[2:]
    if "--keep-uids" in args:
        idx = args.index("--keep-uids")
        if idx + 1 < len(args):
            keep_uids = parse_keep_uids(args[idx + 1])
        else:
            print("[fatal] --keep-uids requires a comma-separated value")
            return 1

    if not os.path.isdir(data_dir):
        print(f"[fatal] Directory not found: {data_dir}")
        return 1

    print(f"[info] Connecting to Turso at {url}")
    print(f"[info] Reading JSON files from: {data_dir}")
    if keep_uids:
        print(f"[info] Keeping only uids/rfids: {sorted(keep_uids)}")
    print()

    client = get_client()  # also creates tables

    total = 0
    total += migrate_users(client, data_dir, keep_uids)
    total += migrate_attendance(client, data_dir)
    total += migrate_work_status(client, data_dir)
    total += migrate_daily_stats(client, data_dir)
    total += migrate_calendar_events(client, data_dir)
    total += migrate_face_scans(client, data_dir)
    total += migrate_leaves(client, data_dir)

    print()
    print(f"[done] {total} total records migrated to Turso")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
