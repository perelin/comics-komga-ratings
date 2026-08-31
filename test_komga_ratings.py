"""Unit tests for komga_ratings pure logic."""
from komga_ratings import (
    author_matches,
    build_goodreads_link,
    build_nomatch_tags,
    build_rating_tags,
    extract_writer,
    format_votes,
    is_thin_match,
    merge_metadata,
    NOMATCH_TAG,
    norm_title,
    pick_best,
    rating_bucket_tag,
    should_notify,
    title_similarity,
)


def test_bucket_rounds_to_nearest_twentieth():
    # 0.05 steps, always two decimals (lexical tag sort stays correct).
    assert rating_bucket_tag(4.15) == "rating:4.15"
    assert rating_bucket_tag(4.13) == "rating:4.15"   # 82.6 -> 83 -> 4.15
    assert rating_bucket_tag(4.12) == "rating:4.10"   # 82.4 -> 82 -> 4.10
    assert rating_bucket_tag(3.66) == "rating:3.65"   # 73.2 -> 73 -> 3.65
    assert rating_bucket_tag(4.0) == "rating:4.00"
    assert rating_bucket_tag(5.0) == "rating:5.00"
    assert rating_bucket_tag(2.93) == "rating:2.95"   # 58.6 -> 59 -> 2.95


def test_format_votes():
    assert format_votes(42) == "42"
    assert format_votes(999) == "999"
    assert format_votes(1460) == "1.5k"
    assert format_votes(78388) == "78k"
    assert format_votes(366887) == "367k"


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


def test_norm_title_strips_single_trailing_parenthetical():
    assert norm_title("Chew (TPB)") == "Chew"
    assert norm_title("Before Watchmen: Nite Owl (2012)") == "Before Watchmen: Nite Owl"


def test_norm_title_strips_multiple_trailing_parentheticals():
    assert norm_title("The Incal (TPB) (2014) (6 issues)") == "The Incal"
    assert norm_title("Invincible Universe (TPB) (2)") == "Invincible Universe"


def test_norm_title_number_disambiguator():
    assert norm_title("52 (4)") == "52"


def test_norm_title_keeps_internal_parentheticals():
    assert norm_title("Batman (something) Returns") == "Batman (something) Returns"


def test_norm_title_never_returns_empty():
    assert norm_title("(TPB)") == "(TPB)"
    assert norm_title("") == ""


def test_norm_title_idempotent():
    once = norm_title("The Incal (TPB) (2014) (6 issues)")
    assert norm_title(once) == once


def test_norm_title_untouched_plain():
    assert norm_title("Saga") == "Saga"


def test_norm_title_strips_edition_suffix_words():
    assert norm_title("Saga Deluxe Edition") == "Saga"
    assert norm_title("We Stand On Guard Deluxe") == "We Stand On Guard"
    assert norm_title("Calvin and Hobbes Complete Collection") == "Calvin and Hobbes"
    assert norm_title("Invincible Universe Compendium") == "Invincible Universe"
    assert norm_title("B.P.R.D. Omnibus") == "B.P.R.D."
    assert norm_title("Eternal Warrior Classic Omnibus") == "Eternal Warrior"


def test_norm_title_strips_dangling_colon_after_suffix():
    assert norm_title("Deadly Class: The Deluxe Edition") == "Deadly Class"
    assert norm_title("Alex + Ada (TPB)") == "Alex + Ada"


def test_norm_title_keeps_internal_edition_words():
    # 'Complete' mid-title must survive
    assert norm_title("The Complete Warren Ellis Run Extra") == "The Complete Warren Ellis Run Extra"


def test_norm_title_suffix_never_returns_empty():
    assert norm_title("Omnibus") == "Omnibus"
    assert norm_title("The Complete Collection") == "The Complete Collection"


def test_title_similarity_normalises_annotations():
    # '(TPB) (2014)' must not dilute similarity against the clean GR title
    assert title_similarity("The Incal (TPB) (2014) (6 issues)", "The Incal") == 1.0


def test_title_similarity():
    assert title_similarity("Animal Man", "Animal Man, Vol. 1") > 0.5
    assert title_similarity("Watchmen", "The Secret") == 0.0
    assert title_similarity("", "anything") == 0.0


def _cand(title, author, count, avg="4.00", url="/book/show/1"):
    return {"title": title, "bookTitleBare": title,
            "author": {"name": author}, "ratingsCount": count,
            "avgRating": avg, "bookUrl": url}


def test_pick_best_prefers_author_match_high_confidence():
    cands = [
        _cand("Aquaman, Vol. 2", "Geoff Johns", 4946),
        _cand("Aquaman", "Andy Lanning", 300),
    ]
    best, conf = pick_best(cands, "Aquaman", "Andy Lanning", min_votes=10)
    assert best["author"]["name"] == "Andy Lanning"
    assert conf == "high"


def test_pick_best_author_token_cannot_beat_better_title():
    # regression (live data, Abe Sapien): a 0-vote duplicate listing sharing one
    # author token used to win via the author-priority pool — similarity first now
    cands = [
        _cand("Abe Sapien, Vol. 3: Dark and Terrible & The New Race of Man",
              "Guy Davis", 693),
        _cand("[Abe Sapien Volume 3: Dark and Terrible and the New Race of Man] "
              "[Author: John Arcudi] published on", "John Arcudi", 0),
    ]
    best, conf = pick_best(cands, "Abe Sapien - Dark and Terrible and the New Race of Man",
                           "John Arcudi", min_votes=0)
    assert best["ratingsCount"] == 693
    assert conf == "low"  # author of the pick does not match


