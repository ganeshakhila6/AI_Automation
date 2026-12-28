import base64
from datetime import datetime, timedelta, timezone
import unittest
from unittest.mock import patch

from backend.services import gmail_otp


class _Response:
    is_error = False

    def __init__(self, body):
        self.body = body

    def json(self):
        return self.body


class _GmailClient:
    def __init__(self, messages):
        self.messages = messages
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    async def get(self, url, headers, params):
        self.calls.append((url, params))
        if url == gmail_otp.GMAIL_MESSAGES_URL:
            return _Response({
                "messages": [{"id": message_id} for message_id in self.messages]
            })
        message_id = url.rsplit("/", 1)[-1]
        return _Response(self.messages[message_id])


def _gmail_message(
    message_id,
    recipient,
    sender,
    body,
    received_at,
    subject="Verification code",
):
    encoded_body = base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")
    return {
        "id": message_id,
        "internalDate": str(int(received_at.timestamp() * 1000)),
        "payload": {
            "mimeType": "text/plain",
            "headers": [
                {"name": "To", "value": recipient},
                {"name": "From", "value": sender},
                {"name": "Subject", "value": subject},
            ],
            "body": {"data": encoded_body},
        },
    }


class GmailOtpTests(unittest.IsolatedAsyncioTestCase):
    async def test_retrieves_generic_verification_link_from_application_context(self):
        requested_at = datetime.now(timezone.utc)
        body = (
            'Confirm your account: '
            '<a href="https://careers.example.com/verify/account">'
            'Verify account</a>'
        )
        message = _gmail_message(
            "generic-verification",
            "candidate@example.com",
            "Careers <noreply@careers.example.com>",
            body,
            requested_at + timedelta(seconds=1),
            subject="Verify your careers account",
        )
        message["payload"]["mimeType"] = "text/html"
        client = _GmailClient({"generic-verification": message})
        with patch.object(gmail_otp.httpx, "AsyncClient", return_value=client):
            result = await gmail_otp.find_candidate_gmail_verification_link(
                "access-token",
                "candidate@example.com",
                requested_at,
                ["https://careers.example.com/apply/job-123"],
            )

        self.assertEqual(
            result.url,
            "https://careers.example.com/verify/account",
        )
        self.assertFalse(result.ambiguous)

    async def test_retrieves_recent_verification_link(self):
        requested_at = datetime.now(timezone.utc)
        body = (
            'Please verify your account: '
            '<a href="https://wd5.myworkday.com/Careers_External/verify/account">'
            'Verify account</a>'
        )
        message = _gmail_message(
            "verification",
            "candidate@example.com",
            "Workday <noreply@myworkday.com>",
            body,
            requested_at + timedelta(seconds=1),
            subject="Verify your Workday account",
        )
        message["payload"]["mimeType"] = "text/html"
        client = _GmailClient({"verification": message})
        with patch.object(gmail_otp.httpx, "AsyncClient", return_value=client):
            result = await gmail_otp.find_candidate_gmail_verification_link(
                "access-token",
                "candidate@example.com",
                requested_at,
                ["https://thehartford.wd5.myworkdayjobs.com/login"],
            )

        self.assertEqual(
            result.url,
            "https://wd5.myworkday.com/Careers_External/verify/account",
        )
        self.assertFalse(result.ambiguous)

    async def test_retrieves_recent_code_for_candidate_and_related_application_domain(self):
        requested_at = datetime.now(timezone.utc)
        client = _GmailClient({
            "recent": _gmail_message(
                "recent",
                "candidate@example.com",
                "Careers Security <security@jobs.example.com>",
                "Your verification code is 482913.",
                requested_at + timedelta(seconds=1),
            )
        })
        with patch.object(gmail_otp.httpx, "AsyncClient", return_value=client):
            result = await gmail_otp.find_candidate_gmail_otp(
                "access-token",
                "candidate@example.com",
                requested_at,
                ["https://apply.jobs.example.com/login"],
            )

        self.assertEqual(result.code, "482913")
        self.assertFalse(result.ambiguous)
        self.assertIn("recent", result.seen_message_ids)
        self.assertIn("to:candidate@example.com", client.calls[0][1]["q"])

    async def test_ignores_stale_messages_and_unrelated_senders(self):
        requested_at = datetime.now(timezone.utc)
        client = _GmailClient({
            "stale": _gmail_message(
                "stale",
                "candidate@example.com",
                "Careers <security@jobs.example.com>",
                "Your verification code is 111222.",
                requested_at - timedelta(minutes=2),
            ),
            "unrelated": _gmail_message(
                "unrelated",
                "candidate@example.com",
                "Other Service <security@other.test>",
                "Your verification code is 333444.",
                requested_at + timedelta(seconds=1),
            ),
        })
        with patch.object(gmail_otp.httpx, "AsyncClient", return_value=client):
            result = await gmail_otp.find_candidate_gmail_otp(
                "access-token",
                "candidate@example.com",
                requested_at,
                ["https://apply.jobs.example.com/login"],
            )

        self.assertIsNone(result.code)
        self.assertFalse(result.ambiguous)

    async def test_rejects_ambiguous_matching_codes(self):
        requested_at = datetime.now(timezone.utc)
        client = _GmailClient({
            "first": _gmail_message(
                "first",
                "candidate@example.com",
                "Careers <security@jobs.example.com>",
                "Your verification code is 111222.",
                requested_at + timedelta(seconds=1),
            ),
            "second": _gmail_message(
                "second",
                "candidate@example.com",
                "Careers <security@jobs.example.com>",
                "Your verification code is 333444.",
                requested_at + timedelta(seconds=2),
            ),
        })
        with patch.object(gmail_otp.httpx, "AsyncClient", return_value=client):
            result = await gmail_otp.find_candidate_gmail_otp(
                "access-token",
                "candidate@example.com",
                requested_at,
                ["https://apply.jobs.example.com/login"],
            )

        self.assertIsNone(result.code)
        self.assertTrue(result.ambiguous)

