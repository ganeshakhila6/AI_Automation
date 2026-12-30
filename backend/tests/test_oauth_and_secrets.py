import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import backend.main as main
from backend.config import Settings, settings
from cryptography.fernet import Fernet
from backend.services.mail_oauth import (
    GOOGLE_GMAIL_READONLY_SCOPE,
    OAuthConfigurationError,
    authorization_url,
)


class OAuthAndSecretTests(unittest.IsolatedAsyncioTestCase):
    def test_google_environment_aliases_and_readonly_scope(self):
        configured = Settings(
            _env_file=None,
            GOOGLE_CLIENT_ID="client-id",
            GOOGLE_CLIENT_SECRET="client-secret",
            GOOGLE_REDIRECT_URI="http://localhost:8001/callback",
            GOOGLE_GMAIL_SCOPES=GOOGLE_GMAIL_READONLY_SCOPE,
            external_auth_hosts="accounts.google.com, login.microsoftonline.com",
        )
        self.assertEqual(configured.google_oauth_client_id, "client-id")
        self.assertEqual(configured.google_oauth_client_secret, "client-secret")
        self.assertEqual(
            configured.google_mailbox_redirect_uri,
            "http://localhost:8001/callback",
        )
        self.assertEqual(configured.google_gmail_scopes, GOOGLE_GMAIL_READONLY_SCOPE)
        self.assertEqual(
            configured.external_auth_host_allowlist,
            {"accounts.google.com", "login.microsoftonline.com"},
        )
        self.assertEqual(
            Settings(_env_file=None).external_auth_host_allowlist,
            {"accounts.google.com"},
        )

        original_settings = (
            settings.google_oauth_client_id,
            settings.google_oauth_client_secret,
            settings.google_mailbox_redirect_uri,
            settings.google_gmail_scopes,
        )
        try:
            settings.google_oauth_client_id = "client-id"
            settings.google_oauth_client_secret = "client-secret"
            settings.google_mailbox_redirect_uri = "http://localhost:8001/callback"
            settings.google_gmail_scopes = GOOGLE_GMAIL_READONLY_SCOPE
            target, redirect_uri = authorization_url(
                "google",
                "mailbox",
                "state",
                "challenge",
            )
        finally:
            (
                settings.google_oauth_client_id,
                settings.google_oauth_client_secret,
                settings.google_mailbox_redirect_uri,
                settings.google_gmail_scopes,
            ) = original_settings

        self.assertIn("accounts.google.com", target)
        self.assertEqual(redirect_uri, "http://localhost:8001/callback")

    def test_google_mailbox_rejects_broader_than_readonly_scope(self):
        original_scope = settings.google_gmail_scopes
        try:
            settings.google_gmail_scopes = "https://mail.google.com/"
            with self.assertRaises(OAuthConfigurationError):
                authorization_url("google", "mailbox", "state", "challenge")
        finally:
            settings.google_gmail_scopes = original_scope

    def test_oauth_secrets_are_encrypted_and_require_the_correct_key(self):
        original_key = settings.credentials_encryption_key
        try:
            settings.credentials_encryption_key = Fernet.generate_key().decode("ascii")
            encrypted = main.encrypt_secret("refresh-token-value")

            self.assertNotIn("refresh-token-value", encrypted)
            self.assertEqual(main.decrypt_secret(encrypted), "refresh-token-value")

            settings.credentials_encryption_key = Fernet.generate_key().decode("ascii")
            with self.assertRaises(RuntimeError):
                main.decrypt_secret(encrypted)
        finally:
            settings.credentials_encryption_key = original_key

    async def test_oauth_callback_rejects_replayed_or_unknown_state(self):
        original_db = main.db
        fake_db = SimpleNamespace(consume_oauth_state=AsyncMock(return_value=None))
        main.db = fake_db
        try:
            response = await main._oauth_callback(
                "google",
                "mailbox",
                "authorization-code",
                "used-state",
                None,
            )
        finally:
            main.db = original_db

        self.assertIn("mailbox=invalid_state", response.headers["location"])
        fake_db.consume_oauth_state.assert_awaited_once()

    async def test_mailbox_callback_does_not_save_tokens_for_a_different_email(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            consume_oauth_state=AsyncMock(return_value={
                "provider": "google",
                "purpose": "mailbox",
                "user_id": "user-1",
                "candidate_id": "candidate-1",
                "pkce_verifier_encrypted": "encrypted-verifier",
            }),
            get_candidate_email=AsyncMock(return_value="candidate@example.com"),
            save_candidate_mailbox=AsyncMock(),
            save_mail_sender_account=AsyncMock(),
        )
        main.db = fake_db
        try:
            with (
                patch.object(main, "decrypt_secret", return_value="verifier"),
                patch.object(
                    main,
                    "exchange_authorization_code",
                    AsyncMock(return_value={
                        "access_token": "access-token",
                        "refresh_token": "refresh-token",
                        "scope": "gmail.readonly",
                    }),
                ),
                patch.object(
                    main,
                    "get_mailbox_identity",
                    AsyncMock(return_value={"email": "other@example.com"}),
                ),
            ):
                response = await main._oauth_callback(
                    "google",
                    "mailbox",
                    "authorization-code",
                    "new-state",
                    None,
                )
        finally:
            main.db = original_db

        self.assertIn("mailbox=email_mismatch", response.headers["location"])
        fake_db.save_candidate_mailbox.assert_not_awaited()

    async def test_revoked_mailbox_is_reported_as_not_connected(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            list_candidate_mailboxes=AsyncMock(return_value=[
                {
                    "provider": "google",
                    "normalized_email": "candidate@example.com",
                    "mailbox_id": "mailbox-1",
                    "status": "revoked",
                },
            ]),
        )
        main.db = fake_db
        try:
            with patch.object(
                main,
                "current_principal",
                AsyncMock(return_value={
                    "role": "candidate",
                    "candidate_id": "candidate-1",
                }),
            ):
                response = await main.candidate_mailboxes()
        finally:
            main.db = original_db

        google = next(item for item in response["mailboxes"] if item["provider"] == "google")
        self.assertFalse(google["connected"])
        self.assertIsNone(google["email"])
        self.assertEqual(google["status"], "not_connected")


if __name__ == "__main__":
    unittest.main()
