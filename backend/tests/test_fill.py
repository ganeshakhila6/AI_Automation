import asyncio
import json
import unittest
from unittest.mock import AsyncMock, patch

from backend.browser.fill import (
    _format_phone,
    FIELD_SELECTOR,
    _select_option_match,
    _fill_verified_radio_answers,
    advance_if_page_valid,
    page_is_valid,
)

from playwright.async_api import async_playwright

from backend.services.field_mapper import (
    _direct_profile_value,
    _field_is_excluded,
    LLMError,
    _normalize_model_suggestions,
    map_fields_with_llm,
    _is_generatable_narrative_field,
    _validate_generated_answers,
    validate_suggestions,
)
from backend.browser.fill import upload_resume
from backend.browser.fill import fill_safe
from backend.browser.form_inspector import inspect


class LLMFieldMappingValidationTests(unittest.TestCase):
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

    def test_rejects_name_parts_inferred_from_an_unlabeled_full_name(self):
        fields = [
            {"index": 0, "label": "First Name", "tag": "input"},
            {"index": 1, "label": "Last Name", "tag": "input"},
        ]
        full_name = "Kokkelagadda Joshua Milton"

        self.assertEqual(
            validate_suggestions(
                fields,
                [
                    {"index": 0, "value": "Kokkelagadda", "evidence": full_name},
                    {"index": 1, "value": "Joshua Milton", "evidence": full_name},
                ],
                f"Full Name: {full_name}",
            ),
            {},
        )

    def test_accepts_name_parts_from_explicitly_labeled_evidence(self):
        fields = [
            {"index": 0, "label": "First Name", "tag": "input"},
            {"index": 1, "label": "Last Name", "tag": "input"},
        ]

        self.assertEqual(
            validate_suggestions(
                fields,
                [
                    {
                        "index": 0,
                        "value": "Joshua Milton",
                        "evidence": "First Name: Joshua Milton",
                    },
                    {
                        "index": 1,
                        "value": "Kokkelagadda",
                        "evidence": "Last Name: Kokkelagadda",
                    },
                ],
                "First Name: Joshua Milton\nLast Name: Kokkelagadda",
            ),
            {0: "Joshua Milton", 1: "Kokkelagadda"},
        )

    def test_accepts_name_parts_from_reviewed_profile_fields(self):
        field = [{"index": 0, "label": "Given Name", "tag": "input"}]
        source = json.dumps(
            {
                "first_name": "Joshua Milton",
                "name_parts_source": "reviewed",
            }
        )

        self.assertEqual(
            validate_suggestions(
                field,
                [
                    {
                        "index": 0,
                        "value": "Joshua Milton",
                        "evidence": "Joshua Milton",
                    }
                ],
                source,
            ),
            {0: "Joshua Milton"},
        )

    def test_generated_answers_are_limited_to_grounded_narrative_fields(self):
        fields = [
            {"index": 0, "label": "Why are you interested in this role?", "tag": "textarea"},
            {"index": 1, "label": "Are you eligible for visa sponsorship?", "tag": "textarea"},
            {"index": 2, "label": "Gender", "tag": "select"},
        ]
        candidate_source = "Skills: Python and FastAPI"

        self.assertTrue(_is_generatable_narrative_field(fields[0]))
        self.assertFalse(_is_generatable_narrative_field(fields[1]))
        self.assertFalse(_is_generatable_narrative_field(fields[2]))
        self.assertEqual(
            _validate_generated_answers(
                fields,
                [
                    {
                        "index": 0,
                        "value": "I can bring my Python and FastAPI experience.",
                        "evidence": "Skills: Python and FastAPI",
                    },
                    {
                        "index": 1,
                        "value": "Yes",
                        "evidence": "Skills: Python and FastAPI",
                    },
                ],
                candidate_source,
            ),
            {
                0: {
                    "value": "I can bring my Python and FastAPI experience.",
                    "evidence": "Skills: Python and FastAPI",
                }
            },
        )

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
            "notice_period": "30 days",
            "work_authorization": "Authorized to work in India",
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
        self.assertEqual(
            _direct_profile_value(
                {"label": "Notice Period in Days"},
                reviewed_profile,
            ),
            "30 days",
        )
        self.assertEqual(
            _direct_profile_value(
                {"label": "Are you authorized to work?"},
                reviewed_profile,
            ),
            "Authorized to work in India",
        )

    def test_nationality_is_not_used_as_country_of_residence(self):
        profile = {"nationality": "Indian"}

        self.assertIsNone(
            _direct_profile_value({"label": "Country"}, profile)
        )
        self.assertEqual(
            _direct_profile_value({"label": "Nationality"}, profile),
            "Indian",
        )
        self.assertIsNone(
            _direct_profile_value(
                {"label": "Country code"},
                {"country": "India"},
            )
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

    def test_job_search_fields_are_excluded_without_excluding_application_location(self):
        self.assertTrue(
            _field_is_excluded(
                {
                    "label": "Location",
                    "name": "location",
                    "is_search_field": True,
                }
            )
        )
        self.assertFalse(_field_is_excluded({"label": "Location"}))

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
        class FakeCompletions:
            async def create(self, **kwargs):
                return type("Response", (), {
                    "choices": [
                        type("Choice", (), {
                            "message": type("Message", (), {
                                "content": json.dumps({"answers": None}),
                            })(),
                        })(),
                    ],
                })()

        fake_client = type("FakeOpenAIClient", (), {
            "chat": type("Chat", (), {"completions": FakeCompletions()})(),
        })()

        with patch(
            "backend.services.field_mapper._openai_client",
            return_value=fake_client,
        ):
            answers = asyncio.run(
                map_fields_with_llm(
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


class ApplicationStepNavigationTests(unittest.IsolatedAsyncioTestCase):
    async def test_advances_portal_specific_continue_label(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <label>Full name<input name="fullName" value="Asha Sharma" required></label>
                    <button type="button" onclick="document.body.dataset.clicked='yes'">
                        Continue to experience
                    </button>
                    <button type="submit" onclick="document.body.dataset.submitted='yes'">
                        Submit application
                    </button>
                   </form>"""
            )

            advanced = await advance_if_page_valid(page)

            self.assertTrue(advanced)
            self.assertEqual(await page.locator("body").get_attribute("data-clicked"), "yes")
            self.assertIsNone(await page.locator("body").get_attribute("data-submitted"))
            await browser.close()

    async def test_advances_multiple_steps_and_stops_before_final_submit(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<section id="step-one">
                    <label>Full name
                        <input name="full_name" value="Asha Sharma" required>
                    </label>
                    <button type="button" onclick="
                        document.querySelector('#step-one').hidden = true;
                        document.querySelector('#step-two').hidden = false;
                    ">Continue</button>
                   </section>
                   <section id="step-two" hidden>
                    <label>Email
                        <input name="email" type="email" required>
                    </label>
                    <button type="button" onclick="
                        document.querySelector('#step-two').hidden = true;
                        document.querySelector('#review').hidden = false;
                    ">Review application</button>
                   </section>
                   <section id="review" hidden>
                    <button type="submit" onclick="
                        document.body.dataset.submitted = 'yes';
                    ">Submit application</button>
                   </section>"""
            )

            self.assertTrue(await advance_if_page_valid(page))
            self.assertFalse(await page.locator("#step-one").is_visible())
            self.assertTrue(await page.locator("#step-two").is_visible())
            self.assertFalse(await advance_if_page_valid(page))
            self.assertTrue(await page.locator("#step-two").is_visible())

            await page.locator('input[name="email"]').fill("asha@example.com")
            self.assertTrue(await advance_if_page_valid(page))
            self.assertTrue(await page.locator("#review").is_visible())
            self.assertFalse(await advance_if_page_valid(page))
            self.assertIsNone(await page.locator("body").get_attribute("data-submitted"))
            await browser.close()

    async def test_required_privacy_checkbox_blocks_page_advancement(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <label>
                        <input type="checkbox" required>
                        Job Applicant Privacy Notice
                    </label>
                    <button type="button" onclick="document.body.dataset.clicked='yes'">
                        Continue
                    </button>
                   </form>"""
            )

            valid, invalid = await page_is_valid(page)
            advanced = await advance_if_page_valid(page)

            self.assertFalse(valid)
            self.assertTrue(any("Job Applicant Privacy Notice" in item for item in invalid))
            self.assertFalse(advanced)
            self.assertIsNone(await page.locator("body").get_attribute("data-clicked"))
            await browser.close()


class ApplicationAnswerCacheTests(unittest.IsolatedAsyncioTestCase):
    async def test_cached_application_answer_is_reused_without_llm(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>Candidate current location<input name="current_location"></label>'
            )
            fields = await inspect(page)
            profile = {
                "_application_answers": {
                    "current location": "Hyderabad, India",
                    "current_location": "Hyderabad, India",
                }
            }

            with (
                patch(
                    "backend.browser.fill.map_fields_with_page_vision",
                    new=AsyncMock(return_value={}),
                ) as vision,
                patch(
                    "backend.browser.fill.map_fields_with_llm",
                    new=AsyncMock(return_value={}),
                ) as llm,
            ):
                filled = await fill_safe(
                    page,
                    fields,
                    "",
                    profile,
                )

            self.assertEqual(
                await page.locator("input").input_value(),
                "Hyderabad, India",
            )
            self.assertTrue(filled)
            vision.assert_not_awaited()
            llm.assert_not_awaited()
            await browser.close()

    async def test_invalid_phone_and_portal_secret_are_not_filled(self):
        password = "PortalSecret@123"
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>Phone<input type="tel" name="phone"></label>
                   <label>Country code<select name="country_code">
                     <option value="">Select</option>
                     <option value="91">India (+91)</option>
                   </select></label>
                   <label>Country<select name="country">
                     <option value="">Select</option>
                     <option value="IN">India</option>
                   </select></label>
                   <label>Website<input name="website"></label>"""
            )
            fields = await inspect(page)
            profile = {
                "phone": "Indian",
                "country": "Indian",
                "website": password,
                "portal_password": password,
                "_application_answers": {
                    "phone": "Indian",
                    "country": "Indian",
                    "website": password,
                },
            }

            with (
                patch(
                    "backend.browser.fill.map_fields_with_page_vision",
                    new=AsyncMock(return_value={}),
                ),
                patch(
                    "backend.browser.fill.map_fields_with_llm",
                    new=AsyncMock(return_value={}),
                ),
            ):
                filled = await fill_safe(page, fields, "", profile)

            self.assertEqual(await page.locator('[name="phone"]').input_value(), "")
            self.assertEqual(
                await page.locator('[name="country_code"]').input_value(),
                "",
            )
            self.assertEqual(await page.locator('[name="country"]').input_value(), "IN")
            self.assertEqual(await page.locator('[name="website"]').input_value(), "")
            self.assertNotIn("phone", [item["name"] for item in filled])
            self.assertNotIn("website", [item["name"] for item in filled])
            await browser.close()

    async def test_linkedin_from_supporting_profile_is_filled_without_llm(self):
        linkedin_url = "https://www.linkedin.com/in/candidate"
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>LinkedIn profile link *'
                '<input name="linkedin"></label>'
            )
            fields = await inspect(page)

            with (
                patch(
                    "backend.browser.fill.map_fields_with_page_vision",
                    new=AsyncMock(return_value={}),
                ) as vision,
                patch(
                    "backend.browser.fill.map_fields_with_llm",
                    new=AsyncMock(return_value={}),
                ) as llm,
            ):
                filled = await fill_safe(
                    page,
                    fields,
                    "SUPPORTING CANDIDATE DOCUMENT:\n"
                    f"LinkedIn profile link: {linkedin_url}",
                    {"linkedin_url": linkedin_url},
                )

            self.assertEqual(
                await page.locator("input").input_value(),
                linkedin_url,
            )
            self.assertEqual([item["label"] for item in filled], [fields[0]["label"]])
            vision.assert_not_awaited()
            llm.assert_not_awaited()
            await browser.close()

    async def test_attached_resume_is_reported_as_filled(self):
        resume_bytes = b"%PDF-1.4 test resume"
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>Resume *<input type="file" name="resume"></label>'
            )
            fields = await inspect(page)
            await page.locator('input[type="file"]').set_input_files({
                "name": "resume.pdf",
                "mimeType": "application/pdf",
                "buffer": resume_bytes,
            })

            filled = await fill_safe(
                page,
                fields,
                "",
                {},
                resume_bytes=resume_bytes,
                resume_filename="resume.pdf",
            )

            self.assertEqual(
                [item["label"] for item in filled],
                [fields[0]["label"]],
            )
            self.assertEqual(filled[0]["source"], "resume_upload")
            await browser.close()

    async def test_field_mapping_errors_are_returned_for_user_visible_diagnostics(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>Reason for applying<input name="reason"></label>'
            )
            fields = await inspect(page)
            mapping_warnings = []

            with (
                patch(
                    "backend.browser.fill.map_fields_with_page_vision",
                    new=AsyncMock(side_effect=LLMError("vision unavailable")),
                ),
                patch(
                    "backend.browser.fill.map_fields_with_llm",
                    new=AsyncMock(side_effect=LLMError("text mapping unavailable")),
                ),
            ):
                filled = await fill_safe(
                    page,
                    fields,
                    "",
                    {},
                    mapping_warnings=mapping_warnings,
                )

            self.assertEqual(filled, [])
            self.assertEqual(len(mapping_warnings), 2)
            self.assertTrue(any("vision unavailable" in warning for warning in mapping_warnings))
            self.assertTrue(any("text mapping unavailable" in warning for warning in mapping_warnings))
            await browser.close()

    async def test_generated_narrative_answer_is_filled_without_learning_answer_cache(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>Why are you interested in this role?'
                '<textarea name="motivation"></textarea></label>'
            )
            fields = await inspect(page)
            profile = {}

            with (
                patch(
                    "backend.browser.fill.map_fields_with_page_vision",
                    new=AsyncMock(return_value={}),
                ),
                patch(
                    "backend.browser.fill.map_fields_with_llm",
                    new=AsyncMock(return_value={}),
                ),
                patch(
                    "backend.browser.fill.generate_unmatched_answers",
                    new=AsyncMock(return_value={
                        fields[0]["index"]: {
                            "value": "I can apply my documented Python experience.",
                            "evidence": "Skills: Python",
                        }
                    }),
                ),
            ):
                filled = await fill_safe(
                    page,
                    fields,
                    "Skills: Python",
                    profile,
                    allow_generated_answers=True,
                )

            self.assertEqual(
                await page.locator("textarea").input_value(),
                "I can apply my documented Python experience.",
            )
            self.assertEqual(filled[0]["source"], "llm_generated")
            self.assertNotIn("_application_answers", profile)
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
                       <label>Country/Region Code*
                           <select id="phoneCountryCode" required>
                               <option value="">Please select</option>
                               <option value="91">India (+91)</option>
                           </select>
                       </label>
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
                        "backend.browser.fill.map_fields_with_page_vision",
                        new=AsyncMock(return_value={}),
                    ),
                    patch(
                        "backend.browser.fill.map_fields_with_llm",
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
                    await page.locator("#phoneCountryCode").input_value(),
                    "91",
                )
                self.assertEqual(
                    await page.locator("#phoneNumber").input_value(),
                    "9876543210",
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

    async def test_resume_upload_prefers_application_attachment_over_autofill(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            resume_path = Path(directory) / "resume.pdf"
            resume_path.write_bytes(b"%PDF-1.7 test")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    """<label>Autofill Application
                           Upload resumes/CVs
                           <input type="file" name="rec-easyresume_file">
                       </label>
                       <label>Attachment Information Resume Browse
                           <input type="file" name="rec-application-resume">
                       </label>"""
                )

                uploaded = await upload_resume(page, str(resume_path))

                self.assertTrue(uploaded)
                self.assertEqual(
                    await page.locator('input[type="file"]').nth(0).evaluate(
                        "element => element.files.length"
                    ),
                    0,
                )
                self.assertEqual(
                    await page.locator('input[type="file"]').nth(1).evaluate(
                        "element => element.files.length"
                    ),
                    1,
                )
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

    async def test_upload_resume_uses_hidden_input_associated_with_resume_label(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            resume_path = Path(directory) / "resume.docx"
            resume_path.write_bytes(b"resume test")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    """<label for="resumeUpload">Upload your CV / resume</label>
                       <input id="resumeUpload" type="file" hidden accept=".pdf,.docx">"""
                )

                uploaded = await upload_resume(page, str(resume_path))

                self.assertTrue(uploaded)
                self.assertEqual(
                    await page.locator("#resumeUpload").evaluate(
                        "element => element.files.length"
                    ),
                    1,
                )
                await browser.close()

    async def test_upload_resume_from_database_bytes_without_disk_file(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                '<label>Upload Resume<input type="file" accept=".pdf,.docx"></label>'
            )

            uploaded = await upload_resume(
                page,
                resume_bytes=b"%PDF-1.7 direct database upload",
                resume_filename="candidate-resume.pdf",
            )

            self.assertTrue(uploaded)
            file_details = await page.locator('input[type="file"]').evaluate(
                """element => ({
                    count: element.files.length,
                    name: element.files[0]?.name || '',
                    type: element.files[0]?.type || ''
                })"""
            )
            self.assertEqual(file_details["count"], 1)
            self.assertEqual(file_details["name"], "candidate-resume.pdf")
            self.assertEqual(file_details["type"], "application/pdf")
            await browser.close()

    async def test_upload_resume_to_unlabeled_hidden_modal_input(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<div role="dialog">
                    <h2>Submit your application</h2>
                    <button type="button">Upload</button>
                    <input type="file" accept=".pdf,.doc,.docx" hidden>
                   </div>"""
            )

            uploaded = await upload_resume(
                page,
                resume_bytes=b"%PDF-1.7 candidate resume",
                resume_filename="candidate.docx",
            )

            self.assertTrue(uploaded)
            self.assertEqual(
                await page.locator('[role="dialog"] input[type="file"]').evaluate(
                    "element => element.files.length"
                ),
                1,
            )
            await browser.close()

    async def test_upload_resume_to_hidden_modal_file_input(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<div role="dialog" aria-label="Upload your resume to apply">
                    <button type="button">Upload resume</button>
                    <input
                        accept="application/pdf,application/msword,
                        application/vnd.openxmlformats-officedocument.wordprocessingml.document,
                        text/plain,application/rtf"
                        type="file"
                        tabindex="-1"
                        style="display:none"
                    >
                   </div>"""
            )

            uploaded = await upload_resume(
                page,
                resume_bytes=b"%PDF-1.7 candidate resume",
                resume_filename="candidate-resume.pdf",
            )

            self.assertTrue(uploaded)
            self.assertEqual(
                await page.locator('[role="dialog"] input[type="file"]').evaluate(
                    "element => element.files.length"
                ),
                1,
            )
            await browser.close()

    async def test_upload_resume_uses_resume_file_chooser_button(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            resume_path = Path(directory) / "resume.pdf"
            resume_path.write_bytes(b"%PDF-1.7 test")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    """<button id="resumeButton" onclick="
                        const input = document.createElement('input');
                        input.type = 'file';
                        input.id = 'chooserResume';
                        document.body.appendChild(input);
                        input.click();
                    ">Choose resume</button>"""
                )

                uploaded = await upload_resume(page, str(resume_path))

                self.assertTrue(uploaded)
                await browser.close()

    async def test_upload_resume_from_iframe_chooser_button(self):
        from pathlib import Path
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            resume_path = Path(directory) / "resume.pdf"
            resume_path.write_bytes(b"%PDF-1.7 test")
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()
                await page.set_content(
                    """<iframe srcdoc="
                        &lt;button onclick=&quot;
                            const input=document.createElement('input');
                            input.type='file';
                            document.body.appendChild(input);
                            input.click();
                        &quot;&gt;Attach CV&lt;/button&gt;
                    "></iframe>"""
                )

                uploaded = await upload_resume(page, str(resume_path))

                self.assertTrue(uploaded)
                await browser.close()


if __name__ == "__main__":
    unittest.main()
