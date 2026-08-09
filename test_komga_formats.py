"""Unit tests for komga_formats pure logic."""
from komga_formats import (
    build_format_tags,
    classify_format,
    has_omnibus_marker,
    is_mixed,
    merge_format_tags,
    MIXED_TAG,
    OGN_TAG,
    OMNIBUS_TAG,
    ONESHOT_TAG,
    SINGLES_TAG,
    TPB_TAG,
    valid_pages,
)
from komga_ratings import merge_metadata


# --- valid_pages / data-quality guard -------------------------------------

def test_valid_pages_drops_none_zero_and_stubs():
    assert valid_pages([32, None, 0, 1, 3, 140]) == [32, 140]


def test_classify_none_when_no_usable_pages():
    assert classify_format("Saga", ["#1", "#2"], [None, 0]) is None


def test_classify_none_when_less_than_half_usable():
    # 1 usable of 3 books -> refuse to guess
    assert classify_format("X", ["a", "b", "c"], [32, None, 0]) is None


def test_classify_accepts_exactly_half_usable():
    # 2 usable of 4 -> classify from the usable ones
    assert classify_format("X", [], [30, 32, None, 0]) == SINGLES_TAG


# --- single-book series -----------------------------------------------------

def test_single_thin_book_is_oneshot():
    assert classify_format("Free Comic Book Day", ["FCBD"], [32]) == ONESHOT_TAG


def test_single_book_at_90_pages_is_ogn():
    assert classify_format("Blankets", ["Blankets"], [90]) == OGN_TAG


def test_single_book_89_pages_is_oneshot():
    assert classify_format("X", ["X"], [89]) == ONESHOT_TAG


def test_single_trade_with_volume_marker_is_tpb():
    assert classify_format("Monstress", ["Monstress, Vol. 1: Awakening"],
                           [192]) == TPB_TAG
    assert classify_format("Paper Girls", ["Paper Girls Volume 2"], [128]) == TPB_TAG


def test_single_thick_book_without_marker_is_ogn():
    assert classify_format("Essex County", ["Essex County"], [250]) == OGN_TAG


def test_single_book_over_400_is_omnibus_even_with_volume_marker():
    assert classify_format("From Hell", ["From Hell"], [576]) == OMNIBUS_TAG
    assert classify_format("Saga Book One", ["Saga Book One"], [504]) == OMNIBUS_TAG


# --- multi-book series ------------------------------------------------------

def test_floppy_series_is_singles():
    assert classify_format("East of West", [f"#{i}" for i in range(1, 11)],
                           [30] * 10) == SINGLES_TAG


def test_prestige_series_folds_into_singles():
    # 48-64 p. prestige issues / euro albums: deliberately singles (see spec)
    assert classify_format("Dark Knight", ["1", "2", "3", "4"],
                           [52, 52, 52, 52]) == SINGLES_TAG


def test_tpb_volume_series():
    assert classify_format("Saga", ["Vol. 1", "Vol. 2", "Vol. 3"],
                           [160, 152, 144]) == TPB_TAG


def test_tpb_marker_in_series_title_beats_page_median():
    # European albums: 48-60 p. per book, but the series title says TPB
    assert classify_format("The Incal (TPB) (2014) (6 issues)",
                           [f"Book {i}" for i in range(1, 7)],
                           [56, 56, 60, 48, 56, 56]) == TPB_TAG
    assert classify_format("Before the Incal (TPB)", ["1", "2"],
                           [52, 52]) == TPB_TAG


def test_single_thin_book_with_tpb_series_marker_is_tpb():
    assert classify_format("Final Incal (TPB)", ["Final Incal"], [60]) == TPB_TAG


def test_relaunch_volume_naming_stays_singles():
    # US relaunches are named "... Vol. 3" but are still singles runs —
    # the broad volume marker must NOT flip a multi-book floppy series
    assert classify_format("The Amazing Spider-Man Vol. 3 (2014)",
                           [f"#{i}" for i in range(1, 11)],
                           [22] * 10) == SINGLES_TAG


