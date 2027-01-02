"""Shared data schema, normalization, timezone helpers, and 3-device merge logic."""

from __future__ import annotations

import calendar
import copy
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

SCHEMA_VERSION = 3
DEFAULT_TIMEZONE = "Europe/Warsaw"
DEFAULT_REMIND_HOURS = ["09:05", "21:05"]
VALID_LISTS = ("EPAM", "PRIV")
WISH_FLAGS = ("P", "M", "S", "G")
TOMBSTONE_RETENTION_DAYS = 30
SENT_SLOT_RETENTION_DAYS = 14
SEED_TIMESTAMP = "2027-01-01T00:00:00Z"
LEGACY_REMIND_MIGRATION_CUTOFF = "2027-01-01T19:00:00Z"

# Recurring monthly bank transfers requested via DEV note (active through end of 2027).
DEFAULT_RECURRING_SERIES: tuple[dict[str, Any], ...] = (
    {
        "series_key": "przelew-bnp",
        "list": "PRIV",
        "text": "Przelew BNP",
        "kind": "monthly_last_day",
        "start_date": "2026-12-31",
        "end_date": "2027-12-31",
        "remind": True,
    },
    {
        "series_key": "przelew-ing",
        "list": "PRIV",
        "text": "Przelew ING",
        "kind": "monthly_last_day",
        "start_date": "2026-12-31",
        "end_date": "2027-12-31",
        "remind": True,
    },
    {
        "series_key": "przelew-ula",
        "list": "PRIV",
        "text": "Przelew ULA",
        "kind": "monthly_last_day",
        "start_date": "2026-12-31",
        "end_date": "2027-12-31",
        "remind": True,
    },
    {
        "series_key": "przelew-eon",
        "list": "PRIV",
        "text": "Przelew EON",
        "kind": "monthly_day",
        "day": 10,
        "start_date": "2027-01-10",
        "end_date": "2027-12-10",
        "remind": True,
    },
)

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


VALID_RECURRENCE_KINDS = ("monthly_last_day", "monthly_day", "every_n_days", "every_n_weeks")


def normalize_recurrence(raw: Any) -> dict[str, Any] | None:
    """Normalize optional recurrence metadata for single-active-instance recurring tasks."""
    if not isinstance(raw, dict):
        return None
    series_key = str(raw.get("series_key") or "").strip()
    kind = str(raw.get("kind") or "").strip()
    end_date = normalize_deadline(raw.get("end_date"))
    if not series_key or kind not in VALID_RECURRENCE_KINDS:
        return None
    out: dict[str, Any] = {
        "series_key": series_key,
        "kind": kind,
        "end_date": end_date,
    }
    if kind == "monthly_day":
        try:
            day_val = max(1, min(31, int(raw.get("day", 1))))
        except (TypeError, ValueError):
            return None
        out["day"] = day_val
    elif kind in ("every_n_days", "every_n_weeks"):
        try:
            interval = max(1, min(365, int(raw.get("interval", 1))))
        except (TypeError, ValueError):
            return None
        out["interval"] = interval
    return out


