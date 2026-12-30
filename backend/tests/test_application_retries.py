import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from fastapi import BackgroundTasks

import backend.main as main
from backend.config import settings


class FakeCursor:
    def __init__(self, documents):
        self.documents = documents

    async def __aiter__(self):
        for document in self.documents:
            yield document


class FakeCollection:
    def __init__(self, documents=None):
        self.documents = list(documents or [])

    async def find_one(self, query, projection=None):
        return next(
            (document for document in self.documents if self._matches(document, query)),
            None,
        )

    async def insert_one(self, document):
        self.documents.append(dict(document))
        return SimpleNamespace(inserted_id=document.get("application_id"))

    async def update_one(self, query, update):
        document = await self.find_one(query)
        if not document:
            return SimpleNamespace(matched_count=0)
        document.update(update.get("$set", {}))
        return SimpleNamespace(matched_count=1)

    def find(self, query, projection=None):
        return FakeCursor([
            document for document in self.documents if self._matches(document, query)
        ])

    @staticmethod
    def _matches(document, query):
        for key, value in query.items():
            if isinstance(value, dict) and "$in" in value:
                if document.get(key) not in value["$in"]:
                    return False
            elif document.get(key) != value:
                return False
        return True


class ApplicationFreshAttemptTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.original_db = main.db
        self.original_validator = main.validate_job_url
        self.original_sessions = main.browser_sessions.copy()
        main.browser_sessions.clear()
        main.queued_application_ids.clear()
        main.running_application_ids.clear()
        main.validate_job_url = lambda url: url
        self.applications = FakeCollection()
        self.batches = FakeCollection()
        self.resumes = FakeCollection([{
            "resume_id": "resume-1",
            "candidate_id": "local-user",
        }])
        main.db = SimpleNamespace(
            applications=self.applications,
            batches=self.batches,
            resumes=self.resumes,
            write_audit_log=AsyncMock(),
        )

    async def asyncTearDown(self):
        main.db = self.original_db
        main.validate_job_url = self.original_validator
        main.browser_sessions.clear()
        main.browser_sessions.update(self.original_sessions)
        main.queued_application_ids.clear()
        main.running_application_ids.clear()

    async def start(self, urls, background=None):
        return await main.start(
            main.BatchIn(
                candidate_id="local-user",
                resume_id="resume-1",
                urls=urls,
            ),
            background if background is not None else BackgroundTasks(),
            f"Bearer {settings.api_token}",
        )

    async def test_each_click_creates_a_fresh_attempt_for_the_same_url(self):
        url = "https://jobs.example.com/role"
        first_background = BackgroundTasks()
        first = await self.start([url], first_background)
        second_background = BackgroundTasks()
        second = await self.start([url], second_background)

        self.assertNotEqual(first["application_ids"], second["application_ids"])
        self.assertEqual(len(self.applications.documents), 2)
        self.assertEqual(len(first_background.tasks), 1)
        self.assertEqual(len(second_background.tasks), 1)
        self.assertTrue(all(
            application["job_url"] == url
            for application in self.applications.documents
        ))

    async def test_batch_processor_runs_application_urls_sequentially(self):
        application_ids = ["application-1", "application-2", "application-3"]
        original_run_application = main.run_application
        original_find_one = main.db.applications.find_one
        calls = []

        async def fake_run(application_id):
            calls.append(application_id)
            await asyncio.sleep(0)

        async def fake_find_one(query, projection=None):
            application_id = query["application_id"]
            return {
                "application_id": application_id,
                "application_status": "Ready for review",
            }

        main.queued_application_ids.update(application_ids)
        main.run_application = fake_run
        main.db.applications.find_one = fake_find_one
        try:
            await main.process_application_batch(application_ids, "batch-sequential")
        finally:
            main.run_application = original_run_application
            main.db.applications.find_one = original_find_one
            main.queued_application_ids.difference_update(application_ids)

        self.assertEqual(calls, application_ids)


    async def test_duplicate_urls_in_one_click_open_only_one_page(self):
        background = BackgroundTasks()

        result = await self.start(
            [
                "https://jobs.example.com/role",
                "https://jobs.example.com/role",
            ],
            background,
        )

        self.assertEqual(len(result["application_ids"]), 1)
        self.assertEqual(len(self.applications.documents), 1)
        self.assertEqual(len(background.tasks), 1)

    async def test_existing_open_page_does_not_replace_a_fresh_attempt(self):
        page = SimpleNamespace(bring_to_front=AsyncMock())
        browser = SimpleNamespace(is_connected=Mock(return_value=True))
        main.browser_sessions["old-application"] = (None, browser, page)
        self.applications.documents.append({
            "application_id": "old-application",
            "batch_id": "old-batch",
            "candidate_id": "local-user",
            "resume_id": "resume-1",
            "job_url": "https://jobs.example.com/role",
            "application_status": "Ready for review",
        })
        background = BackgroundTasks()

        result = await self.start(["https://jobs.example.com/role"], background)

        self.assertNotEqual(result["application_ids"], ["old-application"])
        self.assertEqual(len(background.tasks), 1)
        page.bring_to_front.assert_not_awaited()

    async def test_submitted_application_does_not_block_a_new_attempt(self):
        self.applications.documents.append({
            "application_id": "submitted-application",
            "batch_id": "old-batch",
            "candidate_id": "local-user",
            "resume_id": "resume-1",
            "job_url": "https://jobs.example.com/role",
            "application_status": "Submitted",
        })
        background = BackgroundTasks()

        result = await self.start(["https://jobs.example.com/role"], background)

        self.assertNotEqual(result["application_ids"], ["submitted-application"])
        self.assertEqual(self.applications.documents[0]["application_status"], "Submitted")
        self.assertEqual(len(self.applications.documents), 2)
        self.assertEqual(len(background.tasks), 1)

    async def test_batch_fetch_uses_its_attempt_ids(self):
        self.applications.documents.append({
            "application_id": "application-1",
            "batch_id": "batch-1",
            "candidate_id": "local-user",
            "job_url": "https://jobs.example.com/role",
            "application_status": "Pending",
        })
        self.batches.documents.append({
            "batch_id": "batch-1",
            "candidate_id": "local-user",
            "application_ids": ["application-1"],
        })

        result = await main.batch_get("batch-1", f"Bearer {settings.api_token}")

        self.assertEqual(
            [application["application_id"] for application in result["applications"]],
            ["application-1"],
        )


if __name__ == "__main__":
    unittest.main()
