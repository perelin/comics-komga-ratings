"""Pure logic for Komga Goodreads ratings — no I/O, stdlib only (unit-testable)."""
from __future__ import annotations
import re

RATING_TAG_PREFIX = "rating:"
CHECK_TAG = "rating:check"
NOMATCH_TAG = "rating:nomatch"

# Curated list of edition-marker words: when they trail a series title, they
# poison the Goodreads autocomplete query ('Deadly Class: The Deluxe Edition'
# -> 0 candidates, 'Deadly Class' -> 13k-vote hit). Maintained reactively:
# when the weekly refresh's nomatch audit shows a new pattern, add the word
# here plus a test in test_komga_ratings.py. Kept in code on purpose — at this
# size a config file would be overhead without benefit.
EDITION_SUFFIX_WORDS = frozenset({
    "tpb", "tpbs", "hc", "hardcover", "paperback",
    "omnibus", "compendium", "deluxe", "oversized", "definitive",
    "complete", "collected", "collection", "collections",
    "edition", "editions", "library", "classic",
    "the",  # only ever stripped when trailing after other suffix words
})


def rating_bucket_tag(avg: float) -> str:
    """Round avg rating to nearest 0.05, e.g. 4.13 -> 'rating:4.15'.

    Always two decimals so the tags sort lexically (rating:4.05 < rating:4.10).
    Goodreads averages carry 2 decimals, so an exact-half input (x.x25/x.x75)
    never occurs — round()'s banker's tie-break is unreachable here.
    """
    bucket = round(avg * 20) / 20
    return f"{RATING_TAG_PREFIX}{bucket:.2f}"


def format_votes(n: int) -> str:
    """Human vote count: 42 -> '42', 1460 -> '1.5k', 366887 -> '367k'."""
    if n < 1000:
        return str(n)
    if n < 10000:
        return f"{n / 1000:.1f}k"
    return f"{round(n / 1000)}k"


def norm_title(title: str) -> str:
    """Strip trailing annotations from a series title that poison the Goodreads
    autocomplete query, iteratively:

    - parentheticals: 'The Incal (TPB) (2014) (6 issues)' -> 'The Incal'
    - edition-suffix words: 'Deadly Class: The Deluxe Edition' -> 'Deadly Class'
      (see EDITION_SUFFIX_WORDS), plus any ':'/'-' left dangling by the strip

    Goodreads returns ZERO candidates for queries carrying either; in this
    library no parenthetical or trailing edition marker is ever part of the
    work's actual title. Internal parentheticals/words stay untouched.
    Never returns empty: if stripping would consume the whole title, the
    original is returned.
    """
    result = (title or "").strip()
    while True:
        stripped = re.sub(r"\s*\([^()]*\)\s*$", "", result)
        words = stripped.split()
        if words and words[-1].lower().strip(".,") in EDITION_SUFFIX_WORDS:
            stripped = " ".join(words[:-1])
        stripped = stripped.rstrip(" :-–,")
        if stripped == result:
            break
        result = stripped
    return result if result else (title or "").strip()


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
    """Jaccard token overlap of two titles, 0.0..1.0. Both sides are normalised
    via norm_title() so a Komga annotation like '(TPB) (2014)' doesn't dilute
    the similarity against the clean Goodreads title."""
    ta, tb = _tokens(norm_title(a)), _tokens(norm_title(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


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


def is_thin_match(gr_title: str, votes: int, min_votes: int) -> bool:
    """True if a match looks thin/noisy: a single floppy issue (e.g. 'Aliens #34')
    or a vote count below min_votes * 5. Used to flag rating:check for review."""
    if re.search(r"#\d", gr_title or ""):
        return True
    return votes < min_votes * 5


def build_rating_tags(avg: float, flag_check: bool) -> list[str]:
    """Filter tag(s): the bucket, plus rating:check when flag_check is set
    (low-confidence author match OR a thin/single-issue match)."""
    tags = [rating_bucket_tag(avg)]
    if flag_check:
        tags.append(CHECK_TAG)
    return tags


def build_goodreads_link(avg_str: str, votes: int, book_url: str) -> dict:
    """Weblink shown on the series page: '★ 4.15 · Goodreads (367k)' -> book page."""
    return {"label": f"★ {avg_str} · Goodreads ({format_votes(votes)})",
            "url": book_url}


def should_notify(counts: dict) -> bool:
    """True when a run did something worth an alert: it wrote a rating or errored.
    A run that only marked no-matches or skipped already-rated series is silent."""
    return counts.get("written", 0) > 0 or counts.get("error", 0) > 0


def _is_rating_tag(tag: str) -> bool:
    return tag.startswith(RATING_TAG_PREFIX)


def _is_our_link(link: dict) -> bool:
    label = link.get("label") or ""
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
    links = [link for link in (existing_links or []) if not _is_our_link(link)]
    if new_link:
        links.append(new_link)
    return deduped, links


def build_nomatch_tags(existing_tags: list[str]) -> list[str]:
    """Tags for a series Goodreads could not match: existing tags + rating:nomatch,
    with any prior rating:* stripped (idempotent). Reuses merge_metadata so the
    rating:* replacement rule stays in one place."""
    tags, _ = merge_metadata(existing_tags, [], [NOMATCH_TAG], None)
    return tags
