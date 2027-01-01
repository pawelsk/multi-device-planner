import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from desktop.models import make_task
from notifier.notify import (
    build_ntfy_payload,
    find_due_slot,
    run_once,
    select_reminder_tasks,
)


class TestNotifier(unittest.TestCase):
    def test_dst_warsaw_winter_and_summer(self):
        # Winter (CET = UTC+1): 09:05 Warsaw == 08:05 UTC
        winter_0905 = datetime(2027, 1, 15, 8, 5, tzinfo=timezone.utc)
        self.assertEqual(
            find_due_slot(winter_0905, "Europe/Warsaw", ["09:05", "18:05"], {}),
            ("2027-01-15@09:05", "09:05"),
        )
        # Jittered +35 min still triggers inside window
        winter_0940 = datetime(2027, 1, 15, 8, 40, tzinfo=timezone.utc)
        self.assertEqual(
            find_due_slot(winter_0940, "Europe/Warsaw", ["09:05", "18:05"], {}),
            ("2027-01-15@09:05", "09:05"),
        )
        # Already sent -> skipped
        self.assertIsNone(
            find_due_slot(winter_0940, "Europe/Warsaw", ["09:05", "18:05"], {"2027-01-15@09:05": "2027-01-15T08:06:00Z"})
        )
        # Summer (CEST = UTC+2): 18:05 Warsaw == 16:05 UTC
        summer_1805 = datetime(2027, 7, 15, 16, 5, tzinfo=timezone.utc)
        self.assertEqual(
            find_due_slot(summer_1805, "Europe/Warsaw", ["09:05", "18:05"], {}),
            ("2027-07-15@18:05", "18:05"),
        )
        # Reconfigured slot works immediately
        reconf = datetime(2027, 7, 15, 6, 5, tzinfo=timezone.utc)  # 08:05 CEST
        self.assertEqual(
            find_due_slot(reconf, "Europe/Warsaw", ["08:05", "20:05"], {}),
            ("2027-07-15@08:05", "08:05"),
        )
        # New 21:05 default under :11/:41 UTC cron in CET (20:11 UTC = 21:11 CET) & CEST (19:11 UTC = 21:11 CEST)
        winter_2111 = datetime(2027, 1, 15, 20, 11, tzinfo=timezone.utc)
        self.assertEqual(
            find_due_slot(winter_2111, "Europe/Warsaw", ["09:05", "21:05"], {}),
            ("2027-01-15@21:05", "21:05"),
        )
        summer_2111 = datetime(2027, 7, 15, 19, 11, tzinfo=timezone.utc)
        self.assertEqual(
            find_due_slot(summer_2111, "Europe/Warsaw", ["09:05", "21:05"], {}),
            ("2027-07-15@21:05", "21:05"),
        )

    def test_select_and_payload_polish_utf8(self):
        t_overdue = make_task("PRIV", "Odebrać paczkę", "2027-01-01", remind=True)
        t_today = make_task("EPAM", "Wysłać summary", "2027-01-02", remind=True)
        t_future = make_task("EPAM", "Przyszły task", "2027-01-20", remind=True)
        t_unflagged = make_task("EPAM", "Bez dzwonka", "2027-01-02", remind=False)
        t_done = make_task("EPAM", "Już zrobione", "2027-01-02", remind=True)
        t_done["done_at"] = "2027-01-02T07:00:00Z"

        selected = select_reminder_tasks(
            {"tasks": [t_future, t_unflagged, t_today, t_done, t_overdue]},
            today_str="2027-01-02",
        )
        self.assertEqual([t["text"] for t in selected], ["Odebrać paczkę", "Wysłać summary"])

        payload = build_ntfy_payload(
            topic="my-topic-xyz",
            tasks=selected,
            slot_label="09:05",
            today_str="2027-01-02",
            pwa_url="https://pawelsk.github.io/multi-device-planner/",
        )
        self.assertEqual(payload["priority"], 4)
        self.assertIn("Odebrać paczkę", payload["message"])
        self.assertIn("zaległe 01.01", payload["message"])
        self.assertEqual(payload["click"], "https://pawelsk.github.io/multi-device-planner/")

    def test_run_once_skips_evening_when_all_done_and_marks_slot_on_send(self):
        state_empty = {
            "schema_version": 3,
            "updated_at": "2027-01-02T17:00:00Z",
            "settings": {"timezone": "Europe/Warsaw", "remind_hours": ["09:05", "18:05"], "last_sent_slots": {}},
            "tasks": [],
            "dev_notes": [],
        }
        evening_utc = datetime(2027, 1, 2, 17, 5, tzinfo=timezone.utc)
        with patch("notifier.notify.GistClient.fetch_state", return_value=state_empty), patch(
            "notifier.notify.ensure_recurring_series", return_value=False
        ), patch("notifier.notify.publish_ntfy") as mock_pub:
            res = run_once("tok", "gist", "topic", now_utc=evening_utc)
            self.assertFalse(res["sent"])
            mock_pub.assert_not_called()

        state_with_task = {
            **state_empty,
            "tasks": [make_task("EPAM", "Ustawić spotkanie", "2027-01-02", remind=True)],
        }
        with patch("notifier.notify.GistClient.fetch_state", return_value=state_with_task), patch(
            "notifier.notify.ensure_recurring_series", return_value=False
        ), patch("notifier.notify.GistClient.push_state") as mock_push, patch(
            "notifier.notify.publish_ntfy"
        ) as mock_pub:
            res = run_once("tok", "gist", "topic", now_utc=evening_utc)
            self.assertTrue(res["sent"])
            self.assertEqual(res["count"], 1)
            mock_pub.assert_called_once()
            pushed_state = mock_push.call_args[0][0]
            self.assertIn("2027-01-02@18:05", pushed_state["settings"]["last_sent_slots"])


if __name__ == "__main__":
    unittest.main()
