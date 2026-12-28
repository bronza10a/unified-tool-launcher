"""Lightweight GitHub REST API client with ETag caching, rate-limit handling, and verified downloads."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

API_BASE = "https://api.github.com"
_USER_AGENT = "UnifiedToolLauncher/1.0"
_SHA256_RE = re.compile(r"sha256:([0-9a-fA-F]{64})")
_REPO_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+?)(?:\.git)?(?:/.*)?$"
)
_SHORT_REPO_RE = re.compile(r"^([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+?)(?:\.git)?$")


class GitHubApiError(RuntimeError):
    """Generic GitHub API / network error."""


class GitHubRateLimitError(GitHubApiError):
    """Raised when GitHub returns 403/429 due to rate limits."""

    def __init__(self, status_code: int, reset_at: str = "", message: str = "") -> None:
        self.status_code = status_code
        self.reset_at = reset_at
        super().__init__(message or f"Превышен лимит запросов GitHub API (HTTP {status_code}).")


@dataclass
class GitHubAsset:
    name: str
    download_url: str
    size: int = 0
    sha256: str = ""
    content_type: str = ""
    is_source_zipball: bool = False


@dataclass
class GitHubRelease:
    tag_name: str
    name: str = ""
    html_url: str = ""
    prerelease: bool = False
    is_latest: bool = False
    is_tag_fallback: bool = False
    published_at: str = ""
    body: str = ""
    zipball_url: str = ""
    assets: list[GitHubAsset] = field(default_factory=list)

    @property
    def display_label(self) -> str:
        tags: list[str] = []
        if self.is_latest:
            tags.append("latest")
        if self.prerelease:
            tags.append("pre-release")
        if self.is_tag_fallback:
            tags.append("tag/branch")
        suffix = f" ({', '.join(tags)})" if tags else ""
        base = self.tag_name or self.name or "version"
        return f"{base}{suffix}"


def parse_github_repo_url(raw_url: str) -> tuple[str, str]:
    text = str(raw_url or "").strip()
    if not text:
        raise ValueError("Введите ссылку на репозиторий GitHub.")
    m = _REPO_URL_RE.match(text) or _SHORT_REPO_RE.match(text)
    if not m:
        raise ValueError("Некорректный URL GitHub. Пример: https://github.com/owner/repo")
    owner, repo = m.group(1), m.group(2)
    return owner, repo


def normalize_repo_url(raw_url: str) -> str:
    owner, repo = parse_github_repo_url(raw_url)
    return f"https://github.com/{owner}/{repo}"


def _extract_sha256_from_digest(digest: str | None) -> str:
    if not digest:
        return ""
    m = _SHA256_RE.search(str(digest))
    return m.group(1).lower() if m else ""


def pick_best_windows_asset(release: GitHubRelease) -> GitHubAsset | None:
    if release.assets:
        def score(asset: GitHubAsset) -> int:
            name = asset.name.lower()
            s = 0
            if name.endswith(".zip"):
                s += 50
            elif name.endswith(".exe"):
                s += 35
            elif name.endswith(".7z") or name.endswith(".rar"):
                s -= 40
            elif name.endswith((".tar.gz", ".tgz", ".dmg", ".appimage", ".deb", ".rpm", ".apk", ".sha256", ".txt", ".md")):
                s -= 60
            if any(k in name for k in ("win", "windows", "x64", "amd64", "x86_64")):
                s += 25
            if any(k in name for k in ("linux", "macos", "darwin", "android", "arm64")):
                s -= 50
            if any(k in name for k in ("source", "src", "symbols", "pdb")):
                s -= 30
            if asset.size > 0:
                s += 5
            return s

        ranked = sorted(release.assets, key=score, reverse=True)
        if score(ranked[0]) > 0:
            return ranked[0]
        return ranked[0]

    if release.zipball_url:
        return GitHubAsset(
            name=f"{release.tag_name or 'source'}.zip",
            download_url=release.zipball_url,
            size=0,
            is_source_zipball=True,
        )
    return None


class GitHubClient:
    def __init__(self, token: str = "", timeout: int = 20) -> None:
        self.token = str(token or "").strip()
        self.timeout = max(5, int(timeout))

    def _build_headers(self, etag: str = "", accept: str = "application/vnd.github+json") -> dict[str, str]:
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": accept,
            "X-GitHub-Api-Version": "2022-11-28",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if etag:
            headers["If-None-Match"] = etag
        return headers

    def _request_json(self, url: str, etag: str = "") -> tuple[Any | None, str, bool]:
        req = urllib.request.Request(url, headers=self._build_headers(etag=etag))
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                new_etag = str(resp.headers.get("ETag") or etag or "")
                raw = resp.read().decode("utf-8", errors="replace")
                return json.loads(raw), new_etag, False
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                new_etag = str(exc.headers.get("ETag") or etag or "")
                return None, new_etag, True
            remaining = str(exc.headers.get("X-RateLimit-Remaining") or "") if exc.headers else ""
            reset_at = str(exc.headers.get("X-RateLimit-Reset") or "") if exc.headers else ""
            if exc.code == 429 or (exc.code == 403 and remaining == "0"):
                msg = (
                    "Превышен лимит запросов GitHub API. "
                    "Подождите или укажите read-only GitHub Token в разделе «Темы и настройки»."
                )
                raise GitHubRateLimitError(exc.code, reset_at=reset_at, message=msg) from exc
            if exc.code == 404:
                raise GitHubApiError("Репозиторий или ресурс не найден (HTTP 404).") from exc
            if exc.code == 401:
                raise GitHubApiError("Неверный GitHub Token (HTTP 401).") from exc
            raise GitHubApiError(f"Ошибка GitHub API (HTTP {exc.code}): {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise GitHubApiError(f"Сетевая ошибка при обращении к GitHub: {exc.reason}") from exc
        except Exception as exc:
            raise GitHubApiError(f"Ошибка чтения ответа GitHub: {exc}") from exc

    def fetch_releases(
        self,
        owner: str,
        repo: str,
        etag: str = "",
    ) -> tuple[list[GitHubRelease] | None, str, bool]:
        owner_q = urllib.parse.quote(owner, safe="")
        repo_q = urllib.parse.quote(repo, safe="")
        url = f"{API_BASE}/repos/{owner_q}/{repo_q}/releases?per_page=30"
        data, new_etag, not_modified = self._request_json(url, etag=etag)
        if not_modified:
            return None, new_etag, True

        releases: list[GitHubRelease] = []
        if isinstance(data, list) and data:
            first_stable_seen = False
            for entry in data:
                if not isinstance(entry, dict) or entry.get("draft"):
                    continue
                tag = str(entry.get("tag_name") or "").strip()
                if not tag:
                    continue
                pre = bool(entry.get("prerelease", False))
                is_latest = False
                if not pre and not first_stable_seen:
                    is_latest = True
                    first_stable_seen = True

                assets: list[GitHubAsset] = []
                for a in entry.get("assets") or []:
                    if not isinstance(a, dict):
                        continue
                    dl = str(a.get("browser_download_url") or "")
                    aname = str(a.get("name") or "")
                    if not dl or not aname:
                        continue
                    assets.append(
                        GitHubAsset(
                            name=aname,
                            download_url=dl,
                            size=max(0, int(a.get("size") or 0)),
                            sha256=_extract_sha256_from_digest(a.get("digest")),
                            content_type=str(a.get("content_type") or ""),
                        )
                    )
                releases.append(
                    GitHubRelease(
                        tag_name=tag,
                        name=str(entry.get("name") or tag),
                        html_url=str(entry.get("html_url") or f"https://github.com/{owner}/{repo}/releases/tag/{tag}"),
                        prerelease=pre,
                        is_latest=is_latest,
                        published_at=str(entry.get("published_at") or ""),
                        body=str(entry.get("body") or ""),
                        zipball_url=str(entry.get("zipball_url") or ""),
                        assets=assets,
                    )
                )
            if releases:
                return releases, new_etag, False

        # Fallback 1: tags
        tags_data, tags_etag, _ = self._request_json(f"{API_BASE}/repos/{owner_q}/{repo_q}/tags?per_page=30")
        if isinstance(tags_data, list) and tags_data:
            for idx, entry in enumerate(tags_data):
                if not isinstance(entry, dict):
                    continue
                tname = str(entry.get("name") or "").strip()
                if not tname:
                    continue
                zip_url = str(entry.get("zipball_url") or f"{API_BASE}/repos/{owner_q}/{repo_q}/zipball/{urllib.parse.quote(tname, safe='')}")
                releases.append(
                    GitHubRelease(
                        tag_name=tname,
                        name=tname,
                        html_url=f"https://github.com/{owner}/{repo}/tree/{tname}",
                        is_latest=(idx == 0),
                        is_tag_fallback=True,
                        zipball_url=zip_url,
                    )
                )
            return releases, new_etag or tags_etag, False

        # Fallback 2: branches
        br_data, br_etag, _ = self._request_json(f"{API_BASE}/repos/{owner_q}/{repo_q}/branches?per_page=10")
        if isinstance(br_data, list) and br_data:
            for idx, entry in enumerate(br_data):
                if not isinstance(entry, dict):
                    continue
                bname = str(entry.get("name") or "").strip()
                if not bname:
                    continue
                zip_url = f"{API_BASE}/repos/{owner_q}/{repo_q}/zipball/{urllib.parse.quote(bname, safe='')}"
                releases.append(
                    GitHubRelease(
                        tag_name=bname,
                        name=bname,
                        html_url=f"https://github.com/{owner}/{repo}/tree/{bname}",
                        is_latest=(idx == 0),
                        is_tag_fallback=True,
                        zipball_url=zip_url,
                    )
                )
            return releases, new_etag or br_etag, False

        return [], new_etag, False

    def download_file(
        self,
        url: str,
        dest_path: Path,
        expected_size: int = 0,
        expected_sha256: str = "",
        progress_cb: Callable[[int, int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")

        req = urllib.request.Request(url, headers=self._build_headers(accept="application/octet-stream"))
        hasher = hashlib.sha256()
        downloaded = 0
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                hdr_len = resp.headers.get("Content-Length")
                total = expected_size or (int(hdr_len) if hdr_len and hdr_len.isdigit() else 0)
                with open(tmp_path, "wb") as fh:
                    while True:
                        if cancel_event and cancel_event.is_set():
                            raise GitHubApiError("Загрузка отменена пользователем.")
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            progress_cb(downloaded, total, "Загрузка...")
        except urllib.error.HTTPError as exc:
            tmp_path.unlink(missing_ok=True)
            if exc.code in (403, 429):
                raise GitHubRateLimitError(exc.code, message=f"Ошибка доступа/лимита при загрузке (HTTP {exc.code}).") from exc
            raise GitHubApiError(f"Ошибка загрузки файла (HTTP {exc.code}): {exc.reason}") from exc
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            if isinstance(exc, GitHubApiError):
                raise
            raise GitHubApiError(f"Ошибка загрузки: {exc}") from exc

        actual_size = tmp_path.stat().st_size
        if expected_size > 0 and actual_size != expected_size:
            tmp_path.unlink(missing_ok=True)
            raise GitHubApiError(
                f"Проверка размера не пройдена: получено {actual_size} байт вместо {expected_size}."
            )

        actual_sha256 = hasher.hexdigest().lower()
        if expected_sha256 and actual_sha256 != expected_sha256.lower():
            tmp_path.unlink(missing_ok=True)
            raise GitHubApiError("Проверка целостности SHA-256 не пройдена.")

        os.replace(tmp_path, dest_path)
        return actual_sha256
