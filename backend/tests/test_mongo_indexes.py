import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

import backend.database.mongo as mongo


class MongoIndexMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_application_url_index_is_non_unique(self):
        applications = SimpleNamespace(
            index_information=AsyncMock(return_value={
                "_id_": {"key": [("_id", 1)]},
                "candidate_id_1_job_url_1": {
                    "key": [("candidate_id", 1), ("job_url", 1)],
                    "unique": True,
                },
            }),
            drop_index=AsyncMock(),
            create_index=AsyncMock(),
        )
        batches = SimpleNamespace(create_index=AsyncMock())
        resumes = SimpleNamespace(create_index=AsyncMock())
        original_db = mongo.db
        mongo.db = SimpleNamespace(
            applications=applications,
            batches=batches,
            resumes=resumes,
        )
        try:
            await mongo.initialize()
        finally:
            mongo.db = original_db

        applications.drop_index.assert_awaited_once_with("candidate_id_1_job_url_1")
        applications.create_index.assert_any_await([
            ("candidate_id", 1),
            ("job_url", 1),
        ])
        applications.create_index.assert_any_await("application_id")


if __name__ == "__main__":
    unittest.main()
