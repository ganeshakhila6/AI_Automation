import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.browser.fill import (
    _format_phone,
    FIELD_SELECTOR,
    _select_option_match,
    _fill_verified_radio_answers,
)

from playwright.async_api import async_playwright

from backend.services.field_mapper import (
    _direct_profile_value,
    _field_is_excluded,
    _normalize_model_suggestions,
    _openai_json,
    map_fields_with_openai,
    validate_suggestions,
)
from backend.browser.fill import upload_resume
from backend.browser.fill import fill_safe
from backend.browser.form_inspector import inspect


class LLMFieldMappingValidationTests(unittest.TestCase):
    def test_openai_json_uses_configured_model_and_json_response_format(self):
        captured = {}

        class FakeCompletions:
            async def create(self, **kwargs):
                captured.update(kwargs)
                return SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            message=SimpleNamespace(content='{"answers": []}')
                        )
                    ]
                )

        class FakeAsyncOpenAI:
            def __init__(self, **kwargs):
                captured["client"] = kwargs
                self.chat = SimpleNamespace(completions=FakeCompletions())

        with (
            patch(
                "backend.services.field_mapper.AsyncOpenAI",
                FakeAsyncOpenAI,
            ),
            patch(
                "backend.services.field_mapper.settings.openai_api_key",
                "test-key",
            ),
            patch(
                "backend.services.field_mapper.settings.openai_timeout_seconds",
                12,
            ),
        ):
            result = asyncio.run(
                _openai_json(
                    "test-model",
                    [{"role": "user", "content": "Return JSON"}],
                )
            )

        self.assertEqual(result, {"answers": []})
        self.assertEqual(captured["client"]["api_key"], "test-key")
        self.assertEqual(captured["client"]["timeout"], 12)
        self.assertEqual(captured["model"], "test-model")
        self.assertEqual(captured["response_format"], {"type": "json_object"})

    def test_separate_country_code_phone_field_uses_national_number(self):
        field = {
            "label": "Phone number",
            "name": "phone",
            "placeholder": "Phone number",
            "type": "tel",
        }
        self.assertEqual(_format_phone("+91 9030226941", field), "9030226941")
        self.assertEqual(_format_phone("919030226941", field), "9030226941")
        self.assertEqual(_format_phone("+44 7700 900123", field), "7700900123")
        self.assertEqual(_format_phone("0044 7700 900123", field), "7700900123")

    def setUp(self):
        self.fields = [
            {"index": 0, "label": "Applicant name", "tag": "input"},
            {"index": 1, "label": "Why do you want this role?", "tag": "textarea"},
            {"index": 2, "label": "Gender", "tag": "select", "options": []},
            {
                "index": 3,
                "label": "Country",
                "tag": "select",
                "options": [{"label": "Canada", "value": "ca"}],
            },
        ]

    def test_accepts_answers_grounded_in_resume_evidence(self):
        answers = validate_suggestions(
            self.fields,
            [
                {"index": 0, "value": "Akhila Sistla", "evidence": "Name: Akhila Sistla"},
                {"index": 1, "value": "I want this role", "evidence": "Name: Akhila Sistla"},
            ],
            "Name: Akhila Sistla",
        )
        self.assertEqual(answers, {0: "Akhila Sistla"})

    def test_rejects_unsupported_and_sensitive_answers(self):
        answers = validate_suggestions(
            self.fields,
            [
                {"index": 0, "value": "Former manager", "evidence": "Name: Akhila Sistla"},
                {"index": 2, "value": "Woman", "evidence": "Gender: Woman"},
                {"index": 3, "value": "United States", "evidence": "Country: United States"},
                {"index": 99, "value": "Akhila", "evidence": "Name: Akhila"},
            ],
            "Name: Akhila Sistla\nGender: Woman\nCountry: United States",
        )
        self.assertEqual(answers, {})

    def test_rejects_password_and_verification_code_answers(self):
        fields = [
            {"index": 0, "label": "Password", "tag": "input"},
            {"index": 1, "label": "One-time verification code", "tag": "input"},
        ]
        answers = validate_suggestions(
            fields,
            [
                {"index": 0, "value": "resume-password", "evidence": "resume-password"},
                {"index": 1, "value": "123456", "evidence": "123456"},
            ],
            "resume-password\n123456",
        )
        self.assertEqual(answers, {})

    def test_profile_aliases_match_case_and_field_name_variations(self):
        reviewed_profile = {
            "full_name": "Jordan Avery",
            "first_name": "Jordan",
            "email": "jordan@example.com",
            "education": ["MSc Computer Science | Example University"],
            "projects": ["Inventory API"],
            "skills": ["Python", "FastAPI"],
            "experience": ["Software Engineer | Northstar Systems | 2023-Present"],
        }

        self.assertEqual(
            _direct_profile_value(
                {"label": "CONTACT E-MAIL", "name": "emailAddress"},
                reviewed_profile,
            ),
            "jordan@example.com",
        )
        self.assertEqual(
            _direct_profile_value({"label": "Given Name", "name": "firstName"}, reviewed_profile),
            "Jordan",
        )
        self.assertEqual(
            _direct_profile_value({"label": "Name"}, reviewed_profile),
            "Jordan Avery",
        )
        self.assertEqual(
            _direct_profile_value({"label": "Highest Education"}, reviewed_profile),
            "MSc Computer Science | Example University",
        )
        self.assertEqual(
            _direct_profile_value({"label": "Projects"}, reviewed_profile),
            "Inventory API",
        )
        self.assertEqual(
            _direct_profile_value({"label": "Most Recent Job Title"}, reviewed_profile),
            "Software Engineer",
        )

    def test_sensitive_field_names_with_underscores_are_excluded(self):
        self.assertTrue(
            _field_is_excluded(
                {
                    "label": "Verification code",
                    "name": "one_time_code",
                }
            )
        )

    def test_normalizes_model_answer_object_for_most_recent_employer(self):
        suggestions = _normalize_model_suggestions(
            {
                "answers": {
                    "8": {
                        "answer": "Northstar Systems",
                        "evidence_quote": (
                            "Senior Engineer | Northstar Systems | 2023-Present"
                        ),
                    }
                }
            }
        )
        field = [{"index": 8, "label": "Most Recent Employer", "tag": "input"}]

        self.assertEqual(
            validate_suggestions(
                field,
                suggestions,
                "Senior Engineer | Northstar Systems | 2023-Present",
            ),
            {8: "Northstar Systems"},
        )

    def test_employer_answers_must_not_include_role_or_date_columns(self):
        field = [{"index": 0, "label": "Current Employer", "tag": "input"}]
        evidence = "Senior Engineer | Northstar Systems | 2023-Present"

        self.assertEqual(
            validate_suggestions(
                field,
                [{"index": 0, "value": evidence, "evidence": evidence}],
                evidence,
            ),
            {},
        )
        self.assertEqual(
            validate_suggestions(
                field,
                [
                    {
                        "index": 0,
                        "value": "Northstar Systems",
                        "evidence": evidence,
                    }
                ],
                evidence,
            ),
            {0: "Northstar Systems"},
        )

    def test_normalizes_stringified_answer_lists_and_rejects_bad_shapes(self):
        self.assertEqual(
            _normalize_model_suggestions(
                {
                    "answers": (
                        '[{"field_index":"0","answer":"jordan@example.com",'
                        '"quote":"Email: jordan@example.com"}]'
                    )
                }
            ),
            [
                {
                    "field_index": "0",
                    "answer": "jordan@example.com",
                    "quote": "Email: jordan@example.com",
                    "index": 0,
                    "value": "jordan@example.com",
                    "evidence": "Email: jordan@example.com",
                }
            ],
        )
        self.assertIsNone(_normalize_model_suggestions({"answers": None}))

    def test_invalid_model_answer_shape_falls_back_to_verified_profile_facts(self):
        with patch(
            "backend.services.field_mapper._openai_json",
            new=AsyncMock(return_value={"answers": None}),
        ):
            answers = asyncio.run(
                map_fields_with_openai(
                    [
                        {
                            "index": 0,
                            "tag": "input",
                            "label": "Contact E-mail",
                        }
                    ],
                    "Email: jordan@example.com",
                    {"email": "jordan@example.com"},
                )
            )

        self.assertEqual(answers, {0: "jordan@example.com"})


