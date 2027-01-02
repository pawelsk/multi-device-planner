"""Config persistence, GitHub Gist merge-safe client, Issues client, and Release updater (stdlib only)."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import DEFAULT_TIMEZONE, empty_state, merge_states, normalize_state, utc_now_iso

GIST_FILENAME = "tasks.json"
DEFAULT_REPO = "pawelsk/multi-device-planner"
GITHUB_API_BASE = "https://api.github.com"
REQUEST_TIMEOUT = 12


def get_app_dir() -> Path:
    """Return directory containing executable (PyInstaller --onefile) or repo root."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def get_config_path() -> Path:
    return get_app_dir() / "config.json"


@dataclass
class AppConfig:
    github_token: str = ""
    gist_id: str = ""
    github_repo: str = DEFAULT_REPO
    update_repo: str = DEFAULT_REPO
    screen_name: str = "S1931"
    x: int | None = None
    y: int | None = None
    sync_interval_sec: int = 20
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def is_configured(self) -> bool:
        return bool(self.github_token.strip() and self.gist_id.strip())

    def to_dict(self) -> dict[str, Any]:
        data = dict(self.extra)
        data.update(
            {
                "github_token": self.github_token,
                "gist_id": self.gist_id,
                "github_repo": self.github_repo or DEFAULT_REPO,
                "update_repo": self.update_repo or self.github_repo or DEFAULT_REPO,
                "screen_name": self.screen_name,
                "x": self.x,
                "y": self.y,
                "sync_interval_sec": max(10, int(self.sync_interval_sec or 20)),
            }
        )
        return data


def load_config(path: Path | None = None) -> AppConfig:
    """Load config.json while preserving unknown extra keys."""
    cfg_path = path or get_config_path()
    if not cfg_path.exists():
        return AppConfig()
    try:
        raw = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return AppConfig()
    if not isinstance(raw, dict):
        return AppConfig()

    known_keys = {
        "github_token",
        "gist_id",
        "github_repo",
        "update_repo",
        "screen_name",
        "x",
        "y",
        "sync_interval_sec",
    }
    extra = {k: v for k, v in raw.items() if k not in known_keys}

    def _opt_int(val: Any) -> int | None:
        if val is None or isinstance(val, bool):
            return None
        try:
            return int(val)
        except (TypeError, ValueError):
            return None

    interval = _opt_int(raw.get("sync_interval_sec"))
    return AppConfig(
        github_token=str(raw.get("github_token") or "").strip(),
        gist_id=str(raw.get("gist_id") or "").strip(),
        github_repo=str(raw.get("github_repo") or DEFAULT_REPO).strip() or DEFAULT_REPO,
        update_repo=str(raw.get("update_repo") or raw.get("github_repo") or DEFAULT_REPO).strip() or DEFAULT_REPO,
        screen_name=str(raw.get("screen_name") if raw.get("screen_name") is not None else "S1931").strip(),
        x=_opt_int(raw.get("x")),
        y=_opt_int(raw.get("y")),
        sync_interval_sec=max(10, interval if interval is not None else 20),
        extra=extra,
    )


