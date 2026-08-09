#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx"]
# ///
"""Classify Komga series into format:* filter tags (singles/tpb/omnibus/...).

A separate pass from the ratings backfill: it needs NO external API — only
Komga data (book count, page counts, title markers) — so it is deliberately
not coupled to rate_comics.py's Goodreads throttle or its already-rated gate.
Writes tags only (tagsLock); series links are never touched, and rating:*
tags written by the ratings pass are always preserved (and vice versa).

Reads credentials from .env next to this script (KOMGA_BASE_URL, KOMGA_API_KEY).

See: docs/format-classifier-spec.md

Usage:
    uv run classify_formats.py --dry-run --limit 100   # classify + audit CSV, no writes
    uv run classify_formats.py                          # full pass (skips already-classified)
    uv run classify_formats.py --refresh                # re-classify tagged series too
"""
from __future__ import annotations

import argparse
import csv
from pathlib import Path

import httpx

from komga_formats import (
    FORMAT_TAG_PREFIX,
    build_format_tags,
    classify_format,
    is_mixed,
    merge_format_tags,
    valid_pages,
)
from rate_comics import iter_series, load_env


def series_books(client: httpx.Client, base: str, key: str,
                 series_id: str) -> tuple[list[str], list[int | None]]:
    """All book titles + page counts of a series (paginated). deleted=false
    keeps books sitting in Komga's trash out of the median — without it a
    --refresh re-derives page counts from tombstones and pushes freshly
    split series back to format:mixed."""
    titles: list[str] = []
    pages: list[int | None] = []
    page = 0
    while True:
        r = client.get(f"{base}/api/v1/series/{series_id}/books",
                       params={"size": 200, "page": page, "deleted": "false",
                               "sort": "metadata.numberSort,asc"},
                       headers={"X-API-Key": key})
        r.raise_for_status()
        data = r.json()
        for b in data.get("content") or []:
            titles.append((b.get("metadata") or {}).get("title") or b.get("name") or "")
            pages.append((b.get("media") or {}).get("pagesCount"))
        if data.get("last", True):
            break
        page += 1
    return titles, pages


def patch_tags(client: httpx.Client, base: str, key: str, series_id: str,
               tags: list[str]) -> None:
    """PATCH only the tags field (+ lock). Links are deliberately absent from
    the body so the ratings pass's Goodreads link is never touched."""
    r = client.patch(f"{base}/api/v1/series/{series_id}/metadata",
                     json={"tags": tags, "tagsLock": True},
                     headers={"X-API-Key": key})
    r.raise_for_status()


def already_classified(series: dict) -> bool:
    return any(t.startswith(FORMAT_TAG_PREFIX)
               for t in series["metadata"].get("tags", []))


AUDIT_FIELDS = ["series_id", "komga_title", "books", "usable_pages",
                "median_pages", "format_tags", "action"]


def process_series(client, base, key, series, *, dry_run: bool) -> dict:
    """Return an audit row for one series (and write tags unless dry_run)."""
    sid = series["id"]
    md = series["metadata"]
    title = md["title"]
    book_titles, page_counts = series_books(client, base, key, sid)
    usable = valid_pages(page_counts)

    row = {f: "" for f in AUDIT_FIELDS}
    row.update(series_id=sid, komga_title=title,
               books=str(len(page_counts)), usable_pages=str(len(usable)))
    if usable:
        mid = sorted(usable)[len(usable) // 2]  # display only; classify uses true median
        row["median_pages"] = str(mid)

    primary = classify_format(title, book_titles, page_counts)
    if primary is None:
        row["action"] = "skipped:no-data"
        return row

    new_tags = build_format_tags(primary, is_mixed(page_counts))
    row["format_tags"] = ",".join(new_tags)
    if dry_run:
        row["action"] = "dry-run"
    else:
        patch_tags(client, base, key, sid,
                   merge_format_tags(md.get("tags", []), new_tags))
        row["action"] = "written"
    return row


def main() -> None:
    ap = argparse.ArgumentParser(description="Classify Komga series into format:* tags.")
    ap.add_argument("--limit", type=int, default=None, help="max series to process")
    ap.add_argument("--dry-run", action="store_true", help="classify + audit only, no writes")
    ap.add_argument("--refresh", action="store_true", help="re-classify already-classified series")
    ap.add_argument("--audit", default=str(Path(__file__).with_name("format-audit.csv")),
                    help="audit CSV output path")
    args = ap.parse_args()

    base, key = load_env()
    processed = 0
    counts: dict[str, int] = {}

    with httpx.Client(timeout=30.0) as client, \
            open(args.audit, "w", newline="", encoding="utf-8", buffering=1) as fh:
        writer = csv.DictWriter(fh, fieldnames=AUDIT_FIELDS)
        writer.writeheader()
        for series in iter_series(client, base, key):
            if args.limit is not None and processed >= args.limit:
                break
            if already_classified(series) and not args.refresh:
                counts["skipped:already-classified"] = \
                    counts.get("skipped:already-classified", 0) + 1
                continue
            try:
                row = process_series(client, base, key, series, dry_run=args.dry_run)
            except httpx.HTTPError as exc:
                row = {f: "" for f in AUDIT_FIELDS}
                row.update(series_id=series["id"],
                           komga_title=series["metadata"].get("title", ""),
                           action="error")
                print(f"    ! error on {series['metadata'].get('title')!r}: {exc!r}")
            writer.writerow(row)
            counts[row["action"]] = counts.get(row["action"], 0) + 1
            processed += 1
            print(f"[{processed}] {row['komga_title']} -> {row['action']} "
                  f"{row['format_tags']} ({row['books']} books, "
                  f"median {row['median_pages'] or '-'} p.)")

    print("\n=== Summary ===")
    for k, v in sorted(counts.items()):
        print(f"  {k}: {v}")
    print(f"  audit CSV: {args.audit}")


if __name__ == "__main__":
    main()
