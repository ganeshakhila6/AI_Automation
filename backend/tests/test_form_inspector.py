import asyncio
import unittest
from unittest.mock import AsyncMock, patch

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

import backend.browser.form_inspector as form_inspector


class ApplicationFormDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_page_action_clicks_continue_not_submit(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<button type="button" onclick="document.body.dataset.clicked='yes'">
                    Continue to next step
                   </button>
                   <button type="submit" onclick="document.body.dataset.submitted='yes'">
                    Submit application
                   </button>"""
            )

            with patch.object(
                form_inspector,
                "find_live_page_actions",
                new=AsyncMock(
                    return_value=[
                    {"action": "click_safe", "label": "Continue to next step"},
                        {"action": "open_application", "label": "Submit application"},
                    ]
                ),
            ):
                progress = await form_inspector.handle_live_page_actions(page)

            self.assertTrue(progress)
            self.assertEqual(await page.locator("body").get_attribute("data-clicked"), "yes")
            self.assertIsNone(await page.locator("body").get_attribute("data-submitted"))
            await browser.close()

    async def test_accepts_location_prompt_and_terms_checkboxes(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<dialog open>
                    <p>Allow this site to use your location?</p>
                    <button onclick="this.closest('dialog').remove()">Allow</button>
                   </dialog>
                   <label><input type="checkbox">I have read and agree to the terms</label>
                   <label><input type="checkbox">I DON'T WISH TO ANSWER</label>"""
            )

            location_accepted = await form_inspector.accept_location_permission_prompt(page)
            terms_accepted = await form_inspector.accept_terms_checkboxes(page)

            self.assertTrue(location_accepted)
            self.assertTrue(terms_accepted)
            self.assertEqual(await page.locator("dialog").count(), 0)
            self.assertTrue(await page.locator('input[type="checkbox"]').nth(0).is_checked())
            self.assertFalse(await page.locator('input[type="checkbox"]').nth(1).is_checked())
            await browser.close()

    async def test_accepts_paypal_data_privacy_agreement(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<dialog open>
                    <h2>Data Privacy Agreement</h2>
                    <p>I have read the PayPal Privacy Statement and acknowledge the terms.</p>
                    <button>Cancel</button>
                    <button onclick="this.closest('dialog').remove()">I Agree</button>
                   </dialog>"""
            )

            accepted = await form_inspector.accept_data_privacy_agreement(page)

            self.assertTrue(accepted)
            self.assertEqual(await page.locator("dialog").count(), 0)
            await browser.close()

    async def test_dismisses_cornerstone_save_progress_modal(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<dialog open>
                    <p>To save your progress, you must be logged in.</p>
                    <button onclick="this.closest('dialog').remove()">Cancel</button>
                    <button>Log In or Create Account</button>
                   </dialog>"""
            )

            dismissed = await form_inspector.dismiss_optional_save_progress_modal(page)

            self.assertTrue(dismissed)
            self.assertEqual(await page.locator("dialog").count(), 0)
            await browser.close()

    async def test_job_page_language_selector_is_not_application_form(self):
        fields = [
            {
                "visible": True,
                "type": "text",
                "label": "Enter location or Language",
                "name": "language-listbox",
                "placeholder": "Enter location or Language",
            },
        ]
        self.assertFalse(form_inspector.has_application_fields(fields))

    async def test_personal_information_fields_are_application_form(self):
        fields = [
            {"visible": True, "type": "text", "label": "First Name*", "name": "", "placeholder": ""},
            {"visible": True, "type": "text", "label": "Email*", "name": "", "placeholder": ""},
        ]
        self.assertTrue(form_inspector.has_application_fields(fields))

    async def test_accepts_cookie_consent_automatically(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<section id="gdpr">
                    <p>We use cookies.</p>
                    <button onclick="this.closest('#gdpr').remove()">Accept All Cookies</button>
                   </section>"""
            )

            self.assertTrue(await form_inspector.accept_cookie_consent(page))
            await page.wait_for_timeout(300)
            self.assertFalse(await form_inspector.has_cookie_consent_banner(page))
            await browser.close()

    async def test_follows_apply_link_and_waits_for_form_fields(self):
        original_validator = form_inspector.validate_job_url
        form_inspector.validate_job_url = lambda url: url
        try:
            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=True)
                page = await browser.new_page()

                async def fulfill_application_page(route):
                    await route.fulfill(
                        status=200,
                        content_type="text/html",
                        body="<label>Email address<input name='email'></label>",
                    )

                await page.route("**/*", fulfill_application_page)
                await page.set_content(
                    """<a
                        href='https://jobs.example.com/apply'
                        aria-label='Apply for this job. This will open the job application in a new tab.'
                    >Apply for this job</a>"""
                )
                page = await form_inspector.open_application_form(page)
                fields = await form_inspector.wait_for_application_fields(
                    page,
                    timeout_ms=1000,
                )

                self.assertEqual(page.url, "https://jobs.example.com/apply")
                self.assertTrue(form_inspector.has_application_fields(fields))
                self.assertEqual(fields[0]["label"], "Email address")
                await browser.close()
        finally:
            form_inspector.validate_job_url = original_validator

    async def test_follows_redirect_page_with_application_fields(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            context = await browser.new_context()
            page = await context.new_page()
            await page.route(
                "**/*",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body=(
                        '<button type="button" onclick="window.location.href=\'/application\'">'
                        'Apply now</button>'
                        if route.request.url.endswith("/start")
                        else '<label>Full name<input name="full_name"></label>'
                             '<label>Email<input name="email"></label>'
                    ),
                ),
            )
            await page.goto("https://jobs.example.com/start")

            opened = await form_inspector.open_application_form(page)
            fields = await form_inspector.wait_for_application_fields(
                opened,
                timeout_ms=2000,
            )

            self.assertTrue(form_inspector.has_application_fields(fields))
            self.assertEqual(opened.url.rstrip("/").endswith("/application"), True)
            await browser.close()

    async def test_clicks_explicit_non_submit_apply_button(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<button type="button" onclick="
                    document.body.innerHTML='<label>Full name<input name=&quot;name&quot;></label>'
                ">Apply now</button>"""
            )

            with patch.object(
                form_inspector,
                "find_page_actions_with_vision",
                new_callable=AsyncMock,
            ) as vision:
                page = await form_inspector.open_application_form(page)
            fields = await form_inspector.wait_for_application_fields(
                page,
                timeout_ms=1000,
            )

            self.assertTrue(form_inspector.has_application_fields(fields))
            self.assertEqual(fields[0]["label"], "Full name")
            vision.assert_not_awaited()
            await browser.close()

    async def test_vision_timeout_does_not_block_application_discovery(self):
        async def slow_vision(_screenshot):
            await asyncio.sleep(1)
            return []

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content("<p>No application controls</p>")

            with (
                patch.object(form_inspector, "PAGE_ACTION_VISION_TIMEOUT_SECONDS", 0.01),
                patch.object(
                    page,
                    "screenshot",
                    new_callable=AsyncMock,
                    return_value=b"fake-screenshot",
                ) as screenshot,
                patch.object(
                    form_inspector,
                    "find_page_actions_with_vision",
                    new_callable=AsyncMock,
                    side_effect=slow_vision,
                ) as vision,
            ):
                result = await form_inspector.open_application_form(page)

            self.assertIs(result, page)
            screenshot.assert_awaited_once_with(full_page=True)
            vision.assert_awaited_once()
            await browser.close()

    async def test_vision_cannot_click_form_submit_button(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form onsubmit="window.submitted = true; return false">
                    <button type="submit" onclick="window.clicked = true">Apply Now</button>
                   </form>"""
            )

            with patch.object(
                form_inspector,
                "find_page_actions_with_vision",
                new_callable=AsyncMock,
                return_value=[{"action": "open_application", "label": "Apply Now"}],
            ) as vision:
                await form_inspector.open_application_form(page)

            self.assertFalse(await page.evaluate("window.clicked || false"))
            self.assertFalse(await page.evaluate("window.submitted || false"))
            vision.assert_awaited_once()
            await browser.close()

    async def test_clicks_submit_application_now_button(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<button type="button" onclick="
                    document.body.innerHTML='<label>First name<input name=&quot;first_name&quot;></label>'
                ">Submit your application now</button>"""
            )

            page = await form_inspector.open_application_form(page)
            fields = await form_inspector.wait_for_application_fields(
                page,
                timeout_ms=1000,
            )

            self.assertTrue(form_inspector.has_application_fields(fields))
            self.assertEqual(fields[0]["label"], "First name")
            await browser.close()

    async def test_follows_multiple_apply_actions_before_application_fields(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<button type="button" onclick="
                    document.body.innerHTML='<button type=&quot;button&quot; id=&quot;continue&quot; onclick=&quot;document.body.innerHTML=\\'<label>Full name<input name=name></label>\\'&quot;>Continue to application</button>'
                ">Apply now</button>"""
            )

            page = await form_inspector.open_application_form(page)
            fields = await form_inspector.wait_for_application_fields(
                page,
                timeout_ms=1000,
            )

            self.assertTrue(form_inspector.has_application_fields(fields))
            self.assertEqual(fields[0]["label"], "Full name")
            await browser.close()

    async def test_clicks_role_button_apply_link_with_blocking_overlays(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<div id="cookie-banner">
                    <button onclick="this.closest('#cookie-banner').remove()">Accept All</button>
                   </div>
                   <iframe id="phenom-chatbot-iframe" src="about:blank"></iframe>
                   <a role="button" href="javascript:"
                      onclick="document.body.innerHTML='<label>Full name<input name=name></label>'"
                   >Apply Now</a>"""
            )

            page = await form_inspector.open_application_form(page)
            fields = await form_inspector.wait_for_application_fields(
                page,
                timeout_ms=1000,
            )

            self.assertTrue(
                form_inspector.has_application_fields(fields),
                f"fields={fields!r}, body={await page.locator('body').inner_text()}",
            )
            self.assertEqual(fields[0]["label"], "Full name")
            await browser.close()

    async def test_accepts_phenom_cookie_and_clears_chatbot_before_apply(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<div class="phw-dialog-backdrop active">
                    <button onclick="this.closest('.phw-dialog-backdrop').remove()">Accept all cookies</button>
                   </div>
                   <div id="phenomChatbotWrapper"><p>Chatbot</p></div>
                   <a role="button" href="javascript:"
                      onclick="event.preventDefault(); document.body.innerHTML='<label>First name<input name=first_name></label>'"
                   >Apply Now</a>"""
            )

            page = await form_inspector.open_application_form(page)
            fields = await form_inspector.wait_for_application_fields(
                page,
                timeout_ms=2000,
            )

            self.assertTrue(form_inspector.has_application_fields(fields))
            await browser.close()

    async def test_clicks_workday_apply_manually_button(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<h2>Start Your Application</h2>
                   <button type="button" onclick="
                    document.body.innerHTML='<h2>Create Account</h2><label>Email Address<input name=email></label>'
                   ">Apply Manually</button>"""
            )

            page = await form_inspector.open_application_form(page)
            fields = await form_inspector.wait_for_application_fields(
                page,
                timeout_ms=2000,
            )

            self.assertTrue(form_inspector.has_application_fields(fields))
            self.assertEqual(fields[0]["label"], "Email Address")
            await browser.close()

    async def test_search_boxes_are_not_mistaken_for_application_forms(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content("<input type='search' aria-label='Search jobs'>")

            fields = await form_inspector.inspect(page)

            self.assertFalse(form_inspector.has_application_fields(fields))
            await browser.close()

    async def test_inspect_includes_resume_file_and_custom_dropdown_controls(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<label>Upload Resume<input type="file" accept=".pdf,.docx"></label>
                <div role="combobox" aria-label="Country" tabindex="0"></div>"""
            )

            fields = await form_inspector.inspect(page)

            file_fields = [field for field in fields if field["kind"] == "resume_upload"]
            dropdown_fields = [field for field in fields if field["kind"] == "custom_dropdown"]
            self.assertEqual(len(file_fields), 1)
            self.assertEqual(file_fields[0]["type"], "file")
            self.assertEqual(len(dropdown_fields), 1)
            await browser.close()

    async def test_inspect_captures_accessible_employment_field_context(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<fieldset>
                    <legend>Employment history</legend>
                    <span id="employer-label">Most recent employer</span>
                    <span id="employer-help">Use the company for your latest role</span>
                    <input
                        name="last_employer"
                        aria-labelledby="employer-label"
                        aria-describedby="employer-help"
                    >
                </fieldset>"""
            )

            fields = await form_inspector.inspect(page)

            self.assertEqual(fields[0]["label"], "Most recent employer")
            self.assertIn("Employment history", fields[0]["context"])
            self.assertIn("latest role", fields[0]["context"])
            await browser.close()

    async def test_submit_apply_control_is_not_clicked(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                "<form><input name='email'><button type='submit'>Apply now</button></form>"
            )

            page = await form_inspector.open_application_form(page)

            self.assertEqual(await page.locator("input").input_value(), "")
            await browser.close()

    async def test_login_email_is_filled_but_password_is_left_for_manual_entry(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form action="/login">
                    <label for="signInName">Email Address</label>
                    <input type="text" name="signInName" id="signInName">
                    <label>Password<input type="password" name="password"></label>
                    <button type="submit">Sign in</button>
                </form>"""
            )

            self.assertTrue(await form_inspector.has_authentication_gate(page))
            self.assertTrue(await form_inspector.fill_login_email(page, "person@example.com"))
            self.assertEqual(
                await page.locator("#signInName").input_value(),
                "person@example.com",
            )
            self.assertEqual(await page.locator("input[type=password]").input_value(), "")
            await browser.close()

    async def test_email_only_sign_in_step_is_detected_from_its_label(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <label for="signInName">Email Address</label>
                    <input type="text" name="signInName" id="signInName">
                    <button type="submit">Sign in</button>
                </form>"""
            )

            self.assertTrue(await form_inspector.has_authentication_gate(page))
            await browser.close()

    async def test_application_continue_button_is_not_mistaken_for_login(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <label for="email">Email</label>
                    <input type="email" id="email" name="email">
                    <label for="firstName">First Name</label>
                    <input id="firstName" name="firstName">
                    <button type="submit">Continue</button>
                </form>"""
            )

            self.assertFalse(await form_inspector.has_authentication_gate(page))
            await browser.close()

    async def test_waits_for_redirected_login_before_returning_application_fields(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content("<main>Redirecting to sign in</main>")
            await page.evaluate(
                """() => setTimeout(() => {
                    document.body.innerHTML = `
                      <form>
                        <label for="signInName">Email Address</label>
                        <input id="signInName" name="signInName">
                        <button type="submit">Sign in</button>
                      </form>`;
                }, 100)"""
            )

            authentication_required, fields = (
                await form_inspector.wait_for_authentication_or_application_fields(
                    page,
                    timeout_ms=2000,
                )
            )

            self.assertTrue(authentication_required)
            self.assertEqual(fields, [])
            await browser.close()

    async def test_authentication_wait_resumes_when_login_page_is_replaced(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form action="/login">
                    <input type="email" name="email">
                    <input type="password" name="password">
                    <button type="submit">Sign in</button>
                </form>"""
            )
            waiting = asyncio.create_task(form_inspector.wait_for_authentication(page))
            await page.wait_for_timeout(50)
            self.assertFalse(waiting.done())
            await page.set_content("<label>Full name<input name='full_name'></label>")

            self.assertTrue(await waiting)
            await browser.close()

    async def test_one_time_code_is_detected_as_manual_authentication(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                "<input autocomplete='one-time-code' aria-label='Verification code'>"
            )

            self.assertTrue(await form_inspector.has_authentication_gate(page))
            await browser.close()

    async def test_fills_single_and_split_one_time_code_inputs(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                "<input autocomplete='one-time-code' aria-label='Verification code'>"
            )

            self.assertTrue(await form_inspector.fill_one_time_code(page, "123456"))
            self.assertEqual(
                await page.locator("input").input_value(),
                "123456",
            )

            await page.set_content(
                """<fieldset>
                    <legend>Verification code</legend>
                    <input name="otp-1" maxlength="1">
                    <input name="otp-2" maxlength="1">
                    <input name="otp-3" maxlength="1">
                    <input name="otp-4" maxlength="1">
                </fieldset>"""
            )
            self.assertTrue(await form_inspector.fill_one_time_code(page, "1234"))
            self.assertEqual(
                await page.locator("input").evaluate_all(
                    "inputs => inputs.map(input => input.value)"
                ),
                ["1", "2", "3", "4"],
            )
            await browser.close()

    async def test_submits_only_an_explicit_otp_action(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<input autocomplete="one-time-code" aria-label="Verification code">
                    <button type="button" onclick="document.body.dataset.clicked='apply'">
                      Submit application
                    </button>"""
            )

            self.assertFalse(await form_inspector.submit_one_time_code(page))
            self.assertIsNone(await page.locator("body").get_attribute("data-clicked"))

            await page.set_content(
                """<input autocomplete="one-time-code" aria-label="Verification code">
                    <button type="button" onclick="document.body.dataset.clicked='verify'">
                      Verify code
                    </button>"""
            )
            self.assertTrue(await form_inspector.submit_one_time_code(page))
            self.assertEqual(
                await page.locator("body").get_attribute("data-clicked"),
                "verify",
            )
            await browser.close()

    async def test_portal_credentials_support_email_only_and_password_only_gates(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()

            await page.set_content("<input type='email' name='email'>")
            self.assertEqual(
                await form_inspector.fill_portal_credentials(
                    page,
                    "candidate@example.com",
                    "unused-password",
                ),
                (True, False),
            )
            self.assertEqual(
                await page.locator("input").input_value(),
                "candidate@example.com",
            )

            await page.set_content("<input type='password' name='password'>")
            self.assertEqual(
                await form_inspector.fill_portal_credentials(
                    page,
                    "candidate@example.com",
                    "portal-password",
                ),
                (False, True),
            )
            self.assertEqual(
                await page.locator("input").input_value(),
                "portal-password",
            )
            await browser.close()

    async def test_login_failure_triggers_account_creation_action(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <input type="email" name="email">
                    <input type="password" name="password">
                    <p>Invalid password. No account was found.</p>
                    <button type="button">Create account</button>
                </form>"""
            )
            self.assertTrue(await form_inspector.has_login_failure(page))
            self.assertTrue(await form_inspector.click_account_creation_action(page))
            await browser.close()

    async def test_filled_authentication_form_submits_automatically(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <input type="email" name="email" value="candidate@example.com" required>
                    <input type="password" name="password" value="Portal@123" required>
                    <input type="password" name="confirm_password" value="Portal@123" required>
                    <button type="submit" onclick="event.preventDefault(); document.body.dataset.submitted='yes'">Create account</button>
                </form>"""
            )
            self.assertTrue(await form_inspector.click_authentication_submit(
                page,
                registration=True,
            ))
            self.assertEqual(
                await page.locator("body").get_attribute("data-submitted"),
                "yes",
            )
            await browser.close()

    async def test_workday_create_account_password_fields_are_filled(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <input type="text" data-automation-id="email"
                        autocomplete="email" aria-required="true">
                    <input type="password" data-automation-id="password"
                        autocomplete="new-password" aria-required="true">
                    <input type="password" data-automation-id="verifyPassword"
                        autocomplete="new-password" aria-required="true">
                   </form>"""
            )

            email_filled, password_filled, _ = (
                await form_inspector.fill_generic_registration_fields(
                    page,
                    "joshuamilton0312@gmail.com",
                    "@Milton0312",
                )
            )

            self.assertTrue(email_filled)
            self.assertTrue(password_filled)
            self.assertEqual(
                await page.locator('[data-automation-id="password"]').input_value(),
                "@Milton0312",
            )
            self.assertEqual(
                await page.locator('[data-automation-id="verifyPassword"]').input_value(),
                "@Milton0312",
            )
            await browser.close()

    async def test_workday_create_account_button_is_submitted_after_password_fill(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <input type="text" data-automation-id="email"
                        value="joshuamilton0312@gmail.com">
                    <input type="password" data-automation-id="password"
                        value="@Milton0312">
                    <input type="password" data-automation-id="verifyPassword"
                        value="@Milton0312">
                    <button type="submit" data-automation-id="createAccountSubmitButton"
                        onclick="event.preventDefault(); document.body.dataset.created='yes'">
                        Create Account
                    </button>
                   </form>"""
            )

            submitted = await form_inspector.submit_registration_form(page)

            self.assertTrue(submitted)
            self.assertEqual(
                await page.locator("body").get_attribute("data-created"),
                "yes",
            )
            await browser.close()

    async def test_generic_registration_passwords_are_filled_across_iframe(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<iframe srcdoc="
                    &lt;form&gt;
                    &lt;input type='email' name='email' value=''&gt;
                    &lt;input type='password' name='password'&gt;
                    &lt;input type='password' name='confirm_password'&gt;
                    &lt;/form&gt;
                "></iframe>"""
            )

            _, password_filled, _ = await form_inspector.fill_generic_registration_fields(
                page,
                "candidate@example.com",
                "Candidate@2026Secure",
                "Candidate Person",
            )

            frame = page.frames[1]
            self.assertTrue(password_filled)
            self.assertEqual(
                await frame.locator('input[name="password"]').input_value(),
                "Candidate@2026Secure",
            )
            self.assertEqual(
                await frame.locator('input[name="confirm_password"]').input_value(),
                "Candidate@2026Secure",
            )
            await browser.close()

    async def test_generic_registration_fields_are_filled(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <input type="text" name="full_name" required>
                    <input type="email" name="email" required>
                    <input type="password" name="password" required>
                    <input type="password" name="confirm_password" required>
                    <input type="date" name="dob">
                    <label><input type="checkbox" name="consent"> I agree to the privacy terms</label>
                    <button type="submit">Create account</button>
                </form>"""
            )
            await form_inspector.fill_generic_registration_fields(
                page,
                "candidate@example.com",
                "Candidate@2026Secure",
                "Candidate Person",
                "03/05/2003",
            )
            self.assertEqual(
                await page.locator('input[name="full_name"]').input_value(),
                "Candidate Person",
            )
            self.assertEqual(
                await page.locator('input[name="email"]').input_value(),
                "candidate@example.com",
            )
            self.assertEqual(
                await page.locator('input[name="dob"]').input_value(),
                "2003-05-03",
            )
            await browser.close()

    async def test_registration_continue_button_submits_completed_step(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <input type="text" name="full_name" value="Candidate Person" required>
                    <input type="email" name="email" value="candidate@example.com" required>
                    <input type="password" name="password" value="Candidate@2026Secure" required>
                    <button type="submit" onclick="event.preventDefault(); document.body.dataset.step='continued'">Continue</button>
                </form>"""
            )
            self.assertTrue(await form_inspector.click_authentication_submit(
                page,
                registration=True,
            ))
            self.assertEqual(
                await page.locator("body").get_attribute("data-step"),
                "continued",
            )
            await browser.close()

    async def test_registration_submit_is_not_repeated_on_same_form(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<form>
                    <input type="email" name="email" value="candidate@example.com" required>
                    <input type="password" name="password" value="Candidate@2026Secure" required>
                    <button type="submit"
                        onclick="event.preventDefault(); window.submitCount=(window.submitCount||0)+1">
                        Continue
                    </button>
                </form>"""
            )
            self.assertTrue(await form_inspector.click_authentication_submit(
                page,
                registration=True,
            ))
            self.assertFalse(await form_inspector.click_authentication_submit(
                page,
                registration=True,
            ))
            submit_count = await page.evaluate("() => window.submitCount || 0")
            self.assertEqual(submit_count, 1)
            await browser.close()

    async def test_waits_for_user_to_dismiss_cookie_consent(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<div id="consent" role="dialog">
                    <button onclick="this.parentElement.remove()">Accept All</button>
                    <button>Reject All</button>
                </div>"""
            )

            self.assertTrue(await form_inspector.has_cookie_consent_banner(page))
            waiting = asyncio.create_task(form_inspector.wait_for_cookie_consent(page))
            await page.wait_for_timeout(50)
            self.assertFalse(waiting.done())
            await page.get_by_role("button", name="Accept All").click()

            self.assertTrue(await waiting)
            self.assertFalse(await form_inspector.has_cookie_consent_banner(page))
            await browser.close()

    async def test_retries_field_inspection_after_navigation_destroys_context(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content("<label>Full name<input name='full_name'></label>")
            original_inspect = form_inspector.inspect
            calls = 0

            async def inspect_during_navigation(current_page):
                nonlocal calls
                calls += 1
                if calls == 1:
                    raise PlaywrightError(
                        "Locator.evaluate_all: Execution context was destroyed, "
                        "most likely because of a navigation"
                    )
                return await original_inspect(current_page)

            form_inspector.inspect = inspect_during_navigation
            try:
                fields = await form_inspector.wait_for_application_fields(
                    page,
                    timeout_ms=1000,
                )
            finally:
                form_inspector.inspect = original_inspect

            self.assertEqual(fields[0]["label"], "Full name")
            self.assertGreaterEqual(calls, 2)
            await browser.close()


if __name__ == "__main__":
    unittest.main()
