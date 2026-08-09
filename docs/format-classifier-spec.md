# Format Classifier — Spec

**Date:** 2026-07-24
**Status:** Implemented (`komga_formats.py` + `classify_formats.py`)
**Origin:** [review-2026-07-24-rating-coverage.md](review-2026-07-24-rating-coverage.md)
(Befund 5 + Architektur-Entscheidung), corrected per the adversarial plan
review in [plan-review-2026-07-24-grill.md](plan-review-2026-07-24-grill.md).

## Goal

Tag every Komga series with its publication format so the library can be
filtered by it — e.g. "show me only complete trades, not floppy runs". Pure
Komga-side classification: book count, page counts, title markers. No external
API, no Goodreads.

### Why this exists (origin motivation, and why the goal narrowed)

The classifier was not conceived as a filter feature. It comes out of the
rating-coverage session as **Maßnahme 2**: knowing a series' format was meant to
enable *format-specific rating matching* — a floppy run, its TPB volumes and an
omnibus of the same work need different Goodreads queries, and Befund 4 there
traced concrete mis-ratings to exactly that confusion (`28 Days Later` tagged
with Vol. 4's rating instead of Vol. 1's).

Two things happened on the way to the shipped artifact, so this spec's Goal is
narrower than the motivation:

1. **The consuming step is deferred.** Maßnahme 3 (format-specific matching) is
   `zurückgestellt` pending eight prerequisites (M1–M8 in the grill review),
   above all a ground-truth sample of the `rating:check` flags. The ratings
   pipeline therefore does **not** read `format:*` today.
2. **The premise is partly refuted.** Grill finding **M6** holds that "whole
   series vs. single arc" stays undecidable *even with* the classifier, and
   advises against volume-family aggregation. So the format tag is a necessary
   input at best, not the fix for the mis-ratings that motivated it.

What shipped is consequently scoped to filtering and cleanup — genuinely useful
on its own (the `format:mixed` flag drove the mixed-series cleanup), but not yet
the rating improvement that prompted it. Sources:
[review-2026-07-24-rating-coverage.md](review-2026-07-24-rating-coverage.md)
(Befund 4 + 5, Maßnahmenplan 2 + 3) and
[plan-review-2026-07-24-grill.md](plan-review-2026-07-24-grill.md) (F2, M6).

## Tag convention (contract for clients)

One **primary** tag per series, mutually exclusive:

| Tag | Meaning |
|---|---|
| `format:singles` | multi-book series of periodical issues (incl. prestige issues & euro albums) |
| `format:tpb` | trade-paperback volume series, or a single trade with a volume marker |
| `format:omnibus` | very thick collections, or an omnibus/compendium title marker |
| `format:oneshot` | a single book under 90 pages |
| `format:ogn` | a single 90–399-page book without a volume marker |

Plus one optional **flag** tag (in addition to the primary, never instead):

| Tag | Meaning |
|---|---|
| `format:mixed` | data-quality flag: floppies (< 50 p.) and trades (≥ 110 p.) shelved in one series — a cleanup candidate, not a format |

Design notes:

- **`mixed` is a flag, not a format.** The original plan listed it as a sixth
  format, but a median-based classifier can never *produce* it (one stray TPB
  among 30 floppies leaves the median at floppy level). It is detected from
  page-count *spread* instead and appended to the primary tag, mirroring how
  `rating:check` rides alongside `rating:<bucket>`. Cleanup of these series is
  file work and out of scope for this repo — the tag just makes the cleanup
  list permanently filterable in Komga.
- **`prestige` got no tag.** The review's distribution table had a
  "Prestige/dicke Hefte (45–90 S.)" row with no corresponding tag. Prestige
  issues are periodicals; they fold into `format:singles`.
- **`ogn` vs `tpb` for single books** is undecidable from page count alone
  (finding 10 of the grill review). The tie-breaker is a volume marker
  (`Vol.`, `Volume`, `Book One`, `TP(B)`) in the series/book title: marker →
  `tpb`, none → `ogn`. Imperfect but deterministic and auditable.

## Canonical decision table

The review draft carried three contradictory threshold sets (≤ 45 / < 50 /
90–250); this table is the single canonical one. Half-open ranges, no gaps.

**Inputs per series:** book titles, page counts of all books
(`media.pagesCount` via `/api/v1/series/{id}/books`, paginated), series title.

