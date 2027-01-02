"""Command parser, deadline handling, sorting, manual ordering, and view partitioning."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from .models import (
    extract_wish_flags_from_text,
    get_series_key,
    iso_to_local_date,
    parse_iso_datetime,
    today_in_tz,
    utc_now_iso,
)

_WEEKDAYS: dict[str, int] = {
    "pn": 0,
    "pon": 0,
    "wt": 1,
    "sr": 2,
    "śr": 2,
    "cz": 3,
    "czw": 3,
    "pt": 4,
    "sb": 5,
    "sob": 5,
    "nd": 6,
    "ndz": 6,
    "niedz": 6,
}

_CLEAR_DEADLINE_TOKENS = {"brak", "-", "usun", "usuń", "clear", "none"}

# Match @token only at start or preceded by whitespace so e-mails (jan@firma.pl) are untouched.
_DATE_TOKEN_RE = re.compile(
    r"(?:(?<=^)|(?<=\s))@(dzis|dziś|jutro|pn|pon|wt|sr|śr|cz|czw|pt|sb|sob|nd|ndz|niedz"
    r"|\d{1,2}\.\d{1,2}|\d{4}-\d{2}-\d{2})(?=$|\s)",
    re.IGNORECASE,
)

# Trailing/standalone reminder marker "!" (e.g. "+e Wysłać raport @jutro !")
_REMIND_MARKER_RE = re.compile(r"(?:(?<=^)|(?<=\s))(!|!przyp|@przyp|przyp)(?=$|\s)", re.IGNORECASE)


@dataclass
class ParsedCommand:
    action: str
    args: dict[str, Any]


def capitalize_first(text: str) -> str:
    """Capitalize only the first character while keeping acronyms (PR, API, EPAM, Jira)."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    return cleaned[0].upper() + cleaned[1:]


def parse_deadline_token(token: str, today: date | None = None) -> str | None:
    """Parse a single @deadline token into YYYY-MM-DD (without @pojutrze by design)."""
    if not token:
        return None
    ref = today or today_in_tz()
    raw = token.strip().lstrip("@").lower()
    if raw in ("dzis", "dziś"):
        return ref.isoformat()
    if raw == "jutro":
        return (ref + timedelta(days=1)).isoformat()
    if raw in _WEEKDAYS:
        target_wd = _WEEKDAYS[raw]
        delta = (target_wd - ref.weekday()) % 7
        if delta == 0:
            delta = 7
        return (ref + timedelta(days=delta)).isoformat()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        try:
            return date.fromisoformat(raw).isoformat()
        except ValueError:
            return None
    m_dm = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", raw)
    if m_dm:
        day_num, month_num = int(m_dm.group(1)), int(m_dm.group(2))
        try:
            candidate = date(ref.year, month_num, day_num)
        except ValueError:
            return None
        if candidate < ref:
            try:
                candidate = date(ref.year + 1, month_num, day_num)
            except ValueError:
                return None
        return candidate.isoformat()
    return None


def extract_deadline_and_remind(text: str, today: date | None = None) -> tuple[str, str | None, bool]:
    """Extract optional @deadline and ! reminder marker from freeform task text."""
    deadline: str | None = None
    remind = False

    def _replace_date(match: re.Match[str]) -> str:
        nonlocal deadline
        parsed = parse_deadline_token(match.group(0), today=today)
        if parsed is not None and deadline is None:
            deadline = parsed
            return " "
        return match.group(0)

    working = _DATE_TOKEN_RE.sub(_replace_date, text)

    def _replace_remind(match: re.Match[str]) -> str:
        nonlocal remind
        token = match.group(1).lower()
        if token in ("!", "!przyp", "@przyp"):
            remind = True
            return " "
        return match.group(0)

    working = _REMIND_MARKER_RE.sub(_replace_remind, working)
    working = re.sub(r"\s+", " ", working).strip()
    return working, deadline, remind