def test_pick_best_correct_thin_edition_beats_wrong_popular_book():
    # regression (live data, Foul Play): the right edition (14 votes) must win
    # over a 25-vote wrong-title book once min_votes allows it
    cands = [
        _cand("Foul Play And Other Stories", "Al Feldstein", 14),
        _cand("[(Oxford Progressive English Readers: The Merchant of Venice "
              "and Other Stories)] [Author: David Foulds] published on",
              "William Shakespeare", 25),
    ]
    best, conf = pick_best(cands, "Foul Play and Other Stories",
                           "Al Feldstein", min_votes=10)
    assert best["author"]["name"] == "Al Feldstein"
    assert conf == "high"


def test_pick_best_garbage_guard_natches_zero_similarity_winner():
    # regression (live data, Omni -> Wool Omnibus): enough votes but wrong book
    cands = [_cand("Wool Omnibus", "Hugh Howey", 291368)]
    best, conf = pick_best(cands, "Omni", "Devin Grayson", min_votes=25)
    assert best is None
    assert conf == "low"


def test_pick_best_guard_passes_at_floor():
    # 'Maus - A Survivor's Tale' vs 'The Complete Maus' scores exactly 0.2:
    # written, but grey-zone similarity never counts as high confidence
    cands = [_cand("The Complete Maus", "Art Spiegelman", 264000)]
    best, conf = pick_best(cands, "Maus - A Survivor's Tale",
                           "Art Spiegelman", min_votes=25)
    assert best is not None
    assert conf == "low"  # sim < SIM_CONF_FLOOR -> rating:check, even with author match


def test_pick_best_grey_zone_author_match_still_flagged():
    # regression (live data, Batman (2011) -> All-Star Batman): franchise-prefix
    # book at sim 0.2 with a matching author must not pass as high confidence
    cands = [_cand("All-Star Batman by Scott Snyder: The Deluxe Edition",
                   "Scott Snyder", 79)]
    best, conf = pick_best(cands, "Batman (2011)", "Scott Snyder", min_votes=10)
    assert best is not None
    assert conf == "low"


def test_pick_best_partial_overlap_no_author_match_still_low_confidence():
    cands = [_cand("Aquaman Vol. 3", "Geoff Johns", 4946)]
    best, conf = pick_best(cands, "Aquaman", "Andy Lanning", min_votes=10)
    assert best["author"]["name"] == "Geoff Johns"
    assert conf == "low"


def test_pick_best_no_judgeable_tokens_skips_guard_and_flags_low():
    # 'FF' tokenises to nothing: similarity cannot judge, so pick by author/votes
    # but never claim high confidence (forces rating:check)
    cands = [
        _cand("FF, Vol. 1", "Matt Fraction", 2000),
        _cand("Green Lantern Vol. 1: Sinestro", "Geoff Johns", 5000),
    ]
    best, conf = pick_best(cands, "FF (2011) (23 issues)",
                           "Matt Fraction", min_votes=10)
    assert best["author"]["name"] == "Matt Fraction"
    assert conf == "low"


def test_pick_best_filters_below_min_votes():
    cands = [_cand("Tiny", "Grant Morrison", 3)]
    best, conf = pick_best(cands, "Tiny", "Grant Morrison", min_votes=10)
    assert best is None
    assert conf == "low"


def test_pick_best_empty_candidates():
    best, conf = pick_best([], "X", "Y", min_votes=10)
    assert best is None
    assert conf == "low"


def test_pick_best_breaks_title_ties_by_votes():
    cands = [
        _cand("Animal Man, Vol. 1", "Grant Morrison", 6448),
        _cand("Animal Man, Vol. 1", "Grant Morrison", 200),
    ]
    best, conf = pick_best(cands, "Animal Man", "Grant Morrison", min_votes=10)
    assert best["ratingsCount"] == 6448


def test_build_rating_tags_high():
    assert build_rating_tags(4.15, False) == ["rating:4.15"]


def test_build_rating_tags_low_adds_check():
    assert build_rating_tags(4.15, True) == ["rating:4.15", "rating:check"]


def test_is_thin_match_single_issue():
    assert is_thin_match("Aliens #34: Glass Corridor", 5000, 25) is True
    assert is_thin_match("Action Comics #1000000", 5000, 25) is True


def test_is_thin_match_low_votes():
    assert is_thin_match("A History of Violence", 100, 25) is True   # 100 < 125
    assert is_thin_match("A History of Violence", 2989, 25) is False


def test_is_thin_match_solid_collection():
    assert is_thin_match("Saga, Volume 1", 366887, 25) is False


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


def test_should_notify_on_written():
    assert should_notify({"written": 3, "marked:nomatch": 10}) is True


def test_should_notify_on_error():
    assert should_notify({"written": 0, "error": 1}) is True


def test_should_notify_silent_when_only_nomatch_or_skips():
    assert should_notify({"marked:nomatch": 12, "skipped:already-rated": 1900}) is False


def test_should_notify_empty():
    assert should_notify({}) is False


def test_nomatch_tag_value():
    assert NOMATCH_TAG == "rating:nomatch"


def test_build_nomatch_adds_marker_preserving_others():
    assert build_nomatch_tags(["genre:horror"]) == ["genre:horror", "rating:nomatch"]


def test_build_nomatch_is_idempotent():
    assert build_nomatch_tags(["rating:nomatch"]) == ["rating:nomatch"]


def test_build_nomatch_strips_stale_rating_tag():
    # a series that lost its Goodreads match on a refresh: old rating:* is replaced
    assert build_nomatch_tags(["genre:horror", "rating:4.15"]) == ["genre:horror", "rating:nomatch"]


def test_build_nomatch_empty_existing():
    assert build_nomatch_tags([]) == ["rating:nomatch"]
