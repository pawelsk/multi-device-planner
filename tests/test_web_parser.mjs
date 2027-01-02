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

test("ensureRecurringSeries seeds 2027 transfers, advances on done, and shows only one active per series", () => {
  const st = Core.emptyState();
  assert.equal(Core.ensureRecurringSeries(st), true);
  assert.equal(st.tasks.length, 4);
  assert.equal(Core.ensureRecurringSeries(st), false);

  const bnp = st.tasks.find((t) => t.recurrence.series_key === "przelew-bnp");
  const eon = st.tasks.find((t) => t.recurrence.series_key === "przelew-eon");
  assert.equal(bnp.deadline, "2026-12-31");
  assert.equal(eon.deadline, "2027-01-10");

  // Completing Dec 2026 BNP spawns Jan 31, 2027; completing Jan spawns Feb 28, 2027.
  bnp.done_at = "2027-01-01T15:00:00Z";
  assert.equal(Core.ensureRecurringSeries(st), true);
  const janBnp = st.tasks.find((t) => t.id === "recurring-przelew-bnp-2027-01-31");
  assert.ok(janBnp);
  janBnp.done_at = "2027-01-31T15:00:00Z";
  assert.equal(Core.ensureRecurringSeries(st), true);
  assert.ok(st.tasks.find((t) => t.id === "recurring-przelew-bnp-2027-02-28"));

  // Duplicate active tasks in same series collapse to earliest deadline on display.
  st.tasks.push({ ...janBnp, id: "dup-later", deadline: "2027-03-31", done_at: null });
  const parts = Core.partitionTasks(st.tasks, "2027-02-01", "Europe/Warsaw");
  const activeBnp = parts.PRIV.filter((t) => t.text === "Przelew BNP" && !t.done_at);
  assert.equal(activeBnp.length, 1);
  assert.equal(activeBnp[0].deadline, "2027-02-28");
});

test("parseCommand supports commutative index-first commands (4 ok, 2 przyp, 3 usun, 2 termin @jutro)", () => {
  assert.deepEqual(Core.parseCommand("4 ok", "2027-01-01"), Core.parseCommand("ok 4", "2027-01-01"));
  assert.deepEqual(Core.parseCommand("2 przyp", "2027-01-01"), Core.parseCommand("przyp 2", "2027-01-01"));
  assert.deepEqual(Core.parseCommand("2 dzwonek", "2027-01-01"), Core.parseCommand("dzwonek 2", "2027-01-01"));
  assert.deepEqual(Core.parseCommand("3 usun", "2027-01-01"), Core.parseCommand("usun 3", "2027-01-01"));
  assert.deepEqual(Core.parseCommand("2 termin @jutro", "2027-01-01"), Core.parseCommand("termin 2 @jutro", "2027-01-01"));
  assert.equal(Core.parseCommand("wish", "2027-01-01").action, "wish");
  assert.deepEqual(Core.parseCommand("+w nowa gitara", "2027-01-01"), { action: "add_wish", args: { text: "Nowa gitara" } });
});

