import unittest
from io import BytesIO

from docx import Document
from pypdf import PdfReader, PdfWriter

from backend.services.supporting_answer_document import append_application_answers


class SupportingAnswerDocumentTests(unittest.TestCase):
    def test_appends_pdf_page_and_skips_duplicate_questions(self):
        source = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=612, height=792)
        writer.write(source)
        existing_text = "Q2. Why this role?\nA. Existing answer"

        updated, appended_text = append_application_answers(
            source.getvalue(),
            "supporting.pdf",
            [
                {"question": "Why this role?", "answer": "Duplicate"},
                {"question": "Describe your experience", "answer": "Python developer"},
            ],
            existing_text,
        )

        reader = PdfReader(BytesIO(updated))
        extracted = "\n".join(page.extract_text() or "" for page in reader.pages)
        self.assertEqual(len(reader.pages), 2)
        self.assertIn("Q3. Describe your experience", appended_text)
        self.assertIn("A. Python developer", extracted)
        self.assertNotIn("Duplicate", extracted)

    def test_appends_question_and_answer_paragraphs_to_docx(self):
        source = BytesIO()
        document = Document()
        document.add_paragraph("Candidate skills: Python")
        document.save(source)

        updated, appended_text = append_application_answers(
            source.getvalue(),
            "supporting.docx",
            [{"question": "Why this role?", "answer": "I use my Python experience."}],
            "Candidate skills: Python",
        )

        paragraphs = [
            paragraph.text
            for paragraph in Document(BytesIO(updated)).paragraphs
        ]
        self.assertIn("Q1. Why this role?", appended_text)
        self.assertIn("Q1. Why this role?", paragraphs)
        self.assertIn("A. I use my Python experience.", paragraphs)
