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


if __name__ == "__main__":
    unittest.main()
