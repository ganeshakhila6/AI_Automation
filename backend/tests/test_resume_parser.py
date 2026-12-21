import unittest

from backend.services.resume_parser import merge_profile, profile, supporting_profile


class ResumeProfileExtractionTests(unittest.TestCase):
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
            "GitHub: https://github.com/example\n"
        )
        self.assertEqual(supporting["work_authorization"], "H1B")
        self.assertEqual(supporting["preferred_location"], "Seattle")
        self.assertEqual(supporting["linkedin_url"], "https://linkedin.com/in/example")
        self.assertEqual(supporting["github_url"], "https://github.com/example")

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
