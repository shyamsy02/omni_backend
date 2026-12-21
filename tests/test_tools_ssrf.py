import pytest
from fastapi import HTTPException
from app.services.tools_ssrf import (
    assert_safe_https_url,
    is_blocked_ip,
    normalize_hostname,
    sanitize_headers,
)


def test_blocked_ips():
    for ip in ("0.0.0.0", "10.0.0.1", "100.64.0.1", "127.0.0.1", "169.254.169.254", "172.16.0.1", "192.168.1.1", "::1", "fc00::1", "fe80::1", "::ffff:10.0.0.1"):
        assert is_blocked_ip(ip) is True
    assert is_blocked_ip("8.8.8.8") is False
    assert is_blocked_ip("1.1.1.1") is False


def test_url_and_header_guards():
    assert normalize_hostname("API.Acme.COM.") == "api.acme.com"
    with pytest.raises(HTTPException):
        assert_safe_https_url("http://api.acme.com/v1")
    with pytest.raises(HTTPException):
        assert_safe_https_url("https://api.acme.com:8443/v1")
    with pytest.raises(HTTPException):
        assert_safe_https_url("https://user:pass@api.acme.com/v1")
    with pytest.raises(HTTPException):
        assert_safe_https_url("https://127.0.0.1/v1")

    assert sanitize_headers({"Host": "evil", "Accept": "application/json"}) == {"Accept": "application/json"}
