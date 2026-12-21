import re
import time
from urllib.parse import urljoin

from fastapi import HTTPException
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from backend.utils.url_validation import validate_job_url
from backend.services.field_mapper import (
    LocalLLMError,
    find_page_actions_with_vision,
)

NON_APPLICATION_FIELD = re.compile(
    r"\b(search|keyword|filter|newsletter|subscribe|login|sign in)\b",
    re.IGNORECASE,
)
AUTHENTICATION_FIELD = re.compile(
    r"\b(email|e-mail|username|user name|sign.?in.?name)\b",
    re.IGNORECASE,
)
NAVIGATION_RACE_MESSAGES = (
    "execution context was destroyed",
    "frame was detached",
    "cannot find context with specified id",
)


def _is_navigation_race(error: PlaywrightError) -> bool:
    message = str(error).casefold()
    return any(fragment in message for fragment in NAVIGATION_RACE_MESSAGES)


def _is_page_closed_error(error: PlaywrightError) -> bool:
    return "target page, context or browser has been closed" in str(error).casefold()


async def _wait_for_poll_interval(page: Page, timeout_ms: int) -> bool:
    try:
        await page.wait_for_timeout(timeout_ms)
    except PlaywrightError as error:
        if page.is_closed() and _is_page_closed_error(error):
            return False
        if not _is_navigation_race(error):
            raise
    return not page.is_closed()


async def inspect(page: Page) -> list[dict]:
    selector = (
        "input:not([type=hidden]):not([type=submit]):not([type=button]):"
        "not([type=password]):not([type=checkbox]):"
        "not([type=radio]):not([type=reset]):not([type=image]):"
        "not([type=range]):not([disabled]), textarea:not([disabled]), "
        "input[type=file]:not([disabled]), select:not([disabled]), [role=combobox]:not([disabled]), "
        "[aria-haspopup=listbox]:not([disabled])"
    )
    return await page.locator(selector).evaluate_all(
        "els => els.map((e,i) => ({"
        "index:i, tag:e.tagName.toLowerCase(), type:e.type||'', "
        "name:e.name||'', placeholder:e.placeholder||'', "
        "pattern:e.getAttribute('pattern')||'', maxlength:e.maxLength>0?e.maxLength:null, "
        "autocomplete:e.getAttribute('autocomplete')||'', "
        "context:(() => {const ids=(e.getAttribute('aria-describedby')||'').split(/\\s+/);"
        "const described=ids.map(id=>document.getElementById(id)?.innerText||'').filter(Boolean);"
        "const legend=e.closest('fieldset')?.querySelector('legend')?.innerText||'';"
        "return [legend,...described].join(' ').trim().slice(0,500);})(), "
        "label:(() => {let text='';if(e.labels?.[0]){const clone=e.labels[0].cloneNode(true);"
        "clone.querySelectorAll('input,textarea,select').forEach(c=>c.remove());"
        "text=clone.innerText||'';}const labelledBy=(e.getAttribute('aria-labelledby')||'')"
        ".split(/\\s+/).map(id=>document.getElementById(id)?.innerText||'').filter(Boolean).join(' ');"
        "return (text||labelledBy||e.getAttribute('aria-label')||"
        "e.getAttribute('placeholder')||e.name||e.id||'').trim();})(), "
        "visible:!!(e.offsetWidth||e.offsetHeight||e.getClientRects().length), "
        "required:!!e.required, options:e.tagName==='SELECT'?"
        "[...e.options].filter(o=>!o.disabled).map(o=>({label:o.label,value:o.value})):[], "
        "selected:e.tagName==='SELECT'?e.selectedIndex:null, "
        "kind:e.type==='file'?'resume_upload':"
        "(e.getAttribute('role')==='combobox'||e.getAttribute('aria-haspopup')==='listbox')?"
        "'custom_dropdown':'field'"
        "}))"
    )


