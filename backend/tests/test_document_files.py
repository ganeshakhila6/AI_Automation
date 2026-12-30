import unittest
from io import BytesIO
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException
from docx import Document

import backend.main as main


class DocumentFileTests(unittest.IsolatedAsyncioTestCase):
    async def test_generated_answers_update_supporting_file_text_profile_and_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            file_path = Path(directory) / "supporting.docx"
            source = BytesIO()
            source_document = Document()
            source_document.add_paragraph("Skills: Python")
            source_document.save(source)
            original_file = source.getvalue()
            file_path.write_bytes(original_file)
            supporting_document = {
                "document_id": "doc-1",
                "candidate_id": "candidate-1",
                "original_filename": "supporting.docx",
                "file_path": str(file_path),
                "extracted_text": "Skills: Python",
                "parsed_profile": {},
            }
            stored_file = {
                "original_filename": "supporting.docx",
                "file_path": str(file_path),
                "file_data": original_file,
                "extracted_text": "Skills: Python",
            }

            async def update_document(filter_document, update):
                supporting_document.update(update["$set"])
                stored_file.update({
                    key: update["$set"][key]
                    for key in ("file_data", "extracted_text")
                })
                return SimpleNamespace(matched_count=1)

            fake_db = SimpleNamespace(
                supporting_documents=SimpleNamespace(
                    find_one=AsyncMock(return_value=supporting_document),
                    update_one=AsyncMock(side_effect=update_document),
                ),
                get_document_file=AsyncMock(return_value=stored_file),
            )
            original_db = main.db
            main.db = fake_db
            try:
                with patch(
                    "backend.main.cache_document",
                    new=AsyncMock(),
                ) as cache_document:
                    saved = await main._persist_generated_supporting_answers(
                        "doc-1",
                        "candidate-1",
                        [{
                            "question": "Why are you interested in this role?",
                            "answer": "I can use my documented Python skills.",
                        }],
                    )
            finally:
                main.db = original_db

            self.assertEqual(saved, 1)
            self.assertNotEqual(file_path.read_bytes(), original_file)
            self.assertEqual(stored_file["file_data"], file_path.read_bytes())
            self.assertIn("Q1. Why are you interested in this role?", supporting_document["extracted_text"])
            self.assertEqual(
                supporting_document["parsed_profile"]["why_are_you_interested_in_this_role"],
                "I can use my documented Python skills.",
            )
            cache_document.assert_awaited_once()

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

