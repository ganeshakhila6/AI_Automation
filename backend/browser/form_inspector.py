import re
import time
from urllib.parse import urljoin

from fastapi import HTTPException
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from backend.utils.url_validation import validate_job_url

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


async def wait_for_authentication(page: Page) -> bool:
    while not page.is_closed() and await has_authentication_gate(page):
        if not await _wait_for_poll_interval(page, 500):
            return False
    return not page.is_closed()


def has_application_fields(fields: list[dict]) -> bool:
    return any(
        field.get("visible", True)
        and field.get("type") != "search"
        and not NON_APPLICATION_FIELD.search(
            " ".join(
                str(field.get(key) or "")
                for key in ("label", "name", "placeholder")
            )
        )
        for field in fields
    )


async def wait_for_application_fields(page: Page, timeout_ms: int = 5000) -> list[dict]:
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
    script = """() => {
          const matches = el => {
            const action = /^(?:apply(?:\\s+(?:now|for this job|to this job|online|on (?:company|employer) site))?|easy apply|start (?:your )?application|continue (?:to )?application|begin application)$/i;
            return [
              el.getAttribute('aria-label'),
              el.innerText,
              el.textContent
            ].filter(Boolean).some(value => action.test(
              value.replace(/\\s+/g, ' ').trim().split(/[.!?\\n]/, 1)[0].trim()
            ));
          };
          for (const link of document.querySelectorAll('a[href]')) {
            if (matches(link)) return {kind: 'link', href: link.href};
          }
          const buttons = [...document.querySelectorAll(
            'button:not([type="submit"]):not(:disabled), [role="button"]:not([aria-disabled="true"])'
          )];
          const index = buttons.findIndex(el => !el.closest('form') && matches(el));
          return index < 0 ? null : {kind: 'button', index};
        }"""
    deadline = time.monotonic() + 10
    while not page.is_closed():
        try:
            action = await page.evaluate(script)
            break
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return page
            if not _is_navigation_race(error) or time.monotonic() >= deadline:
                raise
            if not await _wait_for_poll_interval(page, 250):
                return page
    else:
        return page
    if not action:
        return page

    if action["kind"] == "link":
        try:
            target_url = validate_job_url(urljoin(page.url, action["href"]))
        except HTTPException:
            return page
        await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
        return page

    button = page.locator(
        'button:not([type="submit"]):not(:disabled), [role="button"]:not([aria-disabled="true"])'
    ).nth(action["index"])
    try:
        async with page.expect_popup(timeout=1500) as popup_info:
            await button.click(timeout=5000)
        return await popup_info.value
    except PlaywrightTimeoutError:
        return page
