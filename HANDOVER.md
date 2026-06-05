# HANDOVER — comics-komga-ratings

For the next agent/developer picking this up. Read this before editing or re-running.

## TL;DR

A standalone tool that backfills **Goodreads ratings** into the p2lab Komga
library (`https://komga.p2lab.com`) as per-series **`rating:<bucket>` tags** +
a **Goodreads weblink**, written via the Komga API into Komga's DB.

**It already ran a full backfill (twice).** Current live state (verified against
the Komga API, 2026-06-04): **~1614 / 1989 series rated (~81%)**, of which **678
carry a `rating:check`** flag (low-confidence or thin/single-issue matches).
Buckets are **0.05-resolution, two decimals** (`rating:4.15`); the distribution
is a clean bell curve peaking at `rating:3.85`. Series Goodreads cannot match
carry a **`rating:nomatch`** tag (locked, like the rating tags): incremental runs
skip them (no redundant Goodreads queries), and the frontend renders no star
because the tag contains no digits.

The tool is only needed again for **re-runs** (new series) or **`--refresh`**.

## Recent changes (2026-06-04) — bucket granularity 0.2 → 0.05

**What & why:** the user wanted finer-grained rating filters in Komga, so the
bucket resolution went from 0.2 (11 buckets) to **0.05** (~50 buckets).
`rating_bucket_tag` now does `round(avg*20)/20` and emits **two-decimal,
zero-padded** tags (`rating:4.15`) so they stay lexically sortable. A full
`--refresh` re-bucketed the live library (1613 series rewritten, 0 errors).

This was a **two-repo change** — the consumer `comics-komga-frontend` had a
parser regex pinned to one decimal that would have dropped the new tags:
- `mapping.ts`: `RATING_RE` widened to `/^rating:(\d(?:\.\d{1,2})?)$/` (reads
  both legacy `rating:4.2` and new `rating:4.15`).
- `Stars.tsx`: display switched to `toFixed(2)` so 0.05 buckets are visible.
- Built + deployed to `comics.p2lab.com` (served bundle verified).

Both repos: committed, merged to `main`, pushed. See git log for commits.

## Quick start

```bash
cd ~/code/comics-komga-ratings
cp .env.example .env          # fill KOMGA_API_KEY:  pass show services/komga/api-key
uv run --with pytest pytest test_komga_ratings.py -v   # 21 tests, all green

uv run rate_comics.py --dry-run --limit 5   # read-only sanity check (no writes)
uv run rate_comics.py                        # incremental: only rates NOT-yet-rated series
uv run rate_comics.py --refresh              # re-rate everything (~30-40 min, ~1989 series)
```

Requires `uv` (`brew install uv`). The script is a uv single-file script (PEP 723);
deps (`httpx`) are auto-installed on run.

## What we did (the story)

1. **Goal:** ratings the user can browse/filter in Komga to decide what to read.
   Komga has **no native rating field**, so ratings live as tags/links.
2. **Source spike** (against a representative sample) decided the source:
   | Source | Coverage | Verdict |
   |---|---|---|
   | Google Books API | **0%** | `averageRating` is effectively dead — unusable |
   | OpenLibrary API | ~11% solid | clean but thin + poor title-only precision |
   | **Goodreads `auto_complete`** | **~87%** | **chosen** — JSON, one request, no scraping |
3. Built pure logic (`komga_ratings.py`, TDD, 21 tests) + uv CLI (`rate_comics.py`).
4. Verified via dry-run on 100 series, then a real 100-series write, then full backfill.
5. Extracted from the `agents` monorepo into this standalone repo (sibling of
   `comics-komga-frontend`). The `agents` repo keeps only a pointer in
   `applications/komga/README.md`.

## Architecture (as-built)

- **`komga_ratings.py`** — pure, stdlib-only decision logic. No I/O, fully unit-tested.
  - `rating_bucket_tag(avg)` → `rating:4.15` (round to nearest 0.05, two decimals)
  - `extract_writer`, `author_matches`, `title_similarity` (token-based)
  - `pick_best(candidates, title, author, min_votes)` → `(best|None, "high"|"low")`
    — filters by min_votes, prefers author-name match (→ "high"), else falls back
    to most-rated eligible (→ "low"); tie-breaks on title similarity then votes.
  - `is_thin_match(gr_title, votes, min_votes)` → True for single issues (`#\d` in
    title) or `votes < min_votes*5` — drives the extra `rating:check` flag.
  - `build_rating_tags`, `build_goodreads_link`, `merge_metadata` (idempotent).
- **`rate_comics.py`** — I/O + orchestration: pages Komga series, pulls the writer
  from each series' first book, queries Goodreads, PATCHes series metadata, writes
  an audit CSV. CLI flags below.