async def has_authentication_gate(page: Page) -> bool:
    if page.is_closed():
        return False
    script = """() => {
          const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
          const inputs = [...document.querySelectorAll('input')].filter(visible);
          const hasPassword = inputs.some(el => el.type === 'password');
          const otpPattern = /otp|one[ -]?time|verification code|security code|authentication code|passcode/i;
          const hasOtp = inputs.some(el =>
            el.autocomplete === 'one-time-code' ||
            otpPattern.test([
              el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
              [...(el.labels || [])].map(label => label.innerText).join(' ')
            ].join(' '))
          );
          const hasEmail = inputs.some(el =>
            el.type === 'email' ||
            el.autocomplete === 'username' ||
            /email|e-mail|username|user name|sign.?in.?name/i.test([
              el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
              [...(el.labels || [])].map(label => label.innerText).join(' ')
            ].join(' '))
          );
          const authPath = /login|log-in|signin|sign-in|authenticate/i.test(location.pathname);
          const authAction = [...document.querySelectorAll('button, input[type="submit"], [role="button"]')]
            .filter(visible)
            .some(el => /\\b(sign in|log in|continue with (?:email|username)|verify|send code)\\b/i.test(
              el.innerText || el.value || el.getAttribute('aria-label') || ''
            ));
          return hasPassword || hasOtp || (hasEmail && (authPath || authAction));
        }"""
    deadline = time.monotonic() + 10
    while not page.is_closed():
        try:
            return await page.evaluate(script)
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return False
            if not _is_navigation_race(error) or time.monotonic() >= deadline:
                raise
            if not await _wait_for_poll_interval(page, 250):
                return False
    return False


async def has_cookie_consent_banner(page: Page) -> bool:
    if page.is_closed():
        return False
    script = """() => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const acceptRejectAll = /^(?:accept|reject|allow)\\s+all(?:\\s+cookies)?$/i;
      return [...document.querySelectorAll(
        'button, [role="button"], a, input[type="button"], input[type="submit"]'
      )].filter(visible).some(el => [
        el.getAttribute('aria-label'),
        el.innerText,
        el.value
      ].filter(Boolean).some(value => acceptRejectAll.test(value.replace(/\\s+/g, ' ').trim())));
    }"""
    for frame in page.frames:
        try:
            if await frame.evaluate(script):
                return True
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return False
            if not _is_navigation_race(error):
                raise
    return False


async def wait_for_cookie_consent(page: Page) -> bool:
    while not page.is_closed() and await has_cookie_consent_banner(page):
        if not await _wait_for_poll_interval(page, 500):
            return False
    return not page.is_closed()


async def accept_cookie_consent(page: Page) -> bool:
    if page.is_closed():
        return False

    script = """() => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const controls = [...document.querySelectorAll(
        'button, [role="button"], a, input[type="button"], input[type="submit"]'
      )].filter(visible);
      const textOf = el => (
        el.getAttribute('aria-label') || el.innerText || el.value || el.textContent || ''
      ).replace(/\\s+/g, ' ').trim();
      const consentContainer = el => {
        let node = el;
        while (node) {
          const marker = `${node.id || ''} ${node.className || ''}`;
          if (/cookie|consent|gdpr|privacy/i.test(marker)) return true;
          node = node.parentElement;
        }
        return false;
      };
      const priority = [
        /^(?:accept|allow)\\s+all(?:\\s+cookies)?$/i,
        /^accept\\s+(?:all\\s+)?cookies$/i,
        /^accept$/i,
        /^allow\\s+all$/i,
        /^i\\s+agree$/i,
        /^agree$/i,
      ];
      for (const pattern of priority) {
        const matches = controls.filter(el => {
          const text = textOf(el);
          return pattern.test(text) && (consentContainer(el) || /all|cookies|consent|agree|allow/i.test(text));
        });
        if (matches.length) {
          matches[0].click();
          return true;
        }
      }
      return false;
    }"""

    accepted = False
    for frame in page.frames:
        try:
            accepted = await frame.evaluate(script) or accepted
            if accepted:
                await page.wait_for_timeout(300)
        except PlaywrightError:
            if page.is_closed():
                return False
    return accepted


