"""Token-free GitHub Atom feed & direct URL client with ETag/If-Modified-Since and verified downloads."""

from __future__ import annotations

import hashlib
import html
import os
import re
import threading
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from src.version import APP_VERSION

_USER_AGENT = f"UnifiedToolLauncher/{APP_VERSION}"
_ATOM_NS = {"atom": "http://www.w3.org/2005/Atom"}
_SHA256_RE = re.compile(r"sha256:([0-9a-fA-F]{64})")
_SHA256_HEX_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_REPO_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+?)(?:\.git)?(?:/.*)?$"
)
_SHORT_REPO_RE = re.compile(r"^([A-Za-z0-9_.\-]+)/([A-Za-z0-9_.\-]+?)(?:\.git)?$")
_PRERELEASE_RE = re.compile(r"(?:^|[-._])(alpha|beta|rc|pre|preview|nightly|dev|canary)(?:[-._0-9]|$)", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_ASSET_HREF_RE = re.compile(
    r'<a\b[^>]*href="([^"]*/releases/download/[^"]+)"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_REL_TAG_LINK_RE = re.compile(r"/releases/tag/([^/?#]+)")


class GitHubApiError(RuntimeError):
    """Generic network / feed error when talking to GitHub without REST API."""


class GitHubRateLimitError(GitHubApiError):
    """Raised when a remote server responds with HTTP 403/429."""

    def __init__(self, status_code: int, reset_at: str = "", message: str = "") -> None:
        self.status_code = status_code
        self.reset_at = reset_at
        super().__init__(message or f"Сервер временно ограничил запросы (HTTP {status_code}).")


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
            tags.append("tag")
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
    return m.group(1), m.group(2)


def normalize_repo_url(raw_url: str) -> str:
    owner, repo = parse_github_repo_url(raw_url)
    return f"https://github.com/{owner}/{repo}"


def is_direct_download_url(raw_url: str) -> bool:
    text = str(raw_url or "").strip()
    if not text.lower().startswith(("http://", "https://")):
        return False
    try:
        path = urllib.parse.urlparse(text).path.lower()
    except Exception:
        return False
    return path.endswith((".zip", ".exe"))


def make_direct_url_release(
    raw_url: str,
    version: str = "",
    sha256: str = "",
) -> tuple[GitHubRelease, GitHubAsset]:
    url = str(raw_url or "").strip()
    parsed = urllib.parse.urlparse(url)
    filename = Path(urllib.parse.unquote(parsed.path)).name or "package.zip"
    inferred_ver = str(version or "").strip()
    if not inferred_ver:
        m = re.search(r"/releases/download/([^/]+)/", parsed.path)
        if m:
            inferred_ver = urllib.parse.unquote(m.group(1)).strip()
        else:
            vm = re.search(r"(v?\d+\.\d+(?:\.\d+)?(?:[-._][A-Za-z0-9]+)?)", filename)
            inferred_ver = vm.group(1) if vm else "direct"
    norm_sha = str(sha256 or "").strip().lower()
    if norm_sha.startswith("sha256:"):
        norm_sha = norm_sha.split(":", 1)[1].strip()
    if norm_sha and not _SHA256_HEX_RE.fullmatch(norm_sha):
        raise ValueError("Указан некорректный SHA-256 (ожидается 64 hex-символа).")
    asset = GitHubAsset(name=filename, download_url=url, size=0, sha256=norm_sha)
    rel = GitHubRelease(
        tag_name=inferred_ver,
        name=filename,
        html_url=url,
        is_latest=True,
        assets=[asset],
    )
    return rel, asset


def _strip_html(raw_html: str) -> str:
    if not raw_html:
        return ""
    text = re.sub(r"<br\s*/?>", "\n", raw_html, flags=re.IGNORECASE)
    text = re.sub(r"</p\s*>", "\n", text, flags=re.IGNORECASE)
    text = re.sub(r"</li\s*>", "\n", text, flags=re.IGNORECASE)
    text = _HTML_TAG_RE.sub("", text)
    lines = [ln.strip() for ln in html.unescape(text).splitlines()]
    return "\n".join(ln for ln in lines if ln)


def _extract_sha256_from_digest(digest: str | None) -> str:
    if not digest:
        return ""
    m = _SHA256_RE.search(str(digest))
    return m.group(1).lower() if m else ""


def parse_releases_atom(
    xml_text: str,
    owner: str,
    repo: str,
    *,
    is_tag_fallback: bool = False,
) -> list[GitHubRelease]:
    """Parse GitHub releases.atom or tags.atom XML into GitHubRelease objects."""
    text = str(xml_text or "").strip()
    if not text:
        return []
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise GitHubApiError(f"Ошибка разбора Atom-ленты GitHub: {exc}") from exc

    entries = root.findall("atom:entry", _ATOM_NS)
    if not entries:
        entries = root.findall("entry")

    releases: list[GitHubRelease] = []
    first_stable_seen = False
    for entry in entries:
        title_el = entry.find("atom:title", _ATOM_NS)
        if title_el is None:
            title_el = entry.find("title")
        title = (title_el.text or "").strip() if title_el is not None else ""

        id_el = entry.find("atom:id", _ATOM_NS)
        if id_el is None:
            id_el = entry.find("id")
        entry_id = (id_el.text or "").strip() if id_el is not None else ""

        href = ""
        for link_el in entry.findall("atom:link", _ATOM_NS) or entry.findall("link"):
            rel_attr = str(link_el.attrib.get("rel") or "alternate").lower()
            cand = str(link_el.attrib.get("href") or "").strip()
            if cand and rel_attr == "alternate":
                href = cand
                break
            if cand and not href:
                href = cand

        tag = ""
        if href:
            tm = _REL_TAG_LINK_RE.search(href)
            if tm:
                tag = urllib.parse.unquote(tm.group(1)).strip()
        if not tag and entry_id:
            if "/" in entry_id:
                tag = entry_id.rsplit("/", 1)[-1].strip()
        if not tag:
            tag = title
        if not tag:
            continue

        updated_el = entry.find("atom:updated", _ATOM_NS)
        if updated_el is None:
            updated_el = entry.find("updated")
        published_at = (updated_el.text or "").strip() if updated_el is not None else ""

        content_el = entry.find("atom:content", _ATOM_NS)
        if content_el is None:
            content_el = entry.find("content")
        body = _strip_html(content_el.text or "") if content_el is not None else ""

        prerelease = bool(_PRERELEASE_RE.search(tag) or _PRERELEASE_RE.search(title))
        is_latest = False
        if not prerelease and not first_stable_seen:
            is_latest = True
            first_stable_seen = True

        tag_q = urllib.parse.quote(tag, safe="")
        zip_url = f"https://github.com/{owner}/{repo}/archive/refs/tags/{tag_q}.zip"
        html_url = href or (
            f"https://github.com/{owner}/{repo}/tree/{tag_q}"
            if is_tag_fallback
            else f"https://github.com/{owner}/{repo}/releases/tag/{tag_q}"
        )

        releases.append(
            GitHubRelease(
                tag_name=tag,
                name=title or tag,
                html_url=html_url,
                prerelease=prerelease,
                is_latest=is_latest,
                is_tag_fallback=is_tag_fallback,
                published_at=published_at,
                body=body,
                zipball_url=zip_url,
            )
        )
    return releases


def parse_expanded_assets_html(html_text: str, owner: str, repo: str) -> list[GitHubAsset]:
    """Extract release download links (and nearby sha256 digests) from GitHub expanded_assets HTML."""
    text = str(html_text or "")
    if not text:
        return []
    assets: list[GitHubAsset] = []
    seen_urls: set[str] = set()
    for m in _ASSET_HREF_RE.finditer(text):
        raw_href = html.unescape(m.group(1).strip())
        if raw_href.startswith("/"):
            dl_url = f"https://github.com{raw_href}"
        elif raw_href.lower().startswith(("http://", "https://")):
            dl_url = raw_href
        else:
            continue
        if dl_url in seen_urls:
            continue
        seen_urls.add(dl_url)

        parsed_path = urllib.parse.urlparse(dl_url).path
        name = Path(urllib.parse.unquote(parsed_path)).name.strip()
        if not name:
            inner = _strip_html(m.group(2)).strip()
            name = inner.splitlines()[0].strip() if inner else ""
        if not name:
            continue

        # Look slightly ahead inside the same list row for GitHub's sha256:... badge
        window = text[m.end() : m.end() + 600]
        sha = _extract_sha256_from_digest(window)
        assets.append(GitHubAsset(name=name, download_url=dl_url, size=0, sha256=sha))
    return assets


def pick_best_windows_asset(release: GitHubRelease) -> GitHubAsset | None:
    if release.assets:
        def score(asset: GitHubAsset) -> int:
            name = asset.name.lower()
            s = 0
            if name.endswith(".zip"):
                s += 50
            elif name.endswith(".exe"):
                s += 35
            elif name.endswith((".7z", ".rar")):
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
        return ranked[0]

    if release.zipball_url:
        return GitHubAsset(
            name=f"{release.tag_name or 'source'}.zip",
            download_url=release.zipball_url,
            size=0,
            is_source_zipball=True,
        )
    return None


def _file_url_to_path(raw_url: str) -> Path | None:
    text = str(raw_url or "").strip()
    if text.lower().startswith("file://"):
        parsed = urllib.parse.urlparse(text)
        local = urllib.request.url2pathname(parsed.path)
        if parsed.netloc and parsed.netloc.lower() != "localhost":
            local = f"//{parsed.netloc}{local}"
        return Path(local)
    return None


class GitHubClient:
    """Token-free client using public GitHub Atom feeds and direct downloads (no REST API)."""

    def __init__(self, timeout: int = 20) -> None:
        self.timeout = max(5, int(timeout))

    def _build_headers(
        self,
        etag: str = "",
        last_modified: str = "",
        accept: str = "application/atom+xml, application/xml, text/xml, */*",
    ) -> dict[str, str]:
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": accept,
        }
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        return headers

    def _request_text(
        self,
        url: str,
        *,
        etag: str = "",
        last_modified: str = "",
        accept: str = "application/atom+xml, application/xml, text/xml, */*",
    ) -> tuple[str | None, str, bool]:
        req = urllib.request.Request(
            url,
            headers=self._build_headers(etag=etag, last_modified=last_modified, accept=accept),
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                new_etag = str(resp.headers.get("ETag") or etag or "")
                raw = resp.read().decode("utf-8", errors="replace")
                return raw, new_etag, False
        except urllib.error.HTTPError as exc:
            if exc.code == 304:
                new_etag = str(exc.headers.get("ETag") or etag or "") if exc.headers else etag
                return None, new_etag, True
            if exc.code in (403, 429):
                reset_at = str(exc.headers.get("X-RateLimit-Reset") or "") if exc.headers else ""
                raise GitHubRateLimitError(
                    exc.code,
                    reset_at=reset_at,
                    message=f"GitHub временно ограничил доступ (HTTP {exc.code}). Используйте прямую ссылку на .zip/.exe или локальный архив.",
                ) from exc
            if exc.code == 404:
                raise GitHubApiError("Репозиторий или лента релизов не найдена (HTTP 404).") from exc
            raise GitHubApiError(f"Ошибка GitHub (HTTP {exc.code}): {exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise GitHubApiError(f"Сетевая ошибка при обращении к GitHub: {exc.reason}") from exc
        except Exception as exc:
            raise GitHubApiError(f"Ошибка чтения ответа GitHub: {exc}") from exc

    def fetch_releases_atom(
        self,
        owner: str,
        repo: str,
        etag: str = "",
        last_modified: str = "",
    ) -> tuple[list[GitHubRelease] | None, str, bool]:
        owner_q = urllib.parse.quote(owner, safe="")
        repo_q = urllib.parse.quote(repo, safe="")
        releases_url = f"https://github.com/{owner_q}/{repo_q}/releases.atom"
        xml_text, new_etag, not_mod = self._request_text(
            releases_url,
            etag=etag,
            last_modified=last_modified,
        )
        if not_mod:
            return None, new_etag, True

        releases = parse_releases_atom(xml_text or "", owner, repo, is_tag_fallback=False)
        if releases:
            return releases, new_etag, False

        # Fallback: tags.atom (still zero REST API calls)
        tags_url = f"https://github.com/{owner_q}/{repo_q}/tags.atom"
        try:
            tags_xml, tags_etag, _ = self._request_text(tags_url)
            tag_releases = parse_releases_atom(tags_xml or "", owner, repo, is_tag_fallback=True)
            if tag_releases:
                return tag_releases, new_etag or tags_etag, False
        except GitHubApiError:
            pass

        return [], new_etag, False

    def enrich_release_assets(self, owner: str, repo: str, release: GitHubRelease) -> GitHubRelease:
        """Best-effort fetch of binary release assets from public expanded_assets HTML fragment."""
        if release.assets or release.is_tag_fallback or not release.tag_name:
            return release
        owner_q = urllib.parse.quote(owner, safe="")
        repo_q = urllib.parse.quote(repo, safe="")
        tag_q = urllib.parse.quote(release.tag_name, safe="")
        url = f"https://github.com/{owner_q}/{repo_q}/releases/expanded_assets/{tag_q}"
        try:
            html_text, _etag, _not_mod = self._request_text(url, accept="text/html, */*")
            assets = parse_expanded_assets_html(html_text or "", owner, repo)
            if assets:
                release.assets = assets
        except Exception:
            pass
        return release

    def fetch_releases(
        self,
        owner: str,
        repo: str,
        etag: str = "",
    ) -> tuple[list[GitHubRelease] | None, str, bool]:
        """Alias using public releases.atom / tags.atom feeds without REST API."""
        return self.fetch_releases_atom(owner, repo, etag=etag)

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

        hasher = hashlib.sha256()
        downloaded = 0
        local_src = _file_url_to_path(url)
        try:
            if local_src is not None:
                total = expected_size or local_src.stat().st_size
                with open(local_src, "rb") as src_fh, open(tmp_path, "wb") as fh:
                    while True:
                        if cancel_event and cancel_event.is_set():
                            raise GitHubApiError("Загрузка отменена пользователем.")
                        chunk = src_fh.read(64 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        if progress_cb:
                            progress_cb(downloaded, total, "Копирование...")
            else:
                req = urllib.request.Request(
                    url,
                    headers=self._build_headers(accept="application/octet-stream"),
                )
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
                raise GitHubRateLimitError(
                    exc.code,
                    message=f"Ошибка доступа/лимита при загрузке (HTTP {exc.code}).",
                ) from exc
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
