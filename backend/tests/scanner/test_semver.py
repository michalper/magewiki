import pytest

from app.scanner.semver import constraints_overlap


def test_exact_version_overlaps_itself():
    assert constraints_overlap("1.2.3", "1.2.3") is True


def test_exact_version_does_not_overlap_a_different_exact_version():
    assert constraints_overlap("1.2.3", "1.2.4") is False


def test_caret_range_overlaps_an_advisory_range_inside_it():
    # ^1.2.0 means >=1.2.0 <2.0.0
    assert constraints_overlap("^1.2.0", ">=1.5.0,<1.6.0") is True


def test_caret_range_does_not_overlap_a_range_entirely_above_it():
    assert constraints_overlap("^1.0.0", ">=2.0.0,<3.0.0") is False


def test_tilde_range_bumps_the_second_to_last_component():
    # ~1.2.3 means >=1.2.3 <1.3.0
    assert constraints_overlap("~1.2.3", ">=1.2.9,<1.4.0") is True
    assert constraints_overlap("~1.2.3", ">=1.3.0,<1.4.0") is False


def test_wildcard_range():
    # 1.2.* means >=1.2.0 <1.3.0
    assert constraints_overlap("1.2.*", ">=1.2.5,<1.2.9") is True
    assert constraints_overlap("1.2.*", ">=1.3.0") is False


def test_comma_separated_and_condition():
    assert constraints_overlap(">=1.0,<2.0", ">=1.5,<1.6") is True
    assert constraints_overlap(">=1.0,<2.0", ">=2.0,<3.0") is False


def test_or_condition_via_double_pipe():
    assert constraints_overlap("^1.0 || ^3.0", ">=3.5.0,<4.0.0") is True
    assert constraints_overlap("^1.0 || ^3.0", ">=2.0.0,<3.0.0") is False


def test_boundary_is_exclusive_on_caret_upper_bound():
    assert constraints_overlap("^1.0.0", ">=2.0.0") is False
    assert constraints_overlap("^1.0.0", ">=1.9.9") is True


def test_unbounded_wildcard_overlaps_everything():
    assert constraints_overlap("*", "1.0.0") is True


def test_hyphenated_range_means_inclusive_bounds_on_both_ends():
    # Composer's officially-supported "1.0.0 - 2.1.0" syntax, equivalent to
    # ">=1.0.0 <=2.1.0" — previously fell through to the exact-version branch on
    # the bare "-" token and produced an inverted/empty interval (a false
    # "no overlap" even when the ranges genuinely did overlap).
    assert constraints_overlap("1.0.0 - 2.1.0", "2.0.0") is True
    assert constraints_overlap("1.0.0 - 2.1.0", "2.1.0") is True
    assert constraints_overlap("1.0.0 - 2.1.0", "2.1.1") is False
    assert constraints_overlap("1.0.0 - 2.1.0", "0.9.9") is False


def test_hyphenated_range_with_short_versions():
    assert constraints_overlap("1.0 - 2.0", "1.5") is True
    assert constraints_overlap("1.0 - 2.0", "2.5") is False


def test_hyphenated_range_is_unaffected_by_a_prerelease_suffix_dash():
    # The embedded dash in "1.0.0-beta" has no surrounding whitespace, unlike the
    # hyphen-range separator, so it must not be mistaken for one.
    assert constraints_overlap("^1.0.0-beta", ">=1.0.0,<2.0.0") is True


def test_exclusive_greater_than():
    # ">1.0.0" excludes 1.0.0 itself but includes anything strictly above it.
    assert constraints_overlap(">1.0.0", "1.0.0") is False
    assert constraints_overlap(">1.0.0", "1.0.1") is True


def test_not_equal_is_treated_as_unbounded():
    # "!=" isn't expressible as a single interval -- never the reason an
    # overlap check reports false, per semver.py's own documented behavior.
    assert constraints_overlap("!=1.0.0", "1.0.0") is True


def test_an_unparseable_version_falls_back_to_zero():
    # A garbage/empty version string parses as (0,) rather than raising.
    assert constraints_overlap("not-a-version", "0.0.0") is True


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        # A space after the operator.
        (">= 7.4", "~8.3.0||~8.4.0", True),
        (">= 7.0", ">=7.0.0,<7.4.5", True),
        (">= 1.0 < 2.0", "2.5", False),
        ("==1.2.3", "1.2.3", True),
        # The end of a range includes a whole release line if it is short.
        ("1.0 - 2.0", "2.0.5", True),
        ("1.0 - 2.0.0", "2.0.5", False),
        ("1.0 - 2.0-p1", "2.0-p2", False),
        # Magento's patches come after the release they patch.
        ("103.0.8", "103.0.8-p5", False),
        ("103.0.*", "103.0.8-p5", True),
        ("^103.0.7", "103.0.7-p3", True),
        ("2.4.5-p14", ">=2.4.5-p1,<2.4.5-p9", False),
        (">=2.4.5-p2", "2.4.5-p1", False),
        # Pre-releases come before it.
        ("1.0.0-beta1", "1.0.0", False),
        ("<2.0", "2.0.0-RC1", False),
        ("1.2.0-dev", "1.2.0", False),
        ("^2.0", "2.0.0-alpha", True),
        # Dev branches.
        ("dev-master", "<6.5.8", False),
        ("dev-master", "dev-master", True),
        ("dev-master", "dev-main", False),
        ("dev-master", "*", True),
        ("dev-master || ^1.0", "1.5.0", True),
        ("6.4.x-dev", "<6.4.29", False),
        # Not part of which versions are allowed.
        ("^1.0@dev", "1.5.0", True),
        ("^1.0 as 2.0.0", "2.0.0", False),
        ("dev-main#a1b2c3", "dev-main", True),
        ("<>1.0", "1.0", True),
    ],
)
def test_matches_composer(a: str, b: str, expected: bool):
    """Expected values from composer/semver itself, except for "<>"."""
    assert constraints_overlap(a, b) is expected
    assert constraints_overlap(b, a) is expected