def format_recurrence_label(rec: dict[str, Any] | None) -> str:
    """Return short Polish label for UI badge/tooltip."""
    norm = normalize_recurrence(rec)
    if norm is None:
        return ""
    kind = norm["kind"]
    if kind == "monthly_last_day":
        return "co mies. (ost.)"
    if kind == "monthly_day":
        return f"co mies. ({norm['day']}.)"
    if kind == "every_n_weeks":
        n = norm["interval"]
        return "co tydz." if n == 1 else f"co {n} tyg."
    if kind == "every_n_days":
        n = norm["interval"]
        return "codziennie" if n == 1 else f"co {n} dni"
    return ""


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

    task: dict[str, Any] = {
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
    rec = normalize_recurrence(raw.get("recurrence"))
    if rec is not None:
        task["recurrence"] = rec
    if raw.get("superseded"):
        task["superseded"] = True
    return task


def _normalize_issue_state(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    low = value.strip().lower()
    return low if low in ("open", "closed") else None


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
            "issue_state": None,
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
    issue_state = _normalize_issue_state(raw.get("issue_state"))

    return {
        "id": str(raw.get("id") or uuid.uuid4()),
        "text": text,
        "created_at": created_at,
        "updated_at": updated_at,
        "done_at": done_at,
        "deleted_at": deleted_at,
        "issue_number": issue_number,
        "issue_url": issue_url,
        "issue_state": issue_state,
    }


_WISH_FLAG_TOKEN_RE = re.compile(r"(?:(?<=^)|(?<=\s))#([pmsgPMSG](?:,?[pmsgPMSG])*)(?=$|\s)")


def normalize_wish_flags(raw: Any) -> list[str]:
    """Normalize wish person flags to canonical subset of ('P', 'M', 'S', 'G')."""
    if not raw:
        return []
    found: set[str] = set()
    if isinstance(raw, str):
        for ch in raw.upper():
            if ch in WISH_FLAGS:
                found.add(ch)
    elif isinstance(raw, (list, tuple, set)):
        for item in raw:
            if isinstance(item, str):
                for ch in item.upper():
                    if ch in WISH_FLAGS:
                        found.add(ch)
    return [f for f in WISH_FLAGS if f in found]


def extract_wish_flags_from_text(text: str) -> tuple[str, list[str]]:
    """Extract optional #P/#M/#PM/#P,S flags from wish text."""
    found: list[str] = []

    def _repl(match: re.Match[str]) -> str:
        found.extend(match.group(1).upper().replace(",", ""))
        return " "

    cleaned = _WISH_FLAG_TOKEN_RE.sub(_repl, text or "")
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned, normalize_wish_flags(found)


def matches_wish_filter(item: dict[str, Any], selected_flags: list[str] | set[str] | tuple[str, ...], mode: str = "or") -> bool:
    """Return True if a wish item matches selected P/M/S/G filter flags (mode: 'or' | 'and')."""
    filt = normalize_wish_flags(list(selected_flags) if selected_flags else [])
    if not filt:
        return True
    item_flags = set(normalize_wish_flags(item.get("flags")))
    if mode == "and":
        return all(f in item_flags for f in filt)
    return any(f in item_flags for f in filt)


POLISH_MONTH_NAMES: dict[int, str] = {
    1: "Styczeń",
    2: "Luty",
    3: "Marzec",
    4: "Kwiecień",
    5: "Maj",
    6: "Czerwiec",
    7: "Lipiec",
    8: "Sierpień",
    9: "Wrzesień",
    10: "Październik",
    11: "Listopad",
    12: "Grudzień",
}


def format_month_label(ym: str) -> str:
    """Format 'YYYY-MM' as Polish label like 'Styczeń 2027'."""
    parts = (ym or "").split("-")
    if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
        month_num = int(parts[1])
        name = POLISH_MONTH_NAMES.get(month_num)
        if name:
            return f"{name} {parts[0]}"
    return ym or "—"


def partition_wishes(
    wishes: list[dict[str, Any]],
    today: date | None = None,
    tz_name: str | None = None,
) -> dict[str, Any]:
    """Split wishes into active view (uncompleted + done today) and monthly completed history."""
    ref = today or today_in_tz(tz_name)
    active_only: list[dict[str, Any]] = []
    done_today: list[dict[str, Any]] = []
    history: list[dict[str, Any]] = []

    for item in wishes or []:
        if item.get("deleted_at"):
            continue
        if not item.get("done_at"):
            active_only.append(item)
        else:
            history.append(item)
            if iso_to_local_date(item.get("done_at"), tz_name) == ref:
                done_today.append(item)

    active_only.sort(key=lambda w: (w.get("created_at") or "", w.get("id") or ""), reverse=True)
    done_today.sort(key=lambda w: (w.get("done_at") or "", w.get("id") or ""))
    history.sort(
        key=lambda w: parse_iso_datetime(w.get("done_at")) or parse_iso_datetime("1970-01-01T00:00:00Z"),
        reverse=True,
    )

    by_month_map: dict[str, list[dict[str, Any]]] = {}
    for item in history:
        d = iso_to_local_date(item.get("done_at"), tz_name)
        ym = f"{d.year:04d}-{d.month:02d}" if d else "0000-00"
        by_month_map.setdefault(ym, []).append(item)

    history_by_month = sorted(by_month_map.items(), key=lambda kv: kv[0], reverse=True)
    return {
        "active_only": active_only,
        "done_today": done_today,
        "active_view": active_only + done_today,
        "history": history,
        "history_by_month": history_by_month,
    }


def format_wish_share_text(
    wishes: list[dict[str, Any]],
    selected_flags: list[str] | set[str] | tuple[str, ...] | None = None,
    mode: str = "or",
    include_done: bool = False,
    today: date | None = None,
    tz_name: str | None = None,
) -> str:
    """Format compact plain-text wish list ready to copy/share to another person."""
    ref = today or today_in_tz(tz_name)
    filt = normalize_wish_flags(list(selected_flags) if selected_flags else [])
    if filt:
        sep = " + " if mode == "and" else ", "
        scope = sep.join(filt)
    else:
        scope = "Wszystkie"

    w_parts = partition_wishes(wishes or [], today=ref, tz_name=tz_name)
    base = w_parts["active_only"] + w_parts["history"] if include_done else w_parts["active_only"]
    visible = [w for w in base if matches_wish_filter(w, filt, mode=mode)]
    lines = [f"WISH ({scope}) — {ref.strftime('%d.%m.%Y')} ({len(visible)})"]
    for w in visible:
        mark = "☑" if w.get("done_at") else "☐"
        fl = normalize_wish_flags(w.get("flags"))
        suffix = f" [{'/'.join(fl)}]" if fl else ""
        lines.append(f"{mark} {w.get('text', '')}{suffix}")
    return "\n".join(lines)


def normalize_wish_item(raw: Any) -> dict[str, Any] | None:
    """Normalize a single WISH item (wishlist with optional P/M/S/G flags and done_at)."""
    now = utc_now_iso()
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        return {
            "id": str(uuid.uuid4()),
            "text": text,
            "flags": [],
            "created_at": now,
            "updated_at": now,
            "done_at": None,
            "deleted_at": None,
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
    return {
        "id": str(raw.get("id") or uuid.uuid4()),
        "text": text,
        "flags": normalize_wish_flags(raw.get("flags")),
        "created_at": created_at,
        "updated_at": updated_at,
        "done_at": done_at,
        "deleted_at": deleted_at,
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
    updated_at = str(raw.get("settings_updated_at") or "").strip() or None
    remind_hours = normalize_remind_hours(raw.get("remind_hours"))
    # One-time migration for Issue #4: upgrade pre-19:00Z default ["09:05", "18:05"] -> ["09:05", "21:05"].
    if remind_hours == ["09:05", "18:05"]:
        dt_upd = parse_iso_datetime(updated_at)
        cutoff = parse_iso_datetime(LEGACY_REMIND_MIGRATION_CUTOFF)
        if dt_upd is None or (cutoff is not None and dt_upd < cutoff):
            remind_hours = list(DEFAULT_REMIND_HOURS)
    return {
        "timezone": tz_raw,
        "remind_hours": remind_hours,
        "settings_updated_at": updated_at,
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
        "wish_items": [],
    }


def normalize_state(raw: Any) -> dict[str, Any]:
    """Normalize full Gist payload (supports v3 object, v2.2 list, or {"tasks": [...]})."""
    if raw is None:
        return empty_state()
    if isinstance(raw, list):
        tasks_raw = raw
        notes_raw: list[Any] = []
        wishes_raw: list[Any] = []
        settings_raw: dict[str, Any] = {}
        updated_at = utc_now_iso()
    elif isinstance(raw, dict):
        tasks_raw = raw.get("tasks", [])
        notes_raw = raw.get("dev_notes", [])
        wishes_raw = raw.get("wish_items", [])
        settings_raw = raw.get("settings", {})
        updated_at = str(raw.get("updated_at") or utc_now_iso()).strip() or utc_now_iso()
    else:
        return empty_state()

    tasks = [t for item in (tasks_raw if isinstance(tasks_raw, list) else []) if (t := normalize_task(item))]
    notes = [n for item in (notes_raw if isinstance(notes_raw, list) else []) if (n := normalize_dev_note(item))]
    wishes = [w for item in (wishes_raw if isinstance(wishes_raw, list) else []) if (w := normalize_wish_item(item))]
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": updated_at,
        "settings": normalize_settings(settings_raw),
        "tasks": tasks,
        "dev_notes": notes,
        "wish_items": wishes,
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
        if (
            winner.get("issue_state") is None
            and loser.get("issue_state") is not None
            and bool(winner.get("done_at")) == bool(loser.get("done_at"))
        ):
            winner["issue_state"] = loser["issue_state"]
        note_map[item["id"]] = winner

    merged_notes = _prune_old_tombstones(list(note_map.values()), now_dt)

    # 3. Merge wish_items by id (LWW + tombstone)
    wish_map: dict[str, dict[str, Any]] = {}
    for item in remote["wish_items"]:
        wish_map[item["id"]] = copy.deepcopy(item)
    for item in local["wish_items"]:
        existing = wish_map.get(item["id"])
        if existing is None:
            wish_map[item["id"]] = copy.deepcopy(item)
            continue
        cmp = _compare_ts(item.get("updated_at"), existing.get("updated_at"))
        if cmp > 0 or (cmp == 0 and (bool(item.get("deleted_at")) or not bool(existing.get("deleted_at")))):
            wish_map[item["id"]] = copy.deepcopy(item)

    merged_wishes = _prune_old_tombstones(list(wish_map.values()), now_dt)

    # 4. Merge settings (latest settings_updated_at wins config; union last_sent_slots)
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
        "wish_items": merged_wishes,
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
        "issue_state": None,
    }


def make_wish_item(text: str, flags: list[str] | tuple[str, ...] | None = None) -> dict[str, Any]:
    """Create a fresh normalized WISH item dict."""
    now = utc_now_iso()
    return {
        "id": str(uuid.uuid4()),
        "text": text.strip(),
        "flags": normalize_wish_flags(flags or []),
        "created_at": now,
        "updated_at": now,
        "done_at": None,
        "deleted_at": None,
    }


def get_series_key(task: dict[str, Any]) -> str | None:
    """Return recurrence series_key for a recurring task, or None."""
    rec = task.get("recurrence")
    if isinstance(rec, dict):
        key = str(rec.get("series_key") or "").strip()
        return key or None
    return None


def next_recurrence_date(deadline_str: str, recurrence: dict[str, Any]) -> str | None:
    """Compute next recurring deadline respecting end_date (monthly, every N weeks, or every N days)."""
    dl_norm = normalize_deadline(deadline_str)
    rec = normalize_recurrence(recurrence)
    if not dl_norm or rec is None:
        return None
    cur = date.fromisoformat(dl_norm)
    kind = rec["kind"]
    if kind == "every_n_days":
        nxt_date = cur + timedelta(days=int(rec["interval"]))
    elif kind == "every_n_weeks":
        nxt_date = cur + timedelta(weeks=int(rec["interval"]))
    else:
        year = cur.year + (1 if cur.month == 12 else 0)
        month = 1 if cur.month == 12 else cur.month + 1
        last_day = calendar.monthrange(year, month)[1]
        target_day = last_day if kind == "monthly_last_day" else min(int(rec["day"]), last_day)
        nxt_date = date(year, month, target_day)
    nxt = nxt_date.isoformat()
    end_date = rec.get("end_date")
    if end_date and nxt > end_date:
        return None
    return nxt


def ensure_recurring_series(
    state: dict[str, Any],
    series_defs: tuple[dict[str, Any], ...] = DEFAULT_RECURRING_SERIES,
) -> bool:
    """Ensure every recurring series has at most one active instance, spawning next only after done.

    Uses deterministic IDs (recurring-<series_key>-<deadline>) and a fixed seed timestamp
    so PC, laptop, and phone never create duplicates when syncing concurrently.
    Returns True if state['tasks'] was modified.
    """
    tasks = state.setdefault("tasks", [])
    by_id: dict[str, dict[str, Any]] = {str(t.get("id")): t for t in tasks if t.get("id")}
    tz_name = str((state.get("settings") or {}).get("timezone") or DEFAULT_TIMEZONE)
    changed = False

    def _build_instance(spec: dict[str, Any], deadline_str: str, is_initial: bool) -> dict[str, Any]:
        rec: dict[str, Any] = {
            "series_key": spec["series_key"],
            "kind": spec["kind"],
            "end_date": spec.get("end_date"),
        }
        if spec["kind"] == "monthly_day":
            rec["day"] = int(spec["day"])
        elif spec["kind"] in ("every_n_days", "every_n_weeks"):
            rec["interval"] = int(spec["interval"])
        ts = SEED_TIMESTAMP if is_initial else utc_now_iso()
        return {
            "id": f"recurring-{spec['series_key']}-{deadline_str}",
            "list": spec.get("list", "PRIV"),
            "text": spec["text"],
            "deadline": deadline_str,
            "remind": bool(spec.get("remind", True)),
            "created_at": ts,
            "updated_at": ts,
            "done_at": None,
            "deleted_at": None,
            "order": None,
            "recurrence": rec,
        }

    def _spawn_or_revive(spec: dict[str, Any], deadline_str: str, is_initial: bool) -> bool:
        new_id = f"recurring-{spec['series_key']}-{deadline_str}"
        existing = by_id.get(new_id)
        if existing is None:
            inst = _build_instance(spec, deadline_str, is_initial=is_initial)
            tasks.append(inst)
            by_id[new_id] = inst
            return True
        # Revive an instance that was only tombstoned when undoing completion (Issue #18).
        if existing.get("deleted_at") and existing.get("superseded"):
            now = utc_now_iso()
            existing["list"] = spec.get("list", "PRIV")
            existing["text"] = spec["text"]
            existing["deadline"] = deadline_str
            existing["remind"] = bool(spec.get("remind", True))
            rec_copy: dict[str, Any] = {
                "series_key": spec["series_key"],
                "kind": spec["kind"],
                "end_date": spec.get("end_date"),
            }
            if spec["kind"] == "monthly_day":
                rec_copy["day"] = int(spec["day"])
            elif spec["kind"] in ("every_n_days", "every_n_weeks"):
                rec_copy["interval"] = int(spec["interval"])
            existing["recurrence"] = rec_copy
            existing["done_at"] = None
            existing["deleted_at"] = None
            existing.pop("superseded", None)
            existing["updated_at"] = now
            return True
        return False

    def _spec_from_latest(key: str, latest: dict[str, Any], fallback: dict[str, Any] | None = None) -> dict[str, Any]:
        rec = latest["recurrence"]
        return {
            "series_key": key,
            "list": latest.get("list", (fallback or {}).get("list", "PRIV")),
            "text": latest.get("text") or (fallback or {}).get("text", ""),
            "kind": rec["kind"],
            "end_date": rec.get("end_date"),
            "day": rec.get("day", (fallback or {}).get("day", 1)),
            "interval": rec.get("interval", (fallback or {}).get("interval", 1)),
            "remind": latest.get("remind", (fallback or {}).get("remind", True)),
        }

    # Check both built-in default series and any custom recurring series present in tasks.
    known_keys: set[str] = set()
    for spec in series_defs:
        key = spec["series_key"]
        known_keys.add(key)
        series_tasks = [t for t in tasks if get_series_key(t) == key and not (t.get("deleted_at") and t.get("superseded"))]
        if not series_tasks:
            if _spawn_or_revive(spec, spec["start_date"], is_initial=True):
                changed = True
            continue
        if any(not t.get("deleted_at") and not t.get("done_at") for t in series_tasks):
            continue
        latest = max(series_tasks, key=lambda t: (t.get("deadline") or "", t.get("created_at") or ""))
        if latest.get("deleted_at"):
            continue
        if latest.get("done_at") and latest.get("deadline"):
            nxt = next_recurrence_date(latest["deadline"], latest["recurrence"])
            if nxt is not None:
                merged_spec = _spec_from_latest(key, latest, fallback=spec)
                if _spawn_or_revive(merged_spec, nxt, is_initial=False):
                    changed = True

    # Also advance any user-defined recurring series not listed in DEFAULT_RECURRING_SERIES.
    custom_keys = {k for t in tasks if (k := get_series_key(t)) and k not in known_keys}
    for key in sorted(custom_keys):
        series_tasks = [t for t in tasks if get_series_key(t) == key and not (t.get("deleted_at") and t.get("superseded"))]
        if not series_tasks:
            continue
        if any(not t.get("deleted_at") and not t.get("done_at") for t in series_tasks):
            continue
        latest = max(series_tasks, key=lambda t: (t.get("deadline") or "", t.get("created_at") or ""))
        if latest.get("deleted_at") or not latest.get("done_at"):
            continue
        rec = latest["recurrence"]
        base_dl = latest.get("deadline") or iso_to_local_date(latest.get("done_at"), tz_name)
        base_str = base_dl if isinstance(base_dl, str) else (base_dl.isoformat() if base_dl else today_in_tz(tz_name).isoformat())
        nxt = next_recurrence_date(base_str, rec)
        if nxt is not None:
            merged_spec = _spec_from_latest(key, latest)
            if _spawn_or_revive(merged_spec, nxt, is_initial=False):
                changed = True

    return changed


def handle_recurring_toggle_done(state: dict[str, Any], task: dict[str, Any], now_iso: str | None = None) -> None:
    """Toggle task done state safely for recurring tasks (Issue #18).

    When completing a task, spawns/revives the next occurrence immediately.
    When undoing completion, marks untouched auto-spawned future occurrences as superseded
    tombstones so editing the deadline and completing again computes the new next date cleanly.
    """
    now = now_iso or utc_now_iso()
    was_done = bool(task.get("done_at"))
    task["done_at"] = None if was_done else now
    task["updated_at"] = now
    skey = get_series_key(task)
    if not skey:
        return
    if not was_done:
        ensure_recurring_series(state)
        return
    prefix = f"recurring-{skey}-"
    task_dl = task.get("deadline") or ""
    for other in state.get("tasks") or []:
        if other is task or get_series_key(other) != skey:
            continue
        if other.get("deleted_at") or other.get("done_at"):
            continue
        other_id = str(other.get("id") or "")
        other_dl = other.get("deadline") or ""
        if other_id.startswith(prefix) and (not task_dl or other_dl > task_dl):
            other["deleted_at"] = now
            other["updated_at"] = now
            other["superseded"] = True
