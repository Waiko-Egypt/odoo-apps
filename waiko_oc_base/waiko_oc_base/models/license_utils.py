"""Validation helpers for the OC ERP offline TRUST license format."""

import base64
import binascii
import hashlib
import hmac
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit


DEFAULT_LICENSE_SECRET = (
    "trust-overseas-license-v1-9f2a7c4e8b1d6a3f5c0e2d7b4a9f1c6e"
)


def _utc_datetime(value):
    text = str(value or "").strip()
    if not text:
        raise ValueError("invalid date")
    if "T" not in text:
        parsed = datetime.fromisoformat(text).replace(
            hour=23, minute=59, second=59, microsecond=0
        )
    else:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _server_address(value):
    raw = str(value or "").strip()
    if not raw:
        return "", None
    candidate = raw if "://" in raw else "https://" + raw
    try:
        parsed = urlsplit(candidate)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return "", None
    if not host:
        return "", None
    if (parsed.scheme.lower(), port) in (("http", 80), ("https", 443)):
        port = None
    return host, port


def _server_matches(pattern, server_url):
    pattern = str(pattern or "").strip().lower()
    if pattern == "*":
        return True
    host, port = _server_address(server_url)
    if not host:
        return False
    if pattern.startswith("*."):
        pattern_host, pattern_port = _server_address(pattern[2:])
        if not pattern_host:
            return False
        return (
            (host == pattern_host or host.endswith("." + pattern_host))
            and (pattern_port is None or port == pattern_port)
        )
    pattern_host, pattern_port = _server_address(pattern)
    if not pattern_host:
        return False
    if pattern_port is not None:
        return (host, port) == (pattern_host, pattern_port)
    return host == pattern_host


def verify_trust_license(
    raw_key,
    server_url,
    database,
    secret=DEFAULT_LICENSE_SECRET,
    now=None,
):
    """Return a parsed active subscription payload or raise ValueError."""
    normalized = "".join(str(raw_key or "").split())
    if not normalized:
        raise ValueError("license key is missing")
    if normalized[:6].upper() != "TRUST-" or len(normalized) <= 6:
        raise ValueError("license key format is invalid")

    body = normalized[6:]
    payload_segment, separator, signature = body.rpartition(".")
    if not separator or not payload_segment or not signature:
        raise ValueError("license key format is invalid")
    expected = base64.urlsafe_b64encode(
        hmac.new(
            str(secret).encode("utf-8"),
            payload_segment.encode("ascii"),
            hashlib.sha256,
        ).digest()
    ).decode("ascii").rstrip("=")
    if not hmac.compare_digest(signature, expected):
        raise ValueError("license signature is invalid")

    try:
        payload_bytes = base64.urlsafe_b64decode(
            payload_segment + "=" * (-len(payload_segment) % 4)
        )
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (ValueError, UnicodeDecodeError, binascii.Error) as error:
        raise ValueError("license payload is invalid") from error
    if not isinstance(payload, dict):
        raise ValueError("license payload is invalid")

    company = str(payload.get("companyName", payload.get("company_name", ""))).strip()
    server_pattern = str(
        payload.get(
            "serverUrlPattern",
            payload.get("server_url_pattern", payload.get("server", "")),
        )
    ).strip()
    licensed_database = str(
        payload.get("database", payload.get("db", ""))
    ).strip()
    plan = str(
        payload.get("planTier", payload.get("plan_tier", ""))
    ).strip().lower().replace("-", "_").replace(" ", "_")
    try:
        issued_at = _utc_datetime(payload.get("issuedAt", payload.get("issued_at")))
        expires_at = _utc_datetime(payload.get("expiresAt", payload.get("expires_at")))
    except (TypeError, ValueError) as error:
        raise ValueError("license dates are invalid") from error

    if not company or not server_pattern or not licensed_database:
        raise ValueError("license payload is incomplete")
    if plan not in ("starter", "business", "enterprise_whitelabel"):
        raise ValueError("license does not include an active subscription")
    current_time = now or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    current_time = current_time.astimezone(timezone.utc)
    if expires_at <= current_time:
        raise ValueError("license has expired")
    if issued_at > current_time + timedelta(days=1):
        raise ValueError("license is not active yet")
    if not _server_matches(server_pattern, server_url):
        raise ValueError("license is for a different server")
    if licensed_database != "*" and licensed_database != str(database or "").strip():
        raise ValueError("license is for a different database")

    max_users = payload.get("maxUsers", payload.get("max_users"))
    try:
        max_users = int(max_users)
    except (TypeError, ValueError) as error:
        raise ValueError("license user allowance is invalid") from error
    if max_users < 0:
        raise ValueError("license user allowance is invalid")
    payload["maxUsers"] = max_users
    return payload
