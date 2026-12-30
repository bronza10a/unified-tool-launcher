"""Static catalog.json manifest client with disk TTL cache, ETag/If-Modified-Since, and SHA-256 verification."""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from src.github_client import GitHubAsset, GitHubClient, GitHubRelease, normalize_repo_url
from src.paths import get_cache_dir
from src.version import APP_VERSION

DEFAULT_CATALOG_URL = (
    "https://raw.githubusercontent.com/bronza10a/unified-tool-launcher/gh-pages/catalog.json"
)
DEFAULT_CATALOG_TTL_MIN = 20

_CATALOG_FILE = "catalog.json"
_CATALOG_META_FILE = "catalog_meta.json"
_SHA256_FULL_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_GITHUB_CATALOG_PATTERNS = (
    re.compile(r"^https?://raw\.githubusercontent\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)/", re.IGNORECASE),
    re.compile(r"^https?://([A-Za-z0-9_.\-]+)\.github\.io/([A-Za-z0-9_.\-]+)(?:/|$)", re.IGNORECASE),
    re.compile(r"^https?://(?:www\.)?github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+)/", re.IGNORECASE),
)
_TOOL_TAG_RE = re.compile(r"^tool-([A-Za-z0-9_.\-]+)-(v?.+)$", re.IGNORECASE)


def _extract_github_repo_from_catalog_url(url: str) -> tuple[str, str] | None:
    text = str(url or "").strip()
    for pat in _GITHUB_CATALOG_PATTERNS:
        m = pat.match(text)
        if m:
            return m.group(1), m.group(2)
    return None


def _extract_sha256_for_exe(text: str, asset_name: str = "UnifiedToolLauncher.exe") -> str:
    if not text:
        return ""
    target = re.escape(asset_name)
    m = re.search(rf"([0-9a-fA-F]{{64}})\s+\*?`?{target}", text, flags=re.IGNORECASE)
    if m:
        return m.group(1).lower()
    if re.search(r"sha-?256", text, flags=re.IGNORECASE):
        m2 = re.search(r"\b([0-9a-fA-F]{64})\b", text)
        if m2:
            return m2.group(1).lower()
    return ""


