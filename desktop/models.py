"""Shared data schema, normalization, timezone helpers, and 3-device merge logic."""

from __future__ import annotations

import copy
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA_VERSION = 3
DEFAULT_TIMEZONE = "Europe/Warsaw"
DEFAULT_REMIND_HOURS = ["09:05", "18:05"]
VALID_LISTS = ("EPAM", "PRIV")
TOMBSTONE_RETENTION_DAYS = 30
SENT_SLOT_RETENTION_DAYS = 14

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def utc_now_iso() -> str:
    """Return current UTC time formatted as ISO-8601 string with Z suffix."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def get_zoneinfo(tz_name: str | None = None) -> ZoneInfo:
    """Resolve an IANA timezone name with safe fallback to Europe/Warsaw / UTC."""
    candidate = (tz_name or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(candidate)
    except ZoneInfoNotFoundError:
        try:
            return ZoneInfo(DEFAULT_TIMEZONE)
        except ZoneInfoNotFoundError:
            return ZoneInfo("UTC")


def parse_iso_datetime(value: str | None) -> datetime | None:
    """Parse ISO-8601 timestamp (Z, offset, or naive assumed UTC) into aware UTC datetime."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def iso_to_local_date(value: str | None, tz_name: str | None = None) -> date | None:
    """Convert an ISO timestamp to a calendar date in the given timezone."""
    dt = parse_iso_datetime(value)
    if dt is None:
        return None
    return dt.astimezone(get_zoneinfo(tz_name)).date()


def today_in_tz(tz_name: str | None = None) -> date:
    """Return today's calendar date in the configured timezone."""
    return datetime.now(get_zoneinfo(tz_name)).date()


def normalize_remind_hours(value: Any) -> list[str]:
    """Validate and deduplicate HH:MM reminder slots."""
    if isinstance(value, str):
        parts = [p.strip() for p in re.split(r"[,;\s]+", value) if p.strip()]
    elif isinstance(value, list):
        parts = [str(p).strip() for p in value if str(p).strip()]
    else:
        return list(DEFAULT_REMIND_HOURS)

    cleaned: list[str] = []
    seen: set[str] = set()
    for part in parts:
        # Accept "9:05" by zero-padding hour to "09:05".
        if re.match(r"^\d:[0-5]\d$", part):
            part = "0" + part
        if _TIME_RE.match(part) and part not in seen:
            cleaned.append(part)
            seen.add(part)
    cleaned.sort()
    return cleaned or list(DEFAULT_REMIND_HOURS)


def normalize_deadline(value: Any) -> str | None:
    """Accept YYYY-MM-DD deadline strings or return None."""
    if not value or not isinstance(value, str):
        return None
    raw = value.strip()
    if not _DATE_RE.match(raw):
        return None
    try:
        date.fromisoformat(raw)
    except ValueError:
        return None
    return raw


def normalize_task(raw: Any) -> dict[str, Any] | None:
    """Normalize a single task item (supports v2.2 dicts and plain strings)."""
    now = utc_now_iso()
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        return {
            "id": str(uuid.uuid4()),
            "list": "PRIV",
            "text": text,
            "deadline": None,
            "remind": False,
            "created_at": now,
            "updated_at": now,
            "done_at": None,
            "deleted_at": None,
            "order": None,
        }
    if not isinstance(raw, dict):
        return None
    text = str(raw.get("text", "")).strip()
    if not text and not raw.get("deleted_at"):
        return None
    list_name = str(raw.get("list", "PRIV")).upper().strip()
    if list_name not in VALID_LISTS:
        list_name = "PRIV"
    raw_order = raw.get("order")
    order_val: int | None
    if isinstance(raw_order, bool) or raw_order is None:
        order_val = None
    else:
        try:
            order_val = int(raw_order)
        except (TypeError, ValueError):
            order_val = None

    created_at = str(raw.get("created_at") or now).strip() or now
    updated_at = str(raw.get("updated_at") or raw.get("done_at") or created_at).strip() or created_at
    done_at = str(raw["done_at"]).strip() if raw.get("done_at") else None
    deleted_at = str(raw["deleted_at"]).strip() if raw.get("deleted_at") else None

    return {
        "id": str(raw.get("id") or uuid.uuid4()),
        "list": list_name,
        "text": text,
        "deadline": normalize_deadline(raw.get("deadline")),
        "remind": bool(raw.get("remind", False)),
        "created_at": created_at,
        "updated_at": updated_at,
        "done_at": done_at,
        "deleted_at": deleted_at,
        "order": order_val,
    }


