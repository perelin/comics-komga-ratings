# comics-komga-ratings

> Enrich a [Komga](https://komga.org) comic library with filterable per-series
> metadata: **Goodreads ratings** (tag + clickable weblink) and **publication
> format** tags (singles / TPB / omnibus / one-shot / OGN).

A small, standalone toolset that enriches your Komga library. Komga has no
native rating or format field, so this writes both as tag conventions that any
client can read and filter on — including its sibling project, the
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
uv run rate_comics.py --retry-nomatch         # retry only rating:nomatch series
uv run rate_comics.py --retry-check           # re-rate only rating:check-flagged series
uv run rate_comics.py --ids suspects.txt      # re-rate exactly these series (dry-run first!)
uv run rate_comics.py --ids suspects.txt --dry-run

# unit tests
uv run --with pytest pytest test_komga_ratings.py -v
```

Flags: `--min-votes` (default **10** — minimum Goodreads ratings before a series
is rated; chosen over 0/25 by a live floor experiment: 0 admits 1-vote noise,
25 excludes correct thin editions), `--sleep` (throttle between Goodreads
calls), `--audit` (CSV path), `--dry-run`, `--limit`, `--refresh`,
`--retry-nomatch` / `--retry-check` (re-query only series marked
`rating:nomatch` / flagged `rating:check` — much cheaper than a full
`--refresh`), `--ids` (re-rate exactly the listed series ids, bypassing the
already-rated skip), `--ntfy` (optional [ntfy](https://ntfy.sh) URL for a
run-summary push).

## Matching: similarity-first + garbage guard

`pick_best` ranks candidates by **title similarity first** (author match and
vote count only break ties), and computes confidence from whether the *picked*
book's author matches. Two guards keep wrong books out:

- **Garbage guard (`SIM_FLOOR = 0.2`):** if the winner's title similarity is
  below the floor, the series is treated as `rating:nomatch` — unrated beats
  wrongly rated (live cases: `Crisis (1991)` → *Hillbilly Elegy*, `Omni (2019)`
  → *Wool Omnibus*). Titles with no judgeable tokens (`FF`, `52`, `X`) skip the
  guard and are always flagged `rating:check`.
- **Thin-match flag:** single-issue listings and vote counts below
  `min_votes * 5` are written but flagged `rating:check` for review.

Goodreads calls are rate-limited (jittered throttle + exponential backoff on
Cloudflare 202/429/403 challenges; a run aborts after repeated consecutive
errors instead of hammering or writing false `rating:nomatch` markers).

Series titles are normalised before querying: trailing parentheticals like
`(TPB)`, `(2014)`, or `(6 issues)` **and** trailing edition markers like
`Omnibus`, `Deluxe Edition`, or `Complete Collection` are stripped iteratively,
because Goodreads' autocomplete returns zero candidates for queries containing
either. The same normalisation feeds title similarity during matching. The
edition-word list is a curated constant (`EDITION_SUFFIX_WORDS` in
`komga_ratings.py`) — when a nomatch audit reveals a new pattern, add the word
there plus a test. If a title+author query returns zero candidates, the lookup
retries once title-only (a wrong writer credit can kill autocomplete too);
author matching still gates confidence as usual.

Each run writes `rating-audit.csv` (Komga title → matched Goodreads
title/author/id, score, votes, bucket, confidence) so you can audit matches —
start with `--dry-run` and skim it before writing anything.

## Format classification

`classify_formats.py` tags every series with its publication format — purely
from Komga data (book count, page counts, title markers), no external API:

- **`format:singles`** — multi-book series of periodical issues
- **`format:tpb`** — trade-paperback volume series, incl. series with an
  explicit `TPB` marker in the title (European albums under the page threshold)
- **`format:omnibus`** — very thick collections or omnibus/compendium titles
- **`format:oneshot`** — a single book under 90 pages
- **`format:ogn`** — a single longer book (original graphic novel)
- **`format:mixed`** — *additional* data-quality flag: floppies and trades
  shelved in one series (cleanup candidates), written alongside the primary tag

```bash
uv run classify_formats.py --dry-run --limit 100   # classify + audit CSV, no writes
uv run classify_formats.py                          # full pass (skips already-classified)
uv run classify_formats.py --refresh                # re-classify tagged series too
```

It is a separate pass from the ratings backfill and safe to combine with it:
each pass strips and rewrites only its own tag prefix, and the format pass
never touches series links. Series with unusable page data (covers-only stubs,
unanalyzed files) are left untagged rather than guessed. Books sitting in
Komga's trash are excluded (`deleted=false`), so a `--refresh` no longer
re-derives medians from tombstones — emptying the trash first is still good
hygiene, but no longer load-bearing. Audit CSV:
`format-audit.csv`. Full decision table:
[`docs/format-classifier-spec.md`](docs/format-classifier-spec.md).

Why it exists: the classifier came out of a rating-coverage review — format was
meant to inform *format-specific* Goodreads matching, since a floppy run and its
TPB volumes match differently. That consumer step is still deferred, so the
ratings pass does not read `format:*` today and these tags stand on their own as
filter + cleanup metadata. Background:
[`docs/review-2026-07-24-rating-coverage.md`](docs/review-2026-07-24-rating-coverage.md).

## The convention (contract for clients)

The `rating:<bucket>` tag + `★ … · Goodreads` link and the `format:<kind>`
tag are stable conventions any Komga client can consume. The
[`comics-komga-frontend`](https://github.com/perelin/comics-komga-frontend)
consumes both: ratings as a star display + Goodreads click-through, formats as a
Format filter, a card badge and a `format:mixed` cleanup list. Native Komga tag
filtering works regardless. See [`docs/design-spec.md`](docs/design-spec.md) and
[`docs/format-classifier-spec.md`](docs/format-classifier-spec.md) for the
full designs — these two documents are the authority for the vocabulary, and
clients are expected to point here rather than restate the tag lists.

One consumer-side caveat worth knowing when writing tags: the frontend's rating
filter enumerates the 0.05 buckets between its bounds as an OR of exact tag
matches, so a **one-decimal** tag (`rating:3.8`, written by an older version of
this tool) still displays a star but matches no rating bound. Re-rating such a
series writes the two-decimal form (`rating:3.80`) — but note there is no
per-series target: `--refresh` re-queries Goodreads for *every* already-rated
series, so these tags realistically get fixed as a by-product of the next full
refresh rather than on their own.

## Layout

- `komga_ratings.py` — pure, dependency-free decision logic (bucketing, matching,
  confidence, idempotent metadata merge). Unit-tested.
- `rate_comics.py` — uv single-file CLI: Komga + Goodreads I/O, main loop, audit CSV.
- `komga_formats.py` — pure format-classification logic (thresholds, markers,
  prefix-scoped tag merge). Unit-tested.
- `classify_formats.py` — uv single-file CLI for the format pass.
- `test_komga_ratings.py`, `test_komga_formats.py` — pytest unit tests.
- `docs/` — design specs, implementation plan, review notes.

## License

[MIT](LICENSE) © Sebastian Patino-Lang

Independent project, not affiliated with or endorsed by Komga or Goodreads.
