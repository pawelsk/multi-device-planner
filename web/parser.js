/* Shared schema, command parser, deadline helpers, and 3-device merge logic for Web PWA.
 * Mirrors desktop/models.py and desktop/parser.py so PC, laptop, and Android behave identically.
 * Exposed on globalThis.PlannerCore for both browser <script> and Node.js unit tests.
 */
(function (root) {
  "use strict";

  const SCHEMA_VERSION = 3;
  const DEFAULT_TIMEZONE = "Europe/Warsaw";
  const DEFAULT_REMIND_HOURS = ["09:05", "21:05"];
  const VALID_LISTS = ["EPAM", "PRIV"];
  const WISH_FLAGS = ["P", "M", "S", "G"];
  const VALID_RECURRENCE_KINDS = ["monthly_last_day", "monthly_day", "every_n_days", "every_n_weeks"];
  const TOMBSTONE_RETENTION_DAYS = 30;
  const SENT_SLOT_RETENTION_DAYS = 14;
  const SEED_TIMESTAMP = "2027-01-01T00:00:00Z";
  const LEGACY_REMIND_MIGRATION_CUTOFF = "2027-01-01T19:00:00Z";

  const DEFAULT_RECURRING_SERIES = [
    { series_key: "przelew-bnp", list: "PRIV", text: "Przelew BNP", kind: "monthly_last_day", start_date: "2026-12-31", end_date: "2027-12-31", remind: true },
    { series_key: "przelew-ing", list: "PRIV", text: "Przelew ING", kind: "monthly_last_day", start_date: "2026-12-31", end_date: "2027-12-31", remind: true },
    { series_key: "przelew-ula", list: "PRIV", text: "Przelew ULA", kind: "monthly_last_day", start_date: "2026-12-31", end_date: "2027-12-31", remind: true },
    { series_key: "przelew-eon", list: "PRIV", text: "Przelew EON", kind: "monthly_day", day: 10, start_date: "2027-01-10", end_date: "2027-12-10", remind: true }
  ];

  const WEEKDAYS = {
    pn: 1, pon: 1,
    wt: 2,
    sr: 3, "śr": 3,
    cz: 4, czw: 4,
    pt: 5,
    sb: 6, sob: 6,
    nd: 0, ndz: 0, niedz: 0
  };

  const CLEAR_DEADLINE_TOKENS = new Set(["brak", "-", "usun", "usuń", "clear", "none"]);
  const DATE_TOKEN_RE = /(^|\s)@(dzis|dziś|jutro|pn|pon|wt|sr|śr|cz|czw|pt|sb|sob|nd|ndz|niedz|\d{1,2}\.\d{1,2}|\d{4}-\d{2}-\d{2})(?=$|\s)/gi;
  const REMIND_TOKEN_RE = /(^|\s)(!|!przyp|@przyp)(?=$|\s)/gi;
  const TIME_RE = /^([01]\d|2[0-3]):([0-5]\d)$/;
  const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

  function utcNowIso() {
    return new Date().toISOString().replace(/\.\d{3}Z$/, "Z");
  }

  function uuid() {
    if (root.crypto && typeof root.crypto.randomUUID === "function") {
      return root.crypto.randomUUID();
    }
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => {
      const r = (Math.random() * 16) | 0;
      const v = c === "x" ? r : (r & 0x3) | 0x8;
      return v.toString(16);
    });
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function todayDateStr(tzName) {
    const tz = tzName || DEFAULT_TIMEZONE;
    try {
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: tz,
        year: "numeric",
        month: "2-digit",
        day: "2-digit"
      }).formatToParts(new Date());
      const y = parts.find((p) => p.type === "year").value;
      const m = parts.find((p) => p.type === "month").value;
      const d = parts.find((p) => p.type === "day").value;
      return `${y}-${m}-${d}`;
    } catch (_err) {
      const now = new Date();
      return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
    }
  }

  function isoToLocalDateStr(isoStr, tzName) {
    if (!isoStr || typeof isoStr !== "string") return null;
    const ms = Date.parse(isoStr);
    if (Number.isNaN(ms)) return null;
    const tz = tzName || DEFAULT_TIMEZONE;
    try {
      const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: tz,
        year: "numeric",
        month: "2-digit",
        day: "2-digit"
      }).formatToParts(new Date(ms));
      const y = parts.find((p) => p.type === "year").value;
      const m = parts.find((p) => p.type === "month").value;
      const d = parts.find((p) => p.type === "day").value;
      return `${y}-${m}-${d}`;
    } catch (_err) {
      const dt = new Date(ms);
      return `${dt.getFullYear()}-${pad2(dt.getMonth() + 1)}-${pad2(dt.getDate())}`;
    }
  }

  function parseDateParts(dateStr) {
    if (!dateStr || !DATE_RE.test(dateStr)) return null;
    const [y, m, d] = dateStr.split("-").map(Number);
    const dt = new Date(Date.UTC(y, m - 1, d));
    if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== m - 1 || dt.getUTCDate() !== d) {
      return null;
    }
    return dt;
  }

  function dateUtcToStr(dt) {
    return `${dt.getUTCFullYear()}-${pad2(dt.getUTCMonth() + 1)}-${pad2(dt.getUTCDate())}`;
  }

  function addDays(dateStr, days) {
    const dt = parseDateParts(dateStr);
    if (!dt) return null;
    dt.setUTCDate(dt.getUTCDate() + days);
    return dateUtcToStr(dt);
  }

  function capitalizeFirst(text) {
    const cleaned = String(text || "").trim();
    if (!cleaned) return "";
    return cleaned[0].toUpperCase() + cleaned.slice(1);
  }

  function normalizeRemindHours(value) {
    let parts = [];
    if (typeof value === "string") {
      parts = value.split(/[,;\s]+/).map((p) => p.trim()).filter(Boolean);
    } else if (Array.isArray(value)) {
      parts = value.map((p) => String(p).trim()).filter(Boolean);
    } else {
      return DEFAULT_REMIND_HOURS.slice();
    }
    const seen = new Set();
    const cleaned = [];
    for (let part of parts) {
      if (/^\d:[0-5]\d$/.test(part)) part = "0" + part;
      if (TIME_RE.test(part) && !seen.has(part)) {
        seen.add(part);
        cleaned.push(part);
      }
    }
    cleaned.sort();
    return cleaned.length ? cleaned : DEFAULT_REMIND_HOURS.slice();
  }

  function normalizeDeadline(value) {
    if (!value || typeof value !== "string") return null;
    const raw = value.trim();
    return parseDateParts(raw) ? raw : null;
  }

  function parseDeadlineToken(token, todayStr) {
    if (!token) return null;
    const refStr = todayStr || todayDateStr();
    const refDt = parseDateParts(refStr);
    if (!refDt) return null;
    const raw = String(token).trim().replace(/^@/, "").toLowerCase();
    if (raw === "dzis" || raw === "dziś") return refStr;
    if (raw === "jutro") return addDays(refStr, 1);
    if (Object.prototype.hasOwnProperty.call(WEEKDAYS, raw)) {
      const targetWd = WEEKDAYS[raw];
      let delta = (targetWd - refDt.getUTCDay() + 7) % 7;
      if (delta === 0) delta = 7;
      return addDays(refStr, delta);
    }
    if (DATE_RE.test(raw)) {
      return parseDateParts(raw) ? raw : null;
    }
    const m = raw.match(/^(\d{1,2})\.(\d{1,2})$/);
    if (m) {
      const dayNum = Number(m[1]);
      const monthNum = Number(m[2]);
      let candidate = new Date(Date.UTC(refDt.getUTCFullYear(), monthNum - 1, dayNum));
      if (candidate.getUTCMonth() !== monthNum - 1 || candidate.getUTCDate() !== dayNum) return null;
      if (candidate.getTime() < refDt.getTime()) {
        candidate = new Date(Date.UTC(refDt.getUTCFullYear() + 1, monthNum - 1, dayNum));
        if (candidate.getUTCMonth() !== monthNum - 1 || candidate.getUTCDate() !== dayNum) return null;
      }
      return dateUtcToStr(candidate);
    }
    return null;
  }

  function extractDeadlineAndRemind(text, todayStr) {
    let deadline = null;
    let remind = false;
    let working = String(text || "").replace(DATE_TOKEN_RE, (full, prefix, tok) => {
      const parsed = parseDeadlineToken("@" + tok, todayStr);
      if (parsed && deadline === null) {
        deadline = parsed;
        return prefix || " ";
      }
      return full;
    });
    working = working.replace(REMIND_TOKEN_RE, (_full, prefix) => {
      remind = true;
      return prefix || " ";
    });
    working = working.replace(/\s+/g, " ").trim();
    return { text: working, deadline, remind };
  }

  function formatDeadlineBadge(deadlineStr, todayStr) {
    if (!deadlineStr) return { label: "", kind: "none" };
    const refStr = todayStr || todayDateStr();
    const dl = parseDateParts(deadlineStr);
    const ref = parseDateParts(refStr);
    if (!dl || !ref) return { label: "", kind: "none" };
    const ddmm = `${pad2(dl.getUTCDate())}.${pad2(dl.getUTCMonth() + 1)}`;
    if (deadlineStr < refStr) return { label: ddmm, kind: "overdue" };
    if (deadlineStr === refStr) return { label: "DZIŚ", kind: "today" };
    if (deadlineStr === addDays(refStr, 1)) return { label: "JUTRO", kind: "tomorrow" };
    return { label: ddmm, kind: "future" };
  }

  const INDEX_FIRST_COMMANDS = new Set([
    "ok", "done", "zrobione",
    "przyp", "remind", "bell", "dzwonek",
    "usun", "usuń", "del",
    "termin"
  ]);

  function parseCommand(raw, todayStr) {
    const trimmed = String(raw || "").trim();
    if (!trimmed) return { action: "empty", args: {} };
    const lower = trimmed.toLowerCase();
    if (["log", "historia", "hist"].includes(lower)) return { action: "history", args: {} };
    if (["lista", "back", "zadania"].includes(lower)) return { action: "list", args: {} };
    if (["dev", "notatki", "notes"].includes(lower)) return { action: "dev", args: {} };
    if (["wish", "marzenia", "wishlist"].includes(lower)) return { action: "wish", args: {} };
    if (["ustawienia", "settings", "config"].includes(lower)) return { action: "settings", args: {} };

    const splitParts = trimmed.split(/\s+/);
    let cmd;
    let rest;
    // Commutativity (Issue #2): allow `<nr> <cmd> [args...]` as an alias for `<cmd> <nr> [args...]`.
    if (splitParts.length >= 2 && /^\d+$/.test(splitParts[0]) && INDEX_FIRST_COMMANDS.has(splitParts[1].toLowerCase())) {
      cmd = splitParts[1].toLowerCase();
      rest = [splitParts[0]].concat(splitParts.slice(2)).join(" ").trim();
    } else {
      const firstSpace = trimmed.search(/\s/);
      cmd = (firstSpace === -1 ? trimmed : trimmed.slice(0, firstSpace)).toLowerCase();
      rest = firstSpace === -1 ? "" : trimmed.slice(firstSpace).trim();
    }

    if (cmd === "+e") {
      const ex = extractDeadlineAndRemind(rest, todayStr);
      const body = capitalizeFirst(ex.text);
      if (!body) return { action: "error", args: { message: "Podaj treść po +e" } };
      return { action: "add", args: { list: "EPAM", text: body, deadline: ex.deadline, remind: ex.remind } };
    }
    if (cmd === "+p" || cmd === "+" || cmd === "dodaj") {
      const ex = extractDeadlineAndRemind(rest, todayStr);
      const body = capitalizeFirst(ex.text);
      if (!body) return { action: "error", args: { message: `Podaj treść po ${cmd}` } };
      return { action: "add", args: { list: "PRIV", text: body, deadline: ex.deadline, remind: ex.remind } };
    }
    if (cmd === "+d" || cmd === "dev+") {
      const body = capitalizeFirst(rest);
      if (!body) return { action: "error", args: { message: "Podaj treść notatki po +d" } };
      return { action: "add_dev", args: { text: body } };
    }
    if (cmd === "+w" || cmd === "wish+") {
      const exW = extractWishFlagsFromText(rest);
      const body = capitalizeFirst(exW.text);
      if (!body) return { action: "error", args: { message: "Podaj treść marzenia po +w" } };
      const args = { text: body };
      if (exW.flags.length) args.flags = exW.flags;
      return { action: "add_wish", args };
    }
    if (["ok", "done", "zrobione"].includes(cmd)) {
      const idx = parseInt(rest, 10);
      if (!Number.isInteger(idx) || idx < 1) return { action: "error", args: { message: "Użycie: ok <nr>" } };
      return { action: "done", args: { index: idx } };
    }
    if (["przyp", "remind", "bell", "dzwonek"].includes(cmd)) {
      const idx = parseInt(rest, 10);
      if (!Number.isInteger(idx) || idx < 1) return { action: "error", args: { message: "Użycie: przyp <nr>" } };
      return { action: "toggle_remind", args: { index: idx } };
    }
    if (["usun", "usuń", "del"].includes(cmd)) {
      const idx = parseInt(rest, 10);
      if (!Number.isInteger(idx) || idx < 1) return { action: "error", args: { message: "Użycie: usun <nr>" } };
      return { action: "delete", args: { index: idx } };
    }
    if (cmd === "termin") {
      const parts = rest.split(/\s+/);
      const idx = parseInt(parts[0], 10);
      const tok = parts.slice(1).join(" ").trim().toLowerCase();
      if (!Number.isInteger(idx) || idx < 1 || !tok) {
        return { action: "error", args: { message: "Użycie: termin <nr> <@termin|brak>" } };
      }
      if (CLEAR_DEADLINE_TOKENS.has(tok)) return { action: "deadline", args: { index: idx, deadline: null } };
      const dl = parseDeadlineToken(tok, todayStr);
      if (!dl) return { action: "error", args: { message: `Nie rozpoznano terminu: ${tok}` } };
      return { action: "deadline", args: { index: idx, deadline: dl } };
    }
    // Plain text fallback (mobile-friendly quick add!)
    const ex = extractDeadlineAndRemind(trimmed, todayStr);
    const body = capitalizeFirst(ex.text);
    if (!body) return { action: "empty", args: {} };
    return { action: "add_default", args: { text: body, deadline: ex.deadline, remind: ex.remind } };
  }

  function normalizeRecurrence(raw) {
    if (!raw || typeof raw !== "object") return null;
    const seriesKey = String(raw.series_key || "").trim();
    const kind = String(raw.kind || "").trim();
    const endDate = normalizeDeadline(raw.end_date);
    if (!seriesKey || !VALID_RECURRENCE_KINDS.includes(kind)) return null;
    const out = { series_key: seriesKey, kind, end_date: endDate };
    if (kind === "monthly_day") {
      const dayVal = Math.trunc(Number(raw.day));
      if (Number.isNaN(dayVal) || dayVal < 1) return null;
      out.day = Math.max(1, Math.min(31, dayVal));
    } else if (kind === "every_n_days" || kind === "every_n_weeks") {
      const interval = Math.trunc(Number(raw.interval));
      if (Number.isNaN(interval) || interval < 1) return null;
      out.interval = Math.max(1, Math.min(365, interval));
    }
    return out;
  }

  function formatRecurrenceLabel(rec) {
    const norm = normalizeRecurrence(rec);
    if (!norm) return "";
    if (norm.kind === "monthly_last_day") return "co mies. (ost.)";
    if (norm.kind === "monthly_day") return `co mies. (${norm.day}.)`;
    if (norm.kind === "every_n_weeks") return norm.interval === 1 ? "co tydz." : `co ${norm.interval} tyg.`;
    if (norm.kind === "every_n_days") return norm.interval === 1 ? "codziennie" : `co ${norm.interval} dni`;
    return "";
  }

  function normalizeTask(raw) {
    const now = utcNowIso();
    if (typeof raw === "string") {
      const text = raw.trim();
      if (!text) return null;
      return { id: uuid(), list: "PRIV", text, deadline: null, remind: false, created_at: now, updated_at: now, done_at: null, deleted_at: null, order: null };
    }
    if (!raw || typeof raw !== "object") return null;
    const text = String(raw.text || "").trim();
    if (!text && !raw.deleted_at) return null;
    const ln = VALID_LISTS.includes(String(raw.list || "").toUpperCase()) ? String(raw.list).toUpperCase() : "PRIV";
    const order = (raw.order === null || raw.order === undefined || typeof raw.order === "boolean" || Number.isNaN(Number(raw.order)))
      ? null
      : Math.trunc(Number(raw.order));
    const createdAt = String(raw.created_at || now).trim() || now;
    const updatedAt = String(raw.updated_at || raw.done_at || createdAt).trim() || createdAt;
    const task = {
      id: String(raw.id || uuid()),
      list: ln,
      text,
      deadline: normalizeDeadline(raw.deadline),
      remind: Boolean(raw.remind),
      created_at: createdAt,
      updated_at: updatedAt,
      done_at: raw.done_at ? String(raw.done_at).trim() : null,
      deleted_at: raw.deleted_at ? String(raw.deleted_at).trim() : null,
      order
    };
    const rec = normalizeRecurrence(raw.recurrence);
    if (rec) task.recurrence = rec;
    if (raw.superseded) task.superseded = true;
    return task;
  }

  function normalizeIssueState(value) {
    if (typeof value !== "string") return null;
    const low = value.trim().toLowerCase();
    return low === "open" || low === "closed" ? low : null;
  }

  function normalizeDevNote(raw) {
    const now = utcNowIso();
    if (typeof raw === "string") {
      const text = raw.trim();
      if (!text) return null;
      return { id: uuid(), text, created_at: now, updated_at: now, done_at: null, deleted_at: null, issue_number: null, issue_url: null, issue_state: null };
    }
    if (!raw || typeof raw !== "object") return null;
    const text = String(raw.text || "").trim();
    if (!text && !raw.deleted_at) return null;
    const createdAt = String(raw.created_at || now).trim() || now;
    const updatedAt = String(raw.updated_at || raw.done_at || createdAt).trim() || createdAt;
    const issueNum = (raw.issue_number === null || raw.issue_number === undefined || typeof raw.issue_number === "boolean" || Number.isNaN(Number(raw.issue_number)))
      ? null
      : Math.trunc(Number(raw.issue_number));
    return {
      id: String(raw.id || uuid()),
      text,
      created_at: createdAt,
      updated_at: updatedAt,
      done_at: raw.done_at ? String(raw.done_at).trim() : null,
      deleted_at: raw.deleted_at ? String(raw.deleted_at).trim() : null,
      issue_number: issueNum,
      issue_url: raw.issue_url ? String(raw.issue_url).trim() : null,
      issue_state: normalizeIssueState(raw.issue_state)
    };
  }

  const WISH_FLAG_TOKEN_RE = /(^|\s)#([pmsgPMSG](?:,?[pmsgPMSG])*)(?=$|\s)/g;

  function normalizeWishFlags(raw) {
    if (!raw) return [];
    const found = new Set();
    if (typeof raw === "string") {
      for (const ch of raw.toUpperCase()) {
        if (WISH_FLAGS.includes(ch)) found.add(ch);
      }
    } else if (Array.isArray(raw) || raw instanceof Set) {
      for (const item of raw) {
        if (typeof item === "string") {
          for (const ch of item.toUpperCase()) {
            if (WISH_FLAGS.includes(ch)) found.add(ch);
          }
        }
      }
    }
    return WISH_FLAGS.filter((f) => found.has(f));
  }

  function extractWishFlagsFromText(text) {
    const found = [];
    const cleaned = String(text || "")
      .replace(WISH_FLAG_TOKEN_RE, (_full, prefix, group) => {
        for (const ch of String(group).toUpperCase().replace(/,/g, "")) {
          found.push(ch);
        }
        return prefix || " ";
      })
      .replace(/\s+/g, " ")
      .trim();
    return { text: cleaned, flags: normalizeWishFlags(found) };
  }

  function matchesWishFilter(item, selectedFlags, mode) {
    const filt = normalizeWishFlags(selectedFlags ? Array.from(selectedFlags) : []);
    if (!filt.length) return true;
    const itemFlags = new Set(normalizeWishFlags(item && item.flags));
    if (mode === "and") return filt.every((f) => itemFlags.has(f));
    return filt.some((f) => itemFlags.has(f));
  }

  const POLISH_MONTH_NAMES = {
    1: "Styczeń", 2: "Luty", 3: "Marzec", 4: "Kwiecień",
    5: "Maj", 6: "Czerwiec", 7: "Lipiec", 8: "Sierpień",
    9: "Wrzesień", 10: "Październik", 11: "Listopad", 12: "Grudzień"
  };

  function formatMonthLabel(ym) {
    const parts = String(ym || "").split("-");
    if (parts.length === 2 && /^\d{4}$/.test(parts[0]) && /^\d{2}$/.test(parts[1])) {
      const name = POLISH_MONTH_NAMES[Number(parts[1])];
      if (name) return `${name} ${parts[0]}`;
    }
    return ym || "—";
  }

  function partitionWishes(wishes, todayStr, tzName) {
    const ref = todayStr || todayDateStr(tzName);
    const activeOnly = [];
    const doneToday = [];
    const history = [];
    for (const item of wishes || []) {
      if (!item || item.deleted_at) continue;
      if (!item.done_at) {
        activeOnly.push(item);
      } else {
        history.push(item);
        if (isoToLocalDateStr(item.done_at, tzName) === ref) doneToday.push(item);
      }
    }
    activeOnly.sort((a, b) => (b.created_at || "").localeCompare(a.created_at || "") || (b.id || "").localeCompare(a.id || ""));
    doneToday.sort((a, b) => (a.done_at || "").localeCompare(b.done_at || "") || (a.id || "").localeCompare(b.id || ""));
    history.sort((a, b) => compareTs(b.done_at, a.done_at));

    const byMonth = new Map();
    for (const item of history) {
      const ds = isoToLocalDateStr(item.done_at, tzName) || "0000-00-00";
      const ym = ds.slice(0, 7);
      if (!byMonth.has(ym)) byMonth.set(ym, []);
      byMonth.get(ym).push(item);
    }
    const historyByMonth = Array.from(byMonth.entries()).sort((a, b) => b[0].localeCompare(a[0]));
    return {
      active_only: activeOnly,
      done_today: doneToday,
      active_view: activeOnly.concat(doneToday),
      history,
      history_by_month: historyByMonth
    };
  }

  function formatWishShareText(wishes, selectedFlags, mode, includeDone, todayStr, tzName) {
    const ref = todayStr || todayDateStr(tzName);
    const ddmmyyyy = DATE_RE.test(ref) ? `${ref.slice(8, 10)}.${ref.slice(5, 7)}.${ref.slice(0, 4)}` : ref;
    const filt = normalizeWishFlags(selectedFlags ? Array.from(selectedFlags) : []);
    const scope = filt.length ? filt.join(mode === "and" ? " + " : ", ") : "Wszystkie";
    const wParts = partitionWishes(wishes || [], ref, tzName);
    const base = includeDone ? wParts.active_only.concat(wParts.history) : wParts.active_only;
    const visible = base.filter((w) => matchesWishFilter(w, filt, mode));
    const lines = [`WISH (${scope}) — ${ddmmyyyy} (${visible.length})`];
    for (const w of visible) {
      const mark = w.done_at ? "☑" : "☐";
      const fl = normalizeWishFlags(w.flags);
      const suffix = fl.length ? ` [${fl.join("/")}]` : "";
      lines.push(`${mark} ${w.text || ""}${suffix}`);
    }
    return lines.join("\n");
  }

  function normalizeWishItem(raw) {
    const now = utcNowIso();
    if (typeof raw === "string") {
      const text = raw.trim();
      if (!text) return null;
      return { id: uuid(), text, flags: [], created_at: now, updated_at: now, done_at: null, deleted_at: null };
    }
    if (!raw || typeof raw !== "object") return null;
    const text = String(raw.text || "").trim();
    if (!text && !raw.deleted_at) return null;
    const createdAt = String(raw.created_at || now).trim() || now;
    const updatedAt = String(raw.updated_at || raw.done_at || createdAt).trim() || createdAt;
    return {
      id: String(raw.id || uuid()),
      text,
      flags: normalizeWishFlags(raw.flags),
      created_at: createdAt,
      updated_at: updatedAt,
      done_at: raw.done_at ? String(raw.done_at).trim() : null,
      deleted_at: raw.deleted_at ? String(raw.deleted_at).trim() : null
    };
  }

  function normalizeSettings(raw) {
    const obj = raw && typeof raw === "object" ? raw : {};
    const lastSent = {};
    if (obj.last_sent_slots && typeof obj.last_sent_slots === "object") {
      for (const [k, v] of Object.entries(obj.last_sent_slots)) {
        if (typeof k === "string" && typeof v === "string" && k.trim()) {
          lastSent[k.trim()] = v.trim();
        }
      }
    }
    const updatedAt = obj.settings_updated_at ? String(obj.settings_updated_at).trim() : null;
    let remindHours = normalizeRemindHours(obj.remind_hours);
    // One-time migration for Issue #4: upgrade pre-19:00Z default ["09:05", "18:05"] -> ["09:05", "21:05"].
    if (remindHours.length === 2 && remindHours[0] === "09:05" && remindHours[1] === "18:05") {
      const msUpd = updatedAt ? Date.parse(updatedAt) : NaN;
      const msCut = Date.parse(LEGACY_REMIND_MIGRATION_CUTOFF);
      if (Number.isNaN(msUpd) || msUpd < msCut) {
        remindHours = DEFAULT_REMIND_HOURS.slice();
      }
    }
    return {
      timezone: String(obj.timezone || DEFAULT_TIMEZONE).trim() || DEFAULT_TIMEZONE,
      remind_hours: remindHours,
      settings_updated_at: updatedAt,
      last_sent_slots: lastSent
    };
  }

  function emptyState() {
    return {
      schema_version: SCHEMA_VERSION,
      updated_at: utcNowIso(),
      settings: normalizeSettings({}),
      tasks: [],
      dev_notes: [],
      wish_items: []
    };
  }

  function normalizeState(raw) {
    if (!raw) return emptyState();
    let tasksRaw = [];
    let notesRaw = [];
    let wishesRaw = [];
    let settingsRaw = {};
    let updatedAt = utcNowIso();
    if (Array.isArray(raw)) {
      tasksRaw = raw;
    } else if (typeof raw === "object") {
      tasksRaw = Array.isArray(raw.tasks) ? raw.tasks : [];
      notesRaw = Array.isArray(raw.dev_notes) ? raw.dev_notes : [];
      wishesRaw = Array.isArray(raw.wish_items) ? raw.wish_items : [];
      settingsRaw = raw.settings || {};
      updatedAt = String(raw.updated_at || updatedAt).trim() || updatedAt;
    }
    return {
      schema_version: SCHEMA_VERSION,
      updated_at: updatedAt,
      settings: normalizeSettings(settingsRaw),
      tasks: tasksRaw.map(normalizeTask).filter(Boolean),
      dev_notes: notesRaw.map(normalizeDevNote).filter(Boolean),
      wish_items: wishesRaw.map(normalizeWishItem).filter(Boolean)
    };
  }

  function compareTs(a, b) {
    const ta = a ? Date.parse(a) : NaN;
    const tb = b ? Date.parse(b) : NaN;
    const aValid = !Number.isNaN(ta);
    const bValid = !Number.isNaN(tb);
    if (!aValid && !bValid) return 0;
    if (!aValid) return -1;
    if (!bValid) return 1;
    if (ta > tb) return 1;
    if (ta < tb) return -1;
    return 0;
  }

  function pruneTombstones(items, nowMs) {
    const cutoff = nowMs - TOMBSTONE_RETENTION_DAYS * 86400 * 1000;
    return items.filter((item) => {
      if (!item.deleted_at) return true;
      const ms = Date.parse(item.deleted_at);
      return Number.isNaN(ms) || ms >= cutoff;
    });
  }

  function pruneSentSlots(slots, nowMs) {
    const cutoff = nowMs - SENT_SLOT_RETENTION_DAYS * 86400 * 1000;
    const out = {};
    for (const [k, v] of Object.entries(slots || {})) {
      const ms = Date.parse(v);
      if (Number.isNaN(ms) || ms >= cutoff) out[k] = v;
    }
    return out;
  }

  function mergeStates(localRaw, remoteRaw, nowMsOverride) {
    const local = normalizeState(localRaw);
    const remote = normalizeState(remoteRaw);
    const nowMs = typeof nowMsOverride === "number" ? nowMsOverride : Date.now();

    const taskMap = new Map();
    for (const item of remote.tasks) taskMap.set(item.id, { ...item });
    for (const item of local.tasks) {
      const existing = taskMap.get(item.id);
      if (!existing) {
        taskMap.set(item.id, { ...item });
        continue;
      }
      const cmp = compareTs(item.updated_at, existing.updated_at);
      if (cmp > 0 || (cmp === 0 && (Boolean(item.deleted_at) || !Boolean(existing.deleted_at)))) {
        taskMap.set(item.id, { ...item });
      }
    }

    const noteMap = new Map();
    for (const item of remote.dev_notes) noteMap.set(item.id, { ...item });
    for (const item of local.dev_notes) {
      const existing = noteMap.get(item.id);
      if (!existing) {
        noteMap.set(item.id, { ...item });
        continue;
      }
      const cmp = compareTs(item.updated_at, existing.updated_at);
      let winner;
      let loser;
      if (cmp > 0 || (cmp === 0 && (Boolean(item.deleted_at) || !Boolean(existing.deleted_at)))) {
        winner = { ...item };
        loser = existing;
      } else {
        winner = existing;
        loser = item;
      }
      if (winner.issue_number === null && loser.issue_number !== null) winner.issue_number = loser.issue_number;
      if (!winner.issue_url && loser.issue_url) winner.issue_url = loser.issue_url;
      if (winner.issue_state === null && loser.issue_state !== null && Boolean(winner.done_at) === Boolean(loser.done_at)) {
        winner.issue_state = loser.issue_state;
      }
      noteMap.set(item.id, winner);
    }

    const wishMap = new Map();
    for (const item of remote.wish_items) wishMap.set(item.id, { ...item });
    for (const item of local.wish_items) {
      const existing = wishMap.get(item.id);
      if (!existing) {
        wishMap.set(item.id, { ...item });
        continue;
      }
      const cmp = compareTs(item.updated_at, existing.updated_at);
      if (cmp > 0 || (cmp === 0 && (Boolean(item.deleted_at) || !Boolean(existing.deleted_at)))) {
        wishMap.set(item.id, { ...item });
      }
    }

    const sCmp = compareTs(local.settings.settings_updated_at, remote.settings.settings_updated_at);
    const chosenSet = sCmp >= 0 ? local.settings : remote.settings;
    const unionSlots = { ...remote.settings.last_sent_slots, ...local.settings.last_sent_slots };

    const latestTs = compareTs(remote.updated_at, local.updated_at) > 0 ? remote.updated_at : local.updated_at;
    return {
      schema_version: SCHEMA_VERSION,
      updated_at: latestTs,
      settings: {
        timezone: chosenSet.timezone,
        remind_hours: chosenSet.remind_hours.slice(),
        settings_updated_at: chosenSet.settings_updated_at,
        last_sent_slots: pruneSentSlots(unionSlots, nowMs)
      },
      tasks: pruneTombstones(Array.from(taskMap.values()), nowMs),
      dev_notes: pruneTombstones(Array.from(noteMap.values()), nowMs),
      wish_items: pruneTombstones(Array.from(wishMap.values()), nowMs)
    };
  }

  function activeSortCompare(a, b) {
    const aHasOrder = a.order !== null && a.order !== undefined;
    const bHasOrder = b.order !== null && b.order !== undefined;
    if (aHasOrder !== bHasOrder) return aHasOrder ? -1 : 1;
    if (aHasOrder && bHasOrder && a.order !== b.order) return a.order - b.order;
    const aDl = a.deadline || "9999-99-99";
    const bDl = b.deadline || "9999-99-99";
    if (aDl !== bDl) return aDl.localeCompare(bDl);
    const ac = a.created_at || "";
    const bc = b.created_at || "";
    if (ac !== bc) return ac.localeCompare(bc);
    return (a.id || "").localeCompare(b.id || "");
  }

  function getSeriesKey(task) {
    if (task && task.recurrence && typeof task.recurrence === "object") {
      const key = String(task.recurrence.series_key || "").trim();
      return key || null;
    }
    return null;
  }

  function nextRecurrenceDate(deadlineStr, recurrence) {
    const dlNorm = normalizeDeadline(deadlineStr);
    const rec = normalizeRecurrence(recurrence);
    if (!dlNorm || !rec) return null;
    let nxt;
    if (rec.kind === "every_n_days") {
      nxt = addDays(dlNorm, rec.interval);
    } else if (rec.kind === "every_n_weeks") {
      nxt = addDays(dlNorm, rec.interval * 7);
    } else {
      const [y, m] = dlNorm.split("-").map(Number);
      const nextYear = m === 12 ? y + 1 : y;
      const nextMonth = m === 12 ? 1 : m + 1;
      const lastDay = new Date(Date.UTC(nextYear, nextMonth, 0)).getUTCDate();
      const targetDay = rec.kind === "monthly_last_day" ? lastDay : Math.min(rec.day, lastDay);
      nxt = `${nextYear}-${pad2(nextMonth)}-${pad2(targetDay)}`;
    }
    if (!nxt) return null;
    if (rec.end_date && nxt > rec.end_date) return null;
    return nxt;
  }

  function ensureRecurringSeries(state, seriesDefs) {
    const defs = Array.isArray(seriesDefs) ? seriesDefs : DEFAULT_RECURRING_SERIES;
    if (!Array.isArray(state.tasks)) state.tasks = [];
    const tasks = state.tasks;
    const byId = new Map();
    for (const t of tasks) {
      if (t && t.id) byId.set(String(t.id), t);
    }
    let changed = false;

    function buildRecObj(spec) {
      const rec = {
        series_key: spec.series_key,
        kind: spec.kind,
        end_date: spec.end_date || null
      };
      if (spec.kind === "monthly_day") rec.day = Number(spec.day);
      else if (spec.kind === "every_n_days" || spec.kind === "every_n_weeks") rec.interval = Number(spec.interval);
      return rec;
    }

    function buildInstance(spec, deadlineStr, isInitial) {
      const ts = isInitial ? SEED_TIMESTAMP : utcNowIso();
      return {
        id: `recurring-${spec.series_key}-${deadlineStr}`,
        list: spec.list === "EPAM" ? "EPAM" : "PRIV",
        text: spec.text,
        deadline: deadlineStr,
        remind: Boolean(spec.remind !== false),
        created_at: ts,
        updated_at: ts,
        done_at: null,
        deleted_at: null,
        order: null,
        recurrence: buildRecObj(spec)
      };
    }

    function spawnOrRevive(spec, deadlineStr, isInitial) {
      const newId = `recurring-${spec.series_key}-${deadlineStr}`;
      const existing = byId.get(newId);
      if (!existing) {
        const inst = buildInstance(spec, deadlineStr, isInitial);
        tasks.push(inst);
        byId.set(newId, inst);
        return true;
      }
      if (existing.deleted_at && existing.superseded) {
        existing.list = spec.list === "EPAM" ? "EPAM" : "PRIV";
        existing.text = spec.text;
        existing.deadline = deadlineStr;
        existing.remind = Boolean(spec.remind !== false);
        existing.recurrence = buildRecObj(spec);
        existing.done_at = null;
        existing.deleted_at = null;
        delete existing.superseded;
        existing.updated_at = utcNowIso();
        return true;
      }
      return false;
    }

    function specFromLatest(key, latest, fallback) {
      const rec = latest.recurrence;
      return {
        series_key: key,
        list: latest.list || (fallback && fallback.list) || "PRIV",
        text: latest.text || (fallback && fallback.text) || "",
        kind: rec.kind,
        end_date: rec.end_date || null,
        day: rec.day || (fallback && fallback.day) || 1,
        interval: rec.interval || (fallback && fallback.interval) || 1,
        remind: latest.remind !== undefined ? latest.remind : (fallback ? fallback.remind : true)
      };
    }

    const knownKeys = new Set();
    for (const spec of defs) {
      const key = spec.series_key;
      knownKeys.add(key);
      const seriesTasks = tasks.filter((t) => getSeriesKey(t) === key && !(t.deleted_at && t.superseded));
      if (!seriesTasks.length) {
        if (spawnOrRevive(spec, spec.start_date, true)) changed = true;
        continue;
      }
      if (seriesTasks.some((t) => !t.deleted_at && !t.done_at)) continue;
      seriesTasks.sort((a, b) => {
        const cmpDl = (b.deadline || "").localeCompare(a.deadline || "");
        return cmpDl !== 0 ? cmpDl : (b.created_at || "").localeCompare(a.created_at || "");
      });
      const latest = seriesTasks[0];
      if (latest.deleted_at || !latest.done_at || !latest.deadline) continue;
      const nxt = nextRecurrenceDate(latest.deadline, latest.recurrence);
      if (nxt) {
        if (spawnOrRevive(specFromLatest(key, latest, spec), nxt, false)) changed = true;
      }
    }

    // Advance custom recurring series not present in DEFAULT_RECURRING_SERIES.
    const customKeys = new Set();
    for (const t of tasks) {
      const sk = getSeriesKey(t);
      if (sk && !knownKeys.has(sk)) customKeys.add(sk);
    }
    const tzName = (state.settings && state.settings.timezone) || DEFAULT_TIMEZONE;
    for (const key of Array.from(customKeys).sort()) {
      const seriesTasks = tasks.filter((t) => getSeriesKey(t) === key && !(t.deleted_at && t.superseded));
      if (!seriesTasks.length) continue;
      if (seriesTasks.some((t) => !t.deleted_at && !t.done_at)) continue;
      seriesTasks.sort((a, b) => {
        const cmpDl = (b.deadline || "").localeCompare(a.deadline || "");
        return cmpDl !== 0 ? cmpDl : (b.created_at || "").localeCompare(a.created_at || "");
      });
      const latest = seriesTasks[0];
      if (latest.deleted_at || !latest.done_at) continue;
      const rec = latest.recurrence;
      const baseDate = latest.deadline || isoToLocalDateStr(latest.done_at, tzName) || todayDateStr(tzName);
      const nxt = nextRecurrenceDate(baseDate, rec);
      if (nxt) {
        if (spawnOrRevive(specFromLatest(key, latest, null), nxt, false)) changed = true;
      }
    }
    return changed;
  }

  function handleRecurringToggleDone(state, task, nowIso) {
    const now = nowIso || utcNowIso();
    const wasDone = Boolean(task.done_at);
    task.done_at = wasDone ? null : now;
    task.updated_at = now;
    const skey = getSeriesKey(task);
    if (!skey) return;
    if (!wasDone) {
      ensureRecurringSeries(state);
      return;
    }
    const prefix = `recurring-${skey}-`;
    const taskDl = task.deadline || "";
    for (const other of state.tasks || []) {
      if (other === task || getSeriesKey(other) !== skey) continue;
      if (other.deleted_at || other.done_at) continue;
      const otherId = String(other.id || "");
      const otherDl = other.deadline || "";
      if (otherId.startsWith(prefix) && (!taskDl || otherDl > taskDl)) {
        other.deleted_at = now;
        other.updated_at = now;
        other.superseded = true;
      }
    }
  }

  function partitionTasks(tasks, todayStr, tzName) {
    const ref = todayStr || todayDateStr(tzName);
    const active = { EPAM: [], PRIV: [] };
    const doneToday = { EPAM: [], PRIV: [] };
    const earliestBySeries = new Map();
    const history = [];
    for (const task of tasks || []) {
      if (task.deleted_at) continue;
      const ln = task.list === "EPAM" ? "EPAM" : "PRIV";
      if (!task.done_at) {
        const skey = getSeriesKey(task);
        if (skey) {
          const prev = earliestBySeries.get(skey);
          const curKey = (task.deadline || "9999-99-99") + "|" + (task.id || "");
          const prevKey = prev ? ((prev.deadline || "9999-99-99") + "|" + (prev.id || "")) : "";
          if (!prev || curKey < prevKey) earliestBySeries.set(skey, task);
        } else {
          active[ln].push(task);
        }
      } else if (isoToLocalDateStr(task.done_at, tzName) === ref) {
        doneToday[ln].push(task);
      } else {
        history.push(task);
      }
    }
    for (const task of earliestBySeries.values()) {
      const ln = task.list === "EPAM" ? "EPAM" : "PRIV";
      active[ln].push(task);
    }
    for (const ln of VALID_LISTS) {
      active[ln].sort(activeSortCompare);
      doneToday[ln].sort((a, b) => (a.done_at || "").localeCompare(b.done_at || ""));
    }
    history.sort((a, b) => compareTs(b.done_at, a.done_at));
    return {
      EPAM: active.EPAM.concat(doneToday.EPAM),
      PRIV: active.PRIV.concat(doneToday.PRIV),
      HISTORY: history
    };
  }

  function makeTask(listName, text, deadline, remind) {
    const now = utcNowIso();
    return {
      id: uuid(),
      list: listName === "EPAM" ? "EPAM" : "PRIV",
      text: String(text || "").trim(),
      deadline: normalizeDeadline(deadline),
      remind: Boolean(remind),
      created_at: now,
      updated_at: now,
      done_at: null,
      deleted_at: null,
      order: null
    };
  }

  function makeDevNote(text) {
    const now = utcNowIso();
    return {
      id: uuid(),
      text: String(text || "").trim(),
      created_at: now,
      updated_at: now,
      done_at: null,
      deleted_at: null,
      issue_number: null,
      issue_url: null,
      issue_state: null
    };
  }

  function makeWishItem(text, flags) {
    const now = utcNowIso();
    return {
      id: uuid(),
      text: String(text || "").trim(),
      flags: normalizeWishFlags(flags || []),
      created_at: now,
      updated_at: now,
      done_at: null,
      deleted_at: null
    };
  }

  function insertTaskRespectingOrder(tasks, newTask) {
    const active = tasks.filter((t) => !t.deleted_at && !t.done_at && t.list === newTask.list);
    const usesOrder = active.some((t) => t.order !== null && t.order !== undefined);
    if (!usesOrder) {
      tasks.push(newTask);
      return;
    }
    active.sort(activeSortCompare);
    let insertPos = active.length;
    if (newTask.deadline) {
      for (let i = 0; i < active.length; i++) {
        if (!active[i].deadline || active[i].deadline > newTask.deadline) {
          insertPos = i;
          break;
        }
      }
    }
    active.splice(insertPos, 0, newTask);
    const now = utcNowIso();
    active.forEach((item, pos) => {
      if (item !== newTask && item.order !== pos) {
        item.order = pos;
        item.updated_at = now;
      } else if (item === newTask) {
        item.order = pos;
      }
    });
    tasks.push(newTask);
  }

  function moveTaskRelative(tasks, taskId, delta) {
    const targetTask = tasks.find((t) => t.id === taskId && !t.deleted_at && !t.done_at);
    if (!targetTask || (delta !== -1 && delta !== 1)) return false;
    const active = tasks
      .filter((t) => !t.deleted_at && !t.done_at && t.list === targetTask.list)
      .sort(activeSortCompare);
    const cur = active.findIndex((t) => t.id === taskId);
    const next = cur + delta;
    if (cur < 0 || next < 0 || next >= active.length) return false;
    const tmp = active[cur];
    active[cur] = active[next];
    active[next] = tmp;
    const now = utcNowIso();
    active.forEach((item, pos) => {
      item.order = pos;
      item.updated_at = now;
    });
    return true;
  }

  const PlannerCore = {
    SCHEMA_VERSION,
    DEFAULT_TIMEZONE,
    DEFAULT_REMIND_HOURS,
    DEFAULT_RECURRING_SERIES,
    VALID_RECURRENCE_KINDS,
    WISH_FLAGS,
    POLISH_MONTH_NAMES,
    utcNowIso,
    todayDateStr,
    isoToLocalDateStr,
    addDays,
    capitalizeFirst,
    normalizeRemindHours,
    normalizeDeadline,
    normalizeRecurrence,
    normalizeWishFlags,
    extractWishFlagsFromText,
    matchesWishFilter,
    formatMonthLabel,
    partitionWishes,
    formatWishShareText,
    formatRecurrenceLabel,
    getSeriesKey,
    nextRecurrenceDate,
    ensureRecurringSeries,
    handleRecurringToggleDone,
    parseDeadlineToken,
    extractDeadlineAndRemind,
    formatDeadlineBadge,
    parseCommand,
    normalizeTask,
    normalizeDevNote,
    normalizeWishItem,
    normalizeSettings,
    emptyState,
    normalizeState,
    mergeStates,
    partitionTasks,
    makeTask,
    makeDevNote,
    makeWishItem,
    insertTaskRespectingOrder,
    moveTaskRelative
  };

  root.PlannerCore = PlannerCore;
  if (typeof module !== "undefined" && module.exports) {
    module.exports = PlannerCore;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