def format_deadline_badge(deadline_str: str | None, today: date | None = None) -> tuple[str, str]:
    """Return (label, kind) for UI badge: overdue | today | tomorrow | future | none."""
    if not deadline_str:
        return "", "none"
    ref = today or today_in_tz()
    try:
        dl = date.fromisoformat(deadline_str)
    except ValueError:
        return "", "none"
    if dl < ref:
        return dl.strftime("%d.%m"), "overdue"
    if dl == ref:
        return "DZIŚ", "today"
    if dl == ref + timedelta(days=1):
        return "JUTRO", "tomorrow"
    return dl.strftime("%d.%m"), "future"


_INDEX_FIRST_COMMANDS = {
    "ok",
    "done",
    "zrobione",
    "przyp",
    "remind",
    "bell",
    "dzwonek",
    "up",
    "gora",
    "góra",
    "down",
    "dol",
    "dół",
    "termin",
    "edytuj",
    "przenies",
    "przenieś",
    "mv",
    "usun",
    "usuń",
    "del",
    "przywroc",
    "przywróć",
    "restore",
}


def parse_command(raw: str, today: date | None = None) -> ParsedCommand:
    """Parse case-insensitive command bar input into a structured ParsedCommand."""
    text = raw.strip()
    if not text:
        return ParsedCommand("empty", {})

    lower = text.lower()

    # Exact navigation / info commands
    if lower in ("pomoc", "help", "?"):
        return ParsedCommand("help", {})
    if lower in ("log", "historia", "hist"):
        return ParsedCommand("history", {})
    if lower in ("lista", "back", "zadania"):
        return ParsedCommand("list", {})
    if lower in ("dev", "notatki", "notes"):
        return ParsedCommand("dev", {})
    if lower in ("wish", "marzenia", "wishlist"):
        return ParsedCommand("wish", {})
    if lower in ("ustawienia", "settings", "config"):
        return ParsedCommand("settings", {})

    tokens = text.split(maxsplit=2)
    # Commutativity (Issue #2): allow `<nr> <cmd> [args...]` as an alias for `<cmd> <nr> [args...]`.
    if len(tokens) >= 2 and tokens[0].isdigit() and tokens[1].lower() in _INDEX_FIRST_COMMANDS:
        cmd = tokens[1].lower()
        rest = f"{tokens[0]} {tokens[2]}".strip() if len(tokens) == 3 else tokens[0]
    else:
        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        rest = parts[1].strip() if len(parts) > 1 else ""

    # Adding tasks
    if cmd == "+e":
        body, dl, remind = extract_deadline_and_remind(rest, today=today)
        body = capitalize_first(body)
        if not body:
            return ParsedCommand("error", {"message": "Podaj treść zadania po +e"})
        return ParsedCommand("add", {"list": "EPAM", "text": body, "deadline": dl, "remind": remind})

    if cmd in ("+p", "+", "dodaj"):
        body, dl, remind = extract_deadline_and_remind(rest, today=today)
        body = capitalize_first(body)
        if not body:
            return ParsedCommand("error", {"message": f"Podaj treść zadania po {cmd}"})
        return ParsedCommand("add", {"list": "PRIV", "text": body, "deadline": dl, "remind": remind})

    # Adding DEV note from command bar anywhere
    if cmd in ("+d", "dev+"):
        body = capitalize_first(rest)
        if not body:
            return ParsedCommand("error", {"message": "Podaj treść notatki po +d"})
        return ParsedCommand("add_dev", {"text": body})

    # Adding WISH item from command bar anywhere
    if cmd in ("+w", "wish+"):
        body_raw, flags = extract_wish_flags_from_text(rest)
        body = capitalize_first(body_raw)
        if not body:
            return ParsedCommand("error", {"message": "Podaj treść marzenia po +w"})
        args: dict[str, Any] = {"text": body}
        if flags:
            args["flags"] = flags
        return ParsedCommand("add_wish", args)

    # Toggle done
    if cmd in ("ok", "done", "zrobione"):
        idx = _parse_index(rest)
        if idx is None:
            return ParsedCommand("error", {"message": "Użycie: ok <nr>"})
        return ParsedCommand("done", {"index": idx})

    # Toggle Android reminder flag
    if cmd in ("przyp", "remind", "bell", "dzwonek"):
        idx = _parse_index(rest)
        if idx is None:
            return ParsedCommand("error", {"message": "Użycie: przyp <nr>"})
        return ParsedCommand("toggle_remind", {"index": idx})

    # Swap / reorder
    if cmd in ("prio", "zamien", "zamień", "swap"):
        nums = rest.split()
        if len(nums) != 2:
            return ParsedCommand("error", {"message": "Użycie: prio <nr1> <nr2>"})
        i1, i2 = _parse_index(nums[0]), _parse_index(nums[1])
        if i1 is None or i2 is None:
            return ParsedCommand("error", {"message": "Numery muszą być liczbami dodatnimi"})
        return ParsedCommand("swap", {"index1": i1, "index2": i2})

    if cmd in ("up", "gora", "góra"):
        idx = _parse_index(rest)
        if idx is None:
            return ParsedCommand("error", {"message": "Użycie: up <nr>"})
        return ParsedCommand("move_rel", {"index": idx, "delta": -1})

    if cmd in ("down", "dol", "dół"):
        idx = _parse_index(rest)
        if idx is None:
            return ParsedCommand("error", {"message": "Użycie: down <nr>"})
        return ParsedCommand("move_rel", {"index": idx, "delta": 1})

    # Deadline update
    if cmd == "termin":
        tparts = rest.split(maxsplit=1)
        if len(tparts) != 2:
            return ParsedCommand("error", {"message": "Użycie: termin <nr> <@termin|brak>"})
        idx = _parse_index(tparts[0])
        if idx is None:
            return ParsedCommand("error", {"message": "Nieprawidłowy numer zadania"})
        token = tparts[1].strip().lower()
        if token in _CLEAR_DEADLINE_TOKENS:
            return ParsedCommand("deadline", {"index": idx, "deadline": None})
        parsed = parse_deadline_token(token, today=today)
        if parsed is None:
            return ParsedCommand("error", {"message": f"Nie rozpoznano terminu: {tparts[1]}"})
        return ParsedCommand("deadline", {"index": idx, "deadline": parsed})

    # Edit text (and optionally deadline / remind)
    if cmd == "edytuj":
        eparts = rest.split(maxsplit=1)
        if len(eparts) != 2:
            return ParsedCommand("error", {"message": "Użycie: edytuj <nr> <treść> [@termin]"})
        idx = _parse_index(eparts[0])
        if idx is None:
            return ParsedCommand("error", {"message": "Nieprawidłowy numer zadania"})
        raw_body = eparts[1].strip()
        has_date_token = bool(_DATE_TOKEN_RE.search(raw_body))
        has_remind_token = bool(re.search(r"(?:(?<=^)|(?<=\s))(!|!przyp|@przyp)(?=$|\s)", raw_body, re.IGNORECASE))
        body, dl, remind = extract_deadline_and_remind(raw_body, today=today)
        body = capitalize_first(body)
        if not body:
            return ParsedCommand("error", {"message": "Treść zadania nie może być pusta"})
        return ParsedCommand(
            "edit",
            {
                "index": idx,
                "text": body,
                "deadline": dl,
                "update_deadline": has_date_token,
                "remind": remind,
                "update_remind": has_remind_token,
            },
        )

    # Move between EPAM / PRIV / DEV
    if cmd in ("przenies", "przenieś", "mv"):
        mparts = rest.split()
        if len(mparts) != 2:
            return ParsedCommand("error", {"message": "Użycie: przenies <nr> <epam|priv|dev>"})
        idx = _parse_index(mparts[0])
        target = mparts[1].upper()
        if idx is None or target not in ("EPAM", "PRIV", "DEV"):
            return ParsedCommand("error", {"message": "Użycie: przenies <nr> <epam|priv|dev>"})
        return ParsedCommand("move_list", {"index": idx, "list": target})

    # Delete
    if cmd in ("usun", "usuń", "del"):
        idx = _parse_index(rest)
        if idx is None:
            return ParsedCommand("error", {"message": "Użycie: usun <nr>"})
        return ParsedCommand("delete", {"index": idx})

    # Restore from history
    if cmd in ("przywroc", "przywróć", "restore"):
        idx = _parse_index(rest)
        if idx is None:
            return ParsedCommand("error", {"message": "Użycie: przywroc <nr>"})
        return ParsedCommand("restore", {"index": idx})

    # Search history
    if cmd in ("szukaj", "find"):
        return ParsedCommand("search", {"query": rest})

    return ParsedCommand("error", {"message": f"Nieznana komenda: {cmd} (wpisz: pomoc)"})


