import unittest
from datetime import date, datetime, timezone
from unittest.mock import patch

from desktop.models import (
    DEFAULT_RECURRING_SERIES,
    empty_state,
    ensure_recurring_series,
    next_recurrence_date,
)
from desktop.parser import parse_command, partition_tasks
from notifier.notify import run_once, select_reminder_tasks


class TestRecurringTransfers(unittest.TestCase):
    def test_initial_seed_and_idempotency(self):
        state = empty_state()
        self.assertTrue(ensure_recurring_series(state))
        by_key = {t["recurrence"]["series_key"]: t for t in state["tasks"]}
        self.assertEqual(set(by_key.keys()), {"przelew-bnp", "przelew-ing", "przelew-ula", "przelew-eon"})
        self.assertEqual(by_key["przelew-bnp"]["deadline"], "2026-12-31")
        self.assertEqual(by_key["przelew-ing"]["deadline"], "2026-12-31")
        self.assertEqual(by_key["przelew-ula"]["deadline"], "2026-12-31")
        self.assertEqual(by_key["przelew-eon"]["deadline"], "2027-01-10")
        for task in by_key.values():
            self.assertEqual(task["list"], "PRIV")
            self.assertTrue(task["remind"])

        # Second call does nothing (deterministic IDs, zero duplicates).
        self.assertFalse(ensure_recurring_series(state))
        self.assertEqual(len(state["tasks"]), 4)

    def test_advance_full_2027_and_stop_after_december(self):
        state = empty_state()
        ensure_recurring_series(state)

        # Verify BNP advances from 2026-12-31 through all of 2027 (incl. Feb 28 2027) and stops.
        expected_bnp = [
            "2026-12-31",
            "2027-01-31",
            "2027-02-28",
            "2027-03-31",
            "2027-04-30",
            "2027-05-31",
            "2027-06-30",
            "2027-07-31",
            "2027-08-31",
            "2027-09-30",
            "2027-10-31",
            "2027-11-30",
            "2027-12-31",
        ]
        seen = []
        for _ in range(15):
            active = [t for t in state["tasks"] if t["recurrence"]["series_key"] == "przelew-bnp" and not t["done_at"]]
            if not active:
                break
            self.assertEqual(len(active), 1)
            seen.append(active[0]["deadline"])
            active[0]["done_at"] = "2027-01-01T10:00:00Z"
            active[0]["updated_at"] = "2027-01-01T10:00:00Z"
            ensure_recurring_series(state)
        self.assertEqual(seen, expected_bnp)

        # Verify EON generates 10th of each month Jan..Dec 2027.
        expected_eon = [f"2027-{m:02d}-10" for m in range(1, 13)]
        seen_eon = []
        for _ in range(14):
            active = [t for t in state["tasks"] if t["recurrence"]["series_key"] == "przelew-eon" and not t["done_at"]]
            if not active:
                break
            self.assertEqual(len(active), 1)
            seen_eon.append(active[0]["deadline"])
            active[0]["done_at"] = "2027-01-10T10:00:00Z"
            ensure_recurring_series(state)
        self.assertEqual(seen_eon, expected_eon)

    def test_single_active_instance_in_partition_and_notifier(self):
        state = empty_state()
        ensure_recurring_series(state)
        # Force a duplicate future BNP task to simulate concurrent race.
        dup = dict(state["tasks"][0])
        dup["id"] = "recurring-przelew-bnp-2027-01-31"
        dup["deadline"] = "2027-01-31"
        state["tasks"].append(dup)

        parts = partition_tasks(state["tasks"], today=date(2027, 1, 1), tz_name="Europe/Warsaw")
        bnp_visible = [t for t in parts["PRIV"] if t["text"] == "Przelew BNP"]
        self.assertEqual(len(bnp_visible), 1)
        self.assertEqual(bnp_visible[0]["deadline"], "2026-12-31")

        # On 2027-01-01, BNP/ING/ULA are overdue (31.12); EON (10.01) is still future!
        due = select_reminder_tasks(state, today_str="2027-01-01")
        self.assertEqual([t["text"] for t in due], ["Przelew BNP", "Przelew ING", "Przelew ULA"])

        # On 2027-01-10, EON joins too.
        due_jan10 = select_reminder_tasks(state, today_str="2027-01-10")
        self.assertEqual(len(due_jan10), 4)

    def test_delete_stops_respawn(self):
        state = empty_state()
        ensure_recurring_series(state)
        bnp = next(t for t in state["tasks"] if t["recurrence"]["series_key"] == "przelew-bnp")
        bnp["deleted_at"] = "2027-01-02T10:00:00Z"
        self.assertFalse(ensure_recurring_series(state))

    def test_przenies_to_dev_command(self):
        cmd = parse_command("przenies 4 dev", date(2027, 1, 1))
        self.assertEqual(cmd.action, "move_list")
        self.assertEqual(cmd.args, {"index": 4, "list": "DEV"})

    def test_notifier_seeds_on_run_once_and_sends_overdue(self):
        state = {
            "schema_version": 3,
            "updated_at": "2027-01-01T14:00:00Z",
            "settings": {"timezone": "Europe/Warsaw", "remind_hours": ["09:05", "18:05"], "last_sent_slots": {}},
            "tasks": [],
            "dev_notes": [],
        }
        evening_utc = datetime(2027, 1, 1, 17, 5, tzinfo=timezone.utc)
        with patch("notifier.notify.GistClient.fetch_state", return_value=state), patch(
            "notifier.notify.GistClient.push_state"
        ) as mock_push, patch("notifier.notify.publish_ntfy") as mock_pub:
            res = run_once("tok", "gist", "topic", now_utc=evening_utc)
            self.assertTrue(res["sent"])
            self.assertEqual(res["count"], 3)
            msg = mock_pub.call_args[0][1]["message"]
            self.assertIn("Przelew BNP", msg)
            self.assertIn("Przelew ING", msg)
            self.assertIn("Przelew ULA", msg)
            self.assertNotIn("Przelew EON", msg)
            mock_push.assert_called_once()

    def test_custom_recurring_intervals_and_missing_deadline(self):
        self.assertEqual(
            next_recurrence_date("2027-01-14", {"series_key": "rent", "kind": "monthly_day", "day": 14}),
            "2027-02-14",
        )
        self.assertEqual(
            next_recurrence_date("2027-01-01", {"series_key": "clean", "kind": "every_n_weeks", "interval": 2}),
            "2027-01-15",
        )
        self.assertEqual(
            next_recurrence_date("2027-01-28", {"series_key": "water", "kind": "every_n_days", "interval": 5}),
            "2027-02-02",
        )
        state = empty_state()
        ensure_recurring_series(state)
        state["tasks"].append({
            "id": "custom-1",
            "list": "PRIV",
            "text": "Podlać kwiaty",
            "deadline": None,
            "remind": True,
            "created_at": "2027-01-01T08:00:00Z",
            "updated_at": "2027-01-01T10:00:00Z",
            "done_at": "2027-01-01T10:00:00Z",
            "deleted_at": None,
            "order": None,
            "recurrence": {"series_key": "custom-custom-1", "kind": "every_n_weeks", "interval": 2, "end_date": None},
        })
        self.assertTrue(ensure_recurring_series(state))
        nxt = next((t for t in state["tasks"] if t["id"] == "recurring-custom-custom-1-2027-01-15"), None)
        self.assertIsNotNone(nxt)
        self.assertEqual(nxt["text"], "Podlać kwiaty")
        self.assertEqual(nxt["deadline"], "2027-01-15")

    def test_przelew_ula_reaches_february_and_march(self):
        state = empty_state()
        ensure_recurring_series(state)
        ula_deadlines = []
        for _ in range(4):
            active = [t for t in state["tasks"] if t["recurrence"]["series_key"] == "przelew-ula" and not t["done_at"]]
            self.assertEqual(len(active), 1)
            ula_deadlines.append(active[0]["deadline"])
            active[0]["done_at"] = "2027-01-01T19:00:00Z"
            ensure_recurring_series(state)
        self.assertEqual(ula_deadlines, ["2026-12-31", "2027-01-31", "2027-02-28", "2027-03-31"])

    def test_deadline_tomorrow_plus_every_3_days_and_undo_flows(self):
        from desktop.models import handle_recurring_toggle_done

        state = empty_state()
        ensure_recurring_series(state)
        t1 = {
            "id": "rec-dl-1",
            "list": "EPAM",
            "text": "Status co 3 dni",
            "deadline": "2027-01-03",
            "remind": True,
            "created_at": "2027-01-02T09:00:00Z",
            "updated_at": "2027-01-02T09:00:00Z",
            "done_at": None,
            "deleted_at": None,
            "order": None,
            "recurrence": {"series_key": "custom-rec-dl-1", "kind": "every_n_days", "interval": 3, "end_date": None},
        }
        state["tasks"].append(t1)

        # Complete -> spawns 2027-01-06.
        handle_recurring_toggle_done(state, t1, now_iso="2027-01-02T10:00:00Z")
        t2 = next(t for t in state["tasks"] if t["id"] == "recurring-custom-rec-dl-1-2027-01-06")
        self.assertEqual(t2["deadline"], "2027-01-06")
        self.assertIsNone(t2["done_at"])

        # Undo completion -> t2 becomes superseded tombstone; re-complete without changes revives t2.
        handle_recurring_toggle_done(state, t1, now_iso="2027-01-02T10:01:00Z")
        self.assertTrue(t2.get("superseded"))
        self.assertIsNotNone(t2.get("deleted_at"))
        handle_recurring_toggle_done(state, t1, now_iso="2027-01-02T10:02:00Z")
        self.assertIsNone(t2.get("deleted_at"))
        self.assertFalse(t2.get("superseded", False))

        # Undo, change deadline to 2027-01-05, re-complete -> spawns 2027-01-08 (ignoring superseded 01-06).
        handle_recurring_toggle_done(state, t1, now_iso="2027-01-02T10:03:00Z")
        t1["deadline"] = "2027-01-05"
        handle_recurring_toggle_done(state, t1, now_iso="2027-01-02T10:04:00Z")
        t3 = next((t for t in state["tasks"] if t["id"] == "recurring-custom-rec-dl-1-2027-01-08"), None)
        self.assertIsNotNone(t3)
        self.assertEqual(t3["deadline"], "2027-01-08")

        # Complete t3 -> spawns 2027-01-11.
        handle_recurring_toggle_done(state, t3, now_iso="2027-01-08T10:00:00Z")
        t4 = next((t for t in state["tasks"] if t["id"] == "recurring-custom-rec-dl-1-2027-01-11"), None)
        self.assertIsNotNone(t4)

    def test_builtin_series_preserves_user_edits_on_advance(self):
        state = empty_state()
        ensure_recurring_series(state)
        bnp = next(t for t in state["tasks"] if t["recurrence"]["series_key"] == "przelew-bnp")
        bnp["text"] = "Przelew BNP (mieszkanie)"
        bnp["remind"] = False
        bnp["done_at"] = "2027-01-02T10:00:00Z"
        ensure_recurring_series(state)
        jan = next(t for t in state["tasks"] if t["id"] == "recurring-przelew-bnp-2027-01-31")
        self.assertEqual(jan["text"], "Przelew BNP (mieszkanie)")
        self.assertFalse(jan["remind"])

    def test_notifier_issue_reconcile_runs_and_never_blocks_push(self):
        state = {
            "schema_version": 3,
            "updated_at": "2027-01-02T08:00:00Z",
            "settings": {"timezone": "Europe/Warsaw", "remind_hours": ["09:05", "21:05"], "last_sent_slots": {}},
            "tasks": [{"id": "t1", "list": "EPAM", "text": "Task", "deadline": "2027-01-02", "remind": True, "created_at": "2027-01-02T07:00:00Z", "updated_at": "2027-01-02T07:00:00Z", "done_at": None, "deleted_at": None, "order": None}],
            "dev_notes": [{"id": "n1", "text": "Done dev", "created_at": "2027-01-01T10:00:00Z", "updated_at": "2027-01-02T07:00:00Z", "done_at": "2027-01-02T07:00:00Z", "deleted_at": None, "issue_number": 9, "issue_url": "https://example.invalid/9", "issue_state": None}],
        }
        morning_utc = datetime(2027, 1, 2, 8, 11, tzinfo=timezone.utc)
        with patch("notifier.notify.GistClient.fetch_state", return_value=state), patch(
            "notifier.notify.GistClient.push_state"
        ), patch("notifier.notify.ensure_recurring_series", return_value=False), patch(
            "notifier.notify.publish_ntfy"
        ) as mock_pub, patch(
            "notifier.notify.reconcile_done_dev_issues", side_effect=RuntimeError("API down")
        ):
            res = run_once(
                "tok",
                "gist",
                "topic",
                now_utc=morning_utc,
                github_token="gh",
                github_repo="pawelsk/multi-device-planner",
            )
            self.assertTrue(res["sent"])
            self.assertIn("issue_errors", res)
            mock_pub.assert_called_once()


if __name__ == "__main__":
    unittest.main()
