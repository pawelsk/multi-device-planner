import unittest
from datetime import date

from desktop.models import make_task, normalize_state
from desktop.parser import (
    capitalize_first,
    format_deadline_badge,
    insert_task_respecting_order,
    move_task_relative,
    parse_command,
    parse_deadline_token,
    partition_tasks,
    swap_tasks,
)


class TestParser(unittest.TestCase):
    def setUp(self):
        self.today = date(2027, 1, 1)  # Friday

    def test_capitalize_first_preserves_acronyms(self):
        self.assertEqual(capitalize_first("sprawdzić PR w API"), "Sprawdzić PR w API")
        self.assertEqual(capitalize_first("EPAM Jira sync"), "EPAM Jira sync")
        self.assertEqual(capitalize_first("   "), "")

    def test_parse_deadlines_and_email_ignored(self):
        self.assertEqual(parse_deadline_token("@dzis", self.today), "2027-01-01")
        self.assertEqual(parse_deadline_token("@dziś", self.today), "2027-01-01")
        self.assertEqual(parse_deadline_token("@jutro", self.today), "2027-01-02")
        self.assertEqual(parse_deadline_token("@pn", self.today), "2027-01-04")
        self.assertEqual(parse_deadline_token("@pt", self.today), "2027-01-08")
        self.assertEqual(parse_deadline_token("@05.01", self.today), "2027-01-05")
        self.assertEqual(parse_deadline_token("@2026-12-31", self.today), "2026-12-31")
        self.assertIsNone(parse_deadline_token("@pojutrze", self.today))

        cmd = parse_command("+e napisać do jan@firma.pl @jutro !", self.today)
        self.assertEqual(cmd.action, "add")
        self.assertEqual(cmd.args["list"], "EPAM")
        self.assertEqual(cmd.args["text"], "Napisać do jan@firma.pl")
        self.assertEqual(cmd.args["deadline"], "2027-01-02")
        self.assertTrue(cmd.args["remind"])

    def test_commands_and_aliases(self):
        self.assertEqual(parse_command("+ zakupy", self.today).args["list"], "PRIV")
        self.assertEqual(parse_command("+d nowy skrót Ctrl+Alt+Z", self.today).action, "add_dev")
        self.assertEqual(parse_command("przyp 2", self.today).action, "toggle_remind")
        self.assertEqual(parse_command("ok 1", self.today).action, "done")
        self.assertEqual(parse_command("prio 1 3", self.today).args, {"index1": 1, "index2": 3})
        self.assertEqual(parse_command("up 2", self.today).args, {"index": 2, "delta": -1})
        self.assertEqual(parse_command("dół 2", self.today).args, {"index": 2, "delta": 1})
        self.assertIsNone(parse_command("termin 1 brak", self.today).args["deadline"])
        self.assertEqual(parse_command("przenieś 2 epam", self.today).args["list"], "EPAM")
        self.assertEqual(parse_command("dev", self.today).action, "dev")
        self.assertEqual(parse_command("wish", self.today).action, "wish")
        self.assertEqual(parse_command("marzenia", self.today).action, "wish")
        self.assertEqual(parse_command("+w wyjazd w góry", self.today).args, {"text": "Wyjazd w góry"})
        self.assertEqual(
            parse_command("+w wyjazd w góry #pm", self.today).args,
            {"text": "Wyjazd w góry", "flags": ["P", "M"]},
        )
        self.assertEqual(parse_command("ustawienia", self.today).action, "settings")

    def test_commutative_index_first_commands(self):
        self.assertEqual(parse_command("4 ok", self.today), parse_command("ok 4", self.today))
        self.assertEqual(parse_command("4 done", self.today), parse_command("done 4", self.today))
        self.assertEqual(parse_command("2 przyp", self.today), parse_command("przyp 2", self.today))
        self.assertEqual(parse_command("3 usun", self.today), parse_command("usun 3", self.today))
        self.assertEqual(parse_command("1 up", self.today), parse_command("up 1", self.today))
        self.assertEqual(parse_command("1 dół", self.today), parse_command("dół 1", self.today))
        self.assertEqual(parse_command("4 przenies dev", self.today), parse_command("przenies 4 dev", self.today))
        self.assertEqual(parse_command("2 termin @jutro", self.today), parse_command("termin 2 @jutro", self.today))
        self.assertEqual(parse_command("2 edytuj Nowy opis", self.today), parse_command("edytuj 2 Nowy opis", self.today))
        self.assertEqual(parse_command("5 przywroc", self.today), parse_command("przywroc 5", self.today))

    def test_badge_formatting(self):
        self.assertEqual(format_deadline_badge("2026-12-31", self.today), ("31.12", "overdue"))
        self.assertEqual(format_deadline_badge("2027-01-01", self.today), ("DZIŚ", "today"))
        self.assertEqual(format_deadline_badge("2027-01-02", self.today), ("JUTRO", "tomorrow"))
        self.assertEqual(format_deadline_badge("2027-01-15", self.today), ("15.01", "future"))
        self.assertEqual(format_deadline_badge(None, self.today), ("", "none"))

    def test_sorting_manual_order_and_swap(self):
        t1 = make_task("EPAM", "No deadline", None)
        t2 = make_task("EPAM", "Due later", "2027-01-10")
        t3 = make_task("EPAM", "Due soon", "2027-01-02")
        p1 = make_task("PRIV", "Private task", "2027-01-03")
        tasks = [t1, t2, t3, p1]

        parts = partition_tasks(tasks, today=self.today, tz_name="Europe/Warsaw")
        self.assertEqual([t["text"] for t in parts["EPAM"]], ["Due soon", "Due later", "No deadline"])

        # Move bottom task up past deadlines
        self.assertTrue(move_task_relative(tasks, t1, -1))
        parts = partition_tasks(tasks, today=self.today, tz_name="Europe/Warsaw")
        self.assertEqual([t["text"] for t in parts["EPAM"]], ["Due soon", "No deadline", "Due later"])

        # Insert a new task with earlier deadline respecting manual order
        t4 = make_task("EPAM", "Urgent", "2027-01-01")
        insert_task_respecting_order(tasks, t4)
        parts = partition_tasks(tasks, today=self.today, tz_name="Europe/Warsaw")
        self.assertEqual(parts["EPAM"][0]["text"], "Urgent")

        # Cross-list swap
        swap_tasks(tasks, t4, p1)
        parts = partition_tasks(tasks, today=self.today, tz_name="Europe/Warsaw")
        self.assertEqual(parts["EPAM"][0]["text"], "Private task")
        self.assertEqual(parts["PRIV"][0]["text"], "Urgent")

    def test_midnight_rollover_warsaw_timezone(self):
        # 2027-01-01T23:30:00Z is already 2027-01-02 00:30 CET in Warsaw!
        done_late_utc = make_task("PRIV", "Późne zadanie", None)
        done_late_utc["done_at"] = "2027-01-01T23:30:00Z"
        parts_jan2 = partition_tasks([done_late_utc], today=date(2027, 1, 2), tz_name="Europe/Warsaw")
        self.assertEqual(len(parts_jan2["PRIV"]), 1)
        self.assertEqual(len(parts_jan2["HISTORY"]), 0)

        parts_jan3 = partition_tasks([done_late_utc], today=date(2027, 1, 3), tz_name="Europe/Warsaw")
        self.assertEqual(len(parts_jan3["PRIV"]), 0)
        self.assertEqual(len(parts_jan3["HISTORY"]), 1)

    def test_legacy_v2_list_normalization(self):
        legacy = [
            {"id": "a1", "list": "EPAM", "text": "Stare zadanie", "deadline": "2027-01-05", "created_at": "2026-12-20T09:00:00", "done_at": None, "order": None},
            "Zwykły tekst",
        ]
        state = normalize_state(legacy)
        self.assertEqual(state["schema_version"], 3)
        self.assertEqual(len(state["tasks"]), 2)
        self.assertFalse(state["tasks"][0]["remind"])
        self.assertEqual(state["tasks"][1]["list"], "PRIV")
        self.assertEqual(state["settings"]["remind_hours"], ["09:05", "21:05"])
        self.assertEqual(state["wish_items"], [])


if __name__ == "__main__":
    unittest.main()
