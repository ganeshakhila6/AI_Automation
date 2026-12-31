import tempfile
import unittest
from pathlib import Path

from docx import Document
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.opc.constants import RELATIONSHIP_TYPE as RT

from backend.services.resume_parser import (
    extract,
    extract_portal_password,
    merge_profile,
    profile,
    supporting_profile,
)


class ResumeProfileExtractionTests(unittest.TestCase):
    def test_extracts_name_and_phone_from_json_like_first_line(self):
        extracted = profile(
            "{'firstName': 'Ganesh', 'lastName': 'Akhila Sistla', "
            "'email': 'ganesh@example.com', 'phone': '+91 9030228941'}"
        )
        self.assertEqual(extracted["first_name"], "Ganesh")
        self.assertEqual(extracted["last_name"], "Akhila Sistla")
        self.assertEqual(extracted["full_name"], "Ganesh Akhila Sistla")
        self.assertEqual(extracted["phone"], "+91 9030228941")

    def test_extracts_linkedin_url_from_resume_text(self):
        parsed = profile(
            "Avery Jordan\nLinkedIn\nhttps://www.linkedin.com/in/avery-jordan\n"
        )

        self.assertEqual(
            parsed["linkedin_url"],
            "https://www.linkedin.com/in/avery-jordan",
        )

    def test_extracts_linkedin_target_from_docx_hyperlink(self):
        target_url = "https://www.linkedin.com/in/avery-jordan"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "resume.docx"
            document = Document()
            document.add_paragraph("Avery Jordan")
            paragraph = document.add_paragraph()
            relationship_id = document.part.relate_to(
                target_url,
                RT.HYPERLINK,
                is_external=True,
            )
            hyperlink = OxmlElement("w:hyperlink")
            hyperlink.set(qn("r:id"), relationship_id)
            run = OxmlElement("w:r")
            text = OxmlElement("w:t")
            text.text = "LinkedIn"
            run.append(text)
            hyperlink.append(run)
            paragraph._p.append(hyperlink)
            document.save(path)

            parsed = profile(extract(path))

        self.assertEqual(parsed["linkedin_url"], target_url)

    def test_extracts_country_of_residence_alias(self):
        supporting = supporting_profile(
            "Q21. Country/Region of Residence?\nA. United States"
        )
        self.assertEqual(supporting["country"], "United States")

    def test_extracts_phone_and_country_code_from_supporting_document(self):
        supporting = supporting_profile(
            "Q12. Phone Number\nA. +919030226941\n"
            "Q13. Country Code\nA. +91"
        )

        self.assertEqual(supporting["phone"], "+919030226941")
        self.assertEqual(supporting["phone_country_code"], "+91")

    def test_preserves_exact_password_value(self):
        supporting = supporting_profile(
            "Q56. Password:  AbC!9  Space#  \n"
        )
        self.assertEqual(supporting["portal_password"], "AbC!9  Space#  ")

    def test_extracts_password_without_separator_or_answer_prefix(self):
        supporting = supporting_profile(
            "Q56.Password\n(Akhila@03)"
        )
        self.assertEqual(supporting["portal_password"], "(Akhila@03)")

    def test_password_is_recovered_from_raw_supporting_text_when_saved_profile_is_empty(self):
        extracted_text = (
            "Q55. Do you have a disability?\nA. No\n"
            "Q56.Password\n(Akhila@03)"
        )
        saved_profile = {}
        recovered = supporting_profile(extracted_text)
        recovered.update(saved_profile)
        self.assertEqual(recovered["portal_password"], "(Akhila@03)")

    def test_extracts_email_from_additional_details(self):
        supporting = supporting_profile(
            "Q1. What is your email address?\n"
            "A. candidate.details@example.com"
        )
        self.assertEqual(supporting["email"], "candidate.details@example.com")

    def test_extracts_voluntary_identity_answers(self):
        supporting = supporting_profile(
            "Q52. What is your gender?\nA. Female\n"
            "Q55. Do you have a disability?\nA. No"
        )
        self.assertEqual(supporting["gender"], "Female")
        self.assertEqual(supporting["disability"], "No")

    def test_extracts_state_as_region_alias(self):
        supporting = supporting_profile(
            "What is your current address?\n"
            "A. 41-5-64/2, Ramakrishnaiah Street, Krishnalanka, Vijayawada, Andhra Pradesh 520013"
        )
        self.assertEqual(supporting["state"], "Andhra Pradesh")
        self.assertEqual(supporting["region"], "Andhra Pradesh")

    def test_extracts_ashby_qa_compensation_fields(self):
        supporting = supporting_profile(
            "Q1. What is your full name?\nA. Ganesh Akhila Sistla\n"
            "Q22. What is your current total CTC?\nA. INR 3,54,000\n"
            "Q25. What is your expected CTC?\nA. INR 10,00,000\n"
            "Q18. What is your notice period?\nA. 30 days"
        )
        self.assertEqual(supporting["full_name"], "Ganesh Akhila Sistla")
        self.assertEqual(supporting["current_ctc_lpa"], "3.54")
        self.assertEqual(supporting["expected_ctc_lpa"], "10")
        self.assertEqual(supporting["notice_period_days"], "30")

    def test_extracts_supporting_document_labeled_fields(self):
        supporting = supporting_profile(
            "Work authorization: H1B\nPreferred location | Seattle\n"
            "LinkedIn: https://linkedin.com/in/example\n"
            "Portal password: Akhila@123\n"
            "GitHub: https://github.com/example\n"
        )
        self.assertEqual(supporting["work_authorization"], "H1B")
        self.assertEqual(supporting["preferred_location"], "Seattle")
        self.assertEqual(supporting["portal_password"], "Akhila@123")
        self.assertEqual(supporting["linkedin_url"], "https://linkedin.com/in/example")
        self.assertEqual(supporting["github_url"], "https://github.com/example")

    def test_extracts_work_authorization_and_visa_sponsorship_aliases(self):
        supporting = supporting_profile(
            "Are you legally authorized to work? | Yes\n"
            "Will you require visa sponsorship? | No"
        )
        self.assertEqual(supporting["work_authorization"], "Yes")
        self.assertEqual(supporting["visa_sponsorship"], "No")

    def test_extracts_password_from_pdf_style_text(self):
        cases = (
            "Portal Password: Joshua@123",
            "Account password | Milton@2026",
            "Q56. What is the job portal password?\nA. Application@456",
        )
        for text in cases:
            supporting = supporting_profile(text)
            self.assertEqual(
                supporting["portal_password"],
                ("Joshua@123" if text.startswith("Portal")
                 else "Milton@2026" if text.startswith("Account")
                 else "Application@456"),
            )

    def test_resolves_password_from_profile_or_pdf_text(self):
        self.assertEqual(
            extract_portal_password(
                {},
                "Additional portal information\nPortal Password: Secure@2026",
            ),
            "Secure@2026",
        )

    def test_extracts_wavelyt_date_of_birth(self):
        supporting = supporting_profile(
            "What is your date of birth (DD/MM/YYYY)?\n"
            "A. 03/05/2003"
        )
        self.assertEqual(supporting["date_of_birth"], "03/05/2003")

    def test_extracts_labeled_and_header_locations(self):
        labeled = profile("Avery Jordan\nLocation: Hyderabad, India\navery@example.com")
        self.assertEqual(labeled["location"], "Hyderabad, India")

        header = profile("Avery Jordan\nHyderabad, India\navery@example.com")
        self.assertEqual(header["location"], "Hyderabad, India")
    def setUp(self):
        self.resume_text = """Avery Jordan
avery@example.com
+1 (555) 010-2345
PROFESSIONAL SUMMARY
Software engineer with experience building cloud applications.
TECHNICAL SKILLS
Languages: Python, TypeScript, FastAPI
Cloud: Azure | AWS
PROFESSIONAL EXPERIENCE
Senior Engineer | Example Company
Built application workflows using Python and FastAPI.
Improved service reliability through automated testing.
EDUCATION
Bachelor of Science
CERTIFICATIONS
Cloud Developer
"""

    def test_extracts_name_contact_skills_and_experience_sections(self):
        parsed = profile(self.resume_text)

        self.assertEqual(parsed["full_name"], "Avery Jordan")
        self.assertEqual(parsed["first_name"], "Avery")
        self.assertEqual(parsed["last_name"], "Jordan")
        self.assertEqual(parsed["email"], "avery@example.com")
        self.assertEqual(parsed["phone"], "+1 (555) 010-2345")
        self.assertEqual(
            parsed["skills"],
            ["Python", "TypeScript", "FastAPI", "Azure", "AWS"],
        )
        self.assertEqual(
            parsed["experience"],
            [
                "Senior Engineer | Example Company",
                "Built application workflows using Python and FastAPI.",
                "Improved service reliability through automated testing.",
            ],
        )

    def test_merges_legacy_profile_with_new_resume_extractions(self):
        parsed = merge_profile(
            self.resume_text,
            {
                "full_name": "Updated Candidate",
                "email": "reviewed@example.com",
                "skills": ["Reviewed Skill"],
            },
        )

        self.assertEqual(parsed["first_name"], "Updated")
        self.assertEqual(parsed["last_name"], "Candidate")
        self.assertEqual(parsed["email"], "reviewed@example.com")
        self.assertEqual(
            parsed["skills"],
            ["Reviewed Skill", "Python", "TypeScript", "FastAPI", "Azure", "AWS"],
        )
        self.assertTrue(parsed["experience"])


if __name__ == "__main__":
    unittest.main()