def normalize_dev_note(raw: Any) -> dict[str, Any] | None:
    """Normalize a single DEV note item."""
    now = utc_now_iso()
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        return {
            "id": str(uuid.uuid4()),
            "text": text,
            "created_at": now,
            "updated_at": now,
            "done_at": None,
            "deleted_at": None,
            "issue_number": None,
            "issue_url": None,
        }
    if not isinstance(raw, dict):
        return None
    text = str(raw.get("text", "")).strip()
    if not text and not raw.get("deleted_at"):
        return None
    created_at = str(raw.get("created_at") or now).strip() or now
    updated_at = str(raw.get("updated_at") or raw.get("done_at") or created_at).strip() or created_at
    done_at = str(raw["done_at"]).strip() if raw.get("done_at") else None
    deleted_at = str(raw["deleted_at"]).strip() if raw.get("deleted_at") else None

    issue_number_raw = raw.get("issue_number")
    issue_number: int | None = None
    if issue_number_raw is not None and not isinstance(issue_number_raw, bool):
        try:
            issue_number = int(issue_number_raw)
        except (TypeError, ValueError):
            issue_number = None
    issue_url = str(raw["issue_url"]).strip() if raw.get("issue_url") else None

    return {
        "id": str(raw.get("id") or uuid.uuid4()),
        "text": text,
        "created_at": created_at,
        "updated_at": updated_at,
        "done_at": done_at,
        "deleted_at": deleted_at,
        "issue_number": issue_number,
        "issue_url": issue_url,
    }


def normalize_settings(raw: Any) -> dict[str, Any]:
    """Normalize shared planner settings stored inside tasks.json."""
    if not isinstance(raw, dict):
        raw = {}
    tz_raw = str(raw.get("timezone") or DEFAULT_TIMEZONE).strip() or DEFAULT_TIMEZONE
    last_sent_raw = raw.get("last_sent_slots")
    last_sent: dict[str, str] = {}
    if isinstance(last_sent_raw, dict):
        for k, v in last_sent_raw.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip():
                last_sent[k.strip()] = v.strip()
    return {
        "timezone": tz_raw,
        "remind_hours": normalize_remind_hours(raw.get("remind_hours")),
        "settings_updated_at": str(raw.get("settings_updated_at") or "").strip() or None,
        "last_sent_slots": last_sent,
    }


def empty_state() -> dict[str, Any]:
    """Return a clean empty v3 planner state."""
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": utc_now_iso(),
        "settings": normalize_settings({}),
        "tasks": [],
        "dev_notes": [],
    }


def normalize_state(raw: Any) -> dict[str, Any]:
    """Normalize full Gist payload (supports v3 object, v2.2 list, or {"tasks": [...]})."""
    if raw is None:
        return empty_state()
    if isinstance(raw, list):
        tasks_raw = raw
        notes_raw: list[Any] = []
        settings_raw: dict[str, Any] = {}
        updated_at = utc_now_iso()
    elif isinstance(raw, dict):
        tasks_raw = raw.get("tasks", [])
        notes_raw = raw.get("dev_notes", [])
        settings_raw = raw.get("settings", {})
        updated_at = str(raw.get("updated_at") or utc_now_iso()).strip() or utc_now_iso()
    else:
        return empty_state()

    tasks = [t for item in (tasks_raw if isinstance(tasks_raw, list) else []) if (t := normalize_task(item))]
    notes = [n for item in (notes_raw if isinstance(notes_raw, list) else []) if (n := normalize_dev_note(item))]
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": updated_at,
        "settings": normalize_settings(settings_raw),
        "tasks": tasks,
        "dev_notes": notes,
    }


def _compare_ts(ts_a: str | None, ts_b: str | None) -> int:
    """Compare two ISO timestamps. Returns >0 if a newer, <0 if b newer, 0 if equal."""
    dt_a = parse_iso_datetime(ts_a)
    dt_b = parse_iso_datetime(ts_b)
    if dt_a is None and dt_b is None:
        return 0
    if dt_a is None:
        return -1
    if dt_b is None:
        return 1
    if dt_a > dt_b:
        return 1
    if dt_a < dt_b:
        return -1
    return 0


def _prune_old_tombstones(items: list[dict[str, Any]], now_utc: datetime) -> list[dict[str, Any]]:
    cutoff = now_utc - timedelta(days=TOMBSTONE_RETENTION_DAYS)
    kept: list[dict[str, Any]] = []
    for item in items:
        del_ts = parse_iso_datetime(item.get("deleted_at"))
        if del_ts is not None and del_ts < cutoff:
            continue
        kept.append(item)
    return kept


def _prune_sent_slots(slots: dict[str, str], now_utc: datetime) -> dict[str, str]:
    cutoff = now_utc - timedelta(days=SENT_SLOT_RETENTION_DAYS)
    kept: dict[str, str] = {}
    for key, val in slots.items():
        ts = parse_iso_datetime(val)
        if ts is not None and ts < cutoff:
            continue
        kept[key] = val
    return kept