def test_tpb_marker_does_not_beat_omnibus_median():
    assert classify_format("Whatever (TPB)", ["1", "2", "3"],
                           [450, 480, 500]) == OMNIBUS_TAG


def test_thick_volume_series_is_omnibus():
    assert classify_format("The Walking Dead Compendium", ["One", "Two"],
                           [1088, 1068]) == OMNIBUS_TAG  # marker AND pages


def test_median_over_400_is_omnibus_without_marker():
    assert classify_format("X Collections", ["a", "b", "c"],
                           [450, 480, 500]) == OMNIBUS_TAG


def test_median_robust_against_single_stray_trade():
    # Kategorie A: one Vol-1 TPB filed as #001 among floppies -> still singles
    pages = [140] + [30] * 30
    assert classify_format("Sex Criminals", [], pages) == SINGLES_TAG


# --- omnibus title markers ----------------------------------------------------

def test_omnibus_marker_in_series_title():
    assert has_omnibus_marker("Bone: The Complete Collection", []) is True
    assert has_omnibus_marker("Y: The Last Man Omnibus", ["Book 1"]) is True
    assert has_omnibus_marker("Saga", ["Vol. 1"]) is False


def test_omnibus_marker_needs_all_book_titles():
    assert has_omnibus_marker("Fables", ["Fables Omnibus 1", "Fables Omnibus 2"]) is True
    # one thick omnibus shelved inside a normal series is NOT an omnibus series
    assert has_omnibus_marker("Fables", ["Fables Omnibus 1", "Fables #7"]) is False


def test_omnibus_marker_overrides_page_math():
    assert classify_format("Locke & Key Omnibus", ["1", "2"], [300, 300]) == OMNIBUS_TAG


# --- mixed flag ---------------------------------------------------------------

def test_mixed_flag_floppies_plus_trade():
    assert is_mixed([30, 28, 140, 32]) is True


def test_mixed_flag_not_for_pure_floppies():
    assert is_mixed([30, 28, 32]) is False


def test_mixed_flag_not_for_pure_trades():
    assert is_mixed([140, 152, 168]) is False


def test_mixed_flag_ignores_anniversary_doubles():
    # a 64-p. anniversary issue among floppies is not "mixed" (64 < 110)
    assert is_mixed([30, 30, 64, 30]) is False


def test_mixed_flag_never_for_single_book():
    assert is_mixed([140]) is False


# --- tag building & merge -------------------------------------------------------

def test_build_format_tags():
    assert build_format_tags(SINGLES_TAG, False) == ["format:singles"]
    assert build_format_tags(SINGLES_TAG, True) == ["format:singles", "format:mixed"]


def test_merge_replaces_old_format_tags():
    tags = merge_format_tags(["horror", "format:tpb"], ["format:singles"])
    assert tags == ["horror", "format:singles"]


def test_merge_is_idempotent():
    once = merge_format_tags(["horror"], ["format:tpb"])
    twice = merge_format_tags(once, ["format:tpb"])
    assert once == twice == ["horror", "format:tpb"]


def test_merge_drops_stale_mixed_flag():
    # a cleaned-up series loses its mixed flag on reclassification
    tags = merge_format_tags(["format:singles", "format:mixed"], ["format:singles"])
    assert tags == ["format:singles"]


# --- cross-convention preservation (the grill-review finding) --------------------

def test_format_merge_preserves_rating_tags():
    tags = merge_format_tags(["rating:4.15", "rating:check", "format:tpb"],
                             ["format:singles", "format:mixed"])
    assert tags == ["rating:4.15", "rating:check", "format:singles", "format:mixed"]


def test_rating_merge_preserves_format_tags():
    tags, links = merge_metadata(
        ["format:singles", "format:mixed", "rating:3.00"], [],
        ["rating:4.15"], None)
    assert tags == ["format:singles", "format:mixed", "rating:4.15"]
    assert links == []