async def fill_login_email(page: Page, email: str) -> bool:
    if not email or page.is_closed():
        return False

    deadline = time.monotonic() + 5
    while not page.is_closed():
        try:
            inputs = page.locator("input")
            for index in range(await inputs.count()):
                locator = inputs.nth(index)
                if not await locator.is_visible() or not await locator.is_enabled():
                    continue
                attributes = " ".join(
                    filter(
                        None,
                        [
                            await locator.get_attribute("name"),
                            await locator.get_attribute("id"),
                            await locator.get_attribute("placeholder"),
                            await locator.get_attribute("aria-label"),
                            await locator.get_attribute("autocomplete"),
                            await locator.evaluate(
                                "element => [...(element.labels || [])].map(label => label.innerText).join(' ')"
                            ),
                        ],
                    )
                )
                input_type = (await locator.get_attribute("type") or "").casefold()
                if input_type != "email" and not AUTHENTICATION_FIELD.search(attributes):
                    continue
                if (await locator.input_value()).strip():
                    return False
                await locator.fill(email)
                return True
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return False
            if not _is_navigation_race(error) or time.monotonic() >= deadline:
                raise
        if time.monotonic() >= deadline:
            return False
        if not await _wait_for_poll_interval(page, 250):
            return False
    return False


async def fill_portal_credentials(
    page: Page,
    email: str,
    password: str,
) -> bool:
    if page.is_closed() or not email or not password:
        return False
    filled_email = await fill_login_email(page, email)
    filled_password = False
    password_inputs = page.locator(
        'input[type="password"]:visible'
    )
    count = await password_inputs.count()
    password_indexes = list(range(count))
    for index in password_indexes:
        locator = password_inputs.nth(index)
        try:
            if (await locator.input_value()).strip():
                continue
            await locator.fill(password)
            await locator.dispatch_event("input")
            await locator.dispatch_event("change")
            filled_password = True
        except PlaywrightError:
            continue

    if not filled_email or not filled_password:
        return False

    confirmation = page.get_by_text(
        re.compile(r"(verify|confirm|repeat).*(password)", re.I)
    )
    if await confirmation.count():
        return True
    return True


async def dismiss_optional_save_progress_modal(page: Page) -> bool:
    if page.is_closed():
        return False

    script = """() => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const text = el => (
        el.innerText || el.getAttribute('aria-label') || el.textContent || ''
      ).replace(/\\s+/g, ' ').trim();
      const modalText = [...document.querySelectorAll('body *')]
        .filter(visible)
        .map(text)
        .join(' ');
      if (!/save your progress|log in or create account/i.test(modalText)) return false;
      const cancel = [...document.querySelectorAll(
        'button, [role="button"], a, input[type="button"]'
      )].filter(visible).find(el => /^cancel$/i.test(text(el)));
      if (cancel) {
        cancel.click();
        return true;
      }
      return false;
    }"""

    dismissed = False
    for frame in page.frames:
        try:
            dismissed = await frame.evaluate(script) or dismissed
            if dismissed:
                await page.wait_for_timeout(300)
        except PlaywrightError:
            if page.is_closed():
                return False
    return dismissed


async def wait_for_authentication(page: Page) -> bool:
    while not page.is_closed() and await has_authentication_gate(page):
        if not await _wait_for_poll_interval(page, 500):
            return False
    return not page.is_closed()


def has_application_fields(fields: list[dict]) -> bool:
    application_evidence = re.compile(
        r"\b(?:first name|last name|full name|email|phone|resume|cv|country|current company|"
        r"experience|employment|work authorization|application|address|date of birth)\b",
        re.IGNORECASE,
    )
    navigation_only = re.compile(
        r"\blanguage(?:-listbox)?\b|\bsearch (?:for )?jobs?\b|enter location or language",
        re.IGNORECASE,
    )
    candidates = []
    for field in fields:
        if not field.get("visible", True) or field.get("type") == "search":
            continue
        description = " ".join(
            str(field.get(key) or "")
            for key in ("label", "name", "placeholder")
        )
        if navigation_only.search(description):
            continue
        if NON_APPLICATION_FIELD.search(description):
            continue
        candidates.append((description, field))

    if any(application_evidence.search(description) for description, _ in candidates):
        return True
    # A real application page may have unlabeled or unusually-worded controls.
    # Require more than one generic control so a language/search alert cannot
    # masquerade as an application form.
    return len(candidates) >= 2


async def wait_for_application_fields(page: Page, timeout_ms: int = 3000) -> list[dict]:
    deadline = time.monotonic() + timeout_ms / 1000
    fields = []
    while not page.is_closed():
        try:
            fields = await inspect(page)
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return fields
            if not _is_navigation_race(error):
                raise

        if has_application_fields(fields):
            return fields
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return fields
        if not await _wait_for_poll_interval(
            page,
            min(500, max(1, int(remaining * 1000))),
        ):
            return fields
    return fields


