"""Background Qt worker thread for merge-safe Gist sync, Issues export, and update checks."""

from __future__ import annotations

import copy
import threading
from typing import Any

from PySide6.QtCore import QThread, Signal

from .models import merge_states
from .sync import AppConfig, GistClient, GitHubIssuesClient, ReleaseUpdater
from .version import __version__


class GistSyncWorker(QThread):
    """Serializes background HTTP calls with deduplicated fetch queue and sequence guards."""

    fetched = Signal(dict, int)
    saved = Signal(dict, int)
    sync_error = Signal(str)
    issue_created = Signal(str, int, str)
    issue_error = Signal(str, str)
    update_available = Signal(dict)
    update_checked_none = Signal()

    def __init__(self, config: AppConfig, parent: Any = None):
        super().__init__(parent)
        self._config = copy.deepcopy(config)
        self._lock = threading.Condition()
        self._running = True
        self._pending_fetch_seq: int | None = None
        self._pending_save: tuple[dict[str, Any], int] | None = None
        self._pending_issues: list[tuple[str, str, str]] = []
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

    def request_update_check(self, manual: bool = False) -> None:
        with self._lock:
            self._pending_update_check = True
            self._manual_update_check = manual or self._manual_update_check
            self._lock.notify()

    def stop(self) -> None:
        with self._lock:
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
                    and not self._pending_update_check
                ):
                    self._lock.wait()
                if not self._running:
                    return
                cfg = copy.deepcopy(self._config)
                save_job = self._pending_save
                self._pending_save = None
                fetch_seq = self._pending_fetch_seq if save_job is None else None
                self._pending_fetch_seq = None
                issue_jobs = list(self._pending_issues)
                self._pending_issues.clear()
                do_update = self._pending_update_check
                manual_update = self._manual_update_check
                self._pending_update_check = False
                self._manual_update_check = False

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

            elif fetch_seq is not None:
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
