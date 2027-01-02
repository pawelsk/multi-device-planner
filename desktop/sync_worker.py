"""Background Qt worker thread for merge-safe Gist sync, Issues export, and update checks."""

from __future__ import annotations

import copy
import threading
from typing import Any

from PySide6.QtCore import QThread, Signal

from .models import merge_states
from .sync import AppConfig, GistClient, GitHubIssuesClient, ReleaseUpdater, reconcile_done_dev_issues
from .version import __version__


class GistSyncWorker(QThread):
    """Serializes background HTTP calls with deduplicated fetch queue and sequence guards."""

    fetched = Signal(dict, int)
    saved = Signal(dict, int)
    sync_error = Signal(str)
    issue_created = Signal(str, int, str)
    issue_error = Signal(str, str)
    issue_state_updated = Signal(str, str)
    update_available = Signal(dict)
    update_checked_none = Signal()

    def __init__(self, config: AppConfig, parent: Any = None):
        super().__init__(parent)
        self._config = copy.deepcopy(config)
        self._lock = threading.Condition()
        self._running = True
        self._flush_on_stop = False
        self._pending_fetch_seq: int | None = None
        self._pending_save: tuple[dict[str, Any], int] | None = None
        self._pending_issues: list[tuple[str, str, str]] = []
        self._pending_issue_states: dict[str, tuple[int, str]] = {}
        self._pending_reconcile: dict[str, Any] | None = None
        self._pending_update_check = False
        self._manual_update_check = False

    def update_config(self, config: AppConfig) -> None:
        with self._lock:
            self._config = copy.deepcopy(config)

    def request_fetch(self, seq: int) -> None:
        with self._lock:
            # Skip redundant fetch if a save is already queued.
            if self._pending_save is None:
                self._pending_fetch_seq = seq
            self._lock.notify()

    def request_save(self, state: dict[str, Any], seq: int) -> None:
        with self._lock:
            self._pending_save = (copy.deepcopy(state), seq)
            self._pending_fetch_seq = None
            self._lock.notify()

    def request_create_issue(self, note_id: str, title: str, body: str) -> None:
        with self._lock:
            if any(existing_id == note_id for existing_id, _, _ in self._pending_issues):
                return
            self._pending_issues.append((note_id, title, body))
            self._lock.notify()

    def request_set_issue_state(self, note_id: str, issue_number: int, target_state: str) -> None:
        with self._lock:
            self._pending_issue_states[note_id] = (int(issue_number), target_state)
            self._lock.notify()

    def request_reconcile_issues(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._pending_reconcile = copy.deepcopy(state)
            self._lock.notify()

    def request_update_check(self, manual: bool = False) -> None:
        with self._lock:
            self._pending_update_check = True
            self._manual_update_check = manual or self._manual_update_check
            self._lock.notify()

    def stop(self, flush_save: bool = False) -> None:
        with self._lock:
            self._flush_on_stop = flush_save
            self._running = False
            self._lock.notify_all()

    def run(self) -> None:
        while True:
            with self._lock:
                while (
                    self._running
                    and self._pending_save is None
                    and self._pending_fetch_seq is None
                    and not self._pending_issues
                    and not self._pending_issue_states
                    and self._pending_reconcile is None
                    and not self._pending_update_check
                ):
                    self._lock.wait()
                if not self._running:
                    if not (self._flush_on_stop and self._pending_save is not None):
                        return
                cfg = copy.deepcopy(self._config)
                save_job = self._pending_save
                self._pending_save = None
                fetch_seq = self._pending_fetch_seq if (self._running and save_job is None) else None
                self._pending_fetch_seq = None
                issue_jobs = list(self._pending_issues) if self._running else []
                self._pending_issues.clear()
                state_jobs = list(self._pending_issue_states.items()) if self._running else []
                self._pending_issue_states.clear()
                reconcile_state = self._pending_reconcile if self._running else None
                self._pending_reconcile = None
                do_update = self._pending_update_check if self._running else False
                manual_update = self._manual_update_check if self._running else False
                self._pending_update_check = False
                self._manual_update_check = False
                should_exit_after = not self._running

            if save_job is not None:
                local_state, seq = save_job
                if not cfg.is_configured:
                    self.sync_error.emit("Brak konfiguracji Gist")
                else:
                    try:
                        client = GistClient(cfg.github_token, cfg.gist_id)
                        remote = client.fetch_state()
                        merged = merge_states(local_state, remote)
                        pushed = client.push_state(merged)
                        self.saved.emit(pushed, seq)
                    except Exception as exc:
                        self.sync_error.emit(str(exc))

            if should_exit_after:
                return

            if save_job is None and fetch_seq is not None:
                if not cfg.is_configured:
                    self.sync_error.emit("Skonfiguruj Gist w Ustawieniach")
                else:
                    try:
                        client = GistClient(cfg.github_token, cfg.gist_id)
                        remote = client.fetch_state()
                        self.fetched.emit(remote, fetch_seq)
                    except Exception as exc:
                        self.sync_error.emit(str(exc))

            for note_id, title, body in issue_jobs:
                try:
                    issues_client = GitHubIssuesClient(cfg.github_token, cfg.github_repo)
                    result = issues_client.create_issue(
                        title=title,
                        body=body,
                        labels=["mobile-note", "dev"],
                    )
                    self.issue_created.emit(
                        note_id,
                        int(result.get("number") or 0),
                        str(result.get("html_url") or ""),
                    )
                except Exception as exc:
                    self.issue_error.emit(note_id, str(exc))

            for note_id, (issue_num, target_state) in state_jobs:
                if not cfg.github_token:
                    continue
                try:
                    issues_client = GitHubIssuesClient(cfg.github_token, cfg.github_repo)
                    issues_client.set_issue_state(issue_num, target_state)
                    self.issue_state_updated.emit(note_id, target_state)
                except Exception as exc:
                    self.issue_error.emit(note_id, str(exc))

            if reconcile_state is not None and cfg.github_token:
                try:
                    issues_client = GitHubIssuesClient(cfg.github_token, cfg.github_repo)
                    updated_pairs, _ = reconcile_done_dev_issues(reconcile_state, issues_client)
                    for note_id, new_state in updated_pairs:
                        self.issue_state_updated.emit(note_id, new_state)
                except Exception:
                    pass

            if do_update:
                try:
                    updater = ReleaseUpdater(cfg.update_repo or cfg.github_repo, cfg.github_token)
                    info = updater.check_latest(__version__)
                    if info:
                        self.update_available.emit(info)
                    elif manual_update:
                        self.update_checked_none.emit()
                except Exception as exc:
                    if manual_update:
                        self.sync_error.emit(f"Sprawdzanie aktualizacji: {exc}")
