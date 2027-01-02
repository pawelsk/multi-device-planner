(function () {
  "use strict";

  const Core = globalThis.PlannerCore;
  const APP_VERSION = "3.5.0";
  const CFG_KEY = "task_organizer_cfg_v3";
  const STATE_KEY = "task_organizer_state_v3";
  const DEFAULT_REPO = "pawelsk/multi-device-planner";
  const GIST_FILENAME = "tasks.json";
  const SYNC_INTERVAL_MS = 25000;
  const WISH_SHARE_PAGE_SIZE = 24;

  let config = loadConfig();
  let state = loadLocalState();
  let currentView = "list";
  let draftList = "EPAM";
  let draftDeadline = null;
  let draftRemind = false;
  let draftWishFlags = new Set();
  let wishFilterFlags = new Set();
  let wishFilterMode = "or"; // or | and
  let wishTab = "active"; // active | history | share
  let wishHistoryMonth = "ALL";
  let wishShareIncludeDone = false;
  let editingTaskId = null;
  let editingNoteTarget = null; // { kind: "dev" | "wish", id: string }
  let editWishFlags = new Set();
  let pendingIssueNoteIds = new Set();
  let syncInFlight = false;
  let mutationQueued = false;
  let toastTimer = null;

  const $ = (id) => document.getElementById(id);

  function loadConfig() {
    try {
      const raw = JSON.parse(localStorage.getItem(CFG_KEY) || "null");
      if (!raw || typeof raw !== "object") {
        return { token: "", gistId: "", repo: DEFAULT_REPO };
      }
      return {
        token: String(raw.token || "").trim(),
        gistId: String(raw.gistId || "").trim(),
        repo: String(raw.repo || DEFAULT_REPO).trim() || DEFAULT_REPO
      };
    } catch (_e) {
      return { token: "", gistId: "", repo: DEFAULT_REPO };
    }
  }

  function saveConfig(next) {
    config = next;
    localStorage.setItem(CFG_KEY, JSON.stringify(config));
  }

  function isConfigured() {
    return Boolean(config.token && config.gistId);
  }

  function buildDemoState() {
    const today = Core.todayDateStr(Core.DEFAULT_TIMEZONE);
    const tomorrow = Core.addDays(today, 1);
    const yesterday = Core.addDays(today, -1);
    const in3 = Core.addDays(today, 3);
    const now = Core.utcNowIso();
    const oldDone = new Date(Date.now() - 2 * 86400 * 1000).toISOString().replace(/\.\d{3}Z$/, "Z");
    const recurringSample = {
      ...Core.makeTask("PRIV", "Zapłacić rachunek za prąd", in3, true),
      created_at: "2027-01-01T08:15:00Z",
      recurrence: { series_key: "demo-monthly-14", kind: "monthly_day", day: 14, end_date: null }
    };
    return {
      schema_version: 3,
      updated_at: now,
      settings: Core.normalizeSettings({ timezone: Core.DEFAULT_TIMEZONE, remind_hours: ["09:05", "21:05"] }),
      tasks: [
        { ...Core.makeTask("EPAM", "Przygotować summary sprintu dla zespołu", today, true), created_at: "2027-01-01T08:00:00Z" },
        { ...Core.makeTask("EPAM", "Ustawić spotkanie sync z klientem", tomorrow, true), created_at: "2027-01-01T08:10:00Z" },
        { ...Core.makeTask("EPAM", "Przejrzeć otwarte PR-y w API", in3, false), created_at: "2027-01-01T08:20:00Z" },
        { ...Core.makeTask("PRIV", "Odebrać paczkę z paczkomatu", yesterday, true), created_at: "2027-01-01T08:05:00Z" },
        recurringSample,
        { ...Core.makeTask("PRIV", "Kupić filtr do ekspresu", null, false), created_at: "2027-01-01T08:30:00Z" },
        { ...Core.makeTask("PRIV", "Zapłacić rachunek za internet", today, false), done_at: now },
        { ...Core.makeTask("EPAM", "Wysłać notatkę po retro", yesterday, false), done_at: oldDone }
      ],
      dev_notes: [
        { ...Core.makeDevNote("Dodać globalny skrót klawiszowy Ctrl+Alt+Z na desktopie") },
        { ...Core.makeDevNote("Sprawdzić działanie widgetu na ekranie głównym HyperOS") }
      ],
      wish_items: [
        { ...Core.makeWishItem("Weekendowy wyjazd w Bieszczady", ["P", "M"]) },
        { ...Core.makeWishItem("Nowy ekspres przelewowy do kawy", ["P"]) },
        { ...Core.makeWishItem("Wspólna kolacja w sushi barze", ["P", "M"]), done_at: oldDone }
      ]
    };
  }

  function loadLocalState() {
    try {
      const raw = JSON.parse(localStorage.getItem(STATE_KEY) || "null");
      if (raw) return Core.normalizeState(raw);
    } catch (_e) {
      /* ignore corrupt cache */
    }
    return isConfigured() ? Core.emptyState() : buildDemoState();
  }

  function persistLocalState() {
    localStorage.setItem(STATE_KEY, JSON.stringify(state));
  }

  function tz() {
    return (state.settings && state.settings.timezone) || Core.DEFAULT_TIMEZONE;
  }

  function setSyncIndicator(kind, text) {
    const dot = $("syncDot");
    dot.className = "brand-dot" + (kind ? " " + kind : "");
    $("syncLabel").textContent = text;
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function escapeHtml(str) {
    return String(str || "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function bellSvg() {
    return '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 8a6 6 0 0 0-12 0c0 7-3 9-3 9h18s-3-2-3-9"/><path d="M13.73 21a2 2 0 0 1-3.46 0"/></svg>';
  }

  function checkSvg() {
    return '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
  }

  function render() {
    if (!Array.isArray(state.wish_items)) state.wish_items = [];
    const today = Core.todayDateStr(tz());
    const parts = Core.partitionTasks(state.tasks, today, tz());

    $("demoBanner").classList.toggle("hidden", isConfigured());
    if (!isConfigured()) {
      setSyncIndicator("", "Demo");
    }

    // EPAM & PRIV
    $("epamCount").textContent = String(parts.EPAM.filter((t) => !t.done_at).length);
    $("privCount").textContent = String(parts.PRIV.filter((t) => !t.done_at).length);
    renderTaskPanel($("epamList"), parts.EPAM, "EPAM", 1, today);
    renderTaskPanel($("privList"), parts.PRIV, "PRIV", parts.EPAM.length + 1, today);

    // DEV
    const notes = state.dev_notes
      .filter((n) => !n.deleted_at)
      .sort((a, b) => {
        const ad = Boolean(a.done_at);
        const bd = Boolean(b.done_at);
        if (ad !== bd) return ad ? 1 : -1;
        return (b.created_at || "").localeCompare(a.created_at || "");
      });
    const openDevCount = notes.filter((n) => !n.done_at).length;
    $("devOpenCount").textContent = String(openDevCount);
    const devBadge = $("navDevBadge");
    devBadge.textContent = String(openDevCount);
    devBadge.classList.toggle("hidden", openDevCount === 0);
    renderDevList(notes);

    // WISH
    const wParts = Core.partitionWishes(state.wish_items, today, tz());
    const activeMatched = wParts.active_only.filter((w) => Core.matchesWishFilter(w, wishFilterFlags, wishFilterMode));
    const histMatched = wParts.history.filter((w) => Core.matchesWishFilter(w, wishFilterFlags, wishFilterMode));
    $("wishTabActive").textContent = `Aktywne (${activeMatched.length})`;
    $("wishTabHistory").textContent = `Historia (${histMatched.length})`;
    $("wishTabActive").classList.toggle("active", wishTab === "active");
    $("wishTabHistory").classList.toggle("active", wishTab === "history");
    $("wishTabShare").classList.toggle("active", wishTab === "share");
    $("wishMonthBar").classList.toggle("hidden", wishTab !== "history");
    $("wishShareTools").classList.toggle("hidden", wishTab !== "share");
    $("wishShareIncludeDone").checked = wishShareIncludeDone;

    if (wishTab === "history") {
      $("wishCount").textContent = String(histMatched.length);
      renderWishHistory(wParts.history_by_month);
    } else if (wishTab === "share") {
      const shareBase = wishShareIncludeDone ? wParts.active_only.concat(wParts.history) : wParts.active_only;
      const shareItems = shareBase.filter((w) => Core.matchesWishFilter(w, wishFilterFlags, wishFilterMode));
      $("wishCount").textContent = String(shareItems.length);
      renderWishShare(shareItems, today);
    } else {
      const viewItems = wParts.active_view.filter((w) => Core.matchesWishFilter(w, wishFilterFlags, wishFilterMode));
      $("wishCount").textContent = wishFilterFlags.size
        ? `${activeMatched.length}/${wParts.active_only.length}`
        : String(wParts.active_only.length);
      renderWishList(viewItems, wParts.active_view.length > 0 && wishFilterFlags.size > 0);
    }
    renderWishFilterBar();

    // History
    const filter = ($("historySearch").value || "").trim().toLowerCase();
    const filteredHist = filter
      ? parts.HISTORY.filter((t) => t.text.toLowerCase().includes(filter) || t.list.toLowerCase().includes(filter))
      : parts.HISTORY;
    $("histCount").textContent = String(filteredHist.length);
    renderHistoryList(filteredHist);

    // Views & composer state
    ["list", "dev", "wish", "history"].forEach((v) => {
      const cap = v[0].toUpperCase() + v.slice(1);
      $("view" + cap).classList.toggle("active", currentView === v);
      $("nav" + cap).classList.toggle("active", currentView === v);
    });
    const showComposer = currentView === "list" || currentView === "dev" || (currentView === "wish" && wishTab === "active");
    $("composerForm").classList.toggle("hidden", !showComposer);
    $("taskChips").classList.toggle("hidden", currentView !== "list");
    $("wishChips").classList.toggle("hidden", currentView !== "wish" || wishTab !== "active");
    if (currentView === "dev") {
      $("composerInput").placeholder = "Dodaj notatkę / pomysł na rozwój apki...";
    } else if (currentView === "wish") {
      $("composerInput").placeholder = "Dodaj marzenie (lub #P #M #PM)...";
    } else {
      $("composerInput").placeholder = "Dodaj zadanie lub +e / +p / +d / +w / @jutro !";
    }
    const sendBtn = $("composerSubmit");
    sendBtn.classList.toggle("dev-mode", currentView === "dev");
    sendBtn.classList.toggle("wish-mode", currentView === "wish");
    sendBtn.classList.toggle("priv-mode", currentView === "list" && draftList === "PRIV");

    updateChipsUi();
  }

  function wishScopeLabel() {
    const filt = Core.normalizeWishFlags(Array.from(wishFilterFlags));
    if (!filt.length) return "Wszystkie";
    return filt.join(wishFilterMode === "and" ? " + " : ", ");
  }

  function renderWishFilterBar() {
    const bar = $("wishFilterBar");
    if (!bar) return;
    const allBtn = bar.querySelector('[data-wish-filter="ALL"]');
    if (allBtn) allBtn.classList.toggle("active-all", wishFilterFlags.size === 0);
    bar.querySelectorAll("[data-wish-filter]").forEach((btn) => {
      const f = btn.dataset.wishFilter;
      if (f === "ALL") return;
      btn.classList.toggle("active", wishFilterFlags.has(f));
    });
    const modeBtn = $("wishFilterModeBtn");
    if (modeBtn) {
      modeBtn.classList.toggle("hidden", wishFilterFlags.size < 2);
      modeBtn.textContent = wishFilterMode === "and" ? "I" : "LUB";
      modeBtn.classList.toggle("and-mode", wishFilterMode === "and");
    }
  }

  function renderTaskPanel(container, items, listName, startIdx, today) {
    if (!items.length) {
      container.innerHTML = `<div class="empty-state">Brak zadań w ${listName}</div>`;
      return;
    }
    let firstActiveMarked = false;
    const html = items.map((task, offset) => {
      const num = startIdx + offset;
      const isDone = Boolean(task.done_at);
      const isFirst = !isDone && !firstActiveMarked;
      if (isFirst) firstActiveMarked = true;
      const rowClasses = ["task-row"];
      if (isFirst) rowClasses.push(listName === "EPAM" ? "first-epam" : "first-priv");
      if (isDone) rowClasses.push("done");

      let badgeHtml = "";
      if (isDone) {
        badgeHtml = '<span class="deadline-badge badge-done">✓</span>';
      } else {
        const b = Core.formatDeadlineBadge(task.deadline, today);
        if (b.label) {
          badgeHtml = `<span class="deadline-badge badge-${b.kind}">${escapeHtml(b.label)}</span>`;
        }
      }

      const recLabel = !isDone ? Core.formatRecurrenceLabel(task.recurrence) : "";
      const recHtml = recLabel
        ? `<span class="rec-badge" title="Powtarzane: ${escapeHtml(recLabel)}">↻</span>`
        : "";

      return `
        <article class="${rowClasses.join(" ")}" data-id="${escapeHtml(task.id)}">
          <button type="button" class="check-btn" data-action="toggle-done" aria-label="Oznacz jako zrobione">${checkSvg()}</button>
          <div class="task-body" data-action="edit">
            <div class="task-text"><span class="task-idx">${num}.</span>${escapeHtml(task.text)}</div>
          </div>
          <div class="task-meta">
            ${recHtml}
            ${badgeHtml}
            <button type="button" class="bell-btn ${task.remind ? "active" : ""}" data-action="toggle-remind" aria-label="Przypomnienie push">${bellSvg()}</button>
            <button type="button" class="more-btn" data-action="edit" aria-label="Edytuj">⋮</button>
          </div>
        </article>`;
    }).join("");
    container.innerHTML = html;
  }

  function renderDevList(notes) {
    const container = $("devList");
    if (!notes.length) {
      container.innerHTML = '<div class="empty-state">Brak notatek DEV. Dodaj pierwszą na dole ekranu.</div>';
      return;
    }
    container.innerHTML = notes.map((note) => {
      const isDone = Boolean(note.done_at);
      let issueBtn;
      if (note.issue_number) {
        const isClosed = note.issue_state === "closed";
        issueBtn = `<a class="dev-chip issue-link${isClosed ? " closed" : ""}" href="${escapeHtml(note.issue_url || "#")}" target="_blank" rel="noopener">Issue #${note.issue_number}${isClosed ? " ✓" : ""}</a>`;
      } else if (pendingIssueNoteIds.has(note.id)) {
        issueBtn = `<button type="button" class="dev-chip" disabled>Wysyłam...</button>`;
      } else {
        issueBtn = `<button type="button" class="dev-chip" data-action="push-issue">→ Issue</button>`;
      }
      return `
        <article class="dev-card ${isDone ? "done" : ""}" data-id="${escapeHtml(note.id)}">
          <div class="dev-text" data-action="dev-edit" title="Dotknij, aby edytować">${escapeHtml(note.text)}</div>
          <div class="dev-actions">
            <button type="button" class="dev-chip" data-action="dev-done">${isDone ? "↩ Otwórz" : "✓ Zrobione"}</button>
            ${issueBtn}
            <div class="spacer"></div>
            <button type="button" class="dev-chip danger" data-action="dev-delete">Usuń</button>
          </div>
        </article>`;
    }).join("");
  }

  function renderWishList(wishes, filteredEmpty) {
    const container = $("wishList");
    if (!wishes.length) {
      container.innerHTML = filteredEmpty
        ? '<div class="empty-state">Brak marzeń pasujących do wybranego filtra.</div>'
        : '<div class="empty-state">Brak aktywnych marzeń. Dodaj pierwsze na dole ekranu.</div>';
      return;
    }
    container.innerHTML = wishes.map((item) => {
      const isDone = Boolean(item.done_at);
      const activeSet = new Set(Core.normalizeWishFlags(item.flags));
      const pills = Core.WISH_FLAGS.map((f) => {
        const act = activeSet.has(f) ? " active" : "";
        return `<button type="button" class="wish-pill${act}" data-action="wish-toggle-flag" data-flag="${f}" aria-pressed="${activeSet.has(f)}">${f}</button>`;
      }).join("");
      return `
        <article class="wish-card${isDone ? " done" : ""}" data-id="${escapeHtml(item.id)}">
          <div class="wish-card-top">
            <button type="button" class="wish-check-btn" data-action="wish-toggle-done" aria-label="${isDone ? "Cofnij realizację" : "Oznacz jako zrealizowane"}">${checkSvg()}</button>
            <div class="wish-text" data-action="wish-edit" title="Dotknij, aby edytować">${escapeHtml(item.text)}</div>
            <button type="button" class="dev-chip danger" data-action="wish-delete">Usuń</button>
          </div>
          <div class="wish-flags-row">${pills}</div>
        </article>`;
    }).join("");
  }

  function renderWishHistory(historyByMonth) {
    const monthBar = $("wishMonthBar");
    const container = $("wishList");
    const groups = [];
    for (const [ym, items] of historyByMonth) {
      const matched = items.filter((w) => Core.matchesWishFilter(w, wishFilterFlags, wishFilterMode));
      if (matched.length) groups.push([ym, matched]);
    }
    if (groups.length > 1) {
      monthBar.classList.remove("hidden");
      const btns = [["ALL", "Wszystkie"]].concat(groups.map(([ym]) => [ym, Core.formatMonthLabel(ym)]));
      monthBar.innerHTML = btns.map(([k, lbl]) => (
        `<button type="button" class="chip chip-sm${wishHistoryMonth === k ? " active-all" : ""}" data-wish-month="${escapeHtml(k)}">${escapeHtml(lbl)}</button>`
      )).join("");
    } else {
      monthBar.innerHTML = "";
      monthBar.classList.add("hidden");
      if (wishHistoryMonth !== "ALL" && !groups.some(([ym]) => ym === wishHistoryMonth)) {
        wishHistoryMonth = "ALL";
      }
    }

    const visibleGroups = groups.filter(([ym]) => wishHistoryMonth === "ALL" || ym === wishHistoryMonth);
    if (!visibleGroups.length) {
      container.innerHTML = '<div class="empty-state">Brak zrealizowanych marzeń dla wybranego filtra.</div>';
      return;
    }
    container.innerHTML = visibleGroups.map(([ym, items]) => {
      const rows = items.map((item) => {
        const dStr = Core.isoToLocalDateStr(item.done_at, tz()) || "";
        const shortDate = dStr.length === 10 ? `${dStr.slice(8, 10)}.${dStr.slice(5, 7)}` : "—";
        const flHtml = Core.normalizeWishFlags(item.flags).map((f) => `<span class="wish-mini-flag" data-flag="${f}">${f}</span>`).join("");
        return `
          <div class="wish-hist-row" data-id="${escapeHtml(item.id)}">
            <span class="wish-hist-date">${escapeHtml(shortDate)}</span>
            <span class="wish-hist-text">${escapeHtml(item.text)}</span>
            <span class="wish-mini-flags">${flHtml}</span>
            <button type="button" class="dev-chip" data-action="wish-toggle-done" title="Przywróć do aktywnych">↩</button>
          </div>`;
      }).join("");
      return `
        <section class="wish-month-group">
          <div class="wish-month-title">
            <span>${escapeHtml(Core.formatMonthLabel(ym))}</span>
            <span>${items.length}</span>
          </div>
          ${rows}
        </section>`;
    }).join("");
  }

  function renderWishShare(items, today) {
    const container = $("wishList");
    const dStr = today.length === 10 ? `${today.slice(8, 10)}.${today.slice(5, 7)}.${today.slice(0, 4)}` : today;
    const rows = items.length
      ? items.map((item) => {
        const isDone = Boolean(item.done_at);
        const flHtml = Core.normalizeWishFlags(item.flags).map((f) => `<span class="wish-mini-flag" data-flag="${f}">${f}</span>`).join("");
        return `
          <div class="wish-share-row${isDone ? " done" : ""}">
            <span class="wish-share-box">${isDone ? "☑" : "☐"}</span>
            <span class="wish-share-text">${escapeHtml(item.text)}</span>
            <span class="wish-mini-flags">${flHtml}</span>
          </div>`;
      }).join("")
      : '<div class="empty-state">Brak marzeń pasujących do filtra.</div>';

    container.innerHTML = `
      <div class="wish-share-card" id="wishShareCard">
        <div class="wish-share-hdr">
          <span>WISH · ${escapeHtml(wishScopeLabel())} (${items.length})</span>
          <span>${escapeHtml(dStr)}</span>
        </div>
        ${rows}
      </div>`;
  }

  function wrapCanvasText(ctx, text, maxWidth) {
    const words = String(text || "").split(/\s+/);
    const lines = [];
    let current = "";
    for (const word of words) {
      const candidate = current ? `${current} ${word}` : word;
      if (ctx.measureText(candidate).width <= maxWidth || !current) {
        current = candidate;
      } else {
        lines.push(current);
        current = word;
      }
    }
    if (current) lines.push(current);
    return lines.length ? lines : [""];
  }

  async function renderWishShareCanvasBlobs(items) {
    const today = Core.todayDateStr(tz());
    const dateLabel = today.length === 10 ? `${today.slice(8, 10)}.${today.slice(5, 7)}.${today.slice(0, 4)}` : today;
    const scope = wishScopeLabel();
    const flagColors = { P: "#58a6ff", M: "#f472b6", S: "#3fb950", G: "#e3b341" };
    const pages = [];
    for (let i = 0; i < items.length; i += WISH_SHARE_PAGE_SIZE) {
      pages.push(items.slice(i, i + WISH_SHARE_PAGE_SIZE));
    }
    const dpr = 2;
    const width = 420;
    const padX = 16;
    const padY = 14;
    const fontRow = '500 13px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
    const fontHdr = '700 13px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
    const fontFlag = '700 10px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
    const blobs = [];

    for (let p = 0; p < pages.length; p++) {
      const pageItems = pages[p];
      const probe = document.createElement("canvas").getContext("2d");
      probe.font = fontRow;
      const measured = pageItems.map((item) => {
        const fl = Core.normalizeWishFlags(item.flags);
        const flagReserve = fl.length ? fl.length * 22 + 8 : 0;
        const lines = wrapCanvasText(probe, item.text, width - padX * 2 - 22 - flagReserve);
        return { item, fl, lines, h: Math.max(22, lines.length * 17 + 7) };
      });
      const totalHeight = padY * 2 + 28 + measured.reduce((acc, m) => acc + m.h, 0) + 6;
      const canvas = document.createElement("canvas");
      canvas.width = width * dpr;
      canvas.height = totalHeight * dpr;
      const ctx = canvas.getContext("2d");
      ctx.scale(dpr, dpr);

      ctx.fillStyle = "#14171c";
      ctx.fillRect(0, 0, width, totalHeight);
      ctx.strokeStyle = "#3b4450";
      ctx.lineWidth = 1;
      ctx.strokeRect(0.5, 0.5, width - 1, totalHeight - 1);

      const pageSuffix = pages.length > 1 ? ` · str. ${p + 1}/${pages.length}` : "";
      ctx.font = fontHdr;
      ctx.fillStyle = "#e3b341";
      ctx.fillText(`WISH · ${scope} (${items.length})${pageSuffix}`, padX, padY + 13);
      ctx.font = '500 11px -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif';
      ctx.fillStyle = "#8b949e";
      const dw = ctx.measureText(dateLabel).width;
      ctx.fillText(dateLabel, width - padX - dw, padY + 13);

      let y = padY + 24;
      ctx.strokeStyle = "#2d333b";
      ctx.beginPath();
      ctx.moveTo(padX, y);
      ctx.lineTo(width - padX, y);
      ctx.stroke();
      y += 6;

      for (const m of measured) {
        const isDone = Boolean(m.item.done_at);
        ctx.font = fontRow;
        ctx.fillStyle = isDone ? "#466d53" : "#8b949e";
        ctx.fillText(isDone ? "☑" : "☐", padX, y + 13);
        ctx.fillStyle = isDone ? "#466d53" : "#e6edf3";
        m.lines.forEach((line, li) => {
          const ly = y + 13 + li * 17;
          ctx.fillText(line, padX + 20, ly);
          if (isDone) {
            const lw = ctx.measureText(line).width;
            ctx.strokeStyle = "#466d53";
            ctx.beginPath();
            ctx.moveTo(padX + 20, ly - 4);
            ctx.lineTo(padX + 20 + lw, ly - 4);
            ctx.stroke();
          }
        });
        let fx = width - padX;
        ctx.font = fontFlag;
        for (let fi = m.fl.length - 1; fi >= 0; fi--) {
          const f = m.fl[fi];
          const bw = 18;
          fx -= bw;
          ctx.strokeStyle = flagColors[f] || "#e3b341";
          ctx.strokeRect(fx + 0.5, y + 2.5, bw - 1, 14);
          ctx.fillStyle = flagColors[f] || "#e3b341";
          const tw = ctx.measureText(f).width;
          ctx.fillText(f, fx + (bw - tw) / 2, y + 13);
          fx -= 4;
        }
        y += m.h;
        ctx.strokeStyle = "rgba(45, 51, 59, 0.5)";
        ctx.beginPath();
        ctx.moveTo(padX, y);
        ctx.lineTo(width - padX, y);
        ctx.stroke();
      }
      const blob = await new Promise((resolve) => canvas.toBlob(resolve, "image/png"));
      const slug = Core.normalizeWishFlags(Array.from(wishFilterFlags)).join("-") || "all";
      const fileName = pages.length === 1 ? `wish-${slug}-${today}.png` : `wish-${slug}-${today}-${p + 1}.png`;
      if (blob) blobs.push({ blob, name: fileName });
    }
    return blobs;
  }

  function renderHistoryList(items) {
    const container = $("historyList");
    if (!items.length) {
      container.innerHTML = '<div class="empty-state">Pusta historia.</div>';
      return;
    }
    container.innerHTML = items.map((task) => {
      const dateStr = Core.isoToLocalDateStr(task.done_at, tz()) || "";
      return `
        <article class="hist-row" data-id="${escapeHtml(task.id)}">
          <div class="hist-body">
            <span class="hist-tag ${task.list}">${task.list}</span>
            <span class="hist-text">${escapeHtml(task.text)}</span>
            <span class="hist-date">Ukończono: ${escapeHtml(dateStr)}</span>
          </div>
          <button type="button" class="dev-chip" data-action="restore">↩ Przywróć</button>
        </article>`;
    }).join("");
  }

  function updateChipsUi() {
    const chipList = $("chipList");
    chipList.textContent = draftList;
    chipList.classList.toggle("active-epam", draftList === "EPAM");
    chipList.classList.toggle("active-priv", draftList === "PRIV");

    const today = Core.todayDateStr(tz());
    const tomorrow = Core.addDays(today, 1);
    $("chipToday").classList.toggle("active-date", draftDeadline === today);
    $("chipTomorrow").classList.toggle("active-date", draftDeadline === tomorrow);
    const customLabel = draftDeadline && draftDeadline !== today && draftDeadline !== tomorrow
      ? draftDeadline.slice(5).split("-").reverse().join(".")
      : "Termin";
    $("chipDateLabel").textContent = customLabel;
    $("chipDateLabel").parentElement.classList.toggle("active-date", customLabel !== "Termin");
    $("chipBell").classList.toggle("active", draftRemind);

    document.querySelectorAll("[data-draft-flag]").forEach((btn) => {
      btn.classList.toggle("active", draftWishFlags.has(btn.dataset.draftFlag));
    });
  }

  // GitHub API helpers
  async function ghFetch(url, options) {
    const res = await fetch(url, {
      ...options,
      headers: {
        Accept: "application/vnd.github+json",
        Authorization: `Bearer ${config.token}`,
        "X-GitHub-Api-Version": "2022-11-28",
        ...((options && options.headers) || {})
      }
    });
    if (!res.ok) {
      const txt = await res.text().catch(() => "");
      throw new Error(`HTTP ${res.status}: ${txt.slice(0, 120)}`);
    }
    return res.json();
  }

  async function fetchRemoteState() {
    const data = await ghFetch(`https://api.github.com/gists/${encodeURIComponent(config.gistId)}`);
    const fileObj = (data.files || {})[GIST_FILENAME];
    if (!fileObj) return Core.emptyState();
    let content = fileObj.content || "";
    if (fileObj.truncated && fileObj.raw_url) {
      const rawRes = await fetch(fileObj.raw_url);
      content = await rawRes.text();
    }
    if (!content.trim()) return Core.emptyState();
    return Core.normalizeState(JSON.parse(content));
  }

  async function pushStateToGist(nextState) {
    const normalized = Core.normalizeState(nextState);
    normalized.updated_at = Core.utcNowIso();
    await ghFetch(`https://api.github.com/gists/${encodeURIComponent(config.gistId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json; charset=utf-8" },
      body: JSON.stringify({
        files: {
          [GIST_FILENAME]: {
            content: JSON.stringify(normalized, null, 2) + "\n"
          }
        }
      })
    });
    return normalized;
  }

  async function syncNow(pushLocal) {
    if (!isConfigured()) return;
    if (syncInFlight) {
      if (pushLocal) mutationQueued = true;
      return;
    }
    syncInFlight = true;
    setSyncIndicator("syncing", pushLocal ? "Zapis..." : "Sync...");
    try {
      const remote = await fetchRemoteState();
      const merged = Core.mergeStates(state, remote);
      const seededOrAdvanced = Core.ensureRecurringSeries(merged);
      state = (pushLocal || seededOrAdvanced) ? await pushStateToGist(merged) : merged;
      persistLocalState();
      const t = new Date();
      setSyncIndicator("ok", `${String(t.getHours()).padStart(2, "0")}:${String(t.getMinutes()).padStart(2, "0")}`);
      render();
    } catch (err) {
      setSyncIndicator("error", "Błąd");
      showToast(err.message || "Błąd synchronizacji");
    } finally {
      syncInFlight = false;
      if (mutationQueued) {
        mutationQueued = false;
        syncNow(true);
      }
    }
  }

  function commitChange() {
    state.updated_at = Core.utcNowIso();
    persistLocalState();
    render();
    if (isConfigured()) {
      syncNow(true);
    }
  }

  async function pushNoteToIssue(note) {
    if (!config.token) {
      showToast("Dodaj GitHub PAT w Ustawieniach");
      return;
    }
    if (pendingIssueNoteIds.has(note.id) || note.issue_number) {
      return;
    }
    const repo = (config.repo || DEFAULT_REPO).trim();
    const parts = repo.split("/");
    if (parts.length !== 2) {
      showToast("Nieprawidłowa nazwa repo (owner/repo)");
      return;
    }
    pendingIssueNoteIds.add(note.id);
    render();
    showToast("Wysyłam jako GitHub Issue...");
    try {
      const created = await ghFetch(`https://api.github.com/repos/${encodeURIComponent(parts[0])}/${encodeURIComponent(parts[1])}/issues`, {
        method: "POST",
        headers: { "Content-Type": "application/json; charset=utf-8" },
        body: JSON.stringify({
          title: Core.capitalizeFirst(note.text).slice(0, 100),
          body: `${note.text}\n\n---\n_Dodane z telefonu (Task Organizer PWA)_`,
          labels: ["mobile-note", "dev"]
        })
      });
      note.issue_number = created.number;
      note.issue_url = created.html_url;
      note.issue_state = "open";
      note.updated_at = Core.utcNowIso();
      showToast(`Utworzono Issue #${created.number}`);
      commitChange();
    } catch (err) {
      showToast(`Issue błąd: ${err.message}`);
    } finally {
      pendingIssueNoteIds.delete(note.id);
      render();
    }
  }

  async function setIssueState(note, targetState) {
    if (!config.token || !note.issue_number) return;
    const repo = (config.repo || DEFAULT_REPO).trim();
    const parts = repo.split("/");
    if (parts.length !== 2) return;
    const payload = { state: targetState };
    if (targetState === "closed") payload.state_reason = "completed";
    try {
      await ghFetch(`https://api.github.com/repos/${encodeURIComponent(parts[0])}/${encodeURIComponent(parts[1])}/issues/${encodeURIComponent(note.issue_number)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json; charset=utf-8" },
        body: JSON.stringify(payload)
      });
      const liveNote = state.dev_notes.find((n) => n.id === note.id);
      if (liveNote) {
        liveNote.issue_state = targetState;
        liveNote.updated_at = Core.utcNowIso();
      }
      if (targetState === "closed") showToast(`Zamknięto Issue #${note.issue_number}`);
      commitChange();
    } catch (_err) {
      // Periodic notify.yml reconciliation will retry closing if offline or transiently blocked.
    }
  }

  // Recurrence controls in task edit sheet
  function updateRecControls(isInit) {
    const mode = $("editRecKind").value;
    const showParam = mode === "monthly_day" || mode === "every_n_weeks" || mode === "every_n_days";
    $("editRecParamWrap").classList.toggle("hidden", !showParam);
    const paramEl = $("editRecParam");
    if (mode === "monthly_day") {
      $("editRecParamLabel").textContent = "Dzień (1–31)";
      paramEl.max = "31";
      if (!isInit && (!paramEl.value || Number(paramEl.value) > 31)) paramEl.value = "14";
    } else if (mode === "every_n_weeks") {
      $("editRecParamLabel").textContent = "Co ile tygodni";
      paramEl.max = "52";
      if (!isInit) paramEl.value = "2";
    } else if (mode === "every_n_days") {
      $("editRecParamLabel").textContent = "Co ile dni";
      paramEl.max = "365";
      if (!isInit) paramEl.value = "3";
    }
  }

  function buildRecurrenceFromSheet(task) {
    const mode = $("editRecKind").value;
    if (mode === "none") return null;
    const oldRec = Core.normalizeRecurrence(task.recurrence);
    const seriesKey = oldRec ? oldRec.series_key : `custom-${String(task.id || "task").slice(0, 8)}`;
    const endDate = oldRec ? oldRec.end_date : null;
    const rawVal = Math.max(1, Math.trunc(Number($("editRecParam").value) || 1));
    if (mode === "monthly_day") {
      return { series_key: seriesKey, kind: "monthly_day", day: Math.min(31, rawVal), end_date: endDate };
    }
    if (mode === "monthly_last_day") {
      return { series_key: seriesKey, kind: "monthly_last_day", end_date: endDate };
    }
    if (mode === "weekly") {
      return { series_key: seriesKey, kind: "every_n_weeks", interval: 1, end_date: endDate };
    }
    if (mode === "biweekly") {
      return { series_key: seriesKey, kind: "every_n_weeks", interval: 2, end_date: endDate };
    }
    if (mode === "every_n_weeks") {
      return { series_key: seriesKey, kind: "every_n_weeks", interval: Math.min(52, rawVal), end_date: endDate };
    }
    if (mode === "every_n_days") {
      return { series_key: seriesKey, kind: "every_n_days", interval: Math.min(365, rawVal), end_date: endDate };
    }
    return null;
  }

  // Edit bottom sheet (tasks)
  function openEditSheet(taskId) {
    const task = state.tasks.find((t) => t.id === taskId && !t.deleted_at);
    if (!task) return;
    editingTaskId = taskId;
    $("editText").value = task.text;
    $("editList").value = task.list;
    $("editDeadline").value = task.deadline || "";
    $("editRemind").checked = Boolean(task.remind);

    const rec = Core.normalizeRecurrence(task.recurrence);
    $("editRecParam").value = "14";
    if (!rec) {
      $("editRecKind").value = "none";
    } else if (rec.kind === "monthly_day") {
      $("editRecKind").value = "monthly_day";
      $("editRecParam").value = String(rec.day);
    } else if (rec.kind === "monthly_last_day") {
      $("editRecKind").value = "monthly_last_day";
    } else if (rec.kind === "every_n_weeks" && rec.interval === 1) {
      $("editRecKind").value = "weekly";
    } else if (rec.kind === "every_n_weeks" && rec.interval === 2) {
      $("editRecKind").value = "biweekly";
    } else if (rec.kind === "every_n_weeks") {
      $("editRecKind").value = "every_n_weeks";
      $("editRecParam").value = String(rec.interval);
    } else if (rec.kind === "every_n_days") {
      $("editRecKind").value = "every_n_days";
      $("editRecParam").value = String(rec.interval);
    }
    updateRecControls(true);
    $("editOverlay").classList.remove("hidden");
  }

  function closeEditSheet() {
    editingTaskId = null;
    $("editOverlay").classList.add("hidden");
  }

  function updateEditWishFlagsUi() {
    document.querySelectorAll("[data-edit-flag]").forEach((btn) => {
      btn.classList.toggle("active", editWishFlags.has(btn.dataset.editFlag));
    });
  }

  // Edit bottom sheet (DEV note / WISH item)
  function openNoteEditSheet(kind, id) {
    const list = kind === "wish" ? state.wish_items : state.dev_notes;
    const item = list.find((x) => x.id === id && !x.deleted_at);
    if (!item) return;
    editingNoteTarget = { kind, id };
    $("noteEditTitle").textContent = kind === "wish" ? "Edytuj marzenie (WISH)" : "Edytuj notatkę DEV";
    $("noteEditText").value = item.text;
    const flagsWrap = $("noteEditFlagsWrap");
    if (flagsWrap) {
      flagsWrap.classList.toggle("hidden", kind !== "wish");
    }
    editWishFlags = new Set(kind === "wish" ? Core.normalizeWishFlags(item.flags) : []);
    updateEditWishFlagsUi();
    $("noteEditOverlay").classList.remove("hidden");
    setTimeout(() => $("noteEditText").focus(), 40);
  }

  function closeNoteEditSheet() {
    editingNoteTarget = null;
    $("noteEditOverlay").classList.add("hidden");
  }

  function openSettings() {
    $("cfgToken").value = config.token;
    $("cfgGistId").value = config.gistId;
    $("cfgRepo").value = config.repo || DEFAULT_REPO;
    $("cfgRemindHours").value = ((state.settings && state.settings.remind_hours) || ["09:05", "21:05"]).join(", ");
    $("cfgTimezone").value = tz();
    $("settingsOverlay").classList.remove("hidden");
  }

  function closeSettings() {
    $("settingsOverlay").classList.add("hidden");
  }

  // Event bindings
  function bindEvents() {
    $("btnRefresh").addEventListener("click", () => {
      if (!isConfigured()) openSettings();
      else syncNow(false);
    });
    $("btnSettings").addEventListener("click", openSettings);
    $("btnDemoConnect").addEventListener("click", openSettings);
    $("editRecKind").addEventListener("change", () => updateRecControls(false));

    const wishFilterBar = $("wishFilterBar");
    if (wishFilterBar) {
      wishFilterBar.addEventListener("click", (e) => {
        const modeBtn = e.target.closest("#wishFilterModeBtn");
        if (modeBtn) {
          wishFilterMode = wishFilterMode === "or" ? "and" : "or";
          render();
          return;
        }
        const btn = e.target.closest("[data-wish-filter]");
        if (!btn) return;
        const val = btn.dataset.wishFilter;
        if (val === "ALL") {
          wishFilterFlags.clear();
        } else if (wishFilterFlags.has(val)) {
          wishFilterFlags.delete(val);
        } else {
          wishFilterFlags.add(val);
        }
        render();
      });
    }

    const wishChips = $("wishChips");
    if (wishChips) {
      wishChips.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-draft-flag]");
        if (!btn) return;
        const f = btn.dataset.draftFlag;
        if (draftWishFlags.has(f)) draftWishFlags.delete(f);
        else draftWishFlags.add(f);
        updateChipsUi();
      });
    }

    const wishSubtabs = $("wishSubtabs");
    if (wishSubtabs) {
      wishSubtabs.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-wish-tab]");
        if (!btn) return;
        wishTab = btn.dataset.wishTab;
        render();
      });
    }

    const wishMonthBar = $("wishMonthBar");
    if (wishMonthBar) {
      wishMonthBar.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-wish-month]");
        if (!btn) return;
        wishHistoryMonth = btn.dataset.wishMonth;
        render();
      });
    }

    const wishShareIncludeDoneEl = $("wishShareIncludeDone");
    if (wishShareIncludeDoneEl) {
      wishShareIncludeDoneEl.addEventListener("change", (e) => {
        wishShareIncludeDone = Boolean(e.target.checked);
        render();
      });
    }

    const btnWishCopyText = $("btnWishCopyText");
    if (btnWishCopyText) {
      btnWishCopyText.addEventListener("click", async () => {
        const today = Core.todayDateStr(tz());
        const text = Core.formatWishShareText(
          state.wish_items,
          wishFilterFlags,
          wishFilterMode,
          wishShareIncludeDone,
          today,
          tz()
        );
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            await navigator.clipboard.writeText(text);
          } else {
            const ta = document.createElement("textarea");
            ta.value = text;
            ta.style.position = "fixed";
            ta.style.opacity = "0";
            document.body.appendChild(ta);
            ta.focus();
            ta.select();
            document.execCommand("copy");
            document.body.removeChild(ta);
          }
          showToast("Skopiowano listę WISH jako tekst");
        } catch (_err) {
          showToast("Nie udało się skopiować tekstu");
        }
      });
    }

    const btnWishSharePng = $("btnWishSharePng");
    if (btnWishSharePng) {
      btnWishSharePng.addEventListener("click", async () => {
        const today = Core.todayDateStr(tz());
        const wParts = Core.partitionWishes(state.wish_items, today, tz());
        const shareBase = wishShareIncludeDone ? wParts.active_only.concat(wParts.history) : wParts.active_only;
        const shareItems = shareBase.filter((w) => Core.matchesWishFilter(w, wishFilterFlags, wishFilterMode));
        if (!shareItems.length) {
          showToast("Brak marzeń do wysłania");
          return;
        }
        try {
          const blobs = await renderWishShareCanvasBlobs(shareItems);
          if (!blobs.length) {
            showToast("Nie udało się wygenerować obrazu PNG");
            return;
          }
          const files = blobs.map((b) => new File([b.blob], b.name, { type: "image/png" }));
          if (navigator.canShare && navigator.canShare({ files }) && navigator.share) {
            try {
              await navigator.share({
                title: `WISH · ${wishScopeLabel()}`,
                files
              });
              return;
            } catch (shareErr) {
              if (shareErr && shareErr.name === "AbortError") return;
            }
          }
          blobs.forEach((b, idx) => {
            const url = URL.createObjectURL(b.blob);
            const a = document.createElement("a");
            a.href = url;
            a.download = b.name;
            document.body.appendChild(a);
            setTimeout(() => {
              a.click();
              document.body.removeChild(a);
              setTimeout(() => URL.revokeObjectURL(url), 2000);
            }, idx * 120);
          });
          showToast(blobs.length > 1 ? `Pobrano ${blobs.length} obrazy PNG` : "Pobrano obraz PNG");
        } catch (_err) {
          showToast("Błąd generowania PNG");
        }
      });
    }

    const noteEditFlags = $("noteEditFlags");
    if (noteEditFlags) {
      noteEditFlags.addEventListener("click", (e) => {
        const btn = e.target.closest("[data-edit-flag]");
        if (!btn) return;
        const f = btn.dataset.editFlag;
        if (editWishFlags.has(f)) editWishFlags.delete(f);
        else editWishFlags.add(f);
        updateEditWishFlagsUi();
      });
    }

    document.querySelectorAll(".nav-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        currentView = btn.dataset.view;
        render();
      });
    });

    $("chipList").addEventListener("click", () => {
      draftList = draftList === "EPAM" ? "PRIV" : "EPAM";
      render();
    });
    $("chipToday").addEventListener("click", () => {
      const today = Core.todayDateStr(tz());
      draftDeadline = draftDeadline === today ? null : today;
      updateChipsUi();
    });
    $("chipTomorrow").addEventListener("click", () => {
      const tmr = Core.addDays(Core.todayDateStr(tz()), 1);
      draftDeadline = draftDeadline === tmr ? null : tmr;
      updateChipsUi();
    });
    $("chipDateInput").addEventListener("change", (e) => {
      draftDeadline = e.target.value || null;
      updateChipsUi();
    });
    $("chipBell").addEventListener("click", () => {
      draftRemind = !draftRemind;
      updateChipsUi();
    });

    $("composerForm").addEventListener("submit", (e) => {
      e.preventDefault();
      const raw = $("composerInput").value;
      if (!raw.trim()) return;
      if (currentView === "dev") {
        const cleaned = raw.trim().replace(/^(?:\+d|\+|dodaj)\s+/i, "");
        if (cleaned) {
          state.dev_notes.push(Core.makeDevNote(Core.capitalizeFirst(cleaned)));
        }
        $("composerInput").value = "";
        commitChange();
        return;
      }
      if (currentView === "wish") {
        const cleaned = raw.trim().replace(/^(?:\+w|wish\+|\+|dodaj)\s+/i, "");
        const exW = Core.extractWishFlagsFromText(cleaned);
        const mergedFlags = Core.normalizeWishFlags(exW.flags.concat(Array.from(draftWishFlags)));
        if (exW.text) {
          state.wish_items.push(Core.makeWishItem(Core.capitalizeFirst(exW.text), mergedFlags));
        }
        $("composerInput").value = "";
        commitChange();
        return;
      }
      const today = Core.todayDateStr(tz());
      const parsed = Core.parseCommand(raw, today);
      $("composerInput").value = "";
      if (parsed.action === "empty") return;
      if (parsed.action === "error") {
        showToast(parsed.args.message);
        return;
      }
      if (parsed.action === "history" || parsed.action === "dev" || parsed.action === "wish" || parsed.action === "list") {
        currentView = parsed.action;
        render();
        return;
      }
      if (parsed.action === "settings") {
        openSettings();
        return;
      }
      if (parsed.action === "add_dev") {
        state.dev_notes.push(Core.makeDevNote(parsed.args.text));
        currentView = "dev";
        commitChange();
        return;
      }
      if (parsed.action === "add_wish") {
        state.wish_items.push(Core.makeWishItem(parsed.args.text, parsed.args.flags));
        currentView = "wish";
        wishTab = "active";
        commitChange();
        return;
      }
      if (parsed.action === "add" || parsed.action === "add_default") {
        const listName = parsed.action === "add" ? parsed.args.list : draftList;
        const dl = parsed.args.deadline !== null ? parsed.args.deadline : draftDeadline;
        const remind = parsed.args.remind || draftRemind;
        const task = Core.makeTask(listName, parsed.args.text, dl, remind);
        Core.insertTaskRespectingOrder(state.tasks, task);
        draftDeadline = null;
        draftRemind = false;
        commitChange();
        return;
      }
      const parts = Core.partitionTasks(state.tasks, today, tz());
      const visible = parts.EPAM.concat(parts.PRIV);
      const target = visible[(parsed.args.index || 0) - 1];
      if (!target) {
        showToast(`Brak zadania nr ${parsed.args.index}`);
        return;
      }
      const now = Core.utcNowIso();
      if (parsed.action === "done") {
        Core.handleRecurringToggleDone(state, target, now);
      } else if (parsed.action === "toggle_remind") {
        target.remind = !target.remind;
        showToast(target.remind ? "Push włączony" : "Push wyłączony");
        target.updated_at = now;
      } else if (parsed.action === "deadline") {
        target.deadline = parsed.args.deadline;
        target.updated_at = now;
      } else if (parsed.action === "delete") {
        target.deleted_at = now;
        target.updated_at = now;
      }
      commitChange();
    });

    // Delegated clicks inside task panels
    const handleTaskClick = (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const card = btn.closest("[data-id]");
      if (!card) return;
      const task = state.tasks.find((t) => t.id === card.dataset.id);
      if (!task) return;
      const act = btn.dataset.action;
      if (act === "toggle-done") {
        Core.handleRecurringToggleDone(state, task, Core.utcNowIso());
        commitChange();
      } else if (act === "toggle-remind") {
        task.remind = !task.remind;
        task.updated_at = Core.utcNowIso();
        showToast(task.remind ? "Push włączony (ntfy)" : "Push wyłączony");
        commitChange();
      } else if (act === "edit") {
        openEditSheet(task.id);
      }
    };
    $("epamList").addEventListener("click", handleTaskClick);
    $("privList").addEventListener("click", handleTaskClick);

    // DEV list actions (click text to edit — Issue #6; auto-close GitHub Issue on done — Issue #16)
    $("devList").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const card = btn.closest("[data-id]");
      if (!card) return;
      const note = state.dev_notes.find((n) => n.id === card.dataset.id);
      if (!note) return;
      const act = btn.dataset.action;
      if (act === "dev-edit") {
        openNoteEditSheet("dev", note.id);
      } else if (act === "dev-done") {
        const now = Core.utcNowIso();
        note.done_at = note.done_at ? null : now;
        note.updated_at = now;
        commitChange();
        if (note.issue_number && config.token) {
          setIssueState(note, note.done_at ? "closed" : "open");
        }
      } else if (act === "dev-delete") {
        const now = Core.utcNowIso();
        note.deleted_at = now;
        note.updated_at = now;
        commitChange();
      } else if (act === "push-issue") {
        pushNoteToIssue(note);
      }
    });

    // WISH list actions (Issues #5, #17, #21)
    $("wishList").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-action]");
      if (!btn) return;
      const card = btn.closest("[data-id]");
      if (!card) return;
      const item = state.wish_items.find((w) => w.id === card.dataset.id);
      if (!item) return;
      const act = btn.dataset.action;
      if (act === "wish-toggle-done") {
        const now = Core.utcNowIso();
        item.done_at = item.done_at ? null : now;
        item.updated_at = now;
        showToast(item.done_at ? "Marzenie zrealizowane!" : "Przywrócono do aktywnych");
        commitChange();
      } else if (act === "wish-edit") {
        openNoteEditSheet("wish", item.id);
      } else if (act === "wish-toggle-flag") {
        const f = btn.dataset.flag;
        const cur = new Set(Core.normalizeWishFlags(item.flags));
        if (cur.has(f)) cur.delete(f);
        else cur.add(f);
        item.flags = Core.normalizeWishFlags(Array.from(cur));
        item.updated_at = Core.utcNowIso();
        commitChange();
      } else if (act === "wish-delete") {
        const now = Core.utcNowIso();
        item.deleted_at = now;
        item.updated_at = now;
        commitChange();
      }
    });

    // History actions
    $("historySearch").addEventListener("input", render);
    $("historyList").addEventListener("click", (e) => {
      const btn = e.target.closest('[data-action="restore"]');
      if (!btn) return;
      const row = btn.closest("[data-id]");
      if (!row) return;
      const task = state.tasks.find((t) => t.id === row.dataset.id);
      if (!task) return;
      task.done_at = null;
      task.updated_at = Core.utcNowIso();
      currentView = "list";
      commitChange();
    });

    // Task edit sheet buttons
    $("btnEditCancel").addEventListener("click", closeEditSheet);
    $("editOverlay").addEventListener("click", (e) => { if (e.target === $("editOverlay")) closeEditSheet(); });
    $("btnClearDeadline").addEventListener("click", () => { $("editDeadline").value = ""; });
    $("btnMoveToDev").addEventListener("click", () => {
      const task = state.tasks.find((t) => t.id === editingTaskId);
      if (!task) return;
      const now = Core.utcNowIso();
      task.deleted_at = now;
      task.updated_at = now;
      state.dev_notes.push(Core.makeDevNote(task.text));
      closeEditSheet();
      currentView = "dev";
      showToast("Przeniesiono do DEV");
      commitChange();
    });
    $("btnMoveUp").addEventListener("click", () => {
      if (editingTaskId && Core.moveTaskRelative(state.tasks, editingTaskId, -1)) commitChange();
    });
    $("btnMoveDown").addEventListener("click", () => {
      if (editingTaskId && Core.moveTaskRelative(state.tasks, editingTaskId, 1)) commitChange();
    });
    $("btnDeleteTask").addEventListener("click", () => {
      const task = state.tasks.find((t) => t.id === editingTaskId);
      if (!task) return;
      const now = Core.utcNowIso();
      task.deleted_at = now;
      task.updated_at = now;
      closeEditSheet();
      commitChange();
    });
    $("btnEditSave").addEventListener("click", () => {
      const task = state.tasks.find((t) => t.id === editingTaskId);
      if (!task) return;
      const txt = Core.capitalizeFirst($("editText").value);
      if (!txt) { showToast("Treść nie może być pusta"); return; }
      const newList = $("editList").value;
      if (newList !== task.list) {
        task.list = newList;
        task.order = null;
      }
      task.text = txt;
      task.deadline = Core.normalizeDeadline($("editDeadline").value);
      task.remind = $("editRemind").checked;
      const rec = buildRecurrenceFromSheet(task);
      if (rec) task.recurrence = rec;
      else delete task.recurrence;
      task.updated_at = Core.utcNowIso();
      if (task.done_at && task.recurrence) Core.ensureRecurringSeries(state);
      closeEditSheet();
      commitChange();
    });

    // Note / WISH edit sheet buttons
    $("btnNoteEditCancel").addEventListener("click", closeNoteEditSheet);
    $("noteEditOverlay").addEventListener("click", (e) => { if (e.target === $("noteEditOverlay")) closeNoteEditSheet(); });
    $("btnNoteEditDelete").addEventListener("click", () => {
      if (!editingNoteTarget) return;
      const list = editingNoteTarget.kind === "wish" ? state.wish_items : state.dev_notes;
      const item = list.find((x) => x.id === editingNoteTarget.id);
      if (!item) return;
      const now = Core.utcNowIso();
      item.deleted_at = now;
      item.updated_at = now;
      closeNoteEditSheet();
      commitChange();
    });
    $("btnNoteEditSave").addEventListener("click", () => {
      if (!editingNoteTarget) return;
      const list = editingNoteTarget.kind === "wish" ? state.wish_items : state.dev_notes;
      const item = list.find((x) => x.id === editingNoteTarget.id);
      if (!item) return;
      const txt = Core.capitalizeFirst($("noteEditText").value);
      if (!txt) { showToast("Treść nie może być pusta"); return; }
      item.text = txt;
      if (editingNoteTarget.kind === "wish") {
        item.flags = Core.normalizeWishFlags(Array.from(editWishFlags));
      }
      item.updated_at = Core.utcNowIso();
      closeNoteEditSheet();
      commitChange();
    });

    // Settings modal
    $("btnSettingsCancel").addEventListener("click", closeSettings);
    $("settingsOverlay").addEventListener("click", (e) => { if (e.target === $("settingsOverlay")) closeSettings(); });
    $("btnResetConfig").addEventListener("click", () => {
      saveConfig({ token: "", gistId: "", repo: DEFAULT_REPO });
      state = buildDemoState();
      persistLocalState();
      closeSettings();
      showToast("Załadowano tryb demo");
      render();
    });
    $("btnSettingsSave").addEventListener("click", () => {
      const rawGist = $("cfgGistId").value.trim().replace(/\/+$/, "");
      const gistId = rawGist.includes("/") ? rawGist.split("/").pop() : rawGist;
      const nextCfg = {
        token: $("cfgToken").value.trim(),
        gistId,
        repo: $("cfgRepo").value.trim() || DEFAULT_REPO
      };
      const prevConfigured = isConfigured();
      saveConfig(nextCfg);
      state.settings.remind_hours = Core.normalizeRemindHours($("cfgRemindHours").value);
      state.settings.timezone = $("cfgTimezone").value.trim() || Core.DEFAULT_TIMEZONE;
      state.settings.settings_updated_at = Core.utcNowIso();
      if (!prevConfigured && isConfigured()) {
        // Don't accidentally pollute a real Gist with demo sample tasks.
        state = {
          ...Core.emptyState(),
          settings: state.settings
        };
      }
      persistLocalState();
      closeSettings();
      render();
      if (isConfigured()) syncNow(true);
    });

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && isConfigured()) syncNow(false);
    });

    const btnForceUpdate = $("btnForceUpdate");
    if (btnForceUpdate) {
      btnForceUpdate.addEventListener("click", async () => {
        showToast("Odświeżam aplikację...");
        try {
          if ("caches" in window) {
            const keys = await caches.keys();
            await Promise.all(keys.map((k) => caches.delete(k)));
          }
          if ("serviceWorker" in navigator) {
            const regs = await navigator.serviceWorker.getRegistrations();
            await Promise.all(regs.map((r) => r.update().catch(() => {})));
          }
        } catch (_err) {
          /* ignore */
        }
        window.location.reload();
      });
    }
  }

  // Init
  const topVer = $("appVersionBadge");
  if (topVer) topVer.textContent = `v${APP_VERSION}`;
  const setVer = $("settingsVersionLabel");
  if (setVer) setVer.textContent = `v${APP_VERSION}`;
  bindEvents();
  render();
  if (isConfigured()) syncNow(false);
  setInterval(() => {
    if (document.visibilityState === "visible" && isConfigured()) syncNow(false);
  }, SYNC_INTERVAL_MS);

  if ("serviceWorker" in navigator) {
    window.addEventListener("load", () => {
      navigator.serviceWorker.register("./sw.js").catch(() => {});
    });
  }
})();
