#!/usr/bin/env python3
"""Stamp live GitHub star count into the static Coming Soon site and stage _site/."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import html
import json
import os
from pathlib import Path
import shutil
import sys
import urllib.error
import urllib.request

STARS_START = "<!-- CONCEPT_STARS:START -->"
STARS_END = "<!-- CONCEPT_STARS:END -->"
UPDATED_START = "<!-- CONCEPT_UPDATED:START -->"
UPDATED_END = "<!-- CONCEPT_UPDATED:END -->"
ALLOWED_HIDDEN_TOP_NAMES = {".nojekyll"}


def _clamp_stars(value: object) -> int:
    if isinstance(value, bool):
        return 0
    if isinstance(value, int):
        return max(0, value)
    if isinstance(value, str) and value.isdigit():
        return max(0, int(value))
    return 0


def format_star_label(stars: int) -> str:
    safe = max(0, int(stars))
    noun = "star" if safe == 1 else "stars"
    return f"{safe:,} {noun}"


def replace_block(doc: str, start: str, end: str, inner: str) -> str:
    s_idx = doc.find(start)
    e_idx = doc.find(end)
    if s_idx == -1 or e_idx == -1 or e_idx <= s_idx:
        raise ValueError(f"Missing markers: {start} .. {end}")
    return doc[: s_idx + len(start)] + inner + doc[e_idx:]


def fetch_repo_stars(repo: str, token: str | None = None) -> tuple[int, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "nilnag-concept-star-refresh/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}", headers=headers, method="GET")
    with urllib.request.urlopen(req, timeout=20) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("Unexpected GitHub API response")
    stars = _clamp_stars(payload.get("stargazers_count", 0))
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    return stars, ts


def _assert_no_symlinks(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"Refusing to stage symlink: {path}")
    if path.is_dir():
        for child in path.iterdir():
            _assert_no_symlinks(child)


def stage_site(site_dir: Path, out_dir: Path) -> None:
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    for entry in sorted(site_dir.iterdir()):
        if entry.name == "__pycache__" or entry.name.endswith(".tmp"):
            continue
        if entry.name.startswith(".") and entry.name not in ALLOWED_HIDDEN_TOP_NAMES:
            continue
        _assert_no_symlinks(entry)
        if entry.name in ALLOWED_HIDDEN_TOP_NAMES and not entry.is_file():
            raise ValueError(f"Expected regular file for {entry.name}: {entry}")
        dest = out_dir / entry.name
        if entry.is_dir():
            shutil.copytree(
                entry,
                dest,
                symlinks=False,
                ignore=shutil.ignore_patterns(".*", "*.tmp", "__pycache__", "*.pyc"),
            )
        elif entry.is_file():
            shutil.copy2(entry, dest)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh concept repo star count and stage _site/.")
    parser.add_argument("--site-dir", type=Path, default=Path(__file__).resolve().parents[2] / "site")
    parser.add_argument("--out-dir", type=Path, required=True)
    parser.add_argument("--stars-json", type=Path, default=None, help="Offline JSON {stargazers_count: N} for tests.")
    parser.add_argument("--updated-at", type=str, default=None)
    parser.add_argument("--fetch-live", action="store_true")
    parser.add_argument("--allow-fallback", action="store_true")
    args = parser.parse_args(argv)

    site_dir = args.site_dir.resolve()
    out_dir = args.out_dir.resolve()
    if (
        out_dir.name != "_site"
        or out_dir == site_dir
        or out_dir in site_dir.parents
        or out_dir == Path(out_dir.anchor)
    ):
        print("ERROR: Refusing unsafe --out-dir path (must be named '_site').", file=sys.stderr)
        return 2

    stars: int | None = None
    stars_unavailable = False
    updated_at: str | None = args.updated_at

    if args.stars_json is not None:
        data = json.loads(args.stars_json.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("--stars-json must be an object")
        stars = _clamp_stars(data.get("stargazers_count", 0))
        if updated_at is None:
            updated_at = "2026-12-30 00:00 UTC"
    elif args.fetch_live:
        repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
        token = os.environ.get("GITHUB_TOKEN") or None
        if not repo or "/" not in repo:
            if not args.allow_fallback:
                print("ERROR: GITHUB_REPOSITORY missing.", file=sys.stderr)
                return 1
            stars_unavailable = True
            updated_at = None
            print("WARN: GITHUB_REPOSITORY missing; rendering 'Stars unavailable'.", file=sys.stderr)
        else:
            try:
                stars, fetched_ts = fetch_repo_stars(repo, token=token)
                if updated_at is None:
                    updated_at = fetched_ts
            except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
                if not args.allow_fallback:
                    print(f"ERROR: Failed to fetch star count: {exc}", file=sys.stderr)
                    return 1
                stars_unavailable = True
                updated_at = None
                print(f"WARN: Live star fetch unavailable ({exc}); rendering 'Stars unavailable'.", file=sys.stderr)

    stage_site(site_dir, out_dir)
    index_path = out_dir / "index.html"
    doc = index_path.read_text(encoding="utf-8")
    if stars_unavailable:
        doc = replace_block(doc, STARS_START, STARS_END, "<span>Stars unavailable</span>")
        doc = replace_block(
            doc,
            UPDATED_START,
            UPDATED_END,
            "Live GitHub star count was temporarily unavailable during this build.",
        )
    else:
        if stars is not None:
            label = html.escape(format_star_label(stars), quote=True)
            doc = replace_block(doc, STARS_START, STARS_END, f"<span>{label}</span>")
        if updated_at:
            safe_ts = html.escape(updated_at, quote=True)
            doc = replace_block(
                doc,
                UPDATED_START,
                UPDATED_END,
                f"Star count last updated {safe_ts} &middot; Built into static HTML with zero JavaScript.",
            )
    index_path.write_text(doc, encoding="utf-8")
    print(f"OK: Staged concept site into {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