def _parse_index(raw: str) -> int | None:
    try:
        val = int(raw.strip())
    except ValueError:
        return None
    return val if val >= 1 else None


def is_task_visible_active(task: dict[str, Any]) -> bool:
    return not task.get("deleted_at") and not task.get("done_at")


def is_task_done_today(task: dict[str, Any], today: date | None = None, tz_name: str | None = None) -> bool:
    if task.get("deleted_at") or not task.get("done_at"):
        return False
    ref = today or today_in_tz(tz_name)
    return iso_to_local_date(task.get("done_at"), tz_name) == ref


def is_task_in_history(task: dict[str, Any], today: date | None = None, tz_name: str | None = None) -> bool:
    if task.get("deleted_at") or not task.get("done_at"):
        return False
    ref = today or today_in_tz(tz_name)
    done_date = iso_to_local_date(task.get("done_at"), tz_name)
    return done_date is not None and done_date < ref


def _active_sort_key(task: dict[str, Any]) -> tuple[Any, ...]:
    order = task.get("order")
    if order is not None:
        return (0, int(order), "", task.get("created_at") or "", task.get("id") or "")
    dl = task.get("deadline")
    if dl:
        return (1, 0, dl, task.get("created_at") or "", task.get("id") or "")
    return (1, 1, "9999-99-99", task.get("created_at") or "", task.get("id") or "")