async def wait_for_authentication_or_application_fields(
    page: Page,
    timeout_ms: int = 15000,
) -> tuple[bool, list[dict]]:
    deadline = time.monotonic() + timeout_ms / 1000
    fields = []
    stable_field_observations = 0
    while not page.is_closed():
        try:
            if await has_authentication_gate(page):
                return True, fields
            fields = await inspect(page)
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return False, fields
            if not _is_navigation_race(error):
                raise
            fields = []
            stable_field_observations = 0

        if has_application_fields(fields):
            stable_field_observations += 1
            if stable_field_observations == 2:
                return False, fields
        else:
            stable_field_observations = 0

        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, fields
        if not await _wait_for_poll_interval(
            page,
            min(500, max(1, int(remaining * 1000))),
        ):
            return False, fields
    return False, fields


async def open_application_form(page: Page) -> Page:
    try:
        for _ in range(2):
            body_text = (await page.locator("body").inner_text(timeout=1500)).strip()
            if re.search(r"\b0\s+jobs?\b", body_text, re.I):
                return page
            await page.wait_for_timeout(250)
    except PlaywrightError:
        pass
    try:
        if has_application_fields(await inspect(page)):
            return page
    except PlaywrightError:
        if page.is_closed():
            return page

    # Always begin a job-page run with consent/chatbot discovery, in that order.
    await accept_cookie_consent(page)
    try:
        await page.evaluate(
            """() => {
                for (const element of document.querySelectorAll(
                    'iframe[id*="chatbot" i], [id*="chatbot" i], [class*="chatbot" i]'
                )) {
                    element.remove();
                }
            }"""
        )
    except PlaywrightError:
        pass

    try:
        actions = await find_page_actions_with_vision(
            await page.screenshot(full_page=True),
        )
    except (LocalLLMError, PlaywrightError) as error:
        if not isinstance(error, LocalLLMError):
            raise
        actions = []

    for action in actions:
        if action["action"] == "accept_cookies":
            try:
                locator = page.get_by_role(
                    "button", name=re.compile(re.escape(action["label"]), re.I)
                ).first
                if await locator.count() == 0:
                    locator = page.get_by_role(
                        "link", name=re.compile(re.escape(action["label"]), re.I)
                    ).first
                if await locator.count() == 0:
                    locator = page.get_by_text(action["label"], exact=False).first
                if await locator.is_visible():
                    await locator.click(timeout=5000)
                    await page.wait_for_timeout(300)
            except PlaywrightError:
                pass
        elif action["action"] == "close_chatbot":
            try:
                locator = page.get_by_role(
                    "button", name=re.compile(re.escape(action["label"]), re.I)
                ).first
                if await locator.count() == 0:
                    locator = page.get_by_text(action["label"], exact=False).first
                if await locator.is_visible():
                    await locator.click(timeout=5000)
                    await page.wait_for_timeout(300)
            except PlaywrightError:
                pass

    for action in actions:
        if action["action"] != "open_application":
            continue
        try:
            locator = page.get_by_role(
                "button", name=re.compile(re.escape(action["label"]), re.I)
            ).first
            if await locator.count() == 0:
                locator = page.get_by_role(
                    "link", name=re.compile(re.escape(action["label"]), re.I)
                ).first
            if await locator.count() == 0:
                locator = page.get_by_text(action["label"], exact=False).first
            if await locator.is_visible():
                async with page.expect_navigation(timeout=10000, wait_until="domcontentloaded"):
                    await locator.click(timeout=5000)
                await page.wait_for_timeout(1000)
        except (PlaywrightError, PlaywrightTimeoutError):
            try:
                locator = page.get_by_text(action["label"], exact=False).first
                if await locator.is_visible():
                    await locator.click(timeout=5000, force=True)
            except PlaywrightError:
                pass

    await accept_cookie_consent(page)
    try:
        await page.evaluate(
            """() => {
                const cookieLabels = /accept(?:\\s+(?:all|cookies))?|allow(?:\\s+all)?|agree/i;
                for (const element of document.querySelectorAll('button, a, [role="button"]')) {
                    const text = (element.innerText || element.textContent || '').replace(/\\s+/g, ' ').trim();
                    if (cookieLabels.test(text) && element.closest('[class*="cookie" i], [id*="cookie" i], [class*="gdpr" i], [id*="gdpr" i], [class*="privacy" i], [id*="privacy" i]')) {
                        element.click();
                        break;
                    }
                }
                for (const element of document.querySelectorAll('iframe')) {
                    const identity = `${element.id || ''} ${element.title || ''} ${element.src || ''}`;
                    if (/chatbot/i.test(identity)) {
                        element.style.display = 'none';
                    }
                }
                for (const element of document.querySelectorAll('[class*="chatbot" i], [id*="chatbot" i]')) {
                    element.remove();
                }
                for (const element of document.querySelectorAll('[id="phenomChatbotWrapper"]')) {
                    element.remove();
                }
                for (const element of document.querySelectorAll(
                    '[aria-label*="How would you rate" i], [aria-label*="experience popup" i]'
                )) {
                    element.closest('[role="dialog"], [aria-modal="true"]')?.remove() || element.remove();
                }
                for (const backdrop of document.querySelectorAll('.phw-dialog-backdrop')) {
                    const text = (backdrop.innerText || '').trim();
                    if (/cookie|privacy matters|manage cookies/i.test(text)) {
                        backdrop.remove();
                    }
                }
            }"""
        )
    except PlaywrightError:
        pass

    script = """() => {
          const matches = el => {
            const action = /(?:\\bapply\\b|\\beasy apply\\b|\\b(?:start|continue|begin|open|enter|go to) (?:to |your |the )?(?:application|application form)\\b|\\b(?:job )?application(?: form)?\\b|\\bs(?:ubmit|end) (?:your )?application(?:\\s+now)?\\b)/i;
            return [
              el.getAttribute('aria-label'),
              el.innerText,
              el.textContent
              ].filter(Boolean).some(value => action.test(value.replace(/\\s+/g, ' ').trim()));
          };
          for (const link of document.querySelectorAll('a[href]')) {
            if (
              !link.matches('[role="button"]')
              && !/^(?:javascript|mailto|tel):/i.test(link.getAttribute('href') || '')
              && matches(link)
            ) return {kind: 'link', href: link.href};
          }
          const buttons = [...document.querySelectorAll(
            'button:not(:disabled), [role="button"]:not([aria-disabled="true"])'
          )];
          const index = buttons.findIndex(el =>
            matches(el)
            && !(el.closest('form') && el.type === 'submit')
          );
          return index < 0 ? null : {kind: 'button', index};
        }"""
    deadline = time.monotonic() + 10
    for _ in range(3):
        if page.is_closed():
            return page
        try:
            if has_application_fields(await inspect(page)):
                return page
            action = await page.evaluate(script)
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return page
            if not _is_navigation_race(error) or time.monotonic() >= deadline:
                raise
            if not await _wait_for_poll_interval(page, 250):
                return page
            continue

        if not action:
            return page

        if action["kind"] == "link":
            try:
                target_url = validate_job_url(urljoin(page.url, action["href"]))
            except HTTPException:
                return page
            await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
            await page.wait_for_timeout(500)
            continue

        button = page.locator(
            'button:not(:disabled), [role="button"]:not([aria-disabled="true"])'
        ).nth(action["index"])
        try:
            popup_task = page.context.wait_for_event("popup", timeout=3000)
            try:
                await button.evaluate("element => element.click()")
            except PlaywrightError:
                await button.click(timeout=5000, force=True)
            try:
                popup = await popup_task
                await popup.wait_for_load_state("domcontentloaded", timeout=30000)
                return popup
            except PlaywrightTimeoutError:
                pass
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
            except PlaywrightError:
                pass
            try:
                await page.wait_for_function(
                    """() => {
                        if (!location.hostname.endsWith('myworkdayjobs.com')) return false;
                        const text = document.body?.innerText || '';
                        return location.pathname.includes('/applyManually')
                            || /Create Account|Apply Manually/i.test(text)
                            || [...document.querySelectorAll(
                                'input:not([type=hidden]), [data-automation-id]'
                            )].some(el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length));
                    }""",
                    timeout=15000,
                )
            except PlaywrightError:
                pass
            await page.wait_for_timeout(1000)
        except PlaywrightError:
            continue
    return page