class VoluntaryRadioFillTests(unittest.IsolatedAsyncioTestCase):
    async def test_fills_paypal_disability_no_radio(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<fieldset>
                    <legend>Voluntary Self-Identification of Disability</legend>
                    <label><input type="radio" name="disability" value="Dont_Wish">I DON'T WISH TO ANSWER (India)</label>
                    <label><input type="radio" name="disability" value="No_India">NO. I DON'T HAVE A DISABILITY (India)</label>
                    <label><input type="radio" name="disability" value="Yes_India">YES, I HAVE A DISABILITY (India)</label>
                   </fieldset>"""
            )

            filled = await _fill_verified_radio_answers(
                page,
                {"disability": "No"},
            )

            self.assertTrue(filled)
            self.assertTrue(await page.locator('input[value="No_India"]').is_checked())
            await browser.close()


class RegionOptionMatchingTests(unittest.TestCase):
    def test_matches_state_region_aliases(self):
        options = [
            {"label": "Please select", "value": ""},
            {"label": "Andhra Pradesh", "value": "IND-AP"},
        ]
        self.assertEqual(
            _select_option_match(options, "Andhra Pradesh"),
            options[1],
        )
        odisha_options = [
            {"label": "Please select", "value": ""},
            {"label": "Orissa", "value": "IND-OR"},
        ]
        self.assertEqual(
            _select_option_match(odisha_options, "Odisha"),
            odisha_options[1],
        )


class ResumeUploadTests(unittest.IsolatedAsyncioTestCase):
    async def test_fills_generic_application_form_and_uploads_resume(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            resume_path = Path(directory) / "resume.pdf"
            resume_path.write_bytes(b"%PDF-1.7 quest test")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    """<label>Upload Resume
                           <input type="file" name="_systemfield_resume">
                       </label>
                       <label>First Name*<input id="firstName" required></label>
                       <label>Last Name*<input id="lastName" required></label>
                       <label>Email*<input id="email" type="email" required></label>
                       <label>Phone number*<input id="phoneNumber" type="tel" required></label>
                       <label>Country*<select id="country" required>
                           <option value="">Please select</option>
                           <option value="IN">India</option>
                       </select></label>
                       <label>Gender*<select id="genderInd" required>
                           <option value="">Please Select</option>
                           <option value="female">Female</option>
                           <option value="male">Male</option>
                       </select></label>
                       <label><input id="DisclaimerText" type="checkbox" required>
                           I agree to the applicant privacy notice
                       </label>"""
                )

                fields = await inspect(page)
                profile = {
                    "first_name": "Asha",
                    "last_name": "Sharma",
                    "full_name": "Asha Sharma",
                    "email": "asha@example.com",
                    "phone": "+91 9876543210",
                    "country": "India",
                }

                with (
                    patch(
                        "backend.browser.fill.map_fields_with_openai_vision",
                        new=AsyncMock(return_value={}),
                    ),
                    patch(
                        "backend.browser.fill.map_fields_with_openai",
                        new=AsyncMock(return_value={}),
                    ),
                ):
                    filled = await fill_safe(
                        page,
                        fields,
                        "Asha Sharma",
                        profile,
                        resume_path=str(resume_path),
                    )

                self.assertEqual(
                    await page.locator("#firstName").input_value(),
                    "Asha",
                )
                self.assertEqual(
                    await page.locator("#lastName").input_value(),
                    "Sharma",
                )
                self.assertEqual(
                    await page.locator("#email").input_value(),
                    "asha@example.com",
                )
                self.assertEqual(
                    await page.locator("#country").input_value(),
                    "IN",
                )
                self.assertEqual(
                    await page.locator('input[type="file"]').evaluate(
                        "element => element.files.length"
                    ),
                    1,
                )
                self.assertFalse(await page.locator("#DisclaimerText").is_checked())
                self.assertTrue(any(item["label"] == "First Name*" for item in filled))
                await browser.close()

    async def test_uploads_to_ashby_system_resume_input(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            resume_path = Path(directory) / "resume.pdf"
            resume_path.write_bytes(b"%PDF-1.7 test")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    """<label>Autofill from resume
                           <input type="file" name="resume_autofill">
                       </label>
                       <label>Resume
                           <input type="file" name="_systemfield_resume">
                       </label>"""
                )

                uploaded = await upload_resume(page, str(resume_path))

                self.assertTrue(uploaded)
                first_count = await page.locator('input[type="file"]').nth(0).evaluate(
                    "element => element.files.length"
                )
                second_count = await page.locator('input[type="file"]').nth(1).evaluate(
                    "element => element.files.length"
                )
                self.assertEqual(first_count, 0)
                self.assertEqual(second_count, 1)
                await browser.close()

    async def test_fill_selector_includes_file_input_for_inspected_index_alignment(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>Upload Resume<input type="file"></label>
                   <label>First name<input name="first_name"></label>"""
            )

            inspected = await page.locator(
                "input:not([type=hidden]):not([type=submit]):not([type=button]):"
                "not([type=password]):not([type=checkbox]):"
                "not([type=radio]):not([type=reset]):not([type=image]):"
                "not([type=range]):not([disabled]), textarea:not([disabled]), "
                "input[type=file]:not([disabled]), select:not([disabled]), "
                "[role=combobox]:not([disabled]), [aria-haspopup=listbox]:not([disabled])"
            ).count()
            fill_selector_count = await page.locator(FIELD_SELECTOR).count()

            self.assertEqual(inspected, 2)
            self.assertEqual(fill_selector_count, 2)
            await browser.close()

    async def test_upload_resume_to_native_resume_file_input(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            resume_path = Path(directory) / "resume.pdf"
            resume_path.write_bytes(b"%PDF-1.4 test")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    '<label>Upload Resume<input type="file" accept=".pdf,.docx"></label>'
                )

                uploaded = await upload_resume(page, str(resume_path))

                self.assertTrue(uploaded)
                self.assertEqual(
                    (await page.locator('input[type="file"]').evaluate(
                        "element => element.files.length"
                    )),
                    1,
                )
                await browser.close()


if __name__ == "__main__":
    unittest.main()
    _openai_json,
