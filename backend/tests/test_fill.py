import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from backend.browser.fill import (
    _format_phone,
    FIELD_SELECTOR,
    _field_locator,
    _select_option_match,
    _fill_verified_radio_answers,
    _fill_verified_checkbox_answers,
    _safe_input_value,
)

from playwright.async_api import async_playwright

from backend.services.field_mapper import (
    _direct_profile_value,
    _field_is_excluded,
    _field_requires_generated_answer,
    _normalize_model_suggestions,
    _openai_json,
    map_fields_with_openai,
    validate_suggestions,
)
from backend.browser.fill import upload_resume
from backend.browser.fill import advance_if_page_valid, fill_safe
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
        self.assertEqual(_format_phone("+919030226941", field), "9030226941")

    def test_country_code_answer_uses_supporting_country_code_and_matches_india_label(self):
        from backend.browser.fill import (
            _country_code_answer,
            _country_code_option_match,
        )

        field = {"label": "Phone country code", "tag": "select"}
        options = [
            {"label": "United States", "value": "US"},
            {"label": "India", "value": "IN"},
        ]
        answer = _country_code_answer(
            field,
            {"phone": "9030226941", "phone_country_code": "+91"},
        )

        self.assertEqual(answer, "India (+91)")
        self.assertEqual(_country_code_option_match(options, answer), options[1])

    def test_country_code_answer_reads_compact_indian_phone_prefix(self):
        from backend.browser.fill import _country_code_answer

        answer = _country_code_answer(
            {"label": "Country calling code"},
            {"phone": "+919030226941", "country": "United States"},
        )

        self.assertEqual(answer, "India (+91)")

    def test_phone_number_context_does_not_override_the_phone_field(self):
        from backend.browser.fill import _country_code_answer

        profile = {
            "phone": "+91 9030226941",
            "phone_country_code": "+91",
        }
        field = {
            "label": "Mobile phone",
            "name": "mobile_phone",
            "type": "tel",
            "context": "Phone country code and mobile phone",
        }

        self.assertIsNone(_country_code_answer(field, profile))
        self.assertEqual(_format_phone(profile["phone"], field), "9030226941")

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

    def test_degree_and_institution_fields_use_separate_education_facts(self):
        profile = {
            "education": [
                "MSc Computer Science | Example University | 2020-2022",
            ],
        }

        self.assertEqual(
            _direct_profile_value({"label": "Degree"}, profile),
            "MSc Computer Science",
        )
        self.assertEqual(
            _direct_profile_value({"label": "University"}, profile),
            "Example University",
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

    def test_referral_field_is_not_filled_from_candidate_name(self):
        reviewed_profile = {
            "full_name": "Jordan Avery",
            "email": "jordan@example.com",
        }
        field = {
            "label": "Referral full name",
            "name": "referral",
            "context": "If you were referred by someone",
        }

        self.assertTrue(_field_is_excluded(field))
        self.assertIsNone(_direct_profile_value(field, reviewed_profile))

    def test_open_ended_screening_answer_requires_resume_evidence(self):
        field = {
            "index": 0,
            "tag": "textarea",
            "label": "What makes you the right hire for this position?",
            "context": "Briefly describe your qualifications",
            "options": [],
        }
        source = "Python, FastAPI, PostgreSQL and production API integration."
        answer = "I bring production Python and FastAPI experience building APIs and integrating databases."

        accepted = validate_suggestions(
            [field],
            [{"index": 0, "value": answer, "evidence": source}],
            source,
        )

        self.assertEqual(accepted, {0: answer})

    def test_cover_letter_is_personalized_and_not_copied_from_project_description(self):
        field = {
            "index": 0,
            "tag": "textarea",
            "label": "Cover Letter",
            "options": [],
        }
        project_description = (
            "Automated interview emails, AI-based feedback analysis to support "
            "round-wise hiring decisions, and offer letter delivery."
        )
        profile = {"projects": [project_description]}
        self.assertTrue(_field_requires_generated_answer(field))
        self.assertIsNone(_direct_profile_value(field, profile))
        self.assertEqual(
            validate_suggestions(
                [field],
                [{
                    "index": 0,
                    "value": project_description,
                    "evidence": project_description,
                }],
                project_description,
            ),
            {},
        )

        evidence = (
            "Built a Python-based interview workflow and performed resume analysis "
            "to support hiring decisions."
        )
        answer = (
            "I built a Python-based interview workflow and analyzed resumes to "
            "support hiring decisions. My experience with automation and data "
            "analysis would help me contribute to your hiring team."
        )
        self.assertEqual(
            validate_suggestions(
                [field],
                [{"index": 0, "value": answer, "evidence": evidence}],
                evidence,
            ),
            {0: answer},
        )

    def test_experience_parts_use_separate_profile_years_and_months(self):
        from backend.browser.fill import _experience_parts

        self.assertEqual(
            _experience_parts({
                "experience_years": "2",
                "experience_months": "0",
            }),
            ("2", "0"),
        )

    def test_calendar_years_are_not_used_as_years_of_experience(self):
        from backend.browser.fill import (
            _basic_profile_answer,
            _experience_profile_answer,
        )

        field = {
            "index": 0,
            "label": "Years of Experience",
            "tag": "input",
        }
        profile = {
            "experience_years": "2024",
            "experience_months": "2026",
        }

        self.assertIsNone(_experience_profile_answer(field, profile))
        self.assertIsNone(_basic_profile_answer(field, profile))
        self.assertEqual(
            validate_suggestions(
                [field],
                [{
                    "index": 0,
                    "value": "2024",
                    "evidence": "Employment dates 2024-2026",
                }],
                "Employment dates 2024-2026",
            ),
            {},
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


class FieldLocatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_uuid_field_id_is_an_exact_attribute_locator(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                field_id = "9a920866-0062-4050-a160-561c2059165c"
                await page.set_content(f'<input id="{field_id}">')

                locator = _field_locator(page, {"id": field_id})

                self.assertEqual(await locator.count(), 1)
                self.assertTrue(await locator.is_visible())
            finally:
                await browser.close()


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
    async def test_advances_with_equivalent_next_button_wording(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<button type="button"
                    onclick="document.body.dataset.advanced='true'">
                    Proceed to the next step
                   </button>"""
            )

            advanced = await advance_if_page_valid(page)

            self.assertTrue(advanced)
            self.assertEqual(
                await page.evaluate("document.body.dataset.advanced"),
                "true",
            )
            await browser.close()

    async def test_advances_with_next_page_link(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<a href="#next"
                    onclick="event.preventDefault(); document.body.dataset.advanced='true'">
                    Next Page
                   </a>"""
            )

            advanced = await advance_if_page_valid(page)

            self.assertTrue(advanced)
            self.assertEqual(
                await page.evaluate("document.body.dataset.advanced"),
                "true",
            )
            await browser.close()

    async def test_retries_when_application_script_clears_filled_value(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>First name*
                       <input name="firstName"
                         oninput="if (!window.resetDone) {
                           window.resetDone = true;
                           setTimeout(() => this.value = '', 350);
                         }">
                   </label>"""
            )
            fields = [
                {
                    "index": 0,
                    "tag": "input",
                    "type": "text",
                    "kind": "field",
                    "label": "First name*",
                    "name": "firstName",
                    "placeholder": "",
                }
            ]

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
                    "Ganesh Akhila",
                    {"first_name": "Ganesh Akhila"},
                )

            self.assertEqual(
                filled,
                [{"index": 0, "label": "First name*"}],
            )
            self.assertEqual(
                await page.locator('input[name="firstName"]').input_value(),
                "Ganesh Akhila",
            )
            await browser.close()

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

    async def test_url_fields_use_only_the_matching_profile_url(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>LinkedIn Profile
                       <input id="linkedin">
                   </label>
                   <label>GitHub Profile
                       <input id="github">
                   </label>
                   <label>Website
                       <input id="website">
                   </label>"""
            )
            await page.locator("#linkedin").fill("SprintPark Solutions")
            fields = await inspect(page)
            profile = {
                "linkedin_url": "https://linkedin.com/in/candidate",
                "github_url": "https://github.com/candidate",
                "portfolio_url": "https://candidate.example",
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
                await fill_safe(page, fields, "", profile)

            self.assertEqual(
                await page.locator("#linkedin").input_value(),
                "https://linkedin.com/in/candidate",
            )
            self.assertEqual(
                await page.locator("#github").input_value(),
                "https://github.com/candidate",
            )
            self.assertEqual(
                await page.locator("#website").input_value(),
                "https://candidate.example",
            )
            await browser.close()

    async def test_referral_field_is_cleared_instead_of_filled_from_candidate(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>If you were referred by someone, share their full name
                       <input id="referral">
                   </label>"""
            )
            await page.locator("#referral").fill("Ganesh Akhila")
            fields = await inspect(page)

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
                await fill_safe(
                    page,
                    fields,
                    "",
                    {"full_name": "Ganesh Akhila"},
                )

            self.assertEqual(await page.locator("#referral").input_value(), "")
            await browser.close()

    async def test_country_code_and_experience_dropdowns_use_profile_facts(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>Mobile Phone Country Code
                       <select id="countryCode">
                           <option value="">Select</option>
                           <option value="+91">India (+91)</option>
                       </select>
                   </label>
                   <label>Experience (in years)
                       <select id="years">
                           <option value="">Select</option>
                           <option value="2">2</option>
                       </select>
                   </label>
                   <label>Experience (in months)
                       <select id="months">
                           <option value="">Select</option>
                           <option value="0">0</option>
                       </select>
                   </label>"""
            )
            fields = await inspect(page)
            profile = {
                "phone": "+91 9030228941",
                "location": "Hyderabad, India",
                "total_experience": "2 years 0 months",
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
                await fill_safe(page, fields, "", profile)

            self.assertEqual(await page.locator("#countryCode").input_value(), "+91")
            self.assertEqual(await page.locator("#years").input_value(), "2")
            self.assertEqual(await page.locator("#months").input_value(), "0")
            await browser.close()

    async def test_fill_safe_expands_experience_and_education_sections(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<fieldset id="experience">
                    <legend>Work experience</legend>
                    <button type="button" aria-label="Add">+</button>
                    <div class="entries"></div>
                   </fieldset>
                   <fieldset id="education">
                    <legend>Education</legend>
                    <button type="button" aria-label="Add">+</button>
                    <div class="entries"></div>
                   </fieldset>
                   <script>
                    document.querySelectorAll('fieldset').forEach(section => {
                      section.querySelector('button').addEventListener('click', () => {
                        const entries = section.querySelector('.entries');
                        entries.innerHTML = section.id === 'experience'
                          ? '<label>Experience details<textarea name="experience"></textarea></label>'
                          : '<label>Highest Education<input name="education"></label>';
                      });
                    });
                   </script>"""
            )
            fields = await inspect(page)
            profile = {
                "experience": [
                    "Software Engineer | Northstar Systems | 2023-Present",
                ],
                "education": [
                    "MSc Computer Science | Example University",
                ],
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
                filled = await fill_safe(page, fields, "", profile)

            self.assertEqual(
                await page.locator('textarea[name="experience"]').input_value(),
                profile["experience"][0],
            )
            self.assertEqual(
                await page.locator('input[name="education"]').input_value(),
                profile["education"][0],
            )
            self.assertEqual(len(filled), 2)
            await browser.close()

    async def test_expected_salary_uses_profile_ctc(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>What is your expected annual CTC/salary?'
                '<input id="salary" name="salaryExpectation"></label>'
            )
            fields = await inspect(page)
            profile = {"expected_ctc_lpa": "10"}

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
                await fill_safe(page, fields, "", profile)

            self.assertEqual(await page.locator("#salary").input_value(), "10")
            await browser.close()

    async def test_registration_profile_fields_use_candidate_profile(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>First Name*<input id="firstName"></label>
                   <label>Last Name*<input id="lastName"></label>
                   <label>Country/Region Code*<select id="phoneCode">
                       <option value="">Select</option>
                       <option value="IN">India (+91)</option>
                   </select></label>
                   <label>Phone Number*<input id="phone" type="tel"></label>
                   <label>Country/Region of Residence*<select id="residence">
                       <option value="">Select</option>
                       <option value="IN">India</option>
                   </select></label>
                   <label>Date of Birth*<input id="dob" type="date"></label>"""
            )
            fields = await inspect(page)
            profile = {
                "first_name": "Akhila",
                "last_name": "Sistla",
                "phone": "+91 9030228941",
                "location": "Hyderabad, India",
                "country": "India",
                "date_of_birth": "03/06/1998",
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
                await fill_safe(page, fields, "", profile)

            self.assertEqual(await page.locator("#firstName").input_value(), "Akhila")
            self.assertEqual(await page.locator("#lastName").input_value(), "Sistla")
            self.assertEqual(await page.locator("#phone").input_value(), "9030228941")
            self.assertEqual(await page.locator("#phoneCode").input_value(), "IN")
            self.assertEqual(await page.locator("#residence").input_value(), "IN")
            self.assertEqual(await page.locator("#dob").input_value(), "1998-06-03")
            await browser.close()

    async def test_country_of_residence_uses_residence_not_current_location(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>Country/Region of Residence*
                       <select id="residence">
                           <option value="">Select</option>
                           <option value="US">United States</option>
                           <option value="IN">India</option>
                       </select>
                   </label>"""
            )
            fields = await inspect(page)
            profile = {
                "location": "Hyderabad, India",
                "country": "United States",
                "country_of_residence": "United States",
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
                await fill_safe(page, fields, "", profile)

            self.assertEqual(await page.locator("#residence").input_value(), "US")
            await browser.close()

    async def test_password_is_not_sent_to_field_mapping(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>Email<input id="email" type="email"></label>'
            )
            fields = await inspect(page)
            profile = {
                "email": "candidate@example.com",
                "portal_password": "SecretPass123!",
            }
            text_mapping = AsyncMock(return_value={})

            with (
                patch(
                    "backend.browser.fill.map_fields_with_openai_vision",
                    new=AsyncMock(return_value={}),
                ),
                patch(
                    "backend.browser.fill.map_fields_with_openai",
                    new=text_mapping,
                ),
            ):
                await fill_safe(page, fields, "Password: SecretPass123!", profile)

            mapped_profile = text_mapping.await_args.args[2]
            self.assertNotIn("portal_password", mapped_profile)
            self.assertNotIn("SecretPass123!", text_mapping.await_args.args[1])
            await browser.close()

    async def test_non_form_custom_dropdown_does_not_get_input_value(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<input id="name" value="">
                   <div id="custom" role="combobox">Select</div>
                   <input id="email">"""
            )
            fields = await inspect(page)
            custom = next(field for field in fields if field.get("kind") == "custom_dropdown")

            self.assertEqual(await _safe_input_value(page.locator("#custom")), "")
            self.assertEqual(custom["index"], 1)
            await browser.close()

    async def test_notice_period_radio_uses_group_question_context(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<div class="row">
                    <h3>What is your notice period?</h3>
                    <label><input type="radio" name="notice" value="immediate">Can join immediately</label>
                    <label><input type="radio" name="notice" value="15">&lt;15 days</label>
                </div>"""
            )
            profile = {"notice_period_days": "0"}

            filled = await _fill_verified_radio_answers(page, profile)

            self.assertTrue(await page.locator('input[value="immediate"]').is_checked())
            self.assertTrue(filled)
            await browser.close()

    async def test_checkbox_group_uses_supporting_profile_answer(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<div class="row">
                    <h3>Which model systems have you worked with in production?</h3>
                    <label><input type="checkbox" value="llm">LLM fine-tuning / post-training</label>
                    <label><input type="checkbox" value="agent">Agent runtimes / tool-use systems</label>
                </div>"""
            )
            profile = {
                "which_model_systems_have_you_worked_with_in_production": (
                    "LLM fine-tuning / post-training"
                )
            }

            filled = await _fill_verified_checkbox_answers(page, profile)

            self.assertTrue(await page.locator('input[value="llm"]').is_checked())
            self.assertFalse(await page.locator('input[value="agent"]').is_checked())
            self.assertTrue(filled)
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
