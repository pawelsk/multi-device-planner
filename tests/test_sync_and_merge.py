import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from desktop.models import make_dev_note, make_task, merge_states, normalize_remind_hours
from desktop.sync import (
    AppConfig,
    GistClient,
    GitHubIssuesClient,
    build_clean_subprocess_env,
    is_newer_version,
    load_config,
    save_config,
)


class TestSyncAndMerge(unittest.TestCase):
    def test_clean_subprocess_env_for_pyinstaller_restart(self):
        import os

        mei = "/tmp/_MEI12345"
        sample_env = {
            "PATH": os.pathsep.join([mei, "/usr/bin"]),
            "_MEIPASS2": mei,
            "_PYI_ARCHIVE_FILE": "/app/TaskOrganizer.exe",
            "_PYI_PARENT_PROCESS_LEVEL": "1",
            "_PYI_APPLICATION_HOME_DIR": mei,
            "KEEP_ME": "yes",
        }
        cleaned = build_clean_subprocess_env(environ=sample_env, meipass=mei)
        self.assertEqual(cleaned["PYINSTALLER_RESET_ENVIRONMENT"], "1")
        self.assertEqual(cleaned["KEEP_ME"], "yes")
        self.assertNotIn("_MEIPASS2", cleaned)
        self.assertNotIn("_PYI_ARCHIVE_FILE", cleaned)
        self.assertNotIn("_PYI_PARENT_PROCESS_LEVEL", cleaned)
        self.assertNotIn("_PYI_APPLICATION_HOME_DIR", cleaned)
        self.assertNotIn(mei, cleaned["PATH"].split(os.pathsep))
        self.assertIn("/usr/bin", cleaned["PATH"].split(os.pathsep))

    def test_config_roundtrip_preserves_extra_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"github_token": "tok", "gist_id": "g1", "custom_flag": 42}), encoding="utf-8")
            cfg = load_config(path)
            self.assertEqual(cfg.github_token, "tok")
            self.assertEqual(cfg.extra["custom_flag"], 42)
            cfg.screen_name = "DELL"
            save_config(cfg, path)
            reloaded = load_config(path)
            self.assertEqual(reloaded.screen_name, "DELL")
            self.assertEqual(reloaded.extra["custom_flag"], 42)

    def test_three_device_merge_lww_and_tombstone(self):
        now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        t_shared = make_task("EPAM", "Stary tytuł", "2027-01-03", remind=False)
        t_shared["id"] = "shared-1"
        t_shared["updated_at"] = "2027-01-02T09:00:00Z"

        t_shared_newer = dict(t_shared)
        t_shared_newer["text"] = "Nowy tytuł z telefonu"
        t_shared_newer["remind"] = True
        t_shared_newer["updated_at"] = "2027-01-02T10:00:00Z"

        t_deleted = make_task("PRIV", "Do usunięcia", None)
        t_deleted["id"] = "del-1"
        t_deleted["updated_at"] = "2027-01-02T08:00:00Z"

        t_deleted_tomb = dict(t_deleted)
        t_deleted_tomb["deleted_at"] = "2027-01-02T11:00:00Z"
        t_deleted_tomb["updated_at"] = "2027-01-02T11:00:00Z"

        t_only_pc = make_task("EPAM", "Tylko na PC", None)
        t_only_phone = make_task("PRIV", "Tylko na telefonie", None)

        note_local = make_dev_note("Skrót Ctrl+Alt+Z")
        note_local["id"] = "n1"
        note_local["updated_at"] = "2027-01-02T11:30:00Z"
        note_remote = dict(note_local)
        note_remote["updated_at"] = "2027-01-02T10:00:00Z"
        note_remote["issue_number"] = 7
        note_remote["issue_url"] = "https://github.com/pawelsk/multi-device-planner/issues/7"

        local_state = {
            "schema_version": 3,
            "updated_at": "2027-01-02T11:30:00Z",
            "settings": {
                "timezone": "Europe/Warsaw",
                "remind_hours": ["08:05", "18:05"],
                "settings_updated_at": "2027-01-02T11:00:00Z",
                "last_sent_slots": {"2027-01-02@09:05": "2027-01-02T08:05:10Z"},
            },
            "tasks": [t_shared, t_deleted_tomb, t_only_pc],
            "dev_notes": [note_local],
        }
        remote_state = {
            "schema_version": 3,
            "updated_at": "2027-01-02T10:00:00Z",
            "settings": {
                "timezone": "Europe/Warsaw",
                "remind_hours": ["09:05", "18:05"],
                "settings_updated_at": "2027-01-01T10:00:00Z",
                "last_sent_slots": {"2027-01-01@18:05": "2027-01-01T17:05:10Z"},
            },
            "tasks": [t_shared_newer, t_deleted, t_only_phone],
            "dev_notes": [note_remote],
        }

        merged = merge_states(local_state, remote_state, now_utc=now)
        by_id = {t["id"]: t for t in merged["tasks"]}
        self.assertEqual(by_id["shared-1"]["text"], "Nowy tytuł z telefonu")
        self.assertTrue(by_id["shared-1"]["remind"])
        self.assertIsNotNone(by_id["del-1"]["deleted_at"])
        self.assertIn(t_only_pc["id"], by_id)
        self.assertIn(t_only_phone["id"], by_id)
        # Preserve issue link across concurrent edits
        self.assertEqual(merged["dev_notes"][0]["issue_number"], 7)
        # Keep newer remind_hours and union sent slots
        self.assertEqual(merged["settings"]["remind_hours"], ["08:05", "18:05"])
        self.assertIn("2027-01-01@18:05", merged["settings"]["last_sent_slots"])
        self.assertIn("2027-01-02@09:05", merged["settings"]["last_sent_slots"])

    def test_gist_client_handles_truncated_and_patch(self):
        client = GistClient("tok", "abc123")
        raw_state = {"schema_version": 3, "tasks": [make_task("EPAM", "Test", None)], "dev_notes": []}
        with patch("desktop.sync._http_json") as mock_json, patch("desktop.sync._http_text") as mock_text:
            mock_json.return_value = (
                200,
                {"files": {"tasks.json": {"truncated": True, "raw_url": "https://example.invalid/raw"}}},
            )
            mock_text.return_value = json.dumps(raw_state)
            fetched = client.fetch_state()
            self.assertEqual(fetched["tasks"][0]["text"], "Test")

            mock_json.return_value = (200, {})
            client.push_state(fetched)
            self.assertEqual(mock_json.call_args[0][0], "PATCH")

    def test_issues_client_and_semver(self):
        with patch("desktop.sync._http_json") as mock_json:
            mock_json.return_value = (201, {"number": 42, "html_url": "https://github.com/o/r/issues/42"})
            ic = GitHubIssuesClient("tok", "o/r")
            created = ic.create_issue("Pomysł", "Opis", labels=["mobile-note"])
            self.assertEqual(created["number"], 42)
        self.assertTrue(is_newer_version("v3.1.0", "3.0.0"))
        self.assertFalse(is_newer_version("v3.0.0", "3.0.0"))
        self.assertEqual(normalize_remind_hours("18:05, 9:05, bad, 09:05"), ["09:05", "18:05"])

    def test_wish_items_merge_and_remind_migration(self):
        from desktop.models import make_wish_item, normalize_settings

        now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        w1 = make_wish_item("Stare marzenie")
        w1["id"] = "w1"
        w1["updated_at"] = "2027-01-01T10:00:00Z"
        w1_new = dict(w1, text="Nowe marzenie", updated_at="2027-01-01T12:00:00Z")
        w2 = make_wish_item("Do usunięcia")
        w2["id"] = "w2"
        w2["updated_at"] = "2027-01-01T10:00:00Z"
        w2_del = dict(w2, deleted_at="2027-01-01T11:00:00Z", updated_at="2027-01-01T11:00:00Z")

        merged = merge_states(
            {"wish_items": [w1, w2_del]},
            {"wish_items": [w1_new, w2]},
            now_utc=now,
        )
        by_id = {w["id"]: w for w in merged["wish_items"]}
        self.assertEqual(by_id["w1"]["text"], "Nowe marzenie")
        self.assertIsNotNone(by_id["w2"]["deleted_at"])

        # Legacy 18:05 default migrates to 21:05 when unset or before cutoff
        self.assertEqual(
            normalize_settings({"remind_hours": ["09:05", "18:05"], "settings_updated_at": None})["remind_hours"],
            ["09:05", "21:05"],
        )
        self.assertEqual(
            normalize_settings({"remind_hours": ["09:05", "18:05"], "settings_updated_at": "2027-01-01T15:00:00Z"})["remind_hours"],
            ["09:05", "21:05"],
        )
        # Explicit choice made after cutoff is respected
        self.assertEqual(
            normalize_settings({"remind_hours": ["09:05", "18:05"], "settings_updated_at": "2027-01-01T20:00:00Z"})["remind_hours"],
            ["09:05", "18:05"],
        )

    def test_issue_close_reconcile_and_merge(self):
        from desktop.sync import reconcile_done_dev_issues

        ic = GitHubIssuesClient("tok", "pawelsk/multi-device-planner")
        with patch("desktop.sync._http_json") as mock_json:
            mock_json.return_value = (200, {"number": 12, "state": "closed"})
            res = ic.set_issue_state(12, "closed")
            self.assertEqual(res["state"], "closed")
            method, url = mock_json.call_args[0][0], mock_json.call_args[0][1]
            self.assertEqual(method, "PATCH")
            self.assertTrue(url.endswith("/issues/12"))
            self.assertEqual(mock_json.call_args[1]["body"], {"state": "closed", "state_reason": "completed"})

        with patch("desktop.sync._http_json") as mock_json:
            mock_json.return_value = (
                200,
                [
                    {"number": 10},
                    {"number": 11, "pull_request": {"url": "https://example.invalid"}},
                    {"number": 12},
                ],
            )
            self.assertEqual(ic.list_open_issue_numbers(), {10, 12})

        state = {
            "dev_notes": [
                {"id": "d1", "text": "Done open", "done_at": "2027-01-02T09:00:00Z", "issue_number": 10, "issue_state": None},
                {"id": "d2", "text": "Done already closed", "done_at": "2027-01-02T09:00:00Z", "issue_number": 9, "issue_state": None},
                {"id": "d3", "text": "Still open", "done_at": None, "issue_number": 12, "issue_state": "open"},
                {"id": "d4", "text": "Deleted", "done_at": "2027-01-02T09:00:00Z", "deleted_at": "2027-01-02T09:10:00Z", "issue_number": 13},
            ]
        }
        with patch.object(ic, "list_open_issue_numbers", return_value={10, 12}), patch.object(
            ic, "set_issue_state", return_value={"number": 10, "state": "closed"}
        ) as mock_set:
            updated, errors = reconcile_done_dev_issues(state, ic)
            self.assertEqual(errors, [])
            self.assertEqual(set(updated), {("d1", "closed"), ("d2", "closed")})
            mock_set.assert_called_once_with(10, "closed")
            by_id = {n["id"]: n for n in state["dev_notes"]}
            self.assertEqual(by_id["d1"]["issue_state"], "closed")
            self.assertEqual(by_id["d2"]["issue_state"], "closed")
            self.assertEqual(by_id["d3"]["issue_state"], "open")

        # merge_states preserves issue_state when completion status matches, not when reopened.
        now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        merged_done = merge_states(
            {"dev_notes": [{"id": "x", "text": "Edited", "done_at": "2027-01-02T09:00:00Z", "updated_at": "2027-01-02T11:00:00Z", "issue_number": 5, "issue_state": None}]},
            {"dev_notes": [{"id": "x", "text": "Old", "done_at": "2027-01-02T09:00:00Z", "updated_at": "2027-01-02T10:00:00Z", "issue_number": 5, "issue_state": "closed"}]},
            now_utc=now,
        )
        self.assertEqual(merged_done["dev_notes"][0]["issue_state"], "closed")

        merged_reopened = merge_states(
            {"dev_notes": [{"id": "x", "text": "Reopened", "done_at": None, "updated_at": "2027-01-02T11:00:00Z", "issue_number": 5, "issue_state": None}]},
            {"dev_notes": [{"id": "x", "text": "Closed", "done_at": "2027-01-02T09:00:00Z", "updated_at": "2027-01-02T10:00:00Z", "issue_number": 5, "issue_state": "closed"}]},
            now_utc=now,
        )
        self.assertIsNone(merged_reopened["dev_notes"][0]["issue_state"])

    def test_wish_flags_and_filtering(self):
        from desktop.models import (
            extract_wish_flags_from_text,
            make_wish_item,
            matches_wish_filter,
            normalize_wish_flags,
        )

        self.assertEqual(normalize_wish_flags(["g", "P", "x", "p"]), ["P", "G"])
        text, flags = extract_wish_flags_from_text("Wyjazd w góry #ms, #P")
        self.assertEqual(text, "Wyjazd w góry #ms,")
        self.assertEqual(flags, ["P"])
        text2, flags2 = extract_wish_flags_from_text("Wyjazd w góry #p,s #PR")
        self.assertEqual(text2, "Wyjazd w góry #PR")
        self.assertEqual(flags2, ["P", "S"])

        w_pm = make_wish_item("Wspólne", ["P", "M"])
        w_p = make_wish_item("Piotra", ["P"])
        w_none = make_wish_item("Ogólne")

        self.assertTrue(matches_wish_filter(w_none, []))
        self.assertTrue(matches_wish_filter(w_pm, ["P", "M"], mode="or"))
        self.assertTrue(matches_wish_filter(w_p, ["P", "M"], mode="or"))
        self.assertFalse(matches_wish_filter(w_none, ["P", "M"], mode="or"))
        self.assertTrue(matches_wish_filter(w_pm, ["P", "M"], mode="and"))
        self.assertFalse(matches_wish_filter(w_p, ["P", "M"], mode="and"))

        now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        w_old = dict(w_p, id="wf1", updated_at="2027-01-02T09:00:00Z")
        w_new = dict(w_p, id="wf1", flags=["P", "G"], updated_at="2027-01-02T10:00:00Z")
        merged = merge_states({"wish_items": [w_old]}, {"wish_items": [w_new]}, now_utc=now)
        self.assertEqual(merged["wish_items"][0]["flags"], ["P", "G"])

    def test_wish_done_history_and_share_text(self):
        from datetime import date

        from desktop.models import (
            format_month_label,
            format_wish_share_text,
            make_wish_item,
            normalize_wish_item,
            partition_wishes,
        )

        # normalize_wish_item keeps done_at and uses it as updated_at fallback
        legacy = normalize_wish_item({"id": "wl", "text": "Stare", "done_at": "2026-12-20T10:00:00Z"})
        self.assertEqual(legacy["done_at"], "2026-12-20T10:00:00Z")
        self.assertEqual(legacy["updated_at"], "2026-12-20T10:00:00Z")

        # LWW merge preserves newer done_at toggle
        w_live = make_wish_item("Rower", ["P"])
        w_live["id"] = "w-toggle"
        w_live["updated_at"] = "2027-01-02T09:00:00Z"
        w_done = dict(w_live, done_at="2027-01-02T10:00:00Z", updated_at="2027-01-02T10:00:00Z")
        now = datetime(2027, 1, 2, 12, 0, tzinfo=timezone.utc)
        merged = merge_states({"wish_items": [w_live]}, {"wish_items": [w_done]}, now_utc=now)
        self.assertEqual(merged["wish_items"][0]["done_at"], "2027-01-02T10:00:00Z")

        self.assertEqual(format_month_label("2027-01"), "Styczeń 2027")
        self.assertEqual(format_month_label("2026-12"), "Grudzień 2026")
        self.assertEqual(format_month_label("bad"), "bad")

        # Warsaw midnight rollover: 2027-01-01T23:30:00Z is 2027-01-02 00:30 CET
        w_act_new = {
            "id": "a2", "text": "Wyjazd", "flags": ["P", "M"],
            "created_at": "2027-01-02T08:00:00Z", "updated_at": "2027-01-02T08:00:00Z",
            "done_at": None, "deleted_at": None,
        }
        w_act_old = {
            "id": "a1", "text": "Książka", "flags": ["P"],
            "created_at": "2027-01-01T08:00:00Z", "updated_at": "2027-01-01T08:00:00Z",
            "done_at": None, "deleted_at": None,
        }
        w_late = {
            "id": "d-jan", "text": "Nocne marzenie", "flags": ["P", "M"],
            "created_at": "2026-12-10T08:00:00Z", "updated_at": "2027-01-01T23:30:00Z",
            "done_at": "2027-01-01T23:30:00Z", "deleted_at": None,
        }
        w_dec = {
            "id": "d-dec", "text": "Grudniowe", "flags": ["M"],
            "created_at": "2026-12-01T08:00:00Z", "updated_at": "2026-12-15T12:00:00Z",
            "done_at": "2026-12-15T12:00:00Z", "deleted_at": None,
        }
        w_del = {
            "id": "del", "text": "Usunięte", "flags": ["P"],
            "created_at": "2027-01-01T08:00:00Z", "updated_at": "2027-01-01T09:00:00Z",
            "done_at": None, "deleted_at": "2027-01-01T09:00:00Z",
        }

        all_items = [w_act_old, w_dec, w_del, w_act_new, w_late]
        jan2 = partition_wishes(all_items, today=date(2027, 1, 2), tz_name="Europe/Warsaw")
        self.assertEqual([w["id"] for w in jan2["active_only"]], ["a2", "a1"])
        self.assertEqual([w["id"] for w in jan2["done_today"]], ["d-jan"])
        self.assertEqual([w["id"] for w in jan2["active_view"]], ["a2", "a1", "d-jan"])
        self.assertEqual([ym for ym, _ in jan2["history_by_month"]], ["2027-01", "2026-12"])

        jan3 = partition_wishes(all_items, today=date(2027, 1, 3), tz_name="Europe/Warsaw")
        self.assertEqual([w["id"] for w in jan3["done_today"]], [])
        self.assertEqual([w["id"] for w in jan3["active_view"]], ["a2", "a1"])

        txt_p_active = format_wish_share_text(
            all_items, selected_flags=["P"], mode="or", include_done=False,
            today=date(2027, 1, 2), tz_name="Europe/Warsaw",
        )
        self.assertEqual(
            txt_p_active,
            "WISH (P) — 02.01.2027 (2)\n☐ Wyjazd [P/M]\n☐ Książka [P]",
        )
        txt_pm_and_done = format_wish_share_text(
            all_items, selected_flags=["P", "M"], mode="and", include_done=True,
            today=date(2027, 1, 2), tz_name="Europe/Warsaw",
        )
        self.assertEqual(
            txt_pm_and_done,
            "WISH (P + M) — 02.01.2027 (2)\n☐ Wyjazd [P/M]\n☑ Nocne marzenie [P/M]",
        )


if __name__ == "__main__":
    unittest.main()