def partition_tasks(
    tasks: list[dict[str, Any]],
    today: date | None = None,
    tz_name: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Split tasks into EPAM/PRIV (active + done today) and History (done before today).

    Guarantees at most one active instance per recurring `series_key` (earliest deadline).
    """
    ref = today or today_in_tz(tz_name)
    result: dict[str, list[dict[str, Any]]] = {"EPAM": [], "PRIV": [], "HISTORY": []}

    active_by_list: dict[str, list[dict[str, Any]]] = {"EPAM": [], "PRIV": []}
    done_today_by_list: dict[str, list[dict[str, Any]]] = {"EPAM": [], "PRIV": []}
    earliest_active_by_series: dict[str, dict[str, Any]] = {}

    for task in tasks:
        if task.get("deleted_at"):
            continue
        list_name = task.get("list") if task.get("list") in ("EPAM", "PRIV") else "PRIV"
        if not task.get("done_at"):
            skey = get_series_key(task)
            if skey:
                prev = earliest_active_by_series.get(skey)
                if prev is None or (task.get("deadline") or "9999-99-99", task.get("id") or "") < (
                    prev.get("deadline") or "9999-99-99",
                    prev.get("id") or "",
                ):
                    earliest_active_by_series[skey] = task
            else:
                active_by_list[list_name].append(task)
        elif is_task_done_today(task, today=ref, tz_name=tz_name):
            done_today_by_list[list_name].append(task)
        else:
            result["HISTORY"].append(task)

    for task in earliest_active_by_series.values():
        list_name = task.get("list") if task.get("list") in ("EPAM", "PRIV") else "PRIV"
        active_by_list[list_name].append(task)

    for ln in ("EPAM", "PRIV"):
        active_by_list[ln].sort(key=_active_sort_key)
        done_today_by_list[ln].sort(key=lambda t: (t.get("done_at") or "", t.get("id") or ""))
        result[ln] = active_by_list[ln] + done_today_by_list[ln]

    result["HISTORY"].sort(
        key=lambda t: parse_iso_datetime(t.get("done_at")) or parse_iso_datetime("1970-01-01T00:00:00Z"),
        reverse=True,
    )
    return result


def insert_task_respecting_order(tasks: list[dict[str, Any]], new_task: dict[str, Any]) -> None:
    """Insert a new task nicely when the section already uses manual `order` values."""
    ln = new_task["list"]
    active = [t for t in tasks if is_task_visible_active(t) and t.get("list") == ln]
    uses_order = any(t.get("order") is not None for t in active)
    if not uses_order:
        tasks.append(new_task)
        return

    active.sort(key=_active_sort_key)
    insert_pos = len(active)
    new_dl = new_task.get("deadline")
    if new_dl:
        for idx, existing in enumerate(active):
            ex_dl = existing.get("deadline")
            if ex_dl is None or ex_dl > new_dl:
                insert_pos = idx
                break
    active.insert(insert_pos, new_task)
    now = utc_now_iso()
    for pos, item in enumerate(active):
        if item is not new_task and item.get("order") != pos:
            item["order"] = pos
            item["updated_at"] = now
        elif item is new_task:
            item["order"] = pos
    tasks.append(new_task)


def reindex_list_order(tasks: list[dict[str, Any]], list_name: str, now_iso: str | None = None) -> list[dict[str, Any]]:
    """Assign consecutive order integers to active tasks in a list."""
    now = now_iso or utc_now_iso()
    active = [t for t in tasks if is_task_visible_active(t) and t.get("list") == list_name]
    active.sort(key=_active_sort_key)
    for pos, item in enumerate(active):
        item["order"] = pos
        item["updated_at"] = now
    return active


def swap_tasks(tasks: list[dict[str, Any]], task_a: dict[str, Any], task_b: dict[str, Any]) -> None:
    """Swap two active tasks (even across EPAM and PRIV)."""
    if task_a is task_b:
        return
    now = utc_now_iso()
    list_a = task_a["list"]
    list_b = task_b["list"]

    if list_a == list_b:
        active = reindex_list_order(tasks, list_a, now_iso=now)
        idx_a = active.index(task_a)
        idx_b = active.index(task_b)
        active[idx_a], active[idx_b] = active[idx_b], active[idx_a]
        for pos, item in enumerate(active):
            item["order"] = pos
            item["updated_at"] = now
    else:
        active_a = reindex_list_order(tasks, list_a, now_iso=now)
        active_b = reindex_list_order(tasks, list_b, now_iso=now)
        idx_a = active_a.index(task_a)
        idx_b = active_b.index(task_b)
        task_a["list"], task_b["list"] = list_b, list_a
        active_a[idx_a] = task_b
        active_b[idx_b] = task_a
        for pos, item in enumerate(active_a):
            item["order"] = pos
            item["updated_at"] = now
        for pos, item in enumerate(active_b):
            item["order"] = pos
            item["updated_at"] = now


def move_task_relative(tasks: list[dict[str, Any]], task: dict[str, Any], delta: int) -> bool:
    """Move an active task up (-1) or down (+1) within its own section (ignoring deadlines)."""
    if delta not in (-1, 1) or not is_task_visible_active(task):
        return False
    active = [t for t in tasks if is_task_visible_active(t) and t.get("list") == task["list"]]
    active.sort(key=_active_sort_key)
    try:
        cur = active.index(task)
    except ValueError:
        return False
    target = cur + delta
    if target < 0 or target >= len(active):
        return False
    now = utc_now_iso()
    active[cur], active[target] = active[target], active[cur]
    for pos, item in enumerate(active):
        item["order"] = pos
        item["updated_at"] = now
    return True
