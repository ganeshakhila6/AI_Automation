import unittest
from unittest.mock import AsyncMock
from types import SimpleNamespace

import backend.database.postgres as postgres


class PostgreSQLStoreTests(unittest.IsolatedAsyncioTestCase):
    def test_exclusion_projection_preserves_full_document(self):
        result = postgres._project({
            "batch_id": "batch-1",
            "candidate_id": "local-user",
            "application_ids": ["application-1"],
            "_id": "legacy",
        }, {"_id": 0})
        self.assertEqual(result["batch_id"], "batch-1")
        self.assertNotIn("_id", result)

    def test_projection_never_exposes_binary_file_data(self):
        result = postgres._project({
            "resume_id": "resume-1",
            "file_data": b"%PDF-test",
            "extracted_text": "text",
        }, None)
        self.assertNotIn("file_data", result)

    async def test_matches_supported_filter_operators(self):
        document = {
            "candidate_id": "local-user",
            "application_status": "Ready for review",
        }
        self.assertTrue(postgres._matches(document, {
            "candidate_id": "local-user",
            "application_status": {"$in": ["Ready for review", "Opened for manual entry"]},
        }))
        self.assertFalse(postgres._matches(document, {
            "application_status": {"$nin": ["Ready for review"]},
        }))

    async def test_nested_update_and_projection(self):
        document = {
            "candidate_id": "local-user",
            "parsed_profile": {"full_name": "Avery"},
        }
        postgres._set_nested(document, "parsed_profile.full_name", "Akhila")
        projected = postgres._project(document, {
            "_id": 0,
            "parsed_profile.full_name": 1,
        })
        self.assertEqual(projected["parsed_profile"]["full_name"], "Akhila")

    async def test_initialize_creates_postgres_table(self):
        connection = AsyncMock()
        pool = SimpleNamespace(acquire=lambda: _AsyncContext(connection))
        store = postgres.PostgreSQLStore()
        store.pool = pool

        await store.initialize()

        connection.execute.assert_awaited_once()


class _AsyncContext:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, exc_type, exc, tb):
        return False
