# Komga Goodreads Ratings — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Backfill Goodreads ratings into the Komga library as per-series filter tags (`rating:4.2`, fifth-star buckets) plus a clickable Goodreads weblink, so the user can browse and filter well-rated comics.

**Architecture:** A uv single-file CLI script (`rate_comics.py`) does all I/O — paging Komga series, pulling the writer from each series' first book, querying the Goodreads `auto_complete` JSON endpoint, and PATCHing series metadata. All decision logic (rounding, match scoring, confidence, idempotent metadata merge) lives in a dependency-free pure module (`komga_ratings.py`) that is unit-tested with pytest. Ratings are written only to Komga's DB (never the `.cbz` files); `tagsLock`/`linksLock` protect them from a file-based metadata refresh.

**Tech Stack:** Python 3.11+, uv (PEP 723 inline deps), httpx, pytest. Source: Goodreads `auto_complete` (validated by spike at ~87% coverage). Komga API key auth via `X-API-Key`.

**Reference spec:** `docs/superpowers/specs/2026-06-01-komga-ratings-design.md`

---

## File Structure

- Create: `applications/komga/scripts/komga_ratings.py` — pure logic, stdlib only. Bucketing, vote formatting, author/title matching, candidate selection + confidence, idempotent metadata merge.
- Create: `applications/komga/scripts/test_komga_ratings.py` — pytest unit tests for the pure module.
- Create: `applications/komga/scripts/rate_comics.py` — uv CLI script: env loading, Komga + Goodreads I/O, main loop, audit CSV.
- Modify: `applications/komga/README.md` — document the script under a "Ratings" section.

**Key contracts (used across tasks):**

- `rating_bucket_tag(avg: float) -> str` → e.g. `"rating:4.2"`
- `format_votes(n: int) -> str` → e.g. `"367k"`, `"1.5k"`, `"42"`
- `extract_writer(book_metadata: dict) -> str`
- `author_matches(komga_author: str, gr_author: str) -> bool`
- `title_similarity(a: str, b: str) -> float`
- `pick_best(candidates: list[dict], komga_title: str, komga_author: str, min_votes: int) -> tuple[dict | None, str]` → `(best_or_none, "high"|"low")`
- `build_rating_tags(avg: float, confidence: str) -> list[str]`
- `build_goodreads_link(avg_str: str, votes: int, book_url: str) -> dict` → `{"label","url"}`
- `merge_metadata(existing_tags, existing_links, new_tags, new_link) -> tuple[list[str], list[dict]]`
- Constants: `RATING_TAG_PREFIX = "rating:"`, `CHECK_TAG = "rating:check"`

**Goodreads `auto_complete` candidate shape** (fields we use): `avgRating` (str), `ratingsCount` (int), `bookUrl` (str, path), `title` / `bookTitleBare` (str), `author.name` (str).

---

## Task 1: Pure module scaffold + `rating_bucket_tag` + `format_votes`

**Files:**
- Create: `applications/komga/scripts/komga_ratings.py`
- Test: `applications/komga/scripts/test_komga_ratings.py`

- [ ] **Step 1: Write the failing tests**

Create `applications/komga/scripts/test_komga_ratings.py`:

```python
"""Unit tests for komga_ratings pure logic."""
from komga_ratings import rating_bucket_tag, format_votes


def test_bucket_rounds_to_nearest_fifth():
    assert rating_bucket_tag(4.15) == "rating:4.2"
    assert rating_bucket_tag(3.66) == "rating:3.6"
    assert rating_bucket_tag(4.0) == "rating:4.0"
    assert rating_bucket_tag(5.0) == "rating:5.0"
    assert rating_bucket_tag(2.93) == "rating:3.0"


def test_format_votes():
    assert format_votes(42) == "42"
    assert format_votes(999) == "999"
    assert format_votes(1460) == "1.5k"
    assert format_votes(78388) == "78k"
    assert format_votes(366887) == "367k"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'komga_ratings'`

- [ ] **Step 3: Write minimal implementation**

