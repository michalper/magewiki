import pytest

from app.scanner.secrets_scanner import scan_hardcoded_secrets


def test_scan_hardcoded_secrets_detects_aws_key():
    findings = scan_hardcoded_secrets({"Config.php": b"<?php\n$key = 'AKIAABCDEFGHIJKLMNOP';\n"})

    assert len(findings) == 1
    assert findings[0].check_type == "hardcoded_secret"
    assert findings[0].severity == "blocking"
    assert "AWS access key" in findings[0].message
    # The actual key value is never stored, only a short redacted preview.
    assert "AKIAABCDEFGHIJKLMNOP" not in findings[0].message
    assert "AKI" in findings[0].message


def test_scan_hardcoded_secrets_detects_generic_password_literal():
    findings = scan_hardcoded_secrets({"Config.php": b"<?php\n$password = 'hunter2hunter2';\n"})

    assert len(findings) == 1
    assert "hunter2hunter2" not in findings[0].message


def test_scan_hardcoded_secrets_detects_a_pem_private_key_with_a_type_prefix():
    # A PEM header literal used to test our own detector catching it, not a
    # real key -- gitleaks:allow
    findings = scan_hardcoded_secrets(
        {"Config.php": b"<?php\n// -----BEGIN RSA PRIVATE KEY-----\n"}  # gitleaks:allow
    )

    assert len(findings) == 1
    assert "PEM private key" in findings[0].message


def test_scan_hardcoded_secrets_detects_a_pkcs8_pem_private_key_with_no_type_prefix():
    # PKCS#8 unencrypted keys have no RSA/EC/OPENSSH/DSA prefix at all --
    # the regex's optional group must still match a bare "PRIVATE KEY"
    # header, not just the prefixed variants. Same as above, a literal used
    # to test our own detector -- gitleaks:allow
    findings = scan_hardcoded_secrets({"Config.php": b"<?php\n// -----BEGIN PRIVATE KEY-----\n"})  # gitleaks:allow

    assert len(findings) == 1
    assert "PEM private key" in findings[0].message


def test_scan_hardcoded_secrets_ignores_placeholders():
    source = b"<?php\n$password = 'changeme';\n$token = 'your_token_here';\n"
    assert scan_hardcoded_secrets({"Config.php": source}) == []


def test_scan_hardcoded_secrets_with_no_secrets():
    assert scan_hardcoded_secrets({"Clean.php": b"<?php\nclass Clean {}\n"}) == []


_VALUE = "Zx9" + "QpL2mN8vR4tW7"  # assembled, so secret scanners leave this file alone


@pytest.mark.parametrize(
    "line",
    [
        f"$config = ['api_key' => '{_VALUE}'];",
        f'$config = ["password" => "{_VALUE}"];',
        f"$dbPassword = '{_VALUE}';",
        f"const SECRET_KEY = '{_VALUE}';",
        f"define('API_KEY', '{_VALUE}');",
        "$password = 'MyRealLatestPassw0rd';",
        "$password = 'abc/def/Ghi';",
        f"$url = 'https://bob:{_VALUE}@shop.com/path';",
    ],
)
def test_scan_hardcoded_secrets_detects_every_common_way_to_write_one(line: str):
    findings = scan_hardcoded_secrets({"Config.php": f"<?php\n{line}\n".encode()})

    assert [f.line for f in findings] == [2]
    assert _VALUE not in findings[0].message


@pytest.mark.parametrize(
    "line",
    [
        "$labels = ['password' => 'Current Password', 'token' => 'access_token_label'];",
        "const XML_PATH_API_KEY = 'payment/acme/api_key';",
        "$map = ['token' => 'oauth2_token_v2'];",
        "$password = 'test1234';",
        "$url = 'https://example.com/?token=' . $token . '&page=1';",
        "const APIKEY = 'apikey';",
        "const API_KEY = 'acme_credentials/credentials/api_key';",
        r"const TOKEN_PATTERN = '/\A[A-Za-z0-9]{32}\z/';",
        "$url = 'https://user:pass@shop.com/path';",
        "$url = 'https://bob:hunter22@example.com/path';",
    ],
)
def test_scan_hardcoded_secrets_ignores_names_labels_and_paths(line: str):
    assert scan_hardcoded_secrets({"Config.php": f"<?php\n{line}\n".encode()}) == []


def test_scan_hardcoded_secrets_reads_default_settings_in_config_xml():
    source = (
        "<config><default><payment><acme>\n"
        "<api_key>payment/acme</api_key><title>Acme 2000 Payments</title>\n"
        f"<client_secret>{_VALUE}</client_secret>\n"
        "</acme></payment></default></config>"
    )
    findings = scan_hardcoded_secrets({"etc/config.xml": source.encode()})
    assert [(f.line, f.file_path) for f in findings] == [(3, "etc/config.xml")]


def test_scan_hardcoded_secrets_reports_only_branded_keys_in_tests():
    source = f"<?php\n$password = '{_VALUE}';\n$key = 'AKIAABCDEFGHIJKLMNOP';\n$url = 'https://bob:{_VALUE}@shop.com';\n"
    for path in ("Test/Unit/FooTest.php", "dev/tests/install-config-mysql.php"):
        findings = scan_hardcoded_secrets({path: source.encode()})
        assert [f.line for f in findings] == [3]


def test_scan_hardcoded_secrets_counts_a_branded_key_in_a_variable_once():
    key = "sk_live_" + "a1b2c3d4" * 3  # made up, split so secret scanners skip it
    source = f"<?php\n$api_key = '{key}';\n$password = 'hunter2hunter2';\n"

    findings = scan_hardcoded_secrets({"Config.php": source.encode()})

    assert [(f.line, f.message.split(":")[0]) for f in findings] == [(2, "Stripe live key"), (3, "hardcoded password")]
