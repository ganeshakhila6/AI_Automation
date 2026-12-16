import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import backend.main as main
from backend.config import DEMO_EMAIL, DEMO_PASSWORD, settings
from fastapi import HTTPException, Response
from starlette.requests import Request


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    async def __aiter__(self):
        for document in self.documents:
            yield document


class FakeCollection:
    def __init__(self, documents):
        self.documents = documents

    def aggregate(self, pipeline):
        return FakeCursor(self.documents)

    def find(self, query, projection):
        return FakeCursor(self.documents)


class FakeDatabase:
    def __init__(self, applications, resumes):
        self.applications = FakeCollection(applications)
        self.resumes = FakeCollection(resumes)


class CandidateSummaryTests(unittest.IsolatedAsyncioTestCase):
    async def test_groups_resumes_by_name_and_sums_application_counts(self):
        original_db = main.db
        main.db = FakeDatabase(
            applications=[
                {
                    "resume_id": "resume-1",
                    "application_status": "Submitted",
                    "submission_confirmation": "2026-01-01T00:00:00Z",
                },
                {"resume_id": "resume-1", "application_status": "Submitting"},
                {"resume_id": "resume-2", "application_status": "Ready for review"},
                {"resume_id": "resume-2", "application_status": "Matching application fields with AI"},
                {"resume_id": "resume-2", "application_status": "Failed"},
                {"resume_id": "resume-3", "application_status": "Pending"},
            ],
            resumes=[
                {"resume_id": "resume-1", "parsed_profile": {"full_name": "Akhila"}},
                {"resume_id": "resume-2", "parsed_profile": {"full_name": "akhila"}},
                {"resume_id": "resume-3", "parsed_profile": {"full_name": "Ganesh"}},
            ],
        )
        try:
            result = await main.candidate_summaries(f"Bearer {settings.api_token}")
        finally:
            main.db = original_db

        self.assertEqual(
            result["candidates"],
            [
                {
                    "name": "Akhila",
                    "applications_sent": 2,
                    "pending_count": 2,
                    "successful_count": 1,
                },
                {
                    "name": "Ganesh",
                    "applications_sent": 0,
                    "pending_count": 1,
                    "successful_count": 0,
                },
            ],
        )

    async def test_demo_login_sets_an_httponly_session_cookie(self):
        request = Request({
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": "/api/session/login",
            "raw_path": b"/api/session/login",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8001),
        })
        response = Response()

        result = await main.session_login(
            main.SessionLogin(email=DEMO_EMAIL, password=f"  {DEMO_PASSWORD}  "),
            request,
            response,
        )

        self.assertEqual(result, {"name": "Demo User"})
        self.assertIn("HttpOnly", response.headers["set-cookie"])

    async def test_demo_login_rejects_an_incorrect_password(self):
        request = Request({
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": "/api/session/login",
            "raw_path": b"/api/session/login",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8001),
        })

        with self.assertRaises(HTTPException) as error:
            await main.session_login(
                main.SessionLogin(email=DEMO_EMAIL, password="wrong-password"),
                request,
                Response(),
            )

        self.assertEqual(error.exception.status_code, 401)

    async def test_manual_submission_confirmation_updates_application_status(self):
        original_db = main.db
        fake_db = FakeDatabase([], [])
        fake_db.applications.find_one = AsyncMock(return_value={
            "application_id": "application-1",
            "candidate_id": "local-user",
            "application_status": "Ready for review",
            "submission_confirmation": None,
        })
        fake_db.applications.update_one = AsyncMock(
            return_value=SimpleNamespace(matched_count=1)
        )
        main.db = fake_db
        try:
            result = await main.confirm_submission(
                "application-1",
                f"Bearer {settings.api_token}",
            )
        finally:
            main.db = original_db

        self.assertEqual(result, {"status": "Submitted", "already_confirmed": False})
        update = fake_db.applications.update_one.call_args.args[1]["$set"]
        self.assertEqual(update["application_status"], "Submitted")
        self.assertIsNotNone(update["submission_confirmation"])


if __name__ == "__main__":
    unittest.main()