Create `applications/komga/scripts/komga_ratings.py`:

```python
"""Pure logic for Komga Goodreads ratings — no I/O, stdlib only (unit-testable)."""
from __future__ import annotations

RATING_TAG_PREFIX = "rating:"
CHECK_TAG = "rating:check"


def rating_bucket_tag(avg: float) -> str:
    """Round avg rating to nearest 0.2 (fifth-stars), e.g. 4.15 -> 'rating:4.2'."""
    bucket = round(avg * 5) / 5
    return f"{RATING_TAG_PREFIX}{bucket:.1f}"


def format_votes(n: int) -> str:
    """Human vote count: 42 -> '42', 1460 -> '1.5k', 366887 -> '367k'."""
    if n < 1000:
        return str(n)
    if n < 10000:
        return f"{n / 1000:.1f}k"
    return f"{round(n / 1000)}k"
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: PASS (2 tests)

- [ ] **Step 5: Commit**

```bash
git add applications/komga/scripts/komga_ratings.py applications/komga/scripts/test_komga_ratings.py
git commit -m "feat(komga): rating bucket + vote formatting (pure logic)"
```

---

## Task 2: Author extraction + author/title matching

**Files:**
- Modify: `applications/komga/scripts/komga_ratings.py`
- Test: `applications/komga/scripts/test_komga_ratings.py`

- [ ] **Step 1: Write the failing tests**

Append to `test_komga_ratings.py`:

```python
from komga_ratings import extract_writer, author_matches, title_similarity


def test_extract_writer_prefers_writer_role():
    md = {"authors": [
        {"name": "Steve Leialoha", "role": "inker"},
        {"name": "Bill Willingham", "role": "writer"},
    ]}
    assert extract_writer(md) == "Bill Willingham"


def test_extract_writer_falls_back_to_first():
    md = {"authors": [{"name": "Some Person", "role": "penciller"}]}
    assert extract_writer(md) == "Some Person"


def test_extract_writer_empty():
    assert extract_writer({}) == ""
    assert extract_writer({"authors": []}) == ""


def test_author_matches_token_overlap():
    assert author_matches("Grant Morrison", "Grant Morrison") is True
    assert author_matches("Brian K. Vaughan", "Brian K Vaughan") is True
    assert author_matches("Alan Moore", "Geoff Johns") is False
    assert author_matches("", "Geoff Johns") is False


def test_title_similarity():
    assert title_similarity("Animal Man", "Animal Man, Vol. 1") > 0.5
    assert title_similarity("Watchmen", "The Secret") == 0.0
    assert title_similarity("", "anything") == 0.0
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: FAIL with `ImportError: cannot import name 'extract_writer'`

- [ ] **Step 3: Write minimal implementation**

Append to `komga_ratings.py`:

```python
import re


def _tokens(name: str) -> set[str]:
    return {t for t in re.split(r"[^a-z0-9]+", (name or "").lower()) if len(t) > 2}


def extract_writer(book_metadata: dict) -> str:
    """Writer name from a book's metadata; prefers role=='writer', else first author."""
    authors = (book_metadata or {}).get("authors") or []
    for a in authors:
        if a.get("role") == "writer":
            return a.get("name", "")
    return authors[0].get("name", "") if authors else ""


def author_matches(komga_author: str, gr_author: str) -> bool:
    """True if the two author names share any significant token."""
    return bool(_tokens(komga_author) & _tokens(gr_author))


def title_similarity(a: str, b: str) -> float:
    """Jaccard token overlap of two titles, 0.0..1.0."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: PASS (7 tests total)

- [ ] **Step 5: Commit**

```bash
git add applications/komga/scripts/komga_ratings.py applications/komga/scripts/test_komga_ratings.py
git commit -m "feat(komga): author extraction + author/title matching"
```

---

## Task 3: `pick_best` — candidate selection + confidence + min-votes

**Files:**
- Modify: `applications/komga/scripts/komga_ratings.py`
- Test: `applications/komga/scripts/test_komga_ratings.py`

- [ ] **Step 1: Write the failing tests**

Append to `test_komga_ratings.py`:

```python
from komga_ratings import pick_best


