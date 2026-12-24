import re

from app.scanner.dto import QualityFinding

# Filters out assignments that are obviously placeholders, not real secrets.
_PLACEHOLDER_RE = re.compile(
    r"(xxx|example|changeme|change_me|dummy|placeholder|your[_-]?\w*|todo|(?<![a-z])test(ing)?|redacted|sample|<|\{\{)",
    re.IGNORECASE,
)

# Branded patterns: specific enough that a match is almost never a false
# positive, unlike a generic high-entropy-string heuristic.
_BRANDED_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("AWS access key", re.compile(r"AKIA[0-9A-Z]{16}")),
    ("GitHub token", re.compile(r"gh[opsu]_[A-Za-z0-9]{36,}")),
    ("Slack token", re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,}")),
    ("Stripe live key", re.compile(r"sk_live_[0-9A-Za-z]{24,}")),
    # The type prefix (RSA/EC/OPENSSH/DSA) is itself optional via the
    # trailing "?" -- PKCS#8 unencrypted keys use a PEM header with no type
    # prefix at all. No empty alternative inside the group itself (flagged
    # by SonarCloud python:S5842/S6323): that would be redundant with the
    # outer "?" and match the empty string pointlessly.
    ("PEM private key", re.compile(r"-----BEGIN (RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
]

_BASIC_AUTH_URL = "Basic-auth URL credential"
_BASIC_AUTH_RE = re.compile(
    r"(?<![a-z0-9+.-])(?P<shown>[a-z][a-z0-9+.-]*://[^\s/'\"]+:(?P<password>[^\s/'\"@]+)@)[^\s/'\"]*"
)
# https://user:pass@... in a description or a comment.
_EXAMPLE_PASSWORD_RE = re.compile(r"(?i)pass(word|wd)?|pwd|secret")

_TEST_FOLDERS = ("test/", "tests/", "dev/tests/")

_KEYWORD = r"(?:password|passwd|secret|api[_-]?key|token)"

# A literal string assigned to something that looks like a credential —
# filtered through _PLACEHOLDER_RE above to cut false positives. The whole name
# may be longer than the keyword ($dbPassword, SECRET_KEY) and be an array key or
# an argument ('api_key' => '...', define('API_KEY', '...')).
# Lengths are bounded so that a long generated string can't make this quadratic.
_ASSIGNED_RE = re.compile(
    rf"""(?ix) (?<![\w-]) ([\w-]{{0,40}}{_KEYWORD}[\w-]{{0,40}}) (['"]?) \s*(=>?|,)\s* (['"])([^'"]{{6,}})\4"""
)
# The same in etc/config.xml, where a module's default settings live.
_XML_VALUE_RE = re.compile(rf"(?i)<([\w-]{{0,40}}{_KEYWORD}[\w-]{{0,40}})(?:\s[^>]*)?>\s*([^<\s]+)\s*</")
_BARE_KEYWORD_RE = re.compile(rf"(?i){_KEYWORD}")


def _is_path_or_pattern(value: str) -> bool:
    """A config path (algolia/credentials/api_key) or a regular expression
    ('/^[a-z0-9]{32}$/') that describes a secret instead of being one."""
    return (
        re.fullmatch(r"[a-z0-9_]+(/[a-z0-9_]+)+", value) is not None
        or re.fullmatch(r"([/#~]).*[\[\\(].*\1[a-zA-Z]*", value) is not None
    )


def _looks_generated(value: str) -> bool:
    """Letters and digits, no spaces, not a name like "oauth2_token". Every
    label, config path and field name that Magento code assigns to such keys
    fails this (checked on Magento core and 16 public extensions)."""
    return (
        len(value) >= 8
        and not re.search(r"\s", value)
        and re.search(r"[A-Za-z]", value) is not None
        and re.search(r"\d", value) is not None
        and not _BARE_KEYWORD_RE.search(value)
    )


def _is_plain_assignment(match: re.Match[str]) -> bool:
    """`$password = '...'`, `->password = '...'` or `const PASSWORD = '...'`: clear
    enough to take any value, unlike `"?token=" . $x . "..."` or a constant that
    only repeats its own name (APIKEY = 'apikey')."""
    name, quote, operator, value = match.group(1), match.group(2), match.group(3), match.group(5)
    return (
        operator == "="
        and not quote
        and match.string[max(match.start() - 1, 0)] in "$> "
        and _BARE_KEYWORD_RE.fullmatch(name) is not None
        and _BARE_KEYWORD_RE.fullmatch(value) is None
    )


def _redact(value: str) -> str:
    return f"{value[:3]}...({len(value)} chars)"


def _line_of(source: str, offset: int) -> int:
    return source.count("\n", 0, offset) + 1


def _scan_text(source: str, relative_file_path: str) -> list[QualityFinding]:
    branded = [(label, match) for label, pattern in _BRANDED_PATTERNS for match in pattern.finditer(source)]
    findings = [
        QualityFinding(
            check_type="hardcoded_secret",
            severity="blocking",
            file_path=relative_file_path,
            line=_line_of(source, match.start()),
            message=f"{label}: {_redact(match.group(0))}",
        )
        for label, match in branded
    ]

    # Test/ is full of made-up passwords; only a branded key above is worth
    # reporting there.
    if relative_file_path.lower().startswith(_TEST_FOLDERS):
        return findings

    for match in _BASIC_AUTH_RE.finditer(source):
        if _PLACEHOLDER_RE.search(match.group(0)) or _EXAMPLE_PASSWORD_RE.fullmatch(match["password"]):
            continue
        branded.append((_BASIC_AUTH_URL, match))
        findings.append(
            QualityFinding(
                check_type="hardcoded_secret",
                severity="blocking",
                file_path=relative_file_path,
                line=_line_of(source, match.start()),
                message=f"{_BASIC_AUTH_URL}: {_redact(match['shown'])}",
            )
        )

    if relative_file_path.endswith(".xml"):
        candidates = [(m, m.group(2), False) for m in _XML_VALUE_RE.finditer(source)]
    else:
        candidates = [(m, m.group(5), _is_plain_assignment(m)) for m in _ASSIGNED_RE.finditer(source)]
    for match, value, any_value in candidates:
        if _PLACEHOLDER_RE.search(value) or _is_path_or_pattern(value) or not (any_value or _looks_generated(value)):
            continue
        # $api_key = 'sk_live_...' is one secret, already reported by its brand.
        if any(match.start() <= found.start() < match.end() for _, found in branded):
            continue
        findings.append(
            QualityFinding(
                check_type="hardcoded_secret",
                severity="blocking",
                file_path=relative_file_path,
                line=_line_of(source, match.start()),
                message=f"hardcoded {match.group(1)}: {_redact(value)}",
            )
        )

    return findings


def scan_hardcoded_secrets(sources: dict[str, bytes]) -> list[QualityFinding]:
    """Pure regex over raw source text — no subprocess, no AST. The matched
    secret value is never stored, only a short redacted preview.

    Takes the module's already-read file bytes (see discovery.py's
    read_module_source_files, the single place every file is read from disk
    per scan) instead of re-walking and re-reading every file itself.
    """
    findings: list[QualityFinding] = []
    for relative_file_path, content in sources.items():
        source = content.decode("utf-8", errors="replace")
        findings.extend(_scan_text(source, relative_file_path))
    return findings
