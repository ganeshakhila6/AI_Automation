import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import backend.main as main
from backend.config import (
    DEMO_EMAIL,
    DEMO_PASSWORD,
    settings,
)
from fastapi import BackgroundTasks, HTTPException, Response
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

        self.assertEqual(
            result,
            {
                "name": "Demo User",
                "email": DEMO_EMAIL,
                "role": "employee",
                "candidate_id": "local-user",
            },
        )
        self.assertIn("HttpOnly", response.headers["set-cookie"])

    async def test_admin_login_accepts_only_admin_accounts(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            get_candidate_account=AsyncMock(side_effect=[
                {
                    "user_id": "admin-1",
                    "normalized_email": "admin@example.com",
                    "password_hash": "stored-hash",
                    "display_name": "Admin",
                    "role": "admin",
                    "candidate_id": None,
                    "email_verified": True,
                },
                {
                    "user_id": "employee-1",
                    "normalized_email": "employee@example.com",
                    "password_hash": "stored-hash",
                    "display_name": "Employee",
                    "role": "employee",
                    "candidate_id": None,
                    "email_verified": True,
                },
            ]),
            create_auth_session=AsyncMock(),
        )
        main.db = fake_db

        def make_request():
            return Request({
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

        try:
            with patch.object(main, "verify_password", return_value=True):
                result = await main.session_login(
                    main.SessionLogin(
                        email="admin@example.com",
                        password="admin-password",
                        login_role="admin",
                    ),
                    make_request(),
                    Response(),
                )
                with self.assertRaises(HTTPException) as error:
                    await main.session_login(
                        main.SessionLogin(
                            email="employee@example.com",
                            password="employee-password",
                            login_role="admin",
                        ),
                        make_request(),
                        Response(),
                    )
        finally:
            main.db = original_db

        self.assertEqual(result["role"], "admin")
        self.assertEqual(error.exception.status_code, 403)

    async def test_candidate_registration_creates_a_scoped_session(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            create_candidate_account=AsyncMock(return_value={
                "user_id": "user-1",
                "candidate_id": "candidate-1",
                "email": "candidate@example.com",
                "name": "Candidate Person",
                "role": "candidate",
            }),
            create_auth_session=AsyncMock(),
            write_audit_log=AsyncMock(),
        )
        main.db = fake_db
        request = Request({
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": "/api/session/register",
            "raw_path": b"/api/session/register",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8001),
        })
        response = Response()
        try:
            result = await main.candidate_register(
                main.CandidateRegistration(
                    email=" Candidate@Example.com ",
                    password="abc123",
                    name=" Candidate Person ",
                ),
                request,
                response,
            )
        finally:
            main.db = original_db

        self.assertEqual(result["role"], "candidate")
        self.assertEqual(result["candidate_id"], "candidate-1")
        self.assertFalse(result["email_verified"])
        fake_db.create_candidate_account.assert_awaited_once()
        created_email, password_hash, display_name = (
            fake_db.create_candidate_account.call_args.args
        )
        self.assertEqual(created_email, "candidate@example.com")
        self.assertNotEqual(password_hash, "abc123")
        self.assertTrue(main.verify_password("abc123", password_hash))
        self.assertEqual(display_name, "Candidate Person")
        fake_db.create_auth_session.assert_awaited_once()
        fake_db.write_audit_log.assert_awaited_once_with(
            "user-1",
            "candidate.registered",
            "candidate-1",
        )
        self.assertIn("HttpOnly", response.headers["set-cookie"])

    async def test_candidate_registration_rejects_passwords_shorter_than_six_characters(self):
        original_db = main.db
        fake_db = SimpleNamespace(create_candidate_account=AsyncMock())
        main.db = fake_db
        request = Request({
            "type": "http",
            "method": "POST",
            "scheme": "http",
            "path": "/api/session/register",
            "raw_path": b"/api/session/register",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 8001),
        })
        try:
            with self.assertRaises(HTTPException) as error:
                await main.candidate_register(
                    main.CandidateRegistration(
                        email="candidate@example.com",
                        password="abc12",
                        name="Candidate Person",
                    ),
                    request,
                    Response(),
                )
        finally:
            main.db = original_db

        self.assertEqual(error.exception.status_code, 422)
        self.assertIn("6 and 1024", error.exception.detail)
        fake_db.create_candidate_account.assert_not_awaited()

    async def test_staff_password_accepts_six_characters(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            create_staff_account=AsyncMock(return_value={
                "user_id": "employee-1",
                "role": "employee",
            }),
            write_audit_log=AsyncMock(),
        )
        main.db = fake_db
        with patch.object(main, "current_principal", AsyncMock(return_value={
            "role": "super_admin",
            "user_id": "admin-1",
        })):
            try:
                result = await main.admin_create_user(
                    main.StaffAccountIn(
                        email="new-employee@example.com",
                        name="New Employee",
                        password="abc123",
                    ),
                    "Bearer admin-session",
                )
            finally:
                main.db = original_db

        self.assertEqual(result["role"], "employee")
        _, password_hash, _, role = fake_db.create_staff_account.call_args.args
        self.assertEqual(role, "employee")
        self.assertTrue(main.verify_password("abc123", password_hash))

    async def test_candidate_cannot_start_employee_automation(self):
        original_principal = main.current_principal
        main.current_principal = AsyncMock(return_value={
            "role": "candidate",
            "candidate_id": "candidate-1",
        })
        try:
            with self.assertRaises(HTTPException) as error:
                await main.start(
                    main.BatchIn(
                        candidate_id="candidate-1",
                        resume_id="resume-1",
                        urls=["https://jobs.example.com/role"],
                    ),
                    main.BackgroundTasks(),
                    "Bearer candidate-session",
                )
        finally:
            main.current_principal = original_principal

        self.assertEqual(error.exception.status_code, 403)

    async def test_candidate_can_log_in_before_mailbox_verification(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            get_candidate_account=AsyncMock(return_value={
                "user_id": "user-1",
                "normalized_email": "candidate@example.com",
                "password_hash": "stored-hash",
                "display_name": "Candidate Person",
                "role": "candidate",
                "candidate_id": "candidate-1",
                "email_verified": False,
            }),
            create_auth_session=AsyncMock(),
        )
        main.db = fake_db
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
        try:
            with patch.object(main, "verify_password", return_value=True):
                result = await main.session_login(
                    main.SessionLogin(
                        email="candidate@example.com",
                        password="candidate-password-123",
                    ),
                    request,
                    response,
                )
        finally:
            main.db = original_db

        self.assertEqual(result["role"], "candidate")
        self.assertEqual(result["candidate_id"], "candidate-1")
        self.assertFalse(result["email_verified"])
        fake_db.create_auth_session.assert_awaited_once()

    async def test_employee_account_cannot_log_in_through_candidate_portal(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            get_candidate_account=AsyncMock(return_value={
                "user_id": "employee-1",
                "normalized_email": "employee@example.com",
                "password_hash": "stored-hash",
                "display_name": "Employee",
                "role": "employee",
                "candidate_id": None,
                "email_verified": True,
            }),
        )
        main.db = fake_db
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
        try:
            with patch.object(main, "verify_password", return_value=True):
                with self.assertRaises(HTTPException) as error:
                    await main.session_login(
                        main.SessionLogin(
                            email="employee@example.com",
                            password="employee-password",
                            login_role="candidate",
                        ),
                        request,
                        Response(),
                    )
        finally:
            main.db = original_db

        self.assertEqual(error.exception.status_code, 403)

    async def test_employee_cannot_access_an_unassigned_candidate(self):
        original_db = main.db
        fake_db = SimpleNamespace(
            is_candidate_assigned=AsyncMock(return_value=False),
        )
        main.db = fake_db
        try:
            with self.assertRaises(HTTPException) as error:
                await main.authorize_candidate_access(
                    {"role": "employee", "employee_id": "employee-1"},
                    "candidate-1",
                )
        finally:
            main.db = original_db

        self.assertEqual(error.exception.status_code, 403)
        fake_db.is_candidate_assigned.assert_awaited_once_with(
            "employee-1",
            "candidate-1",
        )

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
                BackgroundTasks(),
                f"Bearer {settings.api_token}",
            )
        finally:
            main.db = original_db

        self.assertEqual(result, {"status": "Submitted", "already_confirmed": False})
        update = fake_db.applications.update_one.call_args.args[1]["$set"]
        self.assertEqual(update["application_status"], "Submitted")
        self.assertIsNotNone(update["submission_confirmation"])

    async def test_manual_submission_is_not_overwritten_by_late_worker_update(self):
        original_db = main.db
        fake_db = FakeDatabase([], [])
        fake_db.applications.find_one = AsyncMock(return_value={
            "application_id": "application-1",
            "candidate_id": "local-user",
            "application_status": "Submitted",
            "submission_confirmation": "2026-12-30T00:00:00Z",
        })
        main.db = fake_db
        try:
            result = await main.confirm_submission(
                "application-1",
                BackgroundTasks(),
                f"Bearer {settings.api_token}",
            )
        finally:
            main.db = original_db

        self.assertEqual(result, {"status": "Submitted", "already_confirmed": True})


if __name__ == "__main__":
    unittest.main()