def _cand(title, author, count, avg="4.00", url="/book/show/1"):
    return {"title": title, "bookTitleBare": title,
            "author": {"name": author}, "ratingsCount": count,
            "avgRating": avg, "bookUrl": url}


def test_pick_best_prefers_author_match_high_confidence():
    cands = [
        _cand("Aquaman, Vol. 2", "Geoff Johns", 4946),   # popular but wrong author
        _cand("Aquaman", "Andy Lanning", 300),           # right author
    ]
    best, conf = pick_best(cands, "Aquaman", "Andy Lanning", min_votes=10)
    assert best["author"]["name"] == "Andy Lanning"
    assert conf == "high"


def test_pick_best_falls_back_low_confidence_when_no_author_match():
    cands = [_cand("Some Volume", "Geoff Johns", 4946)]
    best, conf = pick_best(cands, "Aquaman", "Andy Lanning", min_votes=10)
    assert best["author"]["name"] == "Geoff Johns"
    assert conf == "low"


def test_pick_best_filters_below_min_votes():
    cands = [_cand("Tiny", "Grant Morrison", 3)]
    best, conf = pick_best(cands, "Tiny", "Grant Morrison", min_votes=10)
    assert best is None


def test_pick_best_empty_candidates():
    best, conf = pick_best([], "X", "Y", min_votes=10)
    assert best is None


def test_pick_best_breaks_title_ties_by_votes():
    cands = [
        _cand("Animal Man, Vol. 1", "Grant Morrison", 6448),
        _cand("Animal Man, Vol. 1", "Grant Morrison", 200),
    ]
    best, conf = pick_best(cands, "Animal Man", "Grant Morrison", min_votes=10)
    assert best["ratingsCount"] == 6448
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: FAIL with `ImportError: cannot import name 'pick_best'`

- [ ] **Step 3: Write minimal implementation**

Append to `komga_ratings.py`:

```python
def pick_best(candidates: list[dict], komga_title: str, komga_author: str,
              min_votes: int) -> tuple[dict | None, str]:
    """Choose the best Goodreads candidate for a series.

    Returns (best, confidence). best is None if nothing meets min_votes.
    confidence is 'high' when an author-name match was found, else 'low'.
    Selection: among author-matching candidates (or all eligible if none match),
    maximise title similarity, tie-break on ratingsCount.
    """
    eligible = [c for c in candidates if int(c.get("ratingsCount") or 0) >= min_votes]
    if not eligible:
        return None, "low"
    author_hits = [c for c in eligible
                   if author_matches(komga_author, (c.get("author") or {}).get("name", ""))]
    pool = author_hits or eligible
    confidence = "high" if author_hits else "low"
    best = max(pool, key=lambda c: (
        title_similarity(komga_title, c.get("bookTitleBare") or c.get("title") or ""),
        int(c.get("ratingsCount") or 0),
    ))
    return best, confidence
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: PASS (12 tests total)

- [ ] **Step 5: Commit**

```bash
git add applications/komga/scripts/komga_ratings.py applications/komga/scripts/test_komga_ratings.py
git commit -m "feat(komga): pick_best candidate selection with confidence"
```

---

## Task 4: Build tags/link + idempotent `merge_metadata`

**Files:**
- Modify: `applications/komga/scripts/komga_ratings.py`
- Test: `applications/komga/scripts/test_komga_ratings.py`

- [ ] **Step 1: Write the failing tests**

Append to `test_komga_ratings.py`:

```python
from komga_ratings import build_rating_tags, build_goodreads_link, merge_metadata


def test_build_rating_tags_high():
    assert build_rating_tags(4.15, "high") == ["rating:4.2"]


def test_build_rating_tags_low_adds_check():
    assert build_rating_tags(4.15, "low") == ["rating:4.2", "rating:check"]


