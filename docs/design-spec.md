# Komga Ratings — Design Spec

**Date:** 2026-06-01
**Status:** Implemented; this document is the **v1 design record for the
`rating:*` convention only** (see scope note).
**Domain:** originally `applications/komga/`; now the standalone repo
`comics-komga-ratings` — the `applications/komga/scripts/` paths below are
historical.

## Scope note (added 2026-07-24)

The repo has since grown from a ratings backfiller into a **Komga metadata
enricher with two independent tag conventions**:

| Convention | Writer | Design doc |
|---|---|---|
| `rating:<bucket>` + `rating:check` + Goodreads weblink | `rate_comics.py` / `komga_ratings.py` | this document |
| `format:<kind>` + `format:mixed` flag | `classify_formats.py` / `komga_formats.py` | [format-classifier-spec.md](format-classifier-spec.md) |

The two passes are deliberately decoupled: each strips and rewrites **only its
own tag prefix**, and the format pass sends no `links` field, so neither can
destroy the other's data (grill finding F1). The format pass also runs its own
skip gate instead of riding `already_rated()`, which would have skipped ~79 % of
series (F2). Format classification needs no external API.

Two corrections to the design below, from later work:

- **§3 quality threshold:** the shipped default was `--min-votes 25`
  (`rate_comics.py`), not the 10 specified here; 10 was the v1 value.
  **Update 2026-08-31:** the default is 10 again — a live floor experiment
  (`experiment_floor.py`, 228-series sample) showed 25 excludes correct thin
  editions (the trigger: *Foul Play and Other Stories* was matched to a
  Shakespeare school reader because both true editions have < 25 votes) while
  0 admits 1-vote noise. Matching moved to similarity-first selection with a
  garbage guard (`SIM_FLOOR` in `komga_ratings.py`); author matches are now a
  tie-break/confidence signal, no longer a pool filter.
- **§2 matching** weaknesses are documented in
  [review-2026-07-24-rating-coverage.md](review-2026-07-24-rating-coverage.md)
  (arbitrary volume choice, over-aggressive `rating:check`, nomatch causes). The
  proposed fixes were **deferred** — see M1–M8 in
  [plan-review-2026-07-24-grill.md](plan-review-2026-07-24-grill.md). The
  2026-08-31 update implements the pool-selection part (M5-adjacent) and the
  garbage guard; franchise-prefix disambiguation (M3) remains open.

## Goal

Add ratings to the Komga comic library (~1865 series, predominantly Western
comics / graphic novels) so that **while browsing, the user can see and filter
which comics are well-rated** — primarily a "what should I read next" decision
aid.

## Background & Constraints

- **Komga has no native rating field.** The `SeriesMetadataDto` exposes only
  `tags`, `genres`, `sharingLabels`, `links`, `summary` (+ per-field `*Lock`
  flags). There is no numeric user-rating field and no star UI.
- **Komga cannot sort numerically by a tag value.** Ratings can be *filtered*
  (by tag/sharingLabel) but not *sorted* "best first" in the UI.
- The library is almost entirely Western comics/graphic novels (DC, Image, Dark
  Horse, Boom!, …), with very few manga. This rules out manga-native APIs
  (AniList/MAL).

## Source Decision (validated by spikes)

Two spikes were run against the same representative 100-series sample
(5 pages × 20, spread across the alphabet):

| Source | Any rating | ≥10 votes | ≥50 votes | Notes |
|---|---|---|---|---|
| Google Books API | **0 / 100** | 0 | 0 | `averageRating` effectively deprecated — dead for this purpose |
| OpenLibrary API | 30 / 100 | 11 | — | Clean API but thin + poor precision on title-only matching |
| **Goodreads (`auto_complete`)** | **87 / 100** | ~80 | **69** | Winner — 6× better coverage |

**Chosen source: Goodreads via the `auto_complete` JSON endpoint.**

- Endpoint: `https://www.goodreads.com/book/auto_complete?format=json&q=<title> <author>`
- The Goodreads *search* endpoint is Cloudflare-blocked (HTTP 202, empty body),
  but `auto_complete` returns HTTP 200 JSON containing everything needed in a
  **single request**: `avgRating`, `ratingsCount`, `bookId`, `bookUrl`,
  `title` / `bookTitleBare`, and `author.name`. No HTML scraping required.
- Requires a browser-like `User-Agent` header.

### Known failure modes (accepted, mitigated)

1. **Novel adaptations match the prose novel, not the comic.** e.g. "Anne Rice's
   Interview with the Vampire" → the novel (660k votes). Rating is still
   informative but is the wrong edition.
2. **Occasional wrong volume/author** when the author filter finds no match and
   the picker falls back to most-rated.

