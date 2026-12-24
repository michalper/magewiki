"""Whether two Composer version constraints have a version in common.

Follows composer/semver, and was compared with it on thousands of pairs of
constraints: exact versions, `>=`/`<=`/`>`/`<`, `^`, `~`, wildcards, `1.0 - 2.0`
ranges, AND, OR, pre-releases, Magento's `-p1` patches and dev branches. Only
`!=` is simplified, see _parse_simple.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# Four numbers, the stability (_STABILITY) and its number: 2.4.5-p14 is
# (2, 4, 5, 0, 1, 14).
Version = tuple[int, ...]

_STABILITY = {"dev": -4, "alpha": -3, "a": -3, "beta": -2, "b": -2, "rc": -1, "": 0, "stable": 0}
_STABILITY |= {"patch": 1, "pl": 1, "p": 1}
_STABLE = (0, 0)
# The very first version of a number: 2.0.0-dev comes before 2.0.0-alpha1.
_EARLIEST = (-4, 0)
# How Composer fills the "x" of a branch: 2.4.x-dev is newer than every 2.4 release.
_BRANCH_NUMBER = 9999999

_VERSION_RE = re.compile(
    r"v?(?P<numbers>\d+(?:\.\d+){0,3})"
    r"(?:[._-]?(?P<stability>stable|beta|b|rc|alpha|a|patch|pl|p)?[.-]?(?P<number>\d+)?)?(?P<dev>[.-]?dev)?",
    re.IGNORECASE,
)
_BRANCH_RE = re.compile(r"v?(?P<numbers>\d+(?:\.\d+){0,2})\.x-dev", re.IGNORECASE)


def _numbers(raw: str) -> list[int]:
    match = _VERSION_RE.match(raw)
    return [int(part) for part in match["numbers"].split(".")] if match else [0]


def _suffix(raw: str) -> tuple[int, int] | None:
    """Stability and its number, None if the version doesn't name any."""
    match = _VERSION_RE.match(raw)
    if match is None or not (match["stability"] or match["dev"]):
        return None
    if match["dev"]:
        return _EARLIEST
    return _STABILITY[match["stability"].lower()], int(match["number"] or 0)


def _version(numbers: list[int], suffix: tuple[int, int]) -> Version:
    return (*numbers, *(0,) * (4 - len(numbers)), *suffix)


def _parse_version(raw: str, default_suffix: tuple[int, int] = _STABLE) -> Version:
    if branch := _BRANCH_RE.fullmatch(raw):
        numbers = [int(part) for part in branch["numbers"].split(".")]
        return (*numbers, *(_BRANCH_NUMBER,) * (4 - len(numbers)), *_EARLIEST)
    return _version(_numbers(raw), _suffix(raw) or default_suffix)


def _bump(numbers: list[int], index: int) -> Version:
    """The first version after all those sharing the first `index + 1` numbers --
    the exclusive upper bound for ^/~/wildcard."""
    return _version([*numbers[:index], numbers[index] + 1], _EARLIEST)


@dataclass
class Interval:
    low: Version | None  # None = unbounded below
    low_inclusive: bool
    high: Version | None  # None = unbounded above
    high_inclusive: bool

    def overlaps(self, other: Interval) -> bool:
        return self._starts_before_end_of(other) and other._starts_before_end_of(self)

    def _starts_before_end_of(self, other: Interval) -> bool:
        if self.low is None or other.high is None:
            return True
        return self.low < other.high or (self.low == other.high and self.low_inclusive and other.high_inclusive)


_UNBOUNDED = Interval(None, True, None, True)


