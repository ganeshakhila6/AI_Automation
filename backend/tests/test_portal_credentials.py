import unittest
from unittest.mock import patch

from backend.services.portal_credentials import (
    default_password,
    decrypt_password,
    encrypt_password,
)


class PortalCredentialTests(unittest.TestCase):
    @patch(
        "backend.services.portal_credentials.settings",
        new=type(
            "Settings",
            (),
            {"credentials_encryption_key": "5WU5OVvVFQ6nIxVNXnIQ-Iaw29sUK0QCBreaWOQLzBY="},
        )(),
    )
    def test_encrypts_and_decrypts_password(self):
        encrypted = encrypt_password("Akhila@123")
        self.assertNotIn("Akhila@123", encrypted)
        self.assertEqual(decrypt_password(encrypted), "Akhila@123")

    def test_default_password_uses_first_name(self):
        self.assertEqual(default_password("Akhila"), "Akhila@2026Secure")
