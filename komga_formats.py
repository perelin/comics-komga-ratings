"""Pure logic for Komga series format classification — no I/O, stdlib only.

Classifies a series into one primary format tag from Komga-side data only
(book count, page counts, title markers) — no external API involved:

    format:singles   multi-book series of periodical issues (median < 90 p.;
                     includes prestige issues and European albums)
    format:tpb       trade-paperback volumes (median 90-399 p.), a single
                     book whose title carries a volume marker, or any series
                     with an explicit TPB marker in its title (European
                     albums: "The Incal (TPB)" at 48-60 p. per book)
    format:omnibus   very thick books (>= 400 p.) or an omnibus title marker
    format:oneshot   a single book under 90 p.
    format:ogn       a single 90-399 p. book without a volume marker

    format:mixed     ADDITIONAL data-quality flag (never the primary format):
                     the series mixes floppies (< 50 p.) with trades (>= 110 p.)
                     in one folder — candidates for library cleanup.

Page counts of 0/None (covers-only stubs, unanalyzed files) are ignored; if
fewer than half of a series' books have usable page counts the series is not
classified at all (better no tag than a guessed one).

See docs/format-classifier-spec.md for the full decision table and rationale.
"""
from __future__ import annotations

import re
from statistics import median

FORMAT_TAG_PREFIX = "format:"
SINGLES_TAG = "format:singles"
TPB_TAG = "format:tpb"
OMNIBUS_TAG = "format:omnibus"
ONESHOT_TAG = "format:oneshot"
OGN_TAG = "format:ogn"
MIXED_TAG = "format:mixed"

# Canonical thresholds (half-open ranges, no gaps — see spec).
MIN_VALID_PAGES = 4     # below: cover stub / unanalyzed file, not a real book
SINGLES_MAX = 90        # median < 90 -> singles / oneshot
OMNIBUS_MIN = 400       # median (or single book) >= 400 -> omnibus
MIXED_FLOPPY_MAX = 50   # mixed flag: some book < 50 ...
MIXED_TRADE_MIN = 110   # ... alongside some book >= 110

_OMNIBUS_MARKER = re.compile(
    r"omnibus|compendium|absolute edition|library edition|complete collection",
    re.IGNORECASE)
_VOLUME_MARKER = re.compile(
    r"\bvol(?:ume)?\b\.?|\btpb?\b|\bbook\s+(?:\d+|one|two|three)\b",
    re.IGNORECASE)
# Narrow marker for the SERIES title of multi-book series: only an explicit
# TPB/trade-paperback label beats the page median there. The broad
# _VOLUME_MARKER must NOT be used for this — US relaunches are named
# "... Vol. 3 (2014)" and are still singles runs.
_TPB_MARKER = re.compile(r"\btpb\b|\btrade\s+paperbacks?\b", re.IGNORECASE)


def valid_pages(page_counts: list[int | None]) -> list[int]:
    """Usable page counts: drop None/0/cover-stub values (< MIN_VALID_PAGES)."""
    return [p for p in page_counts if p is not None and p >= MIN_VALID_PAGES]


def has_omnibus_marker(series_title: str, book_titles: list[str]) -> bool:
    """Omnibus named in the series title, or in every book title (a series
    shelving 'X Omnibus Vol. 1..3'). A marker on just one book is not enough —
    that's one thick book in an otherwise normal series."""
    if _OMNIBUS_MARKER.search(series_title or ""):
        return True
    titles = [t for t in book_titles if t]
    return bool(titles) and all(_OMNIBUS_MARKER.search(t) for t in titles)


def classify_format(series_title: str, book_titles: list[str],
                    page_counts: list[int | None]) -> str | None:
    """Primary format tag for a series, or None when the data is too thin
    (no usable page counts, or fewer than half the books have one)."""
    pages = valid_pages(page_counts)
    if not pages or len(pages) * 2 < len(page_counts):
        return None
    if has_omnibus_marker(series_title, book_titles):
        return OMNIBUS_TAG

    if len(page_counts) == 1:
        p = pages[0]
        if p >= OMNIBUS_MIN:
            return OMNIBUS_TAG
        if p >= SINGLES_MAX:
            titled = f"{series_title} {book_titles[0] if book_titles else ''}"
            return TPB_TAG if _VOLUME_MARKER.search(titled) else OGN_TAG
        if _TPB_MARKER.search(series_title or ""):
            return TPB_TAG
        return ONESHOT_TAG

    m = median(pages)
    if m >= OMNIBUS_MIN:
        return OMNIBUS_TAG
    if m >= SINGLES_MAX or _TPB_MARKER.search(series_title or ""):
        return TPB_TAG
    return SINGLES_TAG


def is_mixed(page_counts: list[int | None]) -> bool:
    """Data-quality flag: floppies and trades shelved in one multi-book series
    (e.g. a Vol-1 TPB filed as '#001' between 30-page issues)."""
    pages = valid_pages(page_counts)
    if len(page_counts) < 2:
        return False
    return (any(p < MIXED_FLOPPY_MAX for p in pages)
            and any(p >= MIXED_TRADE_MIN for p in pages))


def build_format_tags(primary: str, mixed: bool) -> list[str]:
    """The tags to write: the primary format, plus the mixed flag if set."""
    tags = [primary]
    if mixed:
        tags.append(MIXED_TAG)
    return tags


def merge_format_tags(existing_tags: list[str] | None,
                      new_tags: list[str]) -> list[str]:
    """Idempotent tag merge scoped to OUR prefix: drop previous format:* tags,
    append the new ones, preserve everything else — including rating:* tags,
    which belong to the ratings pass and must never be touched here.
    Returns the FULL tag array for the PATCH (PATCH replaces the field)."""
    tags = [t for t in (existing_tags or []) if not t.startswith(FORMAT_TAG_PREFIX)]
    seen, deduped = set(), []
    for t in tags + list(new_tags):
        if t not in seen:
            seen.add(t)
            deduped.append(t)
    return deduped
