import assert from "node:assert/strict";
import test from "node:test";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const Core = require("../web/parser.js");

test("parseCommand mirrors desktop parser with email preservation and ! flag", () => {
  const cmd = Core.parseCommand("+e napisać do jan@firma.pl @jutro !", "2027-01-01");
  assert.equal(cmd.action, "add");
  assert.equal(cmd.args.list, "EPAM");
  assert.equal(cmd.args.text, "Napisać do jan@firma.pl");
  assert.equal(cmd.args.deadline, "2027-01-02");
  assert.equal(cmd.args.remind, true);
});

test("plain text mobile quick add preserves acronyms", () => {
  const cmd = Core.parseCommand("sprawdzić PR w API @dzis", "2027-01-01");
  assert.equal(cmd.action, "add_default");
  assert.equal(cmd.args.text, "Sprawdzić PR w API");
  assert.equal(cmd.args.deadline, "2027-01-01");
});

test("mergeStates resolves 3-device edits, tombstones, and preserves issue link", () => {
  const local = {
    schema_version: 3,
    updated_at: "2027-01-02T11:00:00Z",
    settings: { timezone: "Europe/Warsaw", remind_hours: ["09:05", "18:05"], last_sent_slots: { "2027-01-02@09:05": "2027-01-02T08:05:00Z" } },
    tasks: [
      { id: "1", list: "EPAM", text: "Starsza", deadline: null, remind: false, created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T08:00:00Z", done_at: null, deleted_at: null, order: null },
      { id: "2", list: "PRIV", text: "Usunięte", deadline: null, remind: false, created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T10:30:00Z", done_at: null, deleted_at: "2027-01-02T10:30:00Z", order: null }
    ],
    dev_notes: [
      { id: "n1", text: "Nowa wersja tekstu", created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T10:45:00Z", done_at: null, deleted_at: null, issue_number: null, issue_url: null }
    ]
  };
  const remote = {
    schema_version: 3,
    updated_at: "2027-01-02T10:00:00Z",
    settings: { timezone: "Europe/Warsaw", remind_hours: ["09:05", "18:05"], last_sent_slots: { "2027-01-01@18:05": "2027-01-01T17:05:00Z" } },
    tasks: [
      { id: "1", list: "EPAM", text: "Nowsza z PC", deadline: "2027-01-05", remind: true, created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T09:59:00Z", done_at: null, deleted_at: null, order: null },
      { id: "2", list: "PRIV", text: "Usunięte", deadline: null, remind: false, created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T09:00:00Z", done_at: null, deleted_at: null, order: null }
    ],
    dev_notes: [
      { id: "n1", text: "Stara", created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T09:00:00Z", done_at: null, deleted_at: null, issue_number: 12, issue_url: "https://github.com/o/r/issues/12" }
    ]
  };
  const merged = Core.mergeStates(local, remote, Date.parse("2027-01-02T12:00:00Z"));
  const t1 = merged.tasks.find((t) => t.id === "1");
  const t2 = merged.tasks.find((t) => t.id === "2");
  assert.equal(t1.text, "Nowsza z PC");
  assert.equal(t1.remind, true);
  assert.ok(t2.deleted_at);
  assert.equal(merged.dev_notes[0].issue_number, 12);
  assert.ok(merged.settings.last_sent_slots["2027-01-01@18:05"]);
  assert.ok(merged.settings.last_sent_slots["2027-01-02@09:05"]);
});

test("partitionTasks respects Warsaw midnight rollover", () => {
  const late = { id: "x", list: "PRIV", text: "Late", deadline: null, remind: false, created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-01T23:30:00Z", done_at: "2027-01-01T23:30:00Z", deleted_at: null, order: null };
  const jan2 = Core.partitionTasks([late], "2027-01-02", "Europe/Warsaw");
  assert.equal(jan2.PRIV.length, 1);
  assert.equal(jan2.HISTORY.length, 0);
  const jan3 = Core.partitionTasks([late], "2027-01-03", "Europe/Warsaw");
  assert.equal(jan3.PRIV.length, 0);
  assert.equal(jan3.HISTORY.length, 1);
});
