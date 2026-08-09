#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx"]
# ///
"""Backfill Goodreads ratings into Komga as filter tags + a Goodreads weblink.

Reads credentials from .env next to this script (KOMGA_BASE_URL, KOMGA_API_KEY).
Ratings are written to Komga's DB only (never the .cbz files); tagsLock/linksLock
protect them from a file-based metadata refresh.

See: docs/design-spec.md

Usage:
    uv run rate_comics.py --dry-run --limit 100     # match + audit CSV, no writes
    uv run rate_comics.py --limit 100               # write first 100
    uv run rate_comics.py                           # full backfill (skips already-rated)
    uv run rate_comics.py --refresh                 # re-rate already-rated series too
    uv run rate_comics.py --retry-nomatch           # retry only rating:nomatch series
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
import time
from pathlib import Path

import httpx

from komga_ratings import (
    NOMATCH_TAG,
    RATING_TAG_PREFIX,
    build_goodreads_link,
    build_rating_tags,
    extract_writer,
    is_thin_match,
    merge_metadata,
    norm_title,
    pick_best,
    should_notify,
)

GR_AUTOCOMPLETE = "https://www.goodreads.com/book/auto_complete"
GR_BASE = "https://www.goodreads.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def load_env() -> tuple[str, str]:
    env = Path(__file__).resolve().parent / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    base = os.environ.get("KOMGA_BASE_URL")
    key = os.environ.get("KOMGA_API_KEY")
    if not base or not key:
        sys.exit("Missing KOMGA_BASE_URL / KOMGA_API_KEY (cp .env.example .env and fill in)")
    return base.rstrip("/"), key


def iter_series(client: httpx.Client, base: str, key: str):
    page = 0
    while True:
        r = client.get(f"{base}/api/v1/series",
                       params={"size": 50, "page": page, "sort": "metadata.titleSort,asc"},
                       headers={"X-API-Key": key})
        r.raise_for_status()
        data = r.json()
        for s in data["content"]:
            yield s
        if data.get("last", True):
            break
        page += 1


def first_book_author(client: httpx.Client, base: str, key: str, series_id: str) -> str:
    r = client.get(f"{base}/api/v1/series/{series_id}/books",
                   params={"size": 1, "sort": "metadata.numberSort,asc"},
                   headers={"X-API-Key": key})
    r.raise_for_status()
    content = r.json().get("content") or []
    return extract_writer(content[0]["metadata"]) if content else ""


def goodreads_lookup(client: httpx.Client, title: str, author: str,
                     sleep_s: float = 0.0) -> list[dict]:
    """Query Goodreads auto_complete. Returns the candidate list (possibly empty
    on a genuine 200 no-match). Transport errors and non-200 responses (e.g. a
    Cloudflare 202 block) are RAISED, not swallowed, so the caller records the
    series as `error` (retried next run) instead of writing a false rating:nomatch
    marker. Throttles before every request so an error storm stays polite."""
    if sleep_s:
        time.sleep(sleep_s)
    q = f"{title} {author}".strip()
    r = client.get(GR_AUTOCOMPLETE, params={"format": "json", "q": q},
                   headers={"User-Agent": UA}, timeout=20.0)
    r.raise_for_status()
    try:
        return r.json() or []
    except ValueError:
        return []


def patch_metadata(client: httpx.Client, base: str, key: str, series_id: str,
                   tags: list[str], links: list[dict]) -> None:
    body = {"tags": tags, "tagsLock": True, "links": links, "linksLock": True}
    r = client.patch(f"{base}/api/v1/series/{series_id}/metadata",
                     json=body, headers={"X-API-Key": key})
    r.raise_for_status()


def notify_ntfy(url: str, title: str, body: str) -> None:
    """POST a one-line alert to an ntfy topic. Best-effort: never raises."""
    try:
        httpx.post(url, content=body.encode("utf-8"),
                   headers={"Title": title, "Tags": "books", "Priority": "default"},
                   timeout=15.0)
    except Exception as exc:
        print(f"    ! ntfy notify failed: {exc!r}")


def already_rated(series: dict) -> bool:
    return any(t.startswith(RATING_TAG_PREFIX)
               for t in series["metadata"].get("tags", []))


def has_nomatch(series: dict) -> bool:
    return NOMATCH_TAG in series["metadata"].get("tags", [])


AUDIT_FIELDS = ["series_id", "komga_title", "komga_author", "gr_title",
                "gr_author", "gr_book_id", "avg_rating", "votes", "bucket_tags",
                "confidence", "action"]


def process_series(client, base, key, series, *, min_votes, dry_run, sleep_s=0.0):
    """Return an audit row dict for one series (and write to Komga unless dry_run)."""
    sid = series["id"]
    md = series["metadata"]
    title = md["title"]
    author = first_book_author(client, base, key, sid)
    # Query with the normalised title: Goodreads' autocomplete returns zero
    # candidates when the query contains a word/year parenthetical like '(TPB)'
    # or a trailing edition marker like 'Deluxe Edition'.
    candidates = goodreads_lookup(client, norm_title(title), author, sleep_s=sleep_s)
    if not candidates and author:
        # A wrong/too-narrow author can also kill autocomplete ('Alex + Ada
        # Joshua Luna' -> 0, 'Alex + Ada' -> 9k-vote hit). Retry title-only;
        # pick_best still requires an author match for high confidence.
        candidates = goodreads_lookup(client, norm_title(title), "", sleep_s=sleep_s)
    best, confidence = pick_best(candidates, title, author, min_votes)

    row = {f: "" for f in AUDIT_FIELDS}
    row.update(series_id=sid, komga_title=title, komga_author=author)

    if best is None:
        if dry_run:
            row["action"] = "skipped:no-match"
        else:
            # build_nomatch_tags() is the unit-tested seam for which tags to write,
            # but we call merge_metadata directly here because PATCH replaces fields
            # wholesale — we need the merged links array too, not just tags.
            tags, links = merge_metadata(md.get("tags", []), md.get("links", []),
                                         [NOMATCH_TAG], None)
            patch_metadata(client, base, key, sid, tags, links)
            row["bucket_tags"] = NOMATCH_TAG
            row["action"] = "marked:nomatch"
        return row

    avg_str = str(best.get("avgRating") or "0")
    try:
        avg = float(avg_str)
    except ValueError:
        # Goodreads returned a non-numeric avgRating — skip rather than crash the run.
        row.update(gr_title=best.get("bookTitleBare") or best.get("title") or "",
                   avg_rating=avg_str, action="skipped:bad-data")
        return row
    votes = int(best.get("ratingsCount") or 0)
    raw_url = best.get("bookUrl") or ""
    gr_title = best.get("bookTitleBare") or best.get("title") or ""
    flag_check = (confidence == "low") or is_thin_match(gr_title, votes, min_votes)
    new_tags = build_rating_tags(avg, flag_check)
    new_link = (build_goodreads_link(avg_str, votes, f"{GR_BASE}{raw_url}")
                if raw_url else None)
    tags, links = merge_metadata(md.get("tags", []), md.get("links", []),
                                 new_tags, new_link)

    row.update(gr_title=gr_title,
               gr_author=(best.get("author") or {}).get("name", ""),
               gr_book_id=str(best.get("bookId") or ""),
               avg_rating=avg_str, votes=str(votes),
               bucket_tags=",".join(new_tags), confidence=confidence)

    if dry_run:
        row["action"] = "dry-run"
    else:
        patch_metadata(client, base, key, sid, tags, links)
        row["action"] = "written"
    return row


def main() -> None:
    ap = argparse.ArgumentParser(description="Backfill Goodreads ratings into Komga.")
    ap.add_argument("--limit", type=int, default=None, help="max series to process")
    ap.add_argument("--dry-run", action="store_true", help="match + audit only, no writes")
    ap.add_argument("--refresh", action="store_true", help="re-rate already-rated series")
    ap.add_argument("--retry-nomatch", action="store_true",
                    help="also retry series marked rating:nomatch (cheaper than --refresh)")
    ap.add_argument("--min-votes", type=int, default=25, help="min Goodreads ratings (default 25)")
    ap.add_argument("--sleep", type=float, default=1.0, help="seconds between Goodreads calls")
    ap.add_argument("--audit", default=str(Path(__file__).with_name("rating-audit.csv")),
                    help="audit CSV output path")
    ap.add_argument("--ntfy", default=None,
                    help="ntfy topic URL; alert posted only when something was written or errored "
                         "(default: NTFY_URL from .env)")
    args = ap.parse_args()

    base, key = load_env()
    ntfy_url = args.ntfy or os.environ.get("NTFY_URL")
    processed = 0
    counts = {"written": 0, "dry-run": 0, "skipped:no-match": 0, "skipped:already-rated": 0}

    with httpx.Client(timeout=30.0) as client, \
            open(args.audit, "w", newline="", encoding="utf-8", buffering=1) as fh:
        writer = csv.DictWriter(fh, fieldnames=AUDIT_FIELDS)
        writer.writeheader()
        for series in iter_series(client, base, key):
            if args.limit is not None and processed >= args.limit:
                break
            if (already_rated(series) and not args.refresh
                    and not (args.retry_nomatch and has_nomatch(series))):
                counts["skipped:already-rated"] += 1
                continue
            try:
                row = process_series(client, base, key, series,
                                     min_votes=args.min_votes, dry_run=args.dry_run,
                                     sleep_s=args.sleep)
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
                  f"{row['bucket_tags']} ({row['votes']} votes, {row['confidence']})")

    print("\n=== Summary ===")
    for k, v in counts.items():
        print(f"  {k}: {v}")
    print(f"  audit CSV: {args.audit}")
    if ntfy_url and should_notify(counts):
        kind = "refresh" if args.refresh else "incremental"
        summary = ", ".join(f"{k}={v}" for k, v in counts.items() if v)
        notify_ntfy(ntfy_url,
                    f"comics-ratings {kind}: {counts.get('written', 0)} rated"
                    + (f", {counts.get('error')} errors" if counts.get("error") else ""),
                    summary)


if __name__ == "__main__":
    main()
