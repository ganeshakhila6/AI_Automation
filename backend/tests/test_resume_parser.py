import unittest

from backend.services.resume_parser import (
    extract_portal_password,
    merge_profile,
    merge_supporting_profile,
    profile,
    redact_profile_secrets,
    redact_portal_password,
    supporting_profile,
)


class ResumeProfileExtractionTests(unittest.TestCase):
    def test_extracts_voluntary_identity_answers(self):
        supporting = supporting_profile(
            "Q52. What is your gender?\nA. Female\n"
            "Q55. Do you have a disability?\nA. No"
        )
        self.assertEqual(supporting["gender"], "Female")
        self.assertEqual(supporting["disability"], "No")

    def test_keeps_nationality_distinct_from_country_of_residence(self):
        supporting = supporting_profile(
            "Q1. What is your nationality?\nA. Indian"
        )

        self.assertEqual(supporting["nationality"], "Indian")
        self.assertNotIn("country", supporting)

    def test_rejects_non_numeric_phone_answers(self):
        parsed = supporting_profile(
            "Q2. What is your phone number?\nA. Indian"
        )
        merged = merge_supporting_profile(
            "",
            {"phone": "Indian"},
        )

        self.assertNotIn("phone", parsed)
        self.assertNotIn("phone", merged)

    def test_redacts_portal_passwords_from_profile_answers_and_cache(self):
        password = "PortalSecret@123"
        profile_data = {
            "portal_password": password,
            "website": password,
            "_application_answers": {
                "website": password,
                "safe answer": "Hyderabad, India",
            },
        }

        redacted = redact_profile_secrets(profile_data, [password])

        self.assertNotIn("website", redacted)
        self.assertEqual(
            redacted["_application_answers"],
            {"safe answer": "Hyderabad, India"},
        )
        self.assertEqual(profile_data["website"], password)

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

    def test_normalizes_linkedin_profile_link_labels(self):
        supporting = supporting_profile(
            "LinkedIn profile link: https://linkedin.com/in/example"
        )

        self.assertEqual(
            supporting["linkedin_url"],
            "https://linkedin.com/in/example",
        )

    def test_reparses_saved_supporting_profile_to_fill_new_canonical_fields(self):
        supporting = merge_supporting_profile(
            "LinkedIn profile link: https://linkedin.com/in/example",
            {"linkedin_profile_link": "https://linkedin.com/in/example"},
        )

        self.assertEqual(
            supporting["linkedin_url"],
            "https://linkedin.com/in/example",
        )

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

    def test_extracts_password_for_all_logins_qa_and_redacts_it(self):
        password = "OnlyForPortal@456"
        text = f"Q56. Password for all logins.\nA. {password}"

        supporting = supporting_profile(text)

        self.assertEqual(supporting["portal_password"], password)
        self.assertNotIn("password_for_all_logins", supporting)
        self.assertEqual(extract_portal_password({}, text), password)
        redacted = redact_portal_password(text, password)
        self.assertNotIn(password, redacted)
        self.assertIn("A. [REDACTED]", redacted)

    def test_resolves_password_from_profile_or_pdf_text(self):
        self.assertEqual(
            extract_portal_password(
                {},
                "Additional portal information\nPortal Password: Secure@2026",
            ),
            "Secure@2026",
        )
        self.assertEqual(
            extract_portal_password(
                {},
                "Additional portal information\nPassword - Joshua@2026Secure",
            ),
            "Joshua@2026Secure",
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
        self.assertIsNone(parsed["first_name"])
        self.assertIsNone(parsed["last_name"])
        self.assertIsNone(parsed["name_parts_source"])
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

        self.assertIsNone(parsed["first_name"])
        self.assertIsNone(parsed["last_name"])
        self.assertEqual(parsed["email"], "reviewed@example.com")
        self.assertEqual(
            parsed["skills"],
            ["Reviewed Skill", "Python", "TypeScript", "FastAPI", "Azure", "AWS"],
        )
        self.assertTrue(parsed["experience"])

    def test_merge_profile_keeps_reviewed_name_parts(self):
        parsed = merge_profile(
            self.resume_text,
            {
                "full_name": "Joshua Milton Kokkelagadda",
                "first_name": "Joshua Milton",
                "last_name": "Kokkelagadda",
                "name_parts_source": "reviewed",
            },
        )

        self.assertEqual(parsed["full_name"], "Joshua Milton Kokkelagadda")
        self.assertEqual(parsed["first_name"], "Joshua Milton")
        self.assertEqual(parsed["last_name"], "Kokkelagadda")
        self.assertEqual(parsed["name_parts_source"], "reviewed")

    def test_extracts_only_explicitly_labeled_name_parts(self):
        parsed = profile(
            "First Name: Joshua Milton\n"
            "Last Name: Kokkelagadda\n"
            "joshuamilton0312@gmail.com"
        )

        self.assertEqual(parsed["full_name"], "Joshua Milton Kokkelagadda")
        self.assertEqual(parsed["first_name"], "Joshua Milton")
        self.assertEqual(parsed["last_name"], "Kokkelagadda")
        self.assertEqual(parsed["name_parts_source"], "labeled")

    def test_merge_profile_discards_unreviewed_legacy_name_parts(self):
        parsed = merge_profile(
            "Kokkelagadda Joshua Milton\n",
            {
                "full_name": "Kokkelagadda Joshua Milton",
                "first_name": "Kokkelagadda",
                "last_name": "Joshua Milton",
            },
        )

        self.assertEqual(parsed["full_name"], "Kokkelagadda Joshua Milton")
        self.assertIsNone(parsed["first_name"])
        self.assertIsNone(parsed["last_name"])

    def test_supporting_full_name_is_not_split_without_labeled_parts(self):
        supporting = supporting_profile(
            "Q1. What is your full name?\nA. Kokkelagadda Joshua Milton"
        )

        self.assertEqual(supporting["full_name"], "Kokkelagadda Joshua Milton")
        self.assertNotIn("first_name", supporting)
        self.assertNotIn("last_name", supporting)

    def test_supporting_document_extracts_explicitly_labeled_name_parts(self):
        supporting = supporting_profile(
            "Q1. What is your first name?\nA. Joshua Milton\n"
            "Q2. What is your last name?\nA. Kokkelagadda"
        )

        self.assertEqual(supporting["first_name"], "Joshua Milton")
        self.assertEqual(supporting["last_name"], "Kokkelagadda")
        self.assertEqual(supporting["name_parts_source"], "labeled")


if __name__ == "__main__":
    unittest.main()