**Data-quality guard first:** page counts < 4 (covers-only stubs, unanalyzed
files) or missing are discarded. If no usable counts remain, or fewer than
half the books have one → **no tag at all** (audit `skipped:no-data`). Better
untagged than guessed.

**Omnibus title marker** (`omnibus`, `compendium`, `absolute edition`,
`library edition`, `complete collection` — in the series title, or in *every*
book title) → `format:omnibus`, overriding page math.

Single-book series (page count *p*):

| Condition | Tag |
|---|---|
| p ≥ 400 | `format:omnibus` |
| 90 ≤ p < 400, volume marker in title | `format:tpb` |
| 90 ≤ p < 400, no marker | `format:ogn` |
| p < 90, TPB marker in series title | `format:tpb` |
| p < 90 | `format:oneshot` |

Multi-book series (median *m* of usable page counts):

| Condition | Tag |
|---|---|
| m ≥ 400 | `format:omnibus` |
| 90 ≤ m < 400 | `format:tpb` |
| m < 90, TPB marker in series title | `format:tpb` |
| m < 90 | `format:singles` |

**TPB marker** (P2L-276): an explicit `TPB` / `trade paperback` in the
*series* title beats the page median — European albums (`The Incal (TPB)`,
48–60 p. per book) are collected editions, not singles. Deliberately much
narrower than the single-book volume marker: `Vol.`/`Book One` must NOT
count here, because US relaunches are named `... Vol. 3 (2014)` and are
still singles runs.

Mixed flag (multi-book only): any usable book < 50 p. **and** any ≥ 110 p.
→ append `format:mixed`. Anniversary double issues (~64–100 p.) deliberately
don't trigger it.

## Write mechanics (why this is a separate pass)

The grill review killed the idea of riding the ratings pipeline:

1. **`already_rated()` gate** — `rate_comics.py` skips ~79 % of series in a
   normal run; format tags would only ever reach untagged series.
2. **No shared fate with Goodreads** — classification needs no throttle and
   must not die when Goodreads blocks.
3. **Naive reuse of `merge_metadata` destroys ratings** — it strips all
   `rating:*` tags and drops the Goodreads link when called without a new
   link.

Therefore:

- `classify_formats.py` is its own CLI with its own audit CSV
  (`format-audit.csv`) and its own skip gate (`format:*` tag present, unless
  `--refresh`).
- `merge_format_tags()` is **prefix-scoped**: it strips only `format:*`,
  preserves `rating:*` and everything else. The ratings-side `merge_metadata`
  already strips only `rating:*`, so the two conventions are mutually safe —
  locked in by cross-preservation unit tests.
- The PATCH body contains **only** `tags` + `tagsLock`. `links` is absent, so
  the Goodreads weblink is untouched (Komga PATCHes only the fields present).

## Cost & cadence

Classification needs the full book list per series: ~2 338 series ≈ ~2 400
Komga API calls (paginated at 200 books/call; the "2 338 calls" figure in the
review omitted this endpoint). All local, no throttle needed; a full pass is
minutes, not hours.

Formats are near-static — they change only when files are added. Run model:
manual after larger imports, or occasionally with `--refresh`. Ongoing series
can legitimately flip (`tpb` ↔ `singles`) as books arrive; the incremental
gate (skip already-classified) keeps churn to explicit `--refresh` runs, and
the audit CSV records what was written.

## Frontend

**Shipped** (updated 2026-07-26). The grill finding F8 was that this was "not
free" — `comics-komga-frontend` hard-coded `rating:` parsing in `mapping.ts` /
`filters.ts`, so `format:*` would have shown up as plain tag chips. That
follow-up has since landed in that repo:

- `lib/komga/format.ts` — `parseFormat`, the `FormatKind` type, display labels,
  and the invariants (at most one primary tag; `mixed` is a flag, never a
  format; untagged series never match a format filter).
- `lib/komga/filters.ts` — a Format facet (OR over the selected primary tags)
  plus a separate "Mixed formats" toggle that maps to `/?mixed=true`, i.e. the
  cleanup work list this spec's `format:mixed` flag exists for.
- Series cards carry a format badge; the Series Detail stat band shows the
  format, falling back to a pages-per-book heuristic only for untagged series.

Native Komga tag filtering also still works, unchanged. The consumer side of
the contract is recorded in that repo's `docs/design-spec.md`; **this document
stays the authority for the vocabulary itself** — clients point here rather than
restating the tag list.