def _parse_simple(token: str) -> Interval:
    if token in ("*", "x"):
        return _UNBOUNDED

    if token.startswith(">="):
        return Interval(_parse_version(token[2:], _EARLIEST), True, None, True)
    if token.startswith("<="):
        return Interval(None, True, _parse_version(token[2:]), True)
    if token.startswith(("!=", "<>")):
        # Not expressible as a single interval; treat as unbounded (never
        # the reason an overlap check says "no overlap") rather than wrong.
        return _UNBOUNDED
    if token.startswith(">"):
        return Interval(_parse_version(token[1:]), False, None, True)
    if token.startswith("<"):
        return Interval(None, True, _parse_version(token[1:], _EARLIEST), False)
    token = token.lstrip("=")

    if token.startswith("^"):
        numbers = _numbers(token[1:])
        bump_index = next((i for i, part in enumerate(numbers) if part != 0), len(numbers) - 1)
        return Interval(_parse_version(token[1:], _EARLIEST), True, _bump(numbers, bump_index), False)

    if token.startswith("~"):
        numbers = _numbers(token[1:])
        return Interval(_parse_version(token[1:], _EARLIEST), True, _bump(numbers, max(len(numbers) - 2, 0)), False)

    if token.endswith((".*", ".x")):
        numbers = _numbers(token)
        return Interval(_version(numbers, _EARLIEST), True, _bump(numbers, len(numbers) - 1), False)

    version = _parse_version(token)
    return Interval(version, True, version, True)


_HYPHEN_RANGE_RE = re.compile(r"(\S+)\s+-\s+(\S+)")


def _expand_hyphen_range(match: re.Match[str]) -> str:
    """"1.0 - 2.1.0" is >=1.0 <=2.1.0, but "1.0 - 2.1" includes all of 2.1."""
    low, high = match.groups()
    numbers = _numbers(high)
    if len(numbers) >= 3 or _suffix(high):
        return f">={low} <={high}"
    return f">={low} <{'.'.join(map(str, [*numbers[:-1], numbers[-1] + 1]))}"


# "^1.0@dev", "dev-main#a1b2c3" and "dev-main as 1.0.0": which of the allowed
# versions gets installed, not which ones are allowed.
_IGNORED_RE = re.compile(r"\s+as\s+\S+|@\w+|#\w+", re.IGNORECASE)
_SPACE_AFTER_OPERATOR_RE = re.compile(r"([<>=!^~])\s+")


def _parse_and_group(group: str) -> Interval:
    group = _IGNORED_RE.sub("", group.strip())
    group = _HYPHEN_RANGE_RE.sub(_expand_hyphen_range, group)
    group = _SPACE_AFTER_OPERATOR_RE.sub(r"\1", group)
    return _intersect_and_group([_parse_simple(token) for token in re.split(r"[,\s]+", group) if token])


def _intersect_and_group(intervals: list[Interval]) -> Interval:
    low: Version | None = None
    low_inclusive = True
    high: Version | None = None
    high_inclusive = True

    for iv in intervals:
        if iv.low is not None and (low is None or iv.low > low or (iv.low == low and not iv.low_inclusive)):
            low, low_inclusive = iv.low, iv.low_inclusive
        if iv.high is not None and (high is None or iv.high < high or (iv.high == high and not iv.high_inclusive)):
            high, high_inclusive = iv.high, iv.high_inclusive

    return Interval(low, low_inclusive, high, high_inclusive)


_OR_RE = re.compile(r"\|\|?")  # composer.json uses "||"; Packagist advisories use a single "|"


_BRANCH_NAME_RE = re.compile(r"dev-[^\s,|@#]+")


def constraints_overlap(a: str, b: str) -> bool:
    """Whether at least one version satisfies both Composer constraints."""
    # A branch such as dev-master has no place among the version numbers.
    groups_a, groups_b = _OR_RE.split(a), _OR_RE.split(b)
    for group_a in groups_a:
        for group_b in groups_b:
            branch_a, branch_b = _BRANCH_NAME_RE.search(group_a), _BRANCH_NAME_RE.search(group_b)
            if branch_a and branch_b:
                if branch_a.group() == branch_b.group():
                    return True
            elif branch_a or branch_b:
                if "*" in (group_a.strip(), group_b.strip()):
                    return True
            elif _parse_and_group(group_a).overlaps(_parse_and_group(group_b)):
                return True
    return False