- **What gets written per series** (via `PATCH /api/v1/series/{id}/metadata`):
  - tag `rating:<bucket>` (+ `rating:check` if low-confidence/thin)
  - weblink `★ <avg> · Goodreads (<votes>)` → the Goodreads book page
  - `tagsLock=true`, `linksLock=true` (so a "refresh from files" won't clobber)

## CLI flags

`--dry-run` (match + audit CSV, no writes) · `--limit N` · `--refresh` (re-rate
already-rated) · `--min-votes` (default **25**) · `--sleep` (throttle, default 1.0s,
only sleeps after a successful Goodreads hit) · `--audit PATH` (default `rating-audit.csv`).

Each run writes `rating-audit.csv`: `series_id, komga_title, komga_author,
gr_title, gr_author, gr_book_id, avg_rating, votes, bucket_tags, confidence, action`.
`action` ∈ `written | dry-run | skipped:no-match | skipped:already-rated | skipped:bad-data | error`.

## Non-obvious gotchas (read before editing)

- **Goodreads `/search` is Cloudflare-blocked** (HTTP 202, empty body). Only the
  **`auto_complete` JSON endpoint** works, and it needs a browser `User-Agent`.
  Don't "fix" it to use the search page — that path is dead.
- **Adaptations match the prose novel, not the comic.** e.g. "Anne Rice's Interview
  with the Vampire" matches the novel (660k votes). Rating is informative but wrong
  edition. These are *not* always `rating:check` (author matches → "high"). Known
  limitation; improving it would mean detecting prose-novel matches.
- **`--limit` walks titleSort order (A→Z).** The first ~100 are a pessimistic
  corner (obscure Dark Horse "Aliens" / "Abe Sapien" minis with thin Goodreads
  data). Don't judge overall precision from the A-A slice.
- **`min_votes=25` was a deliberate choice** (coverage vs precision). Lower = more
  noisy single-issue matches; higher = less coverage. The `rating:check` thin-flag
  (`#N` or `votes < min_votes*5`) is the safety net so noisy matches stay reviewable.
- **Idempotency:** `merge_metadata` strips prior `rating:*` tags + our `★…Goodreads`
  link before re-adding, and preserves all other tags/links. `already_rated` skips
  series that already have a `rating:*` tag (unless `--refresh`). Safe to re-run.
- **Robustness:** per-series `httpx.HTTPError` is caught → `action=error`, run
  continues (errored series are untagged, so a rerun retries them). CSV is
  line-buffered. `float(avgRating)` is guarded → `skipped:bad-data`.
- **`.env` is read from the repo root** (`load_env` uses `Path(__file__).parent`).
  If you move `rate_comics.py` into a subdir, fix that path.
- **0.05 buckets** (`round(avg*20)/20`, two decimals, e.g. `rating:4.15`). The
  banker's-rounding tie-break is unreachable: an exact half at 0.05 resolution is
  `x.x25`/`x.x75` (3 decimals), and Goodreads averages only have 2. Tags are
  zero-padded to two decimals so they sort lexically (`rating:4.05 < rating:4.10`).
- **Format note:** the 2026-06-04 `--refresh` re-bucketed the whole library to
  0.05. One series still shows a legacy one-decimal `rating:3.8` — it was rated in
  the first backfill but `no-match`ed on the refresh, so its old tag was never
  overwritten (`merge_metadata` only rewrites on a hit). Harmless: the frontend
  parser accepts both formats (`\.\d{1,2}`).

## Suggested next steps / backlog

1. **Review the 678 `rating:check` series.** Either filter `rating:check` in the
   Komga UI, or regenerate a full audit read-only: `uv run rate_comics.py --dry-run
   --refresh` then `grep rating:check rating-audit.csv`. Fix/clear false matches
   (the prose-novel adaptations are the main offenders). **This is the top open
   task** — nothing has been reviewed yet.
2. **`--unrate` cleanup (not built yet).** There is currently no one-shot "remove
   all ratings" — it would PATCH each rated series to drop `rating:*` tags + the
   Goodreads link and clear the locks. Worth adding as a safety net before any
   large `--refresh`.
3. **Periodic refresh — DONE / automated.** CT 101 runs `rate_comics.py` via
   systemd timers: hourly incremental + monthly `--refresh`. New series that
   Goodreads can't match get a `rating:nomatch` marker, so hourly runs only query
   Goodreads for genuinely new series; the monthly `--refresh` retries the
   no-matches. ntfy alerts fire only on written/error. See `deploy/DEPLOY.md` and
   `docs/superpowers/specs/2026-06-05-ratings-automation-design.md`.
4. **Better matching (optional):** detect prose-novel matches for adaptations;
   optionally per-book (per-volume) ratings instead of one per series.

## References

- `README.md` — usage overview.
- `docs/design-spec.md` — full design + decisions (the canonical `rating:X.X` +
  Goodreads-link convention contract).
- `docs/implementation-plan.md` — the original TDD build plan (historical; paths
  reference the old monorepo location).
- **Consumer:** `comics-komga-frontend` reads the `rating:X.X` tag + Goodreads link.
- **Monorepo pointer:** `agents` repo → `applications/komga/README.md` ("Ratings (separate repo)").
- Komga API spec: `agents` repo → `applications/komga/api-docs.yaml`.