Mitigation: a minimum-votes threshold, storing the matched title in the link
text (so the user sees *what* was matched), and a `rating:check` tag flag on
low-confidence (author-mismatch / fallback) matches.

## Design

### 1. Granularity

**One rating per series.** Most of the library is single-volume trades/graphic
novels (1:1). For genuine multi-volume series, a single **representative
volume** is matched and its rating applied to the series.

### 2. Matching (series → Goodreads book)

For each series:

1. Pull the writer/author from the series' first book
   (`/api/v1/series/{id}/books?size=1&sort=metadata.numberSort,asc`,
   prefer `authors[].role == "writer"`).
2. Query `auto_complete` with `"<series title> <author>"`.
3. Score candidate results by:
   - **(a)** author-name token match against the Komga author (primary),
   - **(b)** title similarity to the Komga series title,
   - **(c)** `ratingsCount` as tie-break.
4. Select the best candidate.
5. **Confidence:** `high` if the author matched; `low` (→ `rating:check` tag) if
   the pick came from the no-author-match fallback.

### 3. Quality threshold

Only write a rating when **`ratingsCount` ≥ 10**. Below threshold → series stays
unrated (no `rating:*` tag, no link). Avoids "5.00 (1 vote)" noise.

### 4. Storage in Komga (per series)

Written via `PATCH /api/v1/series/{id}/metadata`:

- **Filter tag** `rating:<bucket>` where bucket = `avgRating` rounded to the
  nearest **0.05**, two decimals, e.g. `4.13 → rating:4.15`,
  `3.66 → rating:3.65`. Buckets range `rating:1.00` … `rating:5.00`. Two decimals
  keep tags lexically sortable (`rating:4.05 < rating:4.10`). Lets the user
  filter "show me `rating:4.15` and up" in the Komga UI.
- **Weblink** on the series page: name `★ <avg> · Goodreads (<votes>)`
  (e.g. `★ 4.15 · Goodreads (367k)`), URL = the real Goodreads book page
  (`https://www.goodreads.com<bookUrl>`). Exact score visible + click-through.
- **`rating:check`** tag added when match confidence is `low`, so suspect
  matches (incl. novel-adaptation cases) can be reviewed and corrected.

### 5. Idempotency & locks

- **Re-runs are non-destructive to other data.** On each write, remove any
  existing `rating:*` tags (incl. `rating:check`) and the existing Goodreads
  rating link, then add the freshly computed ones. Other tags and links are
  preserved untouched.
- Set **`tagsLock = true`** and **`linksLock = true`** on written series so a
  Komga "refresh metadata from files" pass does not clobber our values.
  Trade-off: other automatic tag/link imports into these fields are also locked;
  acceptable given the library's tags are currently empty and this script is the
  primary writer of these fields.

### 6. Execution & audit

- **Script** in `applications/komga/scripts/` (Python), driven by
  `applications/komga/.env` (`KOMGA_BASE_URL`, `KOMGA_API_KEY`).
- **Backfill** across all ~1865 series, politely rate-limited (short sleep
  between Goodreads calls). **Resumable**: skips already-rated series unless
  `--refresh` forces re-evaluation.
- **`--limit N` flag** and a **`--dry-run` flag**:
  - `--dry-run` does matching + audit CSV only, **no writes to Komga**.
  - `--limit N` caps how many series are processed in one run.
- **Verification-first rollout (required):**
  1. First run on **~100 series** (`--limit 100`) — ideally `--dry-run` first to
     inspect the audit CSV, then a real write of those 100.
  2. **Audit** the CSV (coverage, confidence flags, eyeball false matches) and
     spot-check a handful in the Komga UI (tag + link present, link resolves).
  3. Only after that looks good: run the **full backfill** over all series.
- **Audit CSV** written each run: Komga series id + title, matched Goodreads
  title/author/bookId, avgRating, ratingsCount, bucket, confidence. For
  eyeballing matches and finding false positives.
- Run model: manual / on-demand. Ratings drift slowly, so a quarterly cron is a
  possible later addition (out of scope for v1).

## Out of scope (v1)

- Per-book (per-volume) ratings.
- Writing `CommunityRating` into ComicInfo.xml inside the `.cbz` files — Komga
  does not surface that field, so it would not help the browse goal (portability
  only). Can be revisited if a different reader is introduced.
- Automatic cron scheduling.
- A second source / multi-source merge (Goodreads coverage is sufficient).

## Success criteria

- ≥ ~80% of series with a real Goodreads presence receive a `rating:*` tag +
  Goodreads link.
- The user can filter the Komga library by rating bucket and click through to
  the Goodreads page from a series.
- Re-running the script updates ratings without duplicating or destroying other
  metadata.
- Low-confidence matches are flagged (`rating:check`) and listed in the audit
  CSV.
