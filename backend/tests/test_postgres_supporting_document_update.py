import json
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from backend.database.postgres import PostgreSQLStore


class FakeConnection:
    def __init__(self):
        self.executed = []
        self.fetchrow_query = ""

    async def fetch(self, query, *args):
        return [{
            "document_id": "support-1",
            "document_json": json.dumps({
                "document_id": "support-1",
                "candidate_id": "candidate-1",
                "original_filename": "supporting.pdf",
                "extracted_text": "Old text",
                "parsed_profile": {},
            }),
        }]

    async def execute(self, query, *args):
        self.executed.append((query, args))

    async def fetchrow(self, query, *args):
        self.fetchrow_query = query
        return {
            "original_filename": "supporting.pdf",
            "file_path": None,
            "file_data": b"%PDF",
            "extracted_text": "Candidate facts",
        }


class FakeAcquire:
    def __init__(self, connection):
        self.connection = connection

    async def __aenter__(self):
        return self.connection

    async def __aexit__(self, *args):
        return None


class SupportingDocumentDatabaseUpdateTests(unittest.IsolatedAsyncioTestCase):
    async def test_updates_binary_and_text_without_serializing_binary_to_json(self):
        connection = FakeConnection()
        store = PostgreSQLStore()
        store.pool = SimpleNamespace(acquire=lambda: FakeAcquire(connection))
        store.connect = AsyncMock()

        result = await store.update_one(
            "supporting_documents",
            {"document_id": "support-1", "candidate_id": "candidate-1"},
            {"$set": {
                "file_data": b"%PDF-updated",
                "extracted_text": "Updated Q/A",
                "parsed_profile": {"why_this_role": "I have experience"},
            }},
        )

        self.assertEqual(result.matched_count, 1)
        table_update_args = connection.executed[0][1]
        self.assertEqual(table_update_args[1], b"%PDF-updated")
        self.assertEqual(table_update_args[2], "Updated Q/A")
        stored_json = json.loads(connection.executed[1][1][0])
        self.assertNotIn("file_data", stored_json)
        self.assertEqual(stored_json["extracted_text"], "Updated Q/A")

    async def test_supporting_file_lookup_uses_columns_present_in_its_table(self):
        connection = FakeConnection()
        store = PostgreSQLStore()
        store.pool = SimpleNamespace(acquire=lambda: FakeAcquire(connection))
        store.connect = AsyncMock()

        document = await store.get_document_file("supporting", "support-1")

        self.assertEqual(document["file_data"], b"%PDF")
        self.assertNotIn("mime_type", connection.fetchrow_query)
