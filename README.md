# comics-komga-ratings

> Backfill **Goodreads ratings** into a [Komga](https://komga.org) comic library as
> filterable per-series tags + a clickable Goodreads weblink.

Sibling of [`comics-komga-frontend`](https://github.com/perelin/comics-komga-frontend).
Targets the p2lab Komga instance (`https://komga.p2lab.com`).

## What it does

For each series in Komga, it finds the matching Goodreads book and writes (via
the Komga API, to Komga's DB — never the `.cbz` files):

- **Filter tag** `rating:<bucket>` — the Goodreads average rounded to the nearest
  0.05, two decimals, e.g. `rating:4.15`. Lets you filter the library by rating in
  the Komga UI.
- **Weblink** `★ <avg> · Goodreads (<votes>)` on the series page — exact score,
  click-through to the Goodreads book.
- **`rating:check`** tag on low-confidence matches (no author match) or
  thin/single-issue matches — surface these for manual review.

`tagsLock`/`linksLock` are set so a Komga "refresh metadata from files" pass
won't overwrite the values.

> This `rating:<bucket>` + Goodreads-link convention is the contract the
> [`comics-komga-frontend`](https://github.com/perelin/comics-komga-frontend)
> reads. See [`docs/design-spec.md`](docs/design-spec.md) for the full design.

## Source: Goodreads `auto_complete`

Validated by a coverage spike against a representative sample of the library:

| Source | Coverage (any rating) | Notes |
|---|---|---|
| Google Books API | 0% | `averageRating` effectively deprecated — dead |
| OpenLibrary API | ~11% solid | clean API but thin + poor title-only precision |
| **Goodreads `auto_complete`** | **~87%** | winner; JSON endpoint, no HTML scraping |

The Goodreads *search* endpoint is Cloudflare-blocked, but
`https://www.goodreads.com/book/auto_complete?format=json&q=<title> <author>`
returns `avgRating`, `ratingsCount`, `bookUrl`, and `author.name` in one request.

## Usage

Requires [`uv`](https://docs.astral.sh/uv/). Set up credentials first:

```bash
cp .env.example .env          # then fill in KOMGA_API_KEY (pass show services/komga/api-key)
```

```bash
uv run rate_comics.py --dry-run --limit 100   # match + audit CSV, no writes
uv run rate_comics.py --limit 100             # write first 100
uv run rate_comics.py                         # full backfill (skips already-rated)
uv run rate_comics.py --refresh               # re-rate already-rated series too

# unit tests
uv run --with pytest pytest test_komga_ratings.py -v
```

Flags: `--min-votes` (default **25** — minimum Goodreads ratings before a series
is rated), `--sleep` (throttle between Goodreads calls), `--audit` (CSV path),
`--dry-run`, `--limit`, `--refresh`.

Each run writes `rating-audit.csv` (Komga title → matched Goodreads
title/author/id, score, votes, bucket, confidence) for auditing matches.

## Status

The full library has already been backfilled (~1573 / 1934 series rated, ~81%;
651 flagged `rating:check`). Re-runs only process newly-added series unless
`--refresh` is passed.

## Layout

- `komga_ratings.py` — pure, dependency-free decision logic (bucketing, matching,
  confidence, idempotent metadata merge). Unit-tested.
- `rate_comics.py` — uv single-file CLI: Komga + Goodreads I/O, main loop, audit CSV.
- `test_komga_ratings.py` — pytest unit tests for the pure logic.
- `docs/` — design spec + original implementation plan.
