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
    uv run rate_comics.py --retry-check             # re-rate only rating:check-flagged series
    uv run rate_comics.py --ids suspects.txt        # re-rate exactly these series (dry-run first!)
"""
from __future__ import annotations

import argparse
import csv
import os
import random
import sys
import time
from pathlib import Path

import httpx

from komga_ratings import (
    CHECK_TAG,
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

# Responses that mean "Cloudflare is challenging us" (or we should ease off):
# 202 challenge interstitial, 403/429/503 soft blocks. 202 is 2xx, so
# raise_for_status() does NOT catch it — without explicit handling the
# challenge HTML would swallow into a false rating:nomatch.
BLOCK_STATUSES = frozenset({202, 403, 429, 503})
MAX_ATTEMPTS = 4          # per query: 1 normal + 3 backoff retries
CONSECUTIVE_ERROR_ABORT = 5  # abort the run after this many series erroring in a row


class GoodreadsBlocked(RuntimeError):
    """Cloudflare challenge persisted through all backoff retries."""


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
                     sleep_s: float = 1.0) -> list[dict]:
    """Query Goodreads auto_complete with polite rate limiting.

    Always throttles (jittered) before every request; on block responses
    (202/403/429/503, non-JSON 200, transport errors) retries with exponential
    backoff + jitter, up to MAX_ATTEMPTS. Returns the candidate list (possibly
    empty on a genuine 200 no-match). Raises GoodreadsBlocked when the block
    persists, and httpx.HTTPStatusError for non-block HTTP errors — callers
    record the series as `error` (retried next run) instead of writing a false
    rating:nomatch marker.
    """
    q = f"{title} {author}".strip()
    last_status: int | None = None
    for attempt in range(MAX_ATTEMPTS):
        time.sleep(max(sleep_s, 0.0) * (1.0 + random.random() * 0.3))
        try:
            r = client.get(GR_AUTOCOMPLETE, params={"format": "json", "q": q},
                           headers={"User-Agent": UA}, timeout=20.0)
        except httpx.TransportError as exc:
            print(f"    ! transport error ({exc!r}), backing off", flush=True)
            time.sleep(_backoff_s(attempt))
            continue
        if r.status_code == 200:
            try:
                data = r.json()
            except ValueError:
                last_status = 202  # 200 with challenge HTML == block interstitial
            else:
                return data or []
        elif r.status_code in BLOCK_STATUSES:
            last_status = r.status_code
        else:
            r.raise_for_status()  # unexpected 4xx/5xx: caller records `error`
        time.sleep(_backoff_s(attempt))
    raise GoodreadsBlocked(f"still blocked (HTTP {last_status}) after {MAX_ATTEMPTS} attempts")


def _backoff_s(attempt: int) -> float:
    """Exponential backoff with jitter: ~15s, ~30s, ~60s (capped 90s)."""
    return min(90.0, 15.0 * 2 ** attempt) * (0.7 + 0.6 * random.random())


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


def has_check(series: dict) -> bool:
    return CHECK_TAG in series["metadata"].get("tags", [])


def load_id_filter(path: str) -> set[str]:
    """Explicit series ids to (re-)rate: one per line, '#' comments allowed,
    commas/whitespace within a line also split. Bypasses the already-rated skip."""
    ids: set[str] = set()
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        for tok in line.replace(",", " ").split():
            if not tok.startswith("#"):
                ids.add(tok)
    if not ids:
        sys.exit(f"--ids file {path!r} contains no series ids")
    return ids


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
    ap.add_argument("--retry-check", action="store_true",
                    help="also re-rate series flagged rating:check (low-confidence/thin)")
    ap.add_argument("--ids", default=None, metavar="FILE",
                    help="only process the series ids listed in FILE (one per line); "
                         "always re-rates them, ignoring already-rated")
    ap.add_argument("--min-votes", type=int, default=10,
                    help="min Goodreads ratings (default 10; chosen over 0/25 by the "
                         "2026-08-31 floor experiment: 0 admits 1-vote noise, 25 "
                         "excludes correct thin editions like 'Foul Play' @14 votes)")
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

    id_filter = load_id_filter(args.ids) if args.ids else None
    seen_ids: set[str] = set()
    consecutive_errors = 0
    aborted = False

    with httpx.Client(timeout=30.0) as client, \
            open(args.audit, "w", newline="", encoding="utf-8", buffering=1) as fh:
        writer = csv.DictWriter(fh, fieldnames=AUDIT_FIELDS)
        writer.writeheader()
        for series in iter_series(client, base, key):
            if id_filter is not None:
                if series["id"] not in id_filter:
                    continue
                seen_ids.add(series["id"])
            elif args.limit is not None and processed >= args.limit:
                break
            if (already_rated(series) and id_filter is None and not args.refresh
                    and not (args.retry_nomatch and has_nomatch(series))
                    and not (args.retry_check and has_check(series))):
                counts["skipped:already-rated"] += 1
                continue
            try:
                row = process_series(client, base, key, series,
                                     min_votes=args.min_votes, dry_run=args.dry_run,
                                     sleep_s=args.sleep)
                consecutive_errors = 0
            except (httpx.HTTPError, GoodreadsBlocked) as exc:
                consecutive_errors += 1
                row = {f: "" for f in AUDIT_FIELDS}
                row.update(series_id=series["id"],
                           komga_title=series["metadata"].get("title", ""),
                           action="error")
                print(f"    ! error on {series['metadata'].get('title')!r}: {exc!r}")
                if consecutive_errors >= CONSECUTIVE_ERROR_ABORT:
                    print(f"    !! {CONSECUTIVE_ERROR_ABORT} consecutive errors — "
                          f"aborting run (Goodreads likely blocking; already-processed "
                          f"rows are safe, the rest stays untouched)", flush=True)
                    aborted = True
                    break
            writer.writerow(row)
            counts[row["action"]] = counts.get(row["action"], 0) + 1
            processed += 1
            print(f"[{processed}] {row['komga_title']} -> {row['action']} "
                  f"{row['bucket_tags']} ({row['votes']} votes, {row['confidence']})")

    if id_filter is not None:
        missing = sorted(id_filter - seen_ids)
        if missing:
            print(f"  ! {len(missing)} id(s) not found in Komga: {', '.join(missing[:10])}"
                  + (" ..." if len(missing) > 10 else ""))

    print("\n=== Summary ===" + (" (ABORTED after consecutive errors)" if aborted else ""))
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
