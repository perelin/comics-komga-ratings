# comics-komga-ratings

> Backfill **Goodreads ratings** into a [Komga](https://komga.org) comic library
> as filterable per-series tags + a clickable Goodreads weblink.

A small, standalone tool that enriches your Komga library with ratings. Komga
has no native rating field, so this writes ratings as a tag + link convention
that any client can read and filter on — including its sibling project, the
[`comics-komga-frontend`](https://github.com/perelin/comics-komga-frontend)
power-user UI.

> **Status: alpha.** Works and has been used against a full ~1900-series
> library, but it's a personal tool shared as-is: one-shot config, minimal
> hand-holding, and matching is best-effort (see confidence flagging below).
> Feedback and issues welcome.

## What it does

For each series in Komga, it finds the matching Goodreads book and writes (via
the Komga REST API, to Komga's database — **never touching your `.cbz` files**):

- **Filter tag** `rating:<bucket>` — the Goodreads average rounded to the nearest
  0.05, two decimals, e.g. `rating:4.15`. Lets you filter the library by rating in
  the Komga UI.
- **Weblink** `★ <avg> · Goodreads (<votes>)` on the series page — exact score,
  click-through to the Goodreads book.
- **`rating:check`** tag on low-confidence matches (no author match) or
  thin/single-issue matches — surface these for manual review.

`tagsLock`/`linksLock` are set so a Komga "refresh metadata from files" pass
won't overwrite the values. Re-runs are idempotent and skip already-rated series
unless `--refresh` is passed.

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

> Note: `auto_complete` is an undocumented, unofficial Goodreads endpoint with no
> stability guarantee. The tool throttles between calls (`--sleep`) — please be a
> considerate client and keep request volume low.

## Requirements

- A running [Komga](https://komga.org) server and a Komga **API key**
  (Komga → *Account Settings* → *API Keys*).
- [`uv`](https://docs.astral.sh/uv/) (the script declares its own dependencies).

## Usage

```bash
git clone https://github.com/perelin/comics-komga-ratings.git
cd comics-komga-ratings
cp .env.example .env          # fill in KOMGA_BASE_URL + KOMGA_API_KEY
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
`--dry-run`, `--limit`, `--refresh`, `--ntfy` (optional [ntfy](https://ntfy.sh)
URL for a run-summary push).

Each run writes `rating-audit.csv` (Komga title → matched Goodreads
title/author/id, score, votes, bucket, confidence) so you can audit matches —
start with `--dry-run` and skim it before writing anything.

## The convention (contract for clients)

The `rating:<bucket>` tag + `★ … · Goodreads` link is a stable convention any
Komga client can consume. The
[`comics-komga-frontend`](https://github.com/perelin/comics-komga-frontend)
parses it into a star display + Goodreads click-through. See
[`docs/design-spec.md`](docs/design-spec.md) for the full design.

## Layout

- `komga_ratings.py` — pure, dependency-free decision logic (bucketing, matching,
  confidence, idempotent metadata merge). Unit-tested.
- `rate_comics.py` — uv single-file CLI: Komga + Goodreads I/O, main loop, audit CSV.
- `test_komga_ratings.py` — pytest unit tests for the pure logic.
- `docs/` — design spec + implementation plan.

## License

[MIT](LICENSE) © Sebastian Patino-Lang

Independent project, not affiliated with or endorsed by Komga or Goodreads.