def test_build_goodreads_link():
    link = build_goodreads_link("4.15", 366887, "https://www.goodreads.com/book/show/1")
    assert link == {"label": "★ 4.15 · Goodreads (367k)",
                    "url": "https://www.goodreads.com/book/show/1"}


def test_merge_strips_old_rating_and_adds_new():
    existing_tags = ["horror", "rating:3.0", "rating:check"]
    existing_links = [
        {"label": "Official", "url": "https://x"},
        {"label": "★ 3.00 · Goodreads (50)", "url": "https://old"},
    ]
    new_tags = ["rating:4.2"]
    new_link = {"label": "★ 4.15 · Goodreads (367k)", "url": "https://new"}
    tags, links = merge_metadata(existing_tags, existing_links, new_tags, new_link)
    assert tags == ["horror", "rating:4.2"]
    assert links == [{"label": "Official", "url": "https://x"},
                     {"label": "★ 4.15 · Goodreads (367k)", "url": "https://new"}]


def test_merge_is_idempotent():
    tags1, links1 = merge_metadata(["horror"], [], ["rating:4.2"],
                                   {"label": "★ 4.15 · Goodreads (367k)", "url": "u"})
    tags2, links2 = merge_metadata(tags1, links1, ["rating:4.2"],
                                   {"label": "★ 4.15 · Goodreads (367k)", "url": "u"})
    assert tags1 == tags2
    assert links1 == links2


def test_merge_with_no_new_link():
    tags, links = merge_metadata(["rating:3.0"], [{"label": "★ 3.00 · Goodreads (5)", "url": "u"}],
                                 [], None)
    assert tags == []
    assert links == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: FAIL with `ImportError: cannot import name 'build_rating_tags'`

- [ ] **Step 3: Write minimal implementation**

Append to `komga_ratings.py`:

