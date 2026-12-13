import base64
import hashlib
import hmac
import json
import unittest
from datetime import datetime, timezone
from pathlib import Path
from importlib.util import module_from_spec, spec_from_file_location


MODULE_PATH = Path(__file__).resolve().parents[1] / "models" / "license_utils.py"
SPEC = spec_from_file_location("waiko_license_utils", MODULE_PATH)
LICENSE_UTILS = module_from_spec(SPEC)
SPEC.loader.exec_module(LICENSE_UTILS)


class TrustLicenseTests(unittest.TestCase):
    now = datetime(2026, 5, 1, tzinfo=timezone.utc)

    def make_key(self, **overrides):
        payload = {
            "companyName": "Waiko Test",
            "serverUrlPattern": "example.com",
            "database": "odoo_test",
            "planTier": "business",
            "issuedAt": "2026-01-01T00:00:00.000Z",
            "expiresAt": "2026-12-31T23:59:59.000Z",
            "maxUsers": 10,
        }
        payload.update(overrides)
        segment = base64.urlsafe_b64encode(
            json.dumps(payload, separators=(",", ":")).encode("utf-8")
        ).decode("ascii").rstrip("=")
        signature = base64.urlsafe_b64encode(
            hmac.new(
                LICENSE_UTILS.DEFAULT_LICENSE_SECRET.encode("utf-8"),
                segment.encode("ascii"),
                hashlib.sha256,
            ).digest()
        ).decode("ascii").rstrip("=")
        return "TRUST-" + segment + "." + signature

    def verify(self, key, server="https://example.com", database="odoo_test"):
        return LICENSE_UTILS.verify_trust_license(
            key, server, database, now=self.now
        )

    def test_valid_license_and_user_limit(self):
        payload = self.verify(self.make_key())
        self.assertEqual(payload["maxUsers"], 10)

    def test_wildcard_server_preserves_explicit_port(self):
        key = self.make_key(serverUrlPattern="*.example.com:8443")
        self.verify(key, "https://shop.example.com:8443")
        with self.assertRaisesRegex(ValueError, "different server"):
            self.verify(key, "https://shop.example.com:9443")

    def test_rejects_bad_signature_expired_trial_and_wrong_bindings(self):
        key = self.make_key()
        with self.assertRaisesRegex(ValueError, "signature"):
            self.verify(key[:-1] + ("A" if key[-1] != "A" else "B"))
        with self.assertRaisesRegex(ValueError, "expired"):
            self.verify(self.make_key(expiresAt="2026-04-30"))
        with self.assertRaisesRegex(ValueError, "active subscription"):
            self.verify(self.make_key(planTier="trial"))
        with self.assertRaisesRegex(ValueError, "different server"):
            self.verify(key, "https://other.example.com")
        with self.assertRaisesRegex(ValueError, "different database"):
            self.verify(key, database="other_database")

    def test_rejects_missing_key_and_invalid_seat_allowance(self):
        with self.assertRaisesRegex(ValueError, "missing"):
            self.verify("")
        with self.assertRaisesRegex(ValueError, "user allowance"):
            self.verify(self.make_key(maxUsers=-1))


if __name__ == "__main__":
    unittest.main()
