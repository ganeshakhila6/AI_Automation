import asyncio
import unittest

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

import backend.browser.form_inspector as form_inspector


class ApplicationFormDiscoveryTests(unittest.IsolatedAsyncioTestCase):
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

    async def test_clicks_explicit_non_submit_apply_button(self):
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=True)
            page = await browser.new_page()
            await page.set_content(
                """<button type="button" onclick="
                    document.body.innerHTML='<label>Full name<input name=&quot;name&quot;></label>'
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
