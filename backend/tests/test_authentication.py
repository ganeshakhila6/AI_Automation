import unittest

from backend.services.authentication import (
    hash_password,
    hash_session_token,
    verify_password,
)


class AuthenticationTests(unittest.TestCase):
    def test_password_hashes_are_salted_and_verified(self):
        first_hash = hash_password("candidate-password-123")
        second_hash = hash_password("candidate-password-123")

        self.assertNotEqual(first_hash, second_hash)
        self.assertTrue(verify_password("candidate-password-123", first_hash))
        self.assertFalse(verify_password("incorrect-password", first_hash))

    def test_password_verification_rejects_malformed_hash(self):
        self.assertFalse(verify_password("password", "not-a-password-hash"))

    def test_session_tokens_are_stored_as_one_way_hashes(self):
        token = "opaque-session-token"

        self.assertEqual(hash_session_token(token), hash_session_token(token))
        self.assertNotEqual(hash_session_token(token), token)
        self.assertNotEqual(hash_session_token(token), hash_session_token("other-token"))


if __name__ == "__main__":
    unittest.main()