test("v3.3.0: wish_items LWW merge, custom recurrence intervals, and 18:05 -> 21:05 migration", () => {
  const merged = Core.mergeStates(
    { wish_items: [{ id: "w1", text: "Stare", created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-01T09:00:00Z", deleted_at: null }] },
    { wish_items: [{ id: "w1", text: "Nowsze", created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-01T10:00:00Z", deleted_at: null }] },
    Date.parse("2027-01-02T12:00:00Z")
  );
  assert.equal(merged.wish_items[0].text, "Nowsze");

  assert.equal(Core.nextRecurrenceDate("2027-01-01", { series_key: "biw", kind: "every_n_weeks", interval: 2 }), "2027-01-15");
  assert.equal(Core.nextRecurrenceDate("2027-01-28", { series_key: "days", kind: "every_n_days", interval: 5 }), "2027-02-02");
  assert.equal(Core.formatRecurrenceLabel({ series_key: "biw", kind: "every_n_weeks", interval: 2 }), "co 2 tyg.");

  const st = Core.emptyState();
  Core.ensureRecurringSeries(st);
  st.tasks.push({
    id: "custom-a",
    list: "PRIV",
    text: "Woda dla roślin",
    deadline: null,
    remind: true,
    created_at: "2027-01-01T08:00:00Z",
    updated_at: "2027-01-01T10:00:00Z",
    done_at: "2027-01-01T10:00:00Z",
    deleted_at: null,
    order: null,
    recurrence: { series_key: "custom-custom-a", kind: "every_n_weeks", interval: 2, end_date: null }
  });
  assert.equal(Core.ensureRecurringSeries(st), true);
  assert.ok(st.tasks.find((t) => t.id === "recurring-custom-custom-a-2027-01-15"));

  assert.deepEqual(Core.normalizeSettings({ remind_hours: ["09:05", "18:05"], settings_updated_at: null }).remind_hours, ["09:05", "21:05"]);
  assert.deepEqual(Core.normalizeSettings({ remind_hours: ["09:05", "18:05"], settings_updated_at: "2027-01-01T15:00:00Z" }).remind_hours, ["09:05", "21:05"]);
  assert.deepEqual(Core.normalizeSettings({ remind_hours: ["09:05", "18:05"], settings_updated_at: "2027-01-01T20:00:00Z" }).remind_hours, ["09:05", "18:05"]);

  const ulaState = Core.emptyState();
  Core.ensureRecurringSeries(ulaState);
  const ulaDates = [];
  for (let i = 0; i < 4; i++) {
    const active = ulaState.tasks.filter((t) => t.recurrence && t.recurrence.series_key === "przelew-ula" && !t.done_at);
    assert.equal(active.length, 1);
    ulaDates.push(active[0].deadline);
    active[0].done_at = "2027-01-01T19:00:00Z";
    Core.ensureRecurringSeries(ulaState);
  }
  assert.deepEqual(ulaDates, ["2026-12-31", "2027-01-31", "2027-02-28", "2027-03-31"]);
});

test("v3.4.0: WISH flags/filters (#17), dev issue_state merge (#16), and deadline+every_n_days undo/revive (#18)", () => {
  assert.deepEqual(Core.parseCommand("+w wyjazd w góry #pm", "2027-01-02"), {
    action: "add_wish",
    args: { text: "Wyjazd w góry", flags: ["P", "M"] }
  });
  assert.deepEqual(Core.normalizeWishFlags(["g", "P", "x", "p"]), ["P", "G"]);
  const wPm = Core.makeWishItem("Wspólne", ["P", "M"]);
  const wP = Core.makeWishItem("Tylko P", ["P"]);
  assert.equal(Core.matchesWishFilter(wPm, ["P", "M"], "or"), true);
  assert.equal(Core.matchesWishFilter(wP, ["P", "M"], "or"), true);
  assert.equal(Core.matchesWishFilter(wPm, ["P", "M"], "and"), true);
  assert.equal(Core.matchesWishFilter(wP, ["P", "M"], "and"), false);

  const mDone = Core.mergeStates(
    { dev_notes: [{ id: "n1", text: "New", done_at: "2027-01-02T09:00:00Z", updated_at: "2027-01-02T11:00:00Z", issue_number: 5, issue_state: null }] },
    { dev_notes: [{ id: "n1", text: "Old", done_at: "2027-01-02T09:00:00Z", updated_at: "2027-01-02T10:00:00Z", issue_number: 5, issue_state: "closed" }] },
    Date.parse("2027-01-02T12:00:00Z")
  );
  assert.equal(mDone.dev_notes[0].issue_state, "closed");

  const mOpen = Core.mergeStates(
    { dev_notes: [{ id: "n1", text: "Reopened", done_at: null, updated_at: "2027-01-02T11:00:00Z", issue_number: 5, issue_state: null }] },
    { dev_notes: [{ id: "n1", text: "Closed", done_at: "2027-01-02T09:00:00Z", updated_at: "2027-01-02T10:00:00Z", issue_number: 5, issue_state: "closed" }] },
    Date.parse("2027-01-02T12:00:00Z")
  );
  assert.equal(mOpen.dev_notes[0].issue_state, null);

  const st = Core.emptyState();
  Core.ensureRecurringSeries(st);
  const t1 = {
    id: "rec-dl-1",
    list: "EPAM",
    text: "Status co 3 dni",
    deadline: "2027-01-03",
    remind: true,
    created_at: "2027-01-02T09:00:00Z",
    updated_at: "2027-01-02T09:00:00Z",
    done_at: null,
    deleted_at: null,
    order: null,
    recurrence: { series_key: "custom-rec-dl-1", kind: "every_n_days", interval: 3, end_date: null }
  };
  st.tasks.push(t1);
  Core.handleRecurringToggleDone(st, t1, "2027-01-02T10:00:00Z");
  const t2 = st.tasks.find((t) => t.id === "recurring-custom-rec-dl-1-2027-01-06");
  assert.ok(t2);
  Core.handleRecurringToggleDone(st, t1, "2027-01-02T10:01:00Z");
  assert.equal(t2.superseded, true);
  assert.ok(t2.deleted_at);
  Core.handleRecurringToggleDone(st, t1, "2027-01-02T10:02:00Z");
  assert.equal(t2.deleted_at, null);
  Core.handleRecurringToggleDone(st, t1, "2027-01-02T10:03:00Z");
  t1.deadline = "2027-01-05";
  Core.handleRecurringToggleDone(st, t1, "2027-01-02T10:04:00Z");
  assert.ok(st.tasks.find((t) => t.id === "recurring-custom-rec-dl-1-2027-01-08"));
});

test("v3.5.0: WISH done_at merge, monthly history grouping, Warsaw midnight rollover, and share text (#21)", () => {
  const legacy = Core.normalizeWishItem({ id: "wl", text: "Stare", done_at: "2026-12-20T10:00:00Z" });
  assert.equal(legacy.done_at, "2026-12-20T10:00:00Z");
  assert.equal(legacy.updated_at, "2026-12-20T10:00:00Z");

  const merged = Core.mergeStates(
    { wish_items: [{ id: "wt", text: "Rower", flags: ["P"], created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T09:00:00Z", done_at: null, deleted_at: null }] },
    { wish_items: [{ id: "wt", text: "Rower", flags: ["P"], created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-02T10:00:00Z", done_at: "2027-01-02T10:00:00Z", deleted_at: null }] },
    Date.parse("2027-01-02T12:00:00Z")
  );
  assert.equal(merged.wish_items[0].done_at, "2027-01-02T10:00:00Z");

  assert.equal(Core.formatMonthLabel("2027-01"), "Styczeń 2027");
  assert.equal(Core.formatMonthLabel("2026-12"), "Grudzień 2026");
  assert.equal(Core.formatMonthLabel("bad"), "bad");

  const items = [
    { id: "a1", text: "Książka", flags: ["P"], created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-01T08:00:00Z", done_at: null, deleted_at: null },
    { id: "d-dec", text: "Grudniowe", flags: ["M"], created_at: "2026-12-01T08:00:00Z", updated_at: "2026-12-15T12:00:00Z", done_at: "2026-12-15T12:00:00Z", deleted_at: null },
    { id: "del", text: "Usunięte", flags: ["P"], created_at: "2027-01-01T08:00:00Z", updated_at: "2027-01-01T09:00:00Z", done_at: null, deleted_at: "2027-01-01T09:00:00Z" },
    { id: "a2", text: "Wyjazd", flags: ["P", "M"], created_at: "2027-01-02T08:00:00Z", updated_at: "2027-01-02T08:00:00Z", done_at: null, deleted_at: null },
    { id: "d-jan", text: "Nocne marzenie", flags: ["P", "M"], created_at: "2026-12-10T08:00:00Z", updated_at: "2027-01-01T23:30:00Z", done_at: "2027-01-01T23:30:00Z", deleted_at: null }
  ];

  const jan2 = Core.partitionWishes(items, "2027-01-02", "Europe/Warsaw");
  assert.deepEqual(jan2.active_only.map((w) => w.id), ["a2", "a1"]);
  assert.deepEqual(jan2.done_today.map((w) => w.id), ["d-jan"]);
  assert.deepEqual(jan2.active_view.map((w) => w.id), ["a2", "a1", "d-jan"]);
  assert.deepEqual(jan2.history_by_month.map(([ym]) => ym), ["2027-01", "2026-12"]);

  const jan3 = Core.partitionWishes(items, "2027-01-03", "Europe/Warsaw");
  assert.deepEqual(jan3.done_today.map((w) => w.id), []);
  assert.deepEqual(jan3.active_view.map((w) => w.id), ["a2", "a1"]);

  assert.equal(
    Core.formatWishShareText(items, ["P"], "or", false, "2027-01-02", "Europe/Warsaw"),
    "WISH (P) — 02.01.2027 (2)\n☐ Wyjazd [P/M]\n☐ Książka [P]"
  );
  assert.equal(
    Core.formatWishShareText(items, ["P", "M"], "and", true, "2027-01-02", "Europe/Warsaw"),
    "WISH (P + M) — 02.01.2027 (2)\n☐ Wyjazd [P/M]\n☑ Nocne marzenie [P/M]"
  );
});