def _normalize_sha256(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text.startswith("sha256:"):
        text = text.split(":", 1)[1].strip()
    return text


def _is_valid_sha256(value: str) -> bool:
    return bool(_SHA256_FULL_RE.fullmatch(str(value or "").strip()))


def _infer_filename_from_url(url: str, fallback: str) -> str:
    try:
        parsed = urllib.parse.urlparse(str(url or ""))
        name = Path(urllib.parse.unquote(parsed.path)).name.strip()
        if name:
            return name
    except Exception:
        pass
    return fallback


def _human_timestamp(iso_or_ts: str | float) -> str:
    if isinstance(iso_or_ts, (int, float)) and iso_or_ts > 0:
        return datetime.fromtimestamp(iso_or_ts).strftime("%d.%m.%Y %H:%M")
    raw = str(iso_or_ts or "").strip()
    if not raw:
        return "неизвестно"
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%d.%m.%Y %H:%M")
    except Exception:
        return raw.replace("T", " ")[:16]


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class CatalogLauncherRelease:
    version: str
    channel: str = "stable"
    date: str = ""
    url: str = ""
    sha256: str = ""
    notes: str = ""
    size: int = 0
    installer_url: str = ""
    installer_sha256: str = ""
    installer_size: int = 0

    @property
    def display_label(self) -> str:
        parts = [self.version]
        if self.channel and self.channel != "stable":
            parts.append(f"[{self.channel}]")
        if self.date:
            parts.append(f"— {self.date[:10]}")
        return " ".join(parts)

    def to_github_release(self) -> GitHubRelease:
        asset_name = _infer_filename_from_url(self.url, "UnifiedToolLauncher.exe")
        if not asset_name.lower().endswith(".exe"):
            asset_name = "UnifiedToolLauncher.exe"
        assets: list[GitHubAsset] = []
        if self.url:
            assets.append(
                GitHubAsset(
                    name=asset_name,
                    download_url=self.url,
                    size=max(0, int(self.size or 0)),
                    sha256=_normalize_sha256(self.sha256),
                )
            )
        if self.installer_url:
            inst_name = _infer_filename_from_url(self.installer_url, "UnifiedToolLauncher_Setup.exe")
            if not inst_name.lower().endswith(".exe") or "setup" not in inst_name.lower():
                inst_name = "UnifiedToolLauncher_Setup.exe"
            assets.append(
                GitHubAsset(
                    name=inst_name,
                    download_url=self.installer_url,
                    size=max(0, int(self.installer_size or 0)),
                    sha256=_normalize_sha256(self.installer_sha256),
                )
            )
        return GitHubRelease(
            tag_name=self.version,
            name=self.version,
            html_url=self.url or self.installer_url,
            prerelease=(self.channel == "prerelease"),
            published_at=self.date,
            body=self.notes,
            assets=assets,
        )


@dataclass
class CatalogToolRelease:
    version: str
    channel: str = "stable"
    date: str = ""
    url: str = ""
    sha256: str = ""
    archive_type: str = "zip"
    size: int = 0
    notes: str = ""
    asset_name: str = ""

    @property
    def resolved_asset_name(self) -> str:
        if self.asset_name:
            return self.asset_name
        ext = str(self.archive_type or "zip").lstrip(".").lower() or "zip"
        fallback = f"package-{self.version}.{ext}"
        return _infer_filename_from_url(self.url, fallback)

    @property
    def display_label(self) -> str:
        parts = [self.version]
        if self.channel and self.channel != "stable":
            parts.append(f"[{self.channel}]")
        if self.date:
            parts.append(f"— {self.date[:10]}")
        return " ".join(parts)

    def to_github_release(self) -> GitHubRelease:
        asset = GitHubAsset(
            name=self.resolved_asset_name,
            download_url=self.url,
            size=max(0, int(self.size or 0)),
            sha256=_normalize_sha256(self.sha256),
        )
        return GitHubRelease(
            tag_name=self.version,
            name=self.version,
            html_url=self.url,
            prerelease=(self.channel == "prerelease"),
            published_at=self.date,
            body=self.notes,
            assets=[asset] if self.url else [],
        )


@dataclass
class CatalogToolEntry:
    id: str
    name: str
    description: str = ""
    category: str = "other"
    repo_url: str = ""
    preserve_paths: list[str] = field(default_factory=list)
    releases: list[CatalogToolRelease] = field(default_factory=list)


@dataclass
class CatalogManifest:
    schema_version: int = 1
    generated_at: str = ""
    launcher: list[CatalogLauncherRelease] = field(default_factory=list)
    tools: list[CatalogToolEntry] = field(default_factory=list)

    def find_tool(self, tool_id: str = "", repo_url: str = "") -> CatalogToolEntry | None:
        tid = str(tool_id or "").strip().lower()
        if tid:
            for entry in self.tools:
                if entry.id.strip().lower() == tid:
                    return entry

        raw_repo = str(repo_url or "").strip()
        if raw_repo:
            try:
                norm_target = normalize_repo_url(raw_repo).lower()
            except ValueError:
                norm_target = raw_repo.rstrip("/").lower()
            matches: list[CatalogToolEntry] = []
            for entry in self.tools:
                if not entry.repo_url:
                    continue
                try:
                    norm_entry = normalize_repo_url(entry.repo_url).lower()
                except ValueError:
                    norm_entry = entry.repo_url.rstrip("/").lower()
                if norm_entry == norm_target:
                    matches.append(entry)
            if len(matches) == 1:
                return matches[0]
        return None


@dataclass
class CatalogFetchResult:
    manifest: CatalogManifest | None
    from_cache: bool = False
    is_stale: bool = False
    not_modified: bool = False
    fetched_at: float = 0.0
    fetched_at_iso: str = ""
    etag: str = ""
    last_modified: str = ""
    warning: str = ""
    error: str = ""


def parse_catalog_dict(data: Any) -> CatalogManifest:
    if not isinstance(data, dict):
        raise ValueError("Корневой объект catalog.json должен быть JSON-объектом.")

    try:
        schema_version = int(data.get("schema_version", 1) or 1)
    except (TypeError, ValueError):
        schema_version = 1
    generated_at = str(data.get("generated_at") or "").strip()

    raw_launcher = data.get("launcher")
    if isinstance(raw_launcher, dict):
        raw_launcher_list = raw_launcher.get("releases") or []
    elif isinstance(raw_launcher, list):
        raw_launcher_list = raw_launcher
    else:
        raw_launcher_list = []

    launcher_releases: list[CatalogLauncherRelease] = []
    for entry in raw_launcher_list:
        if not isinstance(entry, dict):
            continue
        ver = str(entry.get("version") or "").strip()
        if not ver:
            continue
        ch = str(entry.get("channel") or "stable").strip().lower()
        if ch not in ("stable", "prerelease"):
            ch = "stable"
        try:
            sz = max(0, int(entry.get("size") or 0))
        except (TypeError, ValueError):
            sz = 0
        try:
            inst_sz = max(0, int(entry.get("installer_size") or 0))
        except (TypeError, ValueError):
            inst_sz = 0
        launcher_releases.append(
            CatalogLauncherRelease(
                version=ver,
                channel=ch,
                date=str(entry.get("date") or "").strip(),
                url=str(entry.get("url") or "").strip(),
                sha256=_normalize_sha256(entry.get("sha256")),
                notes=str(entry.get("notes") or "").strip(),
                size=sz,
                installer_url=str(entry.get("installer_url") or "").strip(),
                installer_sha256=_normalize_sha256(entry.get("installer_sha256")),
                installer_size=inst_sz,
            )
        )

    raw_tools = data.get("tools") or []
    tools: list[CatalogToolEntry] = []
    if isinstance(raw_tools, list):
        for entry in raw_tools:
            if not isinstance(entry, dict):
                continue
            tid = str(entry.get("id") or "").strip()
            if not tid:
                continue
            name = str(entry.get("name") or tid).strip()
            raw_rels = entry.get("releases") or []
            rels: list[CatalogToolRelease] = []
            if isinstance(raw_rels, list):
                for r in raw_rels:
                    if not isinstance(r, dict):
                        continue
                    rver = str(r.get("version") or "").strip()
                    if not rver:
                        continue
                    rch = str(r.get("channel") or "stable").strip().lower()
                    if rch not in ("stable", "prerelease"):
                        rch = "stable"
                    atype = str(r.get("archive_type") or "zip").strip().lower().lstrip(".") or "zip"
                    try:
                        rsz = max(0, int(r.get("size") or 0))
                    except (TypeError, ValueError):
                        rsz = 0
                    rels.append(
                        CatalogToolRelease(
                            version=rver,
                            channel=rch,
                            date=str(r.get("date") or "").strip(),
                            url=str(r.get("url") or "").strip(),
                            sha256=_normalize_sha256(r.get("sha256")),
                            archive_type=atype,
                            size=rsz,
                            notes=str(r.get("notes") or "").strip(),
                            asset_name=str(r.get("asset_name") or "").strip(),
                        )
                    )
            tools.append(
                CatalogToolEntry(
                    id=tid,
                    name=name,
                    description=str(entry.get("description") or "").strip(),
                    category=str(entry.get("category") or "other").strip() or "other",
                    repo_url=str(entry.get("repo_url") or "").strip(),
                    preserve_paths=[
                        str(x).strip()
                        for x in (entry.get("preserve_paths") or [])
                        if str(x).strip()
                    ],
                    releases=rels,
                )
            )

    return CatalogManifest(
        schema_version=schema_version,
        generated_at=generated_at,
        launcher=launcher_releases,
        tools=tools,
    )


def _file_url_to_path(raw_url: str) -> Path | None:
    text = str(raw_url or "").strip()
    if not text:
        return None
    if text.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(text)
        local = urllib.request.url2pathname(parsed.path)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            local = f"//{parsed.netloc}{local}"
        return Path(local)
    if not text.lower().startswith(("http://", "https://")):
        p = Path(text)
        if p.exists():
            return p
    return None


class CatalogClient:
    """Fetches static catalog.json with disk TTL caching, ETag / If-Modified-Since, and verified downloads."""

    def __init__(
        self,
        catalog_url: str = DEFAULT_CATALOG_URL,
        cache_dir: Path | None = None,
        ttl_minutes: int = DEFAULT_CATALOG_TTL_MIN,
        timeout: int = 15,
    ) -> None:
        self.catalog_url = str(catalog_url or "").strip() or DEFAULT_CATALOG_URL
        self.cache_dir = Path(cache_dir) if cache_dir is not None else get_cache_dir()
        self.ttl_minutes = max(1, int(ttl_minutes or DEFAULT_CATALOG_TTL_MIN))
        self.timeout = max(3, int(timeout))

    @property
    def ttl_seconds(self) -> int:
        return self.ttl_minutes * 60

    @property
    def cache_file(self) -> Path:
        return self.cache_dir / _CATALOG_FILE

    @property
    def meta_file(self) -> Path:
        return self.cache_dir / _CATALOG_META_FILE

    def _read_cache(self) -> tuple[CatalogManifest | None, dict[str, Any]]:
        meta: dict[str, Any] = {}
        if self.meta_file.is_file():
            try:
                loaded_meta = json.loads(self.meta_file.read_text(encoding="utf-8"))
                if isinstance(loaded_meta, dict):
                    meta = loaded_meta
            except Exception:
                meta = {}
        if not self.cache_file.is_file():
            return None, meta
        try:
            raw = json.loads(self.cache_file.read_text(encoding="utf-8"))
            return parse_catalog_dict(raw), meta
        except Exception:
            return None, meta

    def _write_cache(
        self,
        raw_text: str,
        *,
        fetched_at: float,
        fetched_at_iso: str,
        etag: str,
        last_modified: str,
    ) -> None:
        try:
            _atomic_write_text(self.cache_file, raw_text)
            meta = {
                "url": self.catalog_url,
                "fetched_at": fetched_at,
                "fetched_at_iso": fetched_at_iso,
                "etag": etag,
                "last_modified": last_modified,
            }
            _atomic_write_text(self.meta_file, json.dumps(meta, ensure_ascii=False, indent=2))
        except OSError:
            pass

    def _touch_cache_meta(
        self,
        *,
        fetched_at: float,
        fetched_at_iso: str,
        etag: str,
        last_modified: str,
    ) -> None:
        try:
            meta = {
                "url": self.catalog_url,
                "fetched_at": fetched_at,
                "fetched_at_iso": fetched_at_iso,
                "etag": etag,
                "last_modified": last_modified,
            }
            _atomic_write_text(self.meta_file, json.dumps(meta, ensure_ascii=False, indent=2))
        except OSError:
            pass

    def fetch_catalog(self, force_refresh: bool = False) -> CatalogFetchResult:
        cached, meta = self._read_cache()
        same_url = str(meta.get("url") or "") == self.catalog_url
        try:
            cached_ts = float(meta.get("fetched_at") or 0.0)
        except (TypeError, ValueError):
            cached_ts = 0.0
        cached_iso = str(meta.get("fetched_at_iso") or "")
        cached_etag = str(meta.get("etag") or "") if same_url else ""
        cached_lm = str(meta.get("last_modified") or "") if same_url else ""

        now = time.time()
        if (
            cached is not None
            and same_url
            and not force_refresh
            and cached_ts > 0
            and 0 <= (now - cached_ts) < self.ttl_seconds
        ):
            return CatalogFetchResult(
                manifest=cached,
                from_cache=True,
                is_stale=False,
                fetched_at=cached_ts,
                fetched_at_iso=cached_iso,
                etag=cached_etag,
                last_modified=cached_lm,
            )

        # Support local file:// URL or filesystem path for testing / offline mirrors
        local_path = _file_url_to_path(self.catalog_url)
        if local_path is not None:
            try:
                raw_text = local_path.read_text(encoding="utf-8")
                manifest = parse_catalog_dict(json.loads(raw_text))
                now_ts = time.time()
                now_iso = datetime.now(timezone.utc).isoformat()
                self._write_cache(
                    raw_text,
                    fetched_at=now_ts,
                    fetched_at_iso=now_iso,
                    etag="",
                    last_modified="",
                )
                return CatalogFetchResult(
                    manifest=manifest,
                    from_cache=False,
                    is_stale=False,
                    fetched_at=now_ts,
                    fetched_at_iso=now_iso,
                )
            except Exception as exc:
                return self._fallback_or_error(cached, same_url, cached_ts, cached_iso, cached_etag, cached_lm, str(exc))

        headers = {
            "User-Agent": f"UnifiedToolLauncher/{APP_VERSION}",
            "Accept": "application/json",
        }
        if cached is not None and same_url:
            if cached_etag:
                headers["If-None-Match"] = cached_etag
            if cached_lm:
                headers["If-Modified-Since"] = cached_lm

        req = urllib.request.Request(self.catalog_url, headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                new_etag = str(resp.headers.get("ETag") or "")
                new_lm = str(resp.headers.get("Last-Modified") or "")
                raw_text = resp.read().decode("utf-8", errors="replace")
            manifest = parse_catalog_dict(json.loads(raw_text))
            now_ts = time.time()
            now_iso = datetime.now(timezone.utc).isoformat()
            self._write_cache(
                raw_text,
                fetched_at=now_ts,
                fetched_at_iso=now_iso,
                etag=new_etag,
                last_modified=new_lm,
            )
            return CatalogFetchResult(
                manifest=manifest,
                from_cache=False,
                is_stale=False,
                fetched_at=now_ts,
                fetched_at_iso=now_iso,
                etag=new_etag,
                last_modified=new_lm,
            )
        except urllib.error.HTTPError as exc:
            if exc.code == 304 and cached is not None and same_url:
                new_etag = str(exc.headers.get("ETag") or cached_etag) if exc.headers else cached_etag
                new_lm = str(exc.headers.get("Last-Modified") or cached_lm) if exc.headers else cached_lm
                now_ts = time.time()
                now_iso = datetime.now(timezone.utc).isoformat()
                self._touch_cache_meta(
                    fetched_at=now_ts,
                    fetched_at_iso=now_iso,
                    etag=new_etag,
                    last_modified=new_lm,
                )
                return CatalogFetchResult(
                    manifest=cached,
                    from_cache=True,
                    is_stale=False,
                    not_modified=True,
                    fetched_at=now_ts,
                    fetched_at_iso=now_iso,
                    etag=new_etag,
                    last_modified=new_lm,
                )
            if exc.code == 404:
                gh_repo = _extract_github_repo_from_catalog_url(self.catalog_url)
                if gh_repo is not None:
                    boot = self._bootstrap_from_releases_atom(gh_repo[0], gh_repo[1])
                    if boot is not None:
                        return boot
            err = f"HTTP {exc.code}: {exc.reason}"
            return self._fallback_or_error(cached, same_url, cached_ts, cached_iso, cached_etag, cached_lm, err)
        except urllib.error.URLError as exc:
            err = f"нет сети ({exc.reason})"
            return self._fallback_or_error(cached, same_url, cached_ts, cached_iso, cached_etag, cached_lm, err)
        except Exception as exc:
            return self._fallback_or_error(cached, same_url, cached_ts, cached_iso, cached_etag, cached_lm, str(exc))

    def _bootstrap_from_releases_atom(self, owner: str, repo: str) -> CatalogFetchResult | None:
        """Synthesize a catalog manifest from public releases.atom when catalog.json is not published yet (404)."""
        try:
            gh = GitHubClient(timeout=self.timeout)
            rels, _etag, _not_mod = gh.fetch_releases_atom(owner, repo)
        except Exception:
            return None
        if not rels:
            return None

        launcher_entries: list[dict[str, Any]] = []
        tools_map: dict[str, dict[str, Any]] = {}
        repo_url = f"https://github.com/{owner}/{repo}"

        for rel in rels:
            tag = str(rel.tag_name or "").strip()
            if not tag:
                continue
            channel = "prerelease" if rel.prerelease else "stable"
            tm = _TOOL_TAG_RE.match(tag)
            if tm:
                tid = tm.group(1)
                ver = tm.group(2)
                tool_obj = tools_map.setdefault(
                    tid,
                    {
                        "id": tid,
                        "name": tid,
                        "description": "",
                        "category": "other",
                        "repo_url": repo_url,
                        "preserve_paths": [],
                        "releases": [],
                    },
                )
                tool_obj["releases"].append(
                    {
                        "version": ver,
                        "channel": channel,
                        "date": str(rel.published_at or ""),
                        "url": str(rel.zipball_url or ""),
                        "sha256": "",
                        "archive_type": "zip",
                        "notes": str(rel.body or ""),
                    }
                )
            else:
                tag_q = urllib.parse.quote(tag, safe="")
                launcher_entries.append(
                    {
                        "version": tag,
                        "channel": channel,
                        "date": str(rel.published_at or ""),
                        "url": f"{repo_url}/releases/download/{tag_q}/UnifiedToolLauncher.exe",
                        "sha256": _extract_sha256_for_exe(str(rel.body or "")),
                        "notes": str(rel.body or ""),
                    }
                )

        if not launcher_entries and not tools_map:
            return None

        now_ts = time.time()
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "schema_version": 1,
            "generated_at": now_iso,
            "launcher": launcher_entries,
            "tools": list(tools_map.values()),
        }
        raw_text = json.dumps(payload, ensure_ascii=False, indent=2)
        manifest = parse_catalog_dict(payload)
        self._write_cache(
            raw_text,
            fetched_at=now_ts,
            fetched_at_iso=now_iso,
            etag="",
            last_modified="",
        )
        return CatalogFetchResult(
            manifest=manifest,
            from_cache=False,
            is_stale=False,
            fetched_at=now_ts,
            fetched_at_iso=now_iso,
        )

    def _fallback_or_error(
        self,
        cached: CatalogManifest | None,
        same_url: bool,
        cached_ts: float,
        cached_iso: str,
        cached_etag: str,
        cached_lm: str,
        err: str,
    ) -> CatalogFetchResult:
        if cached is not None and same_url:
            when = _human_timestamp(cached_iso or cached_ts)
            return CatalogFetchResult(
                manifest=cached,
                from_cache=True,
                is_stale=True,
                fetched_at=cached_ts,
                fetched_at_iso=cached_iso,
                etag=cached_etag,
                last_modified=cached_lm,
                warning=f"Офлайн / ошибка сети ({err}) — показаны данные из кэша от {when}.",
            )
        return CatalogFetchResult(
            manifest=None,
            error=f"Не удалось загрузить catalog.json: {err}",
        )

    def download_verified(
        self,
        url: str,
        dest_path: Path,
        expected_sha256: str,
        expected_size: int = 0,
        require_sha256: bool = True,
        progress_cb: Callable[[int, int, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> str:
        norm_sha = _normalize_sha256(expected_sha256)
        if require_sha256 and not _is_valid_sha256(norm_sha):
            raise ValueError("В манифесте отсутствует корректный SHA-256 для проверки файла.")

        dest_path = Path(dest_path)
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
        hasher = hashlib.sha256()
        downloaded = 0

        local_src = _file_url_to_path(url)
        try:
            if local_src is not None:
                total = expected_size or local_src.stat().st_size
                with open(local_src, "rb") as src_fh, open(tmp_path, "wb") as dst_fh:
                    while True:
                        if cancel_event and cancel_event.is_set():
                            raise RuntimeError("Загрузка отменена пользователем.")
                        chunk = src_fh.read(64 * 1024)
                        if not chunk:
                            break
                        dst_fh.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            progress_cb(downloaded, total, "Копирование...")
            else:
                req = urllib.request.Request(
                    url,
                    headers={
                        "User-Agent": f"UnifiedToolLauncher/{APP_VERSION}",
                        "Accept": "application/octet-stream",
                    },
                )
                with urllib.request.urlopen(req, timeout=max(self.timeout, 30)) as resp:
                    hdr_len = resp.headers.get("Content-Length")
                    total = expected_size or (int(hdr_len) if hdr_len and hdr_len.isdigit() else 0)
                    with open(tmp_path, "wb") as dst_fh:
                        while True:
                            if cancel_event and cancel_event.is_set():
                                raise RuntimeError("Загрузка отменена пользователем.")
                            chunk = resp.read(64 * 1024)
                            if not chunk:
                                break
                            dst_fh.write(chunk)
                            hasher.update(chunk)
                            downloaded += len(chunk)
                            if progress_cb:
                                progress_cb(downloaded, total, "Загрузка...")
        except urllib.error.HTTPError as exc:
            tmp_path.unlink(missing_ok=True)
            raise RuntimeError(f"Ошибка загрузки файла (HTTP {exc.code}): {exc.reason}") from exc
        except Exception as exc:
            tmp_path.unlink(missing_ok=True)
            raise

        actual_size = tmp_path.stat().st_size
        if expected_size > 0 and actual_size != expected_size:
            tmp_path.unlink(missing_ok=True)
            raise RuntimeError(
                f"Проверка размера не пройдена: получено {actual_size} байт вместо {expected_size}."
            )

        actual_sha256 = hasher.hexdigest().lower()
        if norm_sha and actual_sha256 != norm_sha:
            tmp_path.unlink(missing_ok=True)
            raise RuntimeError("Проверка целостности SHA-256 не пройдена.")

        os.replace(tmp_path, dest_path)
        return actual_sha256