def save_config(cfg: AppConfig, path: Path | None = None) -> None:
    """Atomically write config.json (mkstemp + fsync + os.replace)."""
    cfg_path = path or get_config_path()
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(cfg.to_dict(), ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(prefix=".config_", suffix=".tmp", dir=str(cfg_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, cfg_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _http_json(
    method: str,
    url: str,
    token: str = "",
    body: dict[str, Any] | None = None,
    timeout: int = REQUEST_TIMEOUT,
) -> tuple[int, Any]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "TaskOrganizer/3.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data: bytes | None = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw_bytes = resp.read()
            status = resp.status
    except urllib.error.HTTPError as exc:
        err_text = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {err_text[:240]}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Błąd sieci: {exc.reason}") from exc

    if not raw_bytes:
        return status, None
    return status, json.loads(raw_bytes.decode("utf-8"))


def _http_text(url: str, timeout: int = REQUEST_TIMEOUT) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "TaskOrganizer/3.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Błąd pobierania raw_url: {exc.reason}") from exc


class GistClient:
    """GitHub Gist REST client with truncated-content handling and merge-safe saves."""

    def __init__(self, token: str, gist_id: str, filename: str = GIST_FILENAME, timeout: int = REQUEST_TIMEOUT):
        self.token = token.strip()
        raw_id = gist_id.strip().rstrip("/")
        self.gist_id = raw_id.split("/")[-1] if "/" in raw_id else raw_id
        self.filename = filename
        self.timeout = timeout

    def _gist_url(self) -> str:
        return f"{GITHUB_API_BASE}/gists/{urllib.parse.quote(self.gist_id, safe='')}"

    def fetch_state(self) -> dict[str, Any]:
        """Fetch and normalize planner state from Gist."""
        if not self.token or not self.gist_id:
            raise RuntimeError("Brak github_token lub gist_id w konfiguracji")
        _, data = _http_json("GET", self._gist_url(), token=self.token, timeout=self.timeout)
        files = (data or {}).get("files") or {}
        file_obj = files.get(self.filename)
        if file_obj is None:
            return empty_state()
        if file_obj.get("truncated") and file_obj.get("raw_url"):
            content = _http_text(str(file_obj["raw_url"]), timeout=self.timeout)
        else:
            content = str(file_obj.get("content") or "")
        if not content.strip():
            return empty_state()
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Uszkodzony JSON w Giście ({self.filename}): {exc}") from exc
        return normalize_state(parsed)

    def push_state(self, state: dict[str, Any]) -> dict[str, Any]:
        """Write normalized state directly to Gist."""
        normalized = normalize_state(state)
        normalized["updated_at"] = utc_now_iso()
        body = {
            "files": {
                self.filename: {
                    "content": json.dumps(normalized, ensure_ascii=False, indent=2) + "\n",
                }
            }
        }
        _http_json("PATCH", self._gist_url(), token=self.token, body=body, timeout=self.timeout)
        return normalized

    def save_merged(self, local_state: dict[str, Any]) -> dict[str, Any]:
        """Fetch latest remote, merge conflict-free per item, then PATCH back."""
        remote_state = self.fetch_state()
        merged = merge_states(local_state, remote_state)
        return self.push_state(merged)


class GitHubIssuesClient:
    """Creates GitHub Issues from DEV notes."""

    def __init__(self, token: str, repo: str = DEFAULT_REPO, timeout: int = REQUEST_TIMEOUT):
        self.token = token.strip()
        self.repo = repo.strip().strip("/")
        self.timeout = timeout

    def create_issue(self, title: str, body: str, labels: list[str] | None = None) -> dict[str, Any]:
        if not self.token:
            raise RuntimeError("Brak github_token w konfiguracji")
        if "/" not in self.repo:
            raise RuntimeError("Nieprawidłowa nazwa repo (wymagany format owner/repo)")
        owner, repo_name = self.repo.split("/", 1)
        url = f"{GITHUB_API_BASE}/repos/{urllib.parse.quote(owner)}/{urllib.parse.quote(repo_name)}/issues"
        payload: dict[str, Any] = {
            "title": title.strip()[:120] or "Notatka DEV",
            "body": body.strip(),
        }
        if labels:
            payload["labels"] = labels
        _, resp = _http_json("POST", url, token=self.token, body=payload, timeout=self.timeout)
        return {
            "number": resp.get("number"),
            "html_url": resp.get("html_url"),
        }

    def set_issue_state(
        self,
        issue_number: int,
        state: str,
        state_reason: str | None = None,
    ) -> dict[str, Any]:
        """Close or reopen a GitHub Issue (state: 'closed' | 'open')."""
        if not self.token:
            raise RuntimeError("Brak github_token w konfiguracji")
        if "/" not in self.repo:
            raise RuntimeError("Nieprawidłowa nazwa repo (wymagany format owner/repo)")
        target = state.strip().lower()
        if target not in ("open", "closed"):
            raise ValueError(f"Nieprawidłowy stan issue: {state}")
        owner, repo_name = self.repo.split("/", 1)
        url = (
            f"{GITHUB_API_BASE}/repos/{urllib.parse.quote(owner)}/"
            f"{urllib.parse.quote(repo_name)}/issues/{int(issue_number)}"
        )
        payload: dict[str, Any] = {"state": target}
        if target == "closed":
            payload["state_reason"] = state_reason or "completed"
        elif state_reason:
            payload["state_reason"] = state_reason
        _, resp = _http_json("PATCH", url, token=self.token, body=payload, timeout=self.timeout)
        return {
            "number": (resp or {}).get("number", int(issue_number)),
            "state": (resp or {}).get("state", target),
            "html_url": (resp or {}).get("html_url"),
        }

    def list_open_issue_numbers(self, label: str | None = None) -> set[int]:
        """Fetch open non-PR issue numbers for periodic reconciliation."""
        if not self.token:
            raise RuntimeError("Brak github_token w konfiguracji")
        if "/" not in self.repo:
            raise RuntimeError("Nieprawidłowa nazwa repo (wymagany format owner/repo)")
        owner, repo_name = self.repo.split("/", 1)
        params: dict[str, str] = {"state": "open", "per_page": "100"}
        if label:
            params["labels"] = label
        query = urllib.parse.urlencode(params)
        url = (
            f"{GITHUB_API_BASE}/repos/{urllib.parse.quote(owner)}/"
            f"{urllib.parse.quote(repo_name)}/issues?{query}"
        )
        open_nums: set[int] = set()
        page = 1
        while page <= 5:
            paged_url = f"{url}&page={page}"
            _, data = _http_json("GET", paged_url, token=self.token, timeout=self.timeout)
            if not isinstance(data, list) or not data:
                break
            for item in data:
                if not isinstance(item, dict) or "pull_request" in item:
                    continue
                num = item.get("number")
                if isinstance(num, int) and not isinstance(num, bool):
                    open_nums.add(num)
            if len(data) < 100:
                break
            page += 1
        return open_nums


def reconcile_done_dev_issues(
    state: dict[str, Any],
    issues_client: GitHubIssuesClient,
) -> tuple[list[tuple[str, str]], list[str]]:
    """Close open GitHub Issues for DEV notes marked done (Issue #16).

    Returns (updated_pairs, errors) where updated_pairs is a list of (note_id, 'closed').
    Never reopens already-closed issues unexpectedly.
    """
    candidates = [
        n
        for n in (state.get("dev_notes") or [])
        if not n.get("deleted_at")
        and n.get("done_at")
        and n.get("issue_number")
        and n.get("issue_state") != "closed"
    ]
    if not candidates:
        return [], []

    updated: list[tuple[str, str]] = []
    errors: list[str] = []
    try:
        open_numbers = issues_client.list_open_issue_numbers()
    except Exception as exc:
        return [], [str(exc)]

    for note in candidates:
        issue_num = int(note["issue_number"])
        note_id = str(note["id"])
        if issue_num in open_numbers:
            try:
                issues_client.set_issue_state(issue_num, "closed")
                note["issue_state"] = "closed"
                updated.append((note_id, "closed"))
            except Exception as exc:
                errors.append(f"Issue #{issue_num}: {exc}")
        else:
            note["issue_state"] = "closed"
            updated.append((note_id, "closed"))
    return updated, errors


def parse_semver(version: str) -> tuple[int, ...]:
    """Extract numeric version tuple (e.g. 'v3.1.2' -> (3, 1, 2))."""
    nums = [int(n) for n in re.findall(r"\d+", version or "")]
    return tuple(nums[:3]) if nums else (0,)


def is_newer_version(latest: str, current: str) -> bool:
    return parse_semver(latest) > parse_semver(current)


class ReleaseUpdater:
    """Checks GitHub Releases for newer TaskOrganizer.exe builds."""

    def __init__(self, repo: str = DEFAULT_REPO, token: str = "", timeout: int = REQUEST_TIMEOUT):
        self.repo = repo.strip().strip("/")
        self.token = token.strip()
        self.timeout = timeout

    def check_latest(self, current_version: str) -> dict[str, Any] | None:
        if "/" not in self.repo:
            return None
        owner, repo_name = self.repo.split("/", 1)
        url = (
            f"{GITHUB_API_BASE}/repos/{urllib.parse.quote(owner)}/"
            f"{urllib.parse.quote(repo_name)}/releases/latest"
        )
        _, data = _http_json("GET", url, token=self.token, timeout=self.timeout)
        tag = str((data or {}).get("tag_name") or "").strip()
        if not tag or not is_newer_version(tag, current_version):
            return None
        assets = (data or {}).get("assets") or []
        exe_asset = None
        for asset in assets:
            name = str(asset.get("name") or "")
            if name.lower().endswith(".exe"):
                exe_asset = asset
                break
        return {
            "tag": tag,
            "html_url": str((data or {}).get("html_url") or ""),
            "asset_name": str((exe_asset or {}).get("name") or ""),
            "download_url": str((exe_asset or {}).get("browser_download_url") or ""),
            "asset_api_url": str((exe_asset or {}).get("url") or ""),
            "asset_id": (exe_asset or {}).get("id"),
        }

    def download_asset(self, download_url: str, dest_path: Path, asset_api_url: str = "") -> Path:
        headers = {"User-Agent": "TaskOrganizer/3.0"}
        target_url = download_url
        if asset_api_url and self.token:
            target_url = asset_api_url
            headers["Authorization"] = f"Bearer {self.token}"
            headers["Accept"] = "application/octet-stream"
        req = urllib.request.Request(target_url, headers=headers)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(req, timeout=60) as resp, open(dest_path, "wb") as fh:
            while chunk := resp.read(65536):
                fh.write(chunk)
        return dest_path


def get_default_timezone() -> str:
    return DEFAULT_TIMEZONE


def build_clean_subprocess_env(
    environ: dict[str, str] | None = None,
    meipass: str | None = None,
) -> dict[str, str]:
    """Strip PyInstaller internal env vars and _MEIPASS PATH entries when spawning a restarted exe.

    Sets PYINSTALLER_RESET_ENVIRONMENT=1 per PyInstaller 6 documentation so a restarted
    --onefile executable unpacks into its own fresh temporary directory instead of reusing
    the dying parent process's _MEI* folder.
    """
    source = dict(os.environ if environ is None else environ)
    cleaned: dict[str, str] = {}
    for key, val in source.items():
        upper = key.upper()
        if upper == "_MEIPASS2" or upper.startswith("_PYI_"):
            continue
        cleaned[key] = val

    mei_dir = str(meipass if meipass is not None else getattr(sys, "_MEIPASS", "") or "").strip()
    if mei_dir:
        mei_norm = os.path.normcase(os.path.normpath(mei_dir))
        for path_key in ("PATH", "Path"):
            if path_key in cleaned:
                kept = []
                for entry in cleaned[path_key].split(os.pathsep):
                    if not entry:
                        continue
                    if os.path.normcase(os.path.normpath(entry)) == mei_norm:
                        continue
                    kept.append(entry)
                cleaned[path_key] = os.pathsep.join(kept)

    cleaned["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return cleaned