```python
def build_rating_tags(avg: float, confidence: str) -> list[str]:
    """Filter tag(s) for a series: the bucket, plus rating:check on low confidence."""
    tags = [rating_bucket_tag(avg)]
    if confidence == "low":
        tags.append(CHECK_TAG)
    return tags


def build_goodreads_link(avg_str: str, votes: int, book_url: str) -> dict:
    """Weblink shown on the series page: '★ 4.15 · Goodreads (367k)' -> book page."""
    return {"label": f"★ {avg_str} · Goodreads ({format_votes(votes)})",
            "url": book_url}


def _is_rating_tag(tag: str) -> bool:
    return tag.startswith(RATING_TAG_PREFIX)


def _is_our_link(link: dict) -> bool:
    label = link.get("label", "")
    return label.startswith("★") and "Goodreads" in label


def merge_metadata(existing_tags, existing_links, new_tags, new_link):
    """Idempotent read-modify-write: drop our previous rating tags + Goodreads
    link, append the new ones, leave all other metadata untouched.
    Returns (tags, links) — the FULL arrays for the PATCH (PATCH replaces fields).
    """
    tags = [t for t in (existing_tags or []) if not _is_rating_tag(t)]
    seen, deduped = set(), []
    for t in tags + list(new_tags):
        if t not in seen:
            seen.add(t)
            deduped.append(t)
    links = [l for l in (existing_links or []) if not _is_our_link(l)]
    if new_link:
        links.append(new_link)
    return deduped, links
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: PASS (18 tests total)

- [ ] **Step 5: Commit**

```bash
git add applications/komga/scripts/komga_ratings.py applications/komga/scripts/test_komga_ratings.py
git commit -m "feat(komga): build tags/link + idempotent metadata merge"
```

---

## Task 5: I/O script `rate_comics.py` (env + Komga + Goodreads clients)

**Files:**
- Create: `applications/komga/scripts/rate_comics.py`

No unit tests (pure I/O); validated by a live smoke run in Step 3.

- [ ] **Step 1: Write the script**

Create `applications/komga/scripts/rate_comics.py`:

```python
#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx"]
# ///
"""Backfill Goodreads ratings into Komga as filter tags + a Goodreads weblink.

Reads credentials from applications/komga/.env (KOMGA_BASE_URL, KOMGA_API_KEY).
Ratings are written to Komga's DB only (never the .cbz files); tagsLock/linksLock
protect them from a file-based metadata refresh.

See: docs/superpowers/specs/2026-06-01-komga-ratings-design.md

Usage:
    uv run rate_comics.py --dry-run --limit 100     # match + audit CSV, no writes
    uv run rate_comics.py --limit 100               # write first 100
    uv run rate_comics.py                           # full backfill (skips already-rated)
    uv run rate_comics.py --refresh                 # re-rate already-rated series too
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
    RATING_TAG_PREFIX,
    build_goodreads_link,
    build_rating_tags,
    extract_writer,
    merge_metadata,
    pick_best,
)

GR_AUTOCOMPLETE = "https://www.goodreads.com/book/auto_complete"
GR_BASE = "https://www.goodreads.com"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/120.0 Safari/537.36")


def load_env() -> tuple[str, str]:
    env = Path(__file__).resolve().parents[1] / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    base = os.environ.get("KOMGA_BASE_URL")
    key = os.environ.get("KOMGA_API_KEY")
    if not base or not key:
        sys.exit("Missing KOMGA_BASE_URL / KOMGA_API_KEY (check applications/komga/.env)")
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


def goodreads_lookup(client: httpx.Client, title: str, author: str) -> list[dict]:
    q = f"{title} {author}".strip()
    try:
        r = client.get(GR_AUTOCOMPLETE, params={"format": "json", "q": q},
                       headers={"User-Agent": UA}, timeout=20.0)
    except httpx.HTTPError:
        return []
    if r.status_code != 200:
        return []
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


def already_rated(series: dict) -> bool:
    return any(t.startswith(RATING_TAG_PREFIX)
               for t in series["metadata"].get("tags", []))
```

- [ ] **Step 2: Verify the module imports cleanly**

Run: `cd applications/komga/scripts && uv run --with httpx python -c "import rate_comics; print('ok')"`
Expected: prints `ok` (no syntax/import errors)

- [ ] **Step 3: Smoke-test the I/O against live services (2 series, read-only)**

Run this one-off check (does NOT write to Komga):

```bash
cd applications/komga/scripts && uv run --with httpx python -c "
import rate_comics as rc, httpx, itertools
base, key = rc.load_env()
with httpx.Client() as c:
    for s in itertools.islice(rc.iter_series(c, base, key), 2):
        sid, title = s['id'], s['metadata']['title']
        author = rc.first_book_author(c, base, key, sid)
        cands = rc.goodreads_lookup(c, title, author)
        print(f'{title!r} author={author!r} candidates={len(cands)} first={cands[0].get(\"title\") if cands else None}')
"
```
Expected: two lines printed, each with a non-zero candidate count for well-known titles and a plausible first match. Confirms Komga paging, author extraction, and the Goodreads endpoint all work.

- [ ] **Step 4: Commit**

```bash
git add applications/komga/scripts/rate_comics.py
git commit -m "feat(komga): rate_comics I/O layer (Komga + Goodreads clients)"
```

---

## Task 6: `rate_comics.py` CLI + main loop + audit CSV

**Files:**
- Modify: `applications/komga/scripts/rate_comics.py`

- [ ] **Step 1: Append the CLI and main loop**

Append to `applications/komga/scripts/rate_comics.py`:

```python
AUDIT_FIELDS = ["series_id", "komga_title", "komga_author", "gr_title",
                "gr_author", "gr_book_id", "avg_rating", "votes", "bucket_tags",
                "confidence", "action"]


def process_series(client, base, key, series, *, min_votes, dry_run):
    """Return an audit row dict for one series (and write to Komga unless dry_run)."""
    sid = series["id"]
    md = series["metadata"]
    title = md["title"]
    author = first_book_author(client, base, key, sid)
    candidates = goodreads_lookup(client, title, author)
    best, confidence = pick_best(candidates, title, author, min_votes)

    row = {f: "" for f in AUDIT_FIELDS}
    row.update(series_id=sid, komga_title=title, komga_author=author)

    if best is None:
        row["action"] = "skipped:no-match"
        return row

    avg_str = str(best.get("avgRating") or "0")
    votes = int(best.get("ratingsCount") or 0)
    book_url = f"{GR_BASE}{best.get('bookUrl', '')}"
    new_tags = build_rating_tags(float(avg_str), confidence)
    new_link = build_goodreads_link(avg_str, votes, book_url)
    tags, links = merge_metadata(md.get("tags", []), md.get("links", []),
                                 new_tags, new_link)

    row.update(gr_title=best.get("bookTitleBare") or best.get("title") or "",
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
    ap.add_argument("--min-votes", type=int, default=10, help="min Goodreads ratings (default 10)")
    ap.add_argument("--sleep", type=float, default=1.0, help="seconds between Goodreads calls")
    ap.add_argument("--audit", default=str(Path(__file__).with_name("rating-audit.csv")),
                    help="audit CSV output path")
    args = ap.parse_args()

    base, key = load_env()
    processed = 0
    counts = {"written": 0, "dry-run": 0, "skipped:no-match": 0, "skipped:already-rated": 0}

    with httpx.Client(timeout=30.0) as client, \
            open(args.audit, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=AUDIT_FIELDS)
        writer.writeheader()
        for series in iter_series(client, base, key):
            if args.limit is not None and processed >= args.limit:
                break
            if already_rated(series) and not args.refresh:
                counts["skipped:already-rated"] += 1
                continue
            row = process_series(client, base, key, series,
                                 min_votes=args.min_votes, dry_run=args.dry_run)
            writer.writerow(row)
            counts[row["action"]] = counts.get(row["action"], 0) + 1
            processed += 1
            print(f"[{processed}] {row['komga_title']} -> {row['action']} "
                  f"{row['bucket_tags']} ({row['votes']} votes, {row['confidence']})")
            time.sleep(args.sleep)

    print("\n=== Summary ===")
    for k, v in counts.items():
        print(f"  {k}: {v}")
    print(f"  audit CSV: {args.audit}")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Verify the script parses and shows help**

Run: `cd applications/komga/scripts && uv run rate_comics.py --help`
Expected: argparse help text listing `--limit`, `--dry-run`, `--refresh`, `--min-votes`, `--sleep`, `--audit`.

- [ ] **Step 3: Dry-run on 3 series (no writes)**

Run: `cd applications/komga/scripts && uv run rate_comics.py --dry-run --limit 3 --sleep 1`
Expected: 3 `[n] ... -> dry-run` lines, a summary, and `rating-audit.csv` written with 3 data rows. No Komga writes.

- [ ] **Step 4: Inspect the audit CSV**

Run: `column -t -s, applications/komga/scripts/rating-audit.csv | head`
Expected: readable rows; matched Goodreads titles look plausible for the 3 series.

- [ ] **Step 5: Commit**

```bash
git add applications/komga/scripts/rate_comics.py
git commit -m "feat(komga): rate_comics CLI, main loop, audit CSV"
```

---

## Task 7: Document the script in the Komga README

**Files:**
- Modify: `applications/komga/README.md`

- [ ] **Step 1: Add a Ratings section**

Add this section to `applications/komga/README.md` (after "Common Operations"):

```markdown
## Ratings (Goodreads)

Series can be rated from Goodreads via `scripts/rate_comics.py`. Ratings are
written to Komga's DB only (never the `.cbz` files):

- **Filter tag** `rating:<bucket>` (fifth-star buckets, e.g. `rating:4.2`) — filter
  the library by rating in the Komga UI.
- **Weblink** `★ <avg> · Goodreads (<votes>)` on the series page — exact score,
  click-through to Goodreads.
- **`rating:check`** tag on low-confidence matches (no author match) — review these.

`tagsLock`/`linksLock` are set so a metadata refresh-from-files won't overwrite them.

```bash
source applications/komga/.env
cd applications/komga/scripts

uv run rate_comics.py --dry-run --limit 100   # match + audit CSV, no writes
uv run rate_comics.py --limit 100             # write first 100
uv run rate_comics.py                         # full backfill (skips already-rated)
uv run rate_comics.py --refresh               # re-rate everything

# unit tests
uv run --with pytest pytest test_komga_ratings.py -v
```

Each run writes `scripts/rating-audit.csv` (matched Goodreads title/author/id,
score, votes, confidence) for auditing matches. Default `--min-votes` is 10.
Source: the Goodreads `auto_complete` JSON endpoint (no API key).
```

- [ ] **Step 2: Commit**

```bash
git add applications/komga/README.md
git commit -m "docs(komga): document Goodreads ratings script"
```

---

## Task 8: Verification run on ~100 series, then full backfill

**Files:** none (operational task).

- [ ] **Step 1: Run all unit tests**

Run: `uv run --with pytest pytest applications/komga/scripts/test_komga_ratings.py -v`
Expected: all tests PASS (18).

- [ ] **Step 2: Dry-run on 100 series and audit**

Run: `cd applications/komga/scripts && uv run rate_comics.py --dry-run --limit 100`
Then inspect:
```bash
echo "rows:"; tail -n +2 rating-audit.csv | wc -l
echo "no-match:"; grep -c 'skipped:no-match' rating-audit.csv
echo "low-confidence:"; grep -c ',low,' rating-audit.csv
column -t -s, rating-audit.csv | less -S   # eyeball matches
```
Expected: ~80%+ matched, `low` rows concentrated on adaptations/ambiguous titles. If matching looks systematically wrong, STOP and revisit `pick_best` before writing.

- [ ] **Step 3: Real write of the 100-series batch**

Run: `cd applications/komga/scripts && uv run rate_comics.py --limit 100`
Expected: ~written count matches the dry-run; summary printed.

- [ ] **Step 4: Spot-check in the Komga UI**

Open `https://komga.p2lab.com`, filter by a `rating:` tag, open 2-3 rated series:
- the `rating:X.X` tag is present,
- the `★ … · Goodreads (…)` link is present and resolves to the correct book,
- `rating:check`-tagged series do look like ambiguous/adaptation matches.

Expected: tags + links present and correct. If a class of mismatches shows up, fix `pick_best`/threshold and re-run with `--refresh --limit 100`.

- [ ] **Step 5: Full backfill**

Run: `cd applications/komga/scripts && uv run rate_comics.py`
Expected: processes the remaining ~1765 series (already-rated 100 are skipped), summary printed, `rating-audit.csv` covers the full run. (~30-40 min at 1s/series.)

- [ ] **Step 6: Final audit**

Run:
```bash
cd applications/komga/scripts
echo "written:"; grep -c ',written' rating-audit.csv
echo "no-match:"; grep -c 'skipped:no-match' rating-audit.csv
echo "check-flagged:"; grep -c 'rating:check' rating-audit.csv
```
Expected: coverage in line with the spike (~80% rated). Note the `rating:check` count to the user for optional manual review.

---

## Self-Review Notes

- **Spec coverage:** source (Goodreads auto_complete) → Tasks 5/6; series granularity + representative match → Tasks 2/3; min-votes=10 → Task 3/6; fifth-star buckets → Task 1; tag+link storage → Task 4/6; `rating:check` low-confidence → Tasks 3/4/6; idempotency + locks → Task 4/6; `--limit`/`--dry-run`/`--refresh`/audit CSV → Task 6; verification-first rollout → Task 8; DB-not-files + docs → Task 7. All covered.
- **No placeholders:** all steps contain complete code and exact commands.
- **Type consistency:** function names/signatures in the contracts section match their use in `process_series`/`main` (`pick_best` returns `(best|None, confidence)`; `merge_metadata` returns `(tags, links)`; `build_goodreads_link(avg_str, votes, book_url)`).
