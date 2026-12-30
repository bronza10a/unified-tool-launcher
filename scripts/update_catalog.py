"""Update static catalog.json manifest by prepending a new release without removing history."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")


def compute_sha256(file_path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    size = 0
    with open(file_path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
            size += len(chunk)
    return h.hexdigest().lower(), size


def load_or_init_catalog(path: Path) -> dict[str, Any]:
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("schema_version", 1)
            data.setdefault("launcher", [])
            data.setdefault("tools", [])
            return data
    return {
        "schema_version": 1,
        "generated_at": "",
        "launcher": [],
        "tools": [],
    }


def _prepend_unique_release(releases: list[dict[str, Any]], entry: dict[str, Any]) -> list[dict[str, Any]]:
    version = str(entry.get("version") or "").strip()
    filtered = [r for r in releases if isinstance(r, dict) and str(r.get("version") or "").strip() != version]
    return [entry, *filtered]


def update_catalog_data(
    catalog: dict[str, Any],
    *,
    kind: str,
    version: str,
    url: str,
    sha256: str,
    channel: str = "stable",
    date: str = "",
    notes: str = "",
    size: int = 0,
    installer_url: str = "",
    installer_sha256: str = "",
    installer_size: int = 0,
    tool_id: str = "",
    tool_name: str = "",
    description: str = "",
    category: str = "other",
    repo_url: str = "",
    archive_type: str = "zip",
    preserve_paths: list[str] | None = None,
) -> dict[str, Any]:
    norm_ver = str(version or "").strip()
    if not norm_ver:
        raise ValueError("version is required")
    norm_sha = str(sha256 or "").strip().lower()
    if norm_sha.startswith("sha256:"):
        norm_sha = norm_sha.split(":", 1)[1].strip()
    if not _SHA256_RE.fullmatch(norm_sha):
        raise ValueError(f"Invalid SHA-256 hex digest: {sha256!r}")
    norm_ch = "prerelease" if str(channel or "").strip().lower() == "prerelease" else "stable"
    norm_date = str(date or "").strip() or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    catalog.setdefault("schema_version", 1)
    catalog["generated_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    if kind == "launcher":
        entry: dict[str, Any] = {
            "version": norm_ver,
            "channel": norm_ch,
            "date": norm_date,
            "url": str(url or "").strip(),
            "sha256": norm_sha,
            "notes": str(notes or "").strip(),
        }
        if size > 0:
            entry["size"] = int(size)
        norm_inst_url = str(installer_url or "").strip()
        if norm_inst_url:
            norm_inst_sha = str(installer_sha256 or "").strip().lower()
            if norm_inst_sha.startswith("sha256:"):
                norm_inst_sha = norm_inst_sha.split(":", 1)[1].strip()
            if norm_inst_sha and not _SHA256_RE.fullmatch(norm_inst_sha):
                raise ValueError(f"Invalid installer SHA-256 hex digest: {installer_sha256!r}")
            entry["installer_url"] = norm_inst_url
            if norm_inst_sha:
                entry["installer_sha256"] = norm_inst_sha
            if installer_size > 0:
                entry["installer_size"] = int(installer_size)
        existing = catalog.get("launcher") if isinstance(catalog.get("launcher"), list) else []
        catalog["launcher"] = _prepend_unique_release(existing, entry)
        return catalog

    if kind == "tool":
        tid = str(tool_id or "").strip()
        if not tid:
            raise ValueError("tool_id is required when kind='tool'")
        atype = str(archive_type or "zip").strip().lower().lstrip(".") or "zip"
        t_entry: dict[str, Any] = {
            "version": norm_ver,
            "channel": norm_ch,
            "date": norm_date,
            "url": str(url or "").strip(),
            "sha256": norm_sha,
            "archive_type": atype,
        }
        if size > 0:
            t_entry["size"] = int(size)
        if notes:
            t_entry["notes"] = str(notes).strip()

        tools = catalog.get("tools") if isinstance(catalog.get("tools"), list) else []
        target = next(
            (t for t in tools if isinstance(t, dict) and str(t.get("id") or "").strip().lower() == tid.lower()),
            None,
        )
        if target is None:
            target = {
                "id": tid,
                "name": str(tool_name or tid).strip(),
                "description": str(description or "").strip(),
                "category": str(category or "other").strip() or "other",
                "repo_url": str(repo_url or "").strip(),
                "preserve_paths": list(preserve_paths or []),
                "releases": [],
            }
            tools.append(target)
        else:
            if tool_name:
                target["name"] = tool_name
            if description:
                target["description"] = description
            if category:
                target["category"] = category
            if repo_url:
                target["repo_url"] = repo_url
            if preserve_paths is not None:
                target["preserve_paths"] = list(preserve_paths)
        existing_rels = target.get("releases") if isinstance(target.get("releases"), list) else []
        target["releases"] = _prepend_unique_release(existing_rels, t_entry)
        catalog["tools"] = tools
        return catalog

    raise ValueError(f"Unsupported kind: {kind!r} (expected 'launcher' or 'tool')")


def main() -> int:
    parser = argparse.ArgumentParser(description="Prepend a release entry to static catalog.json.")
    parser.add_argument("--catalog", required=True, help="Path to catalog.json")
    parser.add_argument("--type", dest="kind", required=True, choices=("launcher", "tool"))
    parser.add_argument("--version", required=True, help="Release version (e.g. 2.1.0)")
    parser.add_argument("--channel", default="stable", choices=("stable", "prerelease"))
    parser.add_argument("--date", default="", help="ISO-8601 date string")
    parser.add_argument("--url", required=True, help="Direct download URL")
    parser.add_argument("--file", default="", help="Local artifact path to compute SHA-256 and size")
    parser.add_argument("--sha256", default="", help="Precomputed SHA-256 hex digest")
    parser.add_argument("--size", type=int, default=0, help="Artifact size in bytes")
    parser.add_argument("--installer-url", default="", help="Optional Setup.exe download URL (for --type launcher)")
    parser.add_argument("--installer-file", default="", help="Optional local Setup.exe path to compute SHA-256/size")
    parser.add_argument("--installer-sha256", default="", help="Optional precomputed Setup.exe SHA-256")
    parser.add_argument("--installer-size", type=int, default=0, help="Optional Setup.exe size in bytes")
    parser.add_argument("--notes", default="", help="Release notes")
    parser.add_argument("--notes-file", default="", help="Path to UTF-8 release notes file")
    parser.add_argument("--tool-id", default="", help="Tool identifier (for --type tool)")
    parser.add_argument("--tool-name", default="", help="Tool display name")
    parser.add_argument("--description", default="", help="Tool description")
    parser.add_argument("--category", default="other", help="Tool category")
    parser.add_argument("--repo-url", default="", help="Optional source repo URL")
    parser.add_argument("--archive-type", default="zip", help="Archive type: zip or exe")
    parser.add_argument("--preserve-paths", default="", help="Comma-separated preserve paths")
    args = parser.parse_args()

    sha = args.sha256
    size = args.size
    if args.file:
        sha, computed_size = compute_sha256(Path(args.file))
        if size <= 0:
            size = computed_size

    inst_url = args.installer_url
    inst_sha = args.installer_sha256
    inst_size = args.installer_size
    if args.installer_file:
        inst_path = Path(args.installer_file)
        if inst_path.is_file():
            inst_sha, computed_inst_size = compute_sha256(inst_path)
            if inst_size <= 0:
                inst_size = computed_inst_size
    elif args.kind == "launcher" and args.file:
        sibling_setup = Path(args.file).resolve().parent / "UnifiedToolLauncher_Setup.exe"
        if sibling_setup.is_file():
            inst_sha, computed_inst_size = compute_sha256(sibling_setup)
            if inst_size <= 0:
                inst_size = computed_inst_size
            if not inst_url and "/" in args.url:
                inst_url = args.url.rsplit("/", 1)[0] + "/UnifiedToolLauncher_Setup.exe"

    notes = args.notes
    if args.notes_file and Path(args.notes_file).is_file():
        notes = Path(args.notes_file).read_text(encoding="utf-8", errors="replace").strip()

    preserve = [p.strip() for p in args.preserve_paths.split(",") if p.strip()] if args.preserve_paths else None

    catalog_path = Path(args.catalog)
    catalog = load_or_init_catalog(catalog_path)
    updated = update_catalog_data(
        catalog,
        kind=args.kind,
        version=args.version,
        url=args.url,
        sha256=sha,
        channel=args.channel,
        date=args.date,
        notes=notes,
        size=size,
        installer_url=inst_url,
        installer_sha256=inst_sha,
        installer_size=inst_size,
        tool_id=args.tool_id,
        tool_name=args.tool_name,
        description=args.description,
        category=args.category,
        repo_url=args.repo_url,
        archive_type=args.archive_type,
        preserve_paths=preserve,
    )
    catalog_path.parent.mkdir(parents=True, exist_ok=True)
    catalog_path.write_text(json.dumps(updated, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Updated {catalog_path}: {args.kind} {args.version} (sha256={sha[:12]}...)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