def merge_states(local_raw: Any, remote_raw: Any, now_utc: datetime | None = None) -> dict[str, Any]:
    """Conflict-free per-item Last-Write-Wins merge for 3-device synchronization."""
    local = normalize_state(local_raw)
    remote = normalize_state(remote_raw)
    now_dt = now_utc or datetime.now(timezone.utc)

    # 1. Merge tasks by id
    task_map: dict[str, dict[str, Any]] = {}
    for item in remote["tasks"]:
        task_map[item["id"]] = copy.deepcopy(item)
    for item in local["tasks"]:
        existing = task_map.get(item["id"])
        if existing is None:
            task_map[item["id"]] = copy.deepcopy(item)
            continue
        cmp = _compare_ts(item.get("updated_at"), existing.get("updated_at"))
        if cmp > 0:
            task_map[item["id"]] = copy.deepcopy(item)
        elif cmp == 0:
            # Deterministic tie-break: tombstone wins over live item; otherwise local wins.
            if bool(item.get("deleted_at")) and not bool(existing.get("deleted_at")):
                task_map[item["id"]] = copy.deepcopy(item)
            elif bool(item.get("deleted_at")) == bool(existing.get("deleted_at")):
                task_map[item["id"]] = copy.deepcopy(item)

    merged_tasks = _prune_old_tombstones(list(task_map.values()), now_dt)

    # 2. Merge dev_notes by id (preserving issue link if only one side recorded it)
    note_map: dict[str, dict[str, Any]] = {}
    for item in remote["dev_notes"]:
        note_map[item["id"]] = copy.deepcopy(item)
    for item in local["dev_notes"]:
        existing = note_map.get(item["id"])
        if existing is None:
            note_map[item["id"]] = copy.deepcopy(item)
            continue
        cmp = _compare_ts(item.get("updated_at"), existing.get("updated_at"))
        if cmp > 0 or (cmp == 0 and (bool(item.get("deleted_at")) or not bool(existing.get("deleted_at")))):
            winner = copy.deepcopy(item)
            loser = existing
        else:
            winner = existing
            loser = item
        if winner.get("issue_number") is None and loser.get("issue_number") is not None:
            winner["issue_number"] = loser["issue_number"]
        if not winner.get("issue_url") and loser.get("issue_url"):
            winner["issue_url"] = loser["issue_url"]
        note_map[item["id"]] = winner

    merged_notes = _prune_old_tombstones(list(note_map.values()), now_dt)

    # 3. Merge settings (latest settings_updated_at wins config; union last_sent_slots)
    l_set = local["settings"]
    r_set = remote["settings"]
    s_cmp = _compare_ts(l_set.get("settings_updated_at"), r_set.get("settings_updated_at"))
    chosen_set = l_set if s_cmp >= 0 else r_set
    union_slots = dict(r_set.get("last_sent_slots", {}))
    union_slots.update(l_set.get("last_sent_slots", {}))
    merged_settings = {
        "timezone": chosen_set["timezone"],
        "remind_hours": list(chosen_set["remind_hours"]),
        "settings_updated_at": chosen_set.get("settings_updated_at"),
        "last_sent_slots": _prune_sent_slots(union_slots, now_dt),
    }

    latest_ts = local["updated_at"]
    if _compare_ts(remote["updated_at"], latest_ts) > 0:
        latest_ts = remote["updated_at"]

    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": latest_ts,
        "settings": merged_settings,
        "tasks": merged_tasks,
        "dev_notes": merged_notes,
    }


def make_task(
    list_name: str,
    text: str,
    deadline: str | None = None,
    remind: bool = False,
) -> dict[str, Any]:
    """Create a fresh normalized task dict."""
    now = utc_now_iso()
    norm_list = list_name.upper().strip()
    if norm_list not in VALID_LISTS:
        norm_list = "PRIV"
    return {
        "id": str(uuid.uuid4()),
        "list": norm_list,
        "text": text.strip(),
        "deadline": normalize_deadline(deadline),
        "remind": bool(remind),
        "created_at": now,
        "updated_at": now,
        "done_at": None,
        "deleted_at": None,
        "order": None,
    }


def make_dev_note(text: str) -> dict[str, Any]:
    """Create a fresh normalized DEV note dict."""
    now = utc_now_iso()
    return {
        "id": str(uuid.uuid4()),
        "text": text.strip(),
        "created_at": now,
        "updated_at": now,
        "done_at": None,
        "deleted_at": None,
        "issue_number": None,
        "issue_url": None,
    }
