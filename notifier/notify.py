"""Scheduled daily push notifier sending Task Organizer digests to ntfy (stdlib only)."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# Allow running directly as `python notifier/notify.py` from repo root.
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from desktop.models import (  # noqa: E402
    DEFAULT_REMIND_HOURS,
    DEFAULT_TIMEZONE,
    ensure_recurring_series,
    get_series_key,
    get_zoneinfo,
    merge_states,
    normalize_remind_hours,
    utc_now_iso,
)
from desktop.sync import DEFAULT_REPO, GistClient, GitHubIssuesClient, reconcile_done_dev_issues  # noqa: E402

WINDOW_MINUTES = 120


def find_due_slot(
    now_utc: datetime,
    tz_name: str,
    remind_hours: list[str],
    last_sent_slots: dict[str, str],
    window_minutes: int = WINDOW_MINUTES,
) -> tuple[str, str] | None:
    """Return (slot_key, hhmm) if current local time falls inside an unsent reminder slot window."""
    tz = get_zoneinfo(tz_name)
    now_local = now_utc.astimezone(tz)
    today_str = now_local.date().isoformat()

    for hhmm in normalize_remind_hours(remind_hours):
        hour_s, min_s = hhmm.split(":", 1)
        slot_local = now_local.replace(
            hour=int(hour_s),
            minute=int(min_s),
            second=0,
            microsecond=0,
        )
        slot_key = f"{today_str}@{hhmm}"
        if slot_key in last_sent_slots:
            continue
        if slot_local <= now_local <= slot_local + timedelta(minutes=window_minutes):
            return slot_key, hhmm
    return None


def select_reminder_tasks(state: dict[str, Any], today_str: str) -> list[dict[str, Any]]:
    """Return active tasks flagged with remind=True that are overdue, due today, or undated.

    Ensures at most one active task per recurring `series_key` (earliest deadline).
    """
    selected: list[dict[str, Any]] = []
    earliest_by_series: dict[str, dict[str, Any]] = {}
    for task in state.get("tasks") or []:
        if task.get("deleted_at") or task.get("done_at"):
            continue
        skey = get_series_key(task)
        if skey:
            prev = earliest_by_series.get(skey)
            if prev is None or (task.get("deadline") or "9999-99-99", task.get("id") or "") < (
                prev.get("deadline") or "9999-99-99",
                prev.get("id") or "",
            ):
                earliest_by_series[skey] = task
            continue
        if not task.get("remind"):
            continue
        dl = task.get("deadline")
        if dl is None or dl <= today_str:
            selected.append(task)

    for task in earliest_by_series.values():
        if not task.get("remind"):
            continue
        dl = task.get("deadline")
        if dl is None or dl <= today_str:
            selected.append(task)

    def _sort_key(t: dict[str, Any]) -> tuple[int, str, int, str]:
        dl = t.get("deadline")
        if dl and dl < today_str:
            bucket = 0
        elif dl == today_str:
            bucket = 1
        else:
            bucket = 2
        list_rank = 0 if t.get("list") == "EPAM" else 1
        return (bucket, dl or "9999-99-99", list_rank, str(t.get("created_at") or ""))

    selected.sort(key=_sort_key)
    return selected


def build_ntfy_payload(
    topic: str,
    tasks: list[dict[str, Any]],
    slot_label: str,
    today_str: str,
    pwa_url: str = "",
    force_test: bool = False,
) -> dict[str, Any]:
    """Build UTF-8 JSON payload for ntfy root endpoint (avoids HTTP Latin-1 header bugs)."""
    count = len(tasks)
    if count == 0 and force_test:
        title = "Zadania — test powiadomień"
        message = f"Połączenie z ntfy działa poprawnie (slot {slot_label}). Brak oznaczonych zadań na dziś."
        tags = ["white_check_mark"]
        priority = 3
    else:
        is_evening = slot_label >= "16:00"
        title = (
            f"Wieczorne przypomnienie ({count})"
            if is_evening
            else f"Zadania na dziś ({count})"
        )
        lines: list[str] = []
        has_overdue = False
        for t in tasks[:12]:
            dl = t.get("deadline")
            prefix = f"[{t.get('list', 'PRIV')}]"
            suffix = ""
            if dl and dl < today_str:
                suffix = f" (zaległe {dl[8:10]}.{dl[5:7]})"
                has_overdue = True
            elif dl == today_str:
                suffix = " (dziś)"
            lines.append(f"• {prefix} {t.get('text', '')}{suffix}")
        if count > 12:
            lines.append(f"... i jeszcze {count - 12}")
        message = "\n".join(lines)
        tags = ["warning", "bell"] if has_overdue else ["bell"]
        priority = 4 if has_overdue else 3

    payload: dict[str, Any] = {
        "topic": topic.strip(),
        "title": title,
        "message": message,
        "priority": priority,
        "tags": tags,
    }
    if pwa_url.strip():
        payload["click"] = pwa_url.strip()
    return payload


def publish_ntfy(server: str, payload: dict[str, Any], timeout: int = 12) -> None:
    """Publish JSON message directly to ntfy root URL so UTF-8 Polish characters always work."""
    endpoint = server.rstrip("/") + "/"
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "TaskOrganizerNotifier/3.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"ntfy zwrócił HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        err = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ntfy HTTP {exc.code}: {err[:200]}") from exc


def run_once(
    gist_token: str,
    gist_id: str,
    ntfy_topic: str,
    ntfy_server: str = "https://ntfy.sh",
    pwa_url: str = "",
    force_send: bool = False,
    now_utc: datetime | None = None,
    github_token: str = "",
    github_repo: str = "",
) -> dict[str, Any]:
    """Execute one notifier check cycle (plus periodic DEV issue closing) and return summary dict."""
    now_dt = now_utc or datetime.now(timezone.utc)
    client = GistClient(gist_token, gist_id)
    state = client.fetch_state()
    seeded_or_advanced = ensure_recurring_series(state)

    issues_closed = 0
    issues_updated = False
    issue_errors: list[str] = []
    if github_token and github_repo:
        try:
            ic = GitHubIssuesClient(github_token, github_repo)
            updated_pairs, issue_errors = reconcile_done_dev_issues(state, ic)
            issues_closed = len(updated_pairs)
            issues_updated = bool(updated_pairs)
        except Exception as exc:
            issue_errors = [str(exc)]

    settings = state.get("settings") or {}
    tz_name = str(settings.get("timezone") or DEFAULT_TIMEZONE)
    remind_hours = settings.get("remind_hours") or list(DEFAULT_REMIND_HOURS)
    last_sent = dict(settings.get("last_sent_slots") or {})
    today_str = now_dt.astimezone(get_zoneinfo(tz_name)).date().isoformat()

    due = find_due_slot(now_dt, tz_name, remind_hours, last_sent)
    if due is None and not force_send:
        if seeded_or_advanced or issues_updated:
            fresh_remote = client.fetch_state()
            client.push_state(merge_states(state, fresh_remote, now_utc=now_dt))
        res: dict[str, Any] = {"sent": False, "reason": "outside_window_or_already_sent", "seeded": seeded_or_advanced}
        if issues_closed:
            res["issues_closed"] = issues_closed
        if issue_errors:
            res["issue_errors"] = issue_errors
        return res

    slot_key, hhmm = due if due is not None else (f"{today_str}@test", now_dt.astimezone(get_zoneinfo(tz_name)).strftime("%H:%M"))
    tasks = select_reminder_tasks(state, today_str)
    if not tasks and not force_send:
        if seeded_or_advanced or issues_updated:
            fresh_remote = client.fetch_state()
            client.push_state(merge_states(state, fresh_remote, now_utc=now_dt))
        res = {"sent": False, "reason": "no_flagged_tasks", "slot": slot_key, "seeded": seeded_or_advanced}
        if issues_closed:
            res["issues_closed"] = issues_closed
        if issue_errors:
            res["issue_errors"] = issue_errors
        return res

    payload = build_ntfy_payload(
        topic=ntfy_topic,
        tasks=tasks,
        slot_label=hhmm,
        today_str=today_str,
        pwa_url=pwa_url,
        force_test=force_send,
    )
    publish_ntfy(ntfy_server, payload)

    if due is not None or seeded_or_advanced or issues_updated:
        fresh_remote = client.fetch_state()
        local_patch = dict(state)
        local_patch["settings"] = dict(state.get("settings") or {})
        if due is not None:
            updated_slots = dict(local_patch["settings"].get("last_sent_slots") or {})
            updated_slots[slot_key] = utc_now_iso()
            local_patch["settings"]["last_sent_slots"] = updated_slots
        merged = merge_states(local_patch, fresh_remote, now_utc=now_dt)
        client.push_state(merged)

    res = {"sent": True, "slot": slot_key, "count": len(tasks), "seeded": seeded_or_advanced}
    if issues_closed:
        res["issues_closed"] = issues_closed
    if issue_errors:
        res["issue_errors"] = issue_errors
    return res


def main() -> int:
    gist_token = os.environ.get("GIST_TOKEN", "").strip()
    gist_id = os.environ.get("GIST_ID", "").strip()
    ntfy_topic = os.environ.get("NTFY_TOPIC", "").strip()
    ntfy_server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh"
    pwa_url = os.environ.get("PWA_URL", "").strip()
    force_send = os.environ.get("FORCE_SEND", "").strip().lower() in ("1", "true", "yes")
    github_token = os.environ.get("GITHUB_TOKEN", "").strip() or gist_token
    github_repo = os.environ.get("GITHUB_REPOSITORY", "").strip() or DEFAULT_REPO

    if not gist_token or not gist_id or not ntfy_topic:
        print("Pominięto: brak wymaganych sekretów (GIST_TOKEN, GIST_ID, NTFY_TOPIC).")
        return 0

    result = run_once(
        gist_token=gist_token,
        gist_id=gist_id,
        ntfy_topic=ntfy_topic,
        ntfy_server=ntfy_server,
        pwa_url=pwa_url,
        force_send=force_send,
        github_token=github_token,
        github_repo=github_repo,
    )
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
