import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

import backend.main as main


class DocumentFileTests(unittest.IsolatedAsyncioTestCase):
    async def test_candidate_can_view_saved_resume_and_supporting_document(self):
        principal = {"role": "candidate", "candidate_id": "candidate-1"}
        fake_db = SimpleNamespace(
            resumes=SimpleNamespace(
                find_one=AsyncMock(return_value={"candidate_id": "candidate-1"})
            ),
            supporting_documents=SimpleNamespace(
                find_one=AsyncMock(return_value={"candidate_id": "candidate-1"})
            ),
            get_document_file=AsyncMock(side_effect=[
                {
                    "original_filename": "resume.pdf",
                    "file_data": b"%PDF-resume",
                    "mime_type": "application/octet-stream",
                },
                {
                    "original_filename": "supporting.pdf",
                    "file_data": b"%PDF-support",
                    "mime_type": "application/octet-stream",
                },
            ]),
        )
        original_db = main.db
        main.db = fake_db
        try:
            with (
                patch.object(main, "current_principal", AsyncMock(return_value=principal)),
                patch.object(main, "authorize_candidate_access", AsyncMock()),
            ):
                resume_response = await main.get_resume_file("resume-1")
                supporting_response = await main.get_supporting_document_file("doc-1")
        finally:
            main.db = original_db

        self.assertEqual(resume_response.body, b"%PDF-resume")
        self.assertEqual(resume_response.media_type, "application/pdf")
        self.assertEqual(supporting_response.body, b"%PDF-support")
        self.assertIn("inline", supporting_response.headers["content-disposition"])
        self.assertEqual(fake_db.get_document_file.await_args_list[0].args, ("resume", "resume-1"))
        self.assertEqual(fake_db.get_document_file.await_args_list[1].args, ("supporting", "doc-1"))

    async def test_candidate_cannot_view_another_candidates_document_file(self):
        fake_db = SimpleNamespace(
            resumes=SimpleNamespace(
                find_one=AsyncMock(return_value={"candidate_id": "other-candidate"})
            ),
            get_document_file=AsyncMock(),
        )
        original_db = main.db
        main.db = fake_db
        try:
            with (
                patch.object(
                    main,
                    "current_principal",
                    AsyncMock(return_value={"role": "candidate", "candidate_id": "candidate-1"}),
                ),
                patch.object(
                    main,
                    "authorize_candidate_access",
                    AsyncMock(side_effect=HTTPException(403, "Candidate access denied")),
                ),
                self.assertRaises(HTTPException),
            ):
                await main.get_resume_file("resume-1")
        finally:
            main.db = original_db

        fake_db.get_document_file.assert_not_awaited()

