import asyncio
import logging
import re
import time
from urllib.parse import urljoin

from fastapi import HTTPException
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from backend.utils.url_validation import validate_job_url
from backend.services.field_mapper import (
    LLMError,
    find_page_actions_with_vision,
    find_live_page_actions,
)

logger = logging.getLogger(__name__)

NON_APPLICATION_FIELD = re.compile(
    r"\b(search|keyword|filter|newsletter|subscribe|login|sign in)\b",
    re.IGNORECASE,
)
AUTHENTICATION_FIELD = re.compile(
    r"\b(email|e-mail|username|user name|sign.?in.?name)\b",
    re.IGNORECASE,
)
PAGE_ACTION_VISION_TIMEOUT_SECONDS = 5
PRIORITY_PAGE_ACTION_PATTERN = re.compile(
    r"\b(?:autofill|auto[- ]?fill|fill|upload)\b.*\b(?:resume|cv|file|document)\b"
    r"|(?:resume|cv|file|document).*"
    r"\b(?:autofill|auto[- ]?fill|fill|upload)\b"
    r"|sign[- ]?in with email",
    re.IGNORECASE,
)
OPEN_APPLICATION_ACTION_SCRIPT = r"""() => {
    const matches = el => {
      const action = /(?:\bapply\b|\beasy apply\b|\b(?:start|continue|begin|open|enter|go to) (?:to |your |the )?(?:application|application form)\b|\b(?:job )?application(?: form)?\b|\bs(?:ubmit|end) (?:your )?application(?:\s+now)?\b)/i;
      return [
        el.getAttribute('aria-label'),
        el.innerText,
        el.textContent
      ].filter(Boolean).some(value => action.test(value.replace(/\s+/g, ' ').trim()));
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
    script = (
        "els => els.map((e,i) => ({"
        "chat_widget:!!e.closest('#PhenomChatbotMain,#PhenomChatbotWidgetWindow,[id*=chatbot i],[class*=chatbot i],[aria-label*=chatbot i],"
        "[id*=messenger i],[class*=messenger i]'),"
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
        "})).filter(field => !field.chat_widget)"
    )
    inspected = []
    for frame_index, frame in enumerate(list(page.frames)):
        if frame.is_detached():
            continue
        try:
            frame_fields = await frame.locator(selector).evaluate_all(script)
        except PlaywrightError as error:
            if frame.is_detached() or _is_navigation_race(error):
                continue
            raise
        for field in frame_fields:
            field["frame_index"] = frame_index
            field["locator_index"] = field["index"]
            field["index"] = len(inspected)
        inspected.extend(frame_fields)
    return inspected


async def dismiss_chatbot_widget(page: Page) -> bool:
    if page.is_closed():
        return False
    script = """() => {
      const selectors = [
        '#PhenomChatbotMain', '#PhenomChatbotWidgetWindow',
        '[id*="chatbot" i]', '[class*="chatbot" i]',
        '[aria-label*="chatbot" i]', '[title*="chatbot" i]',
        'iframe[src*="chat" i]', 'iframe[title*="chat" i]',
        '[id*="messenger" i]', '[class*="messenger" i]'
      ].join(',');
      let removed = false;
      for (const node of document.querySelectorAll(selectors)) {
        if (node === document.body || node === document.documentElement) continue;
        node.remove();
        removed = true;
      }
      return removed;
    }"""
    removed = False
    for frame in list(page.frames):
        if frame.is_detached():
            continue
        try:
            close_button = frame.locator(
                '#PhenomChatbotWindowHeaderCloseButton, '
                'button[aria-label*="close chatbot" i], '
                'button[title*="close chatbot" i]'
            ).first
            if await close_button.count() and await close_button.is_visible():
                await close_button.click(timeout=1500)
                removed = True
            removed = await frame.evaluate(script) or removed
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return removed
            if not _is_navigation_race(error):
                logger.debug("Could not dismiss chatbot widget: %s", error)
    return removed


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
            for frame in list(page.frames):
                if frame.is_detached():
                    continue
                try:
                    if await frame.evaluate(script):
                        return True
                except PlaywrightError as error:
                    if frame.is_detached() or _is_navigation_race(error):
                        continue
                    raise
            return False
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return False
            if not _is_navigation_race(error) or time.monotonic() >= deadline:
                raise
            if not await _wait_for_poll_interval(page, 250):
                return False
    return False


async def one_time_code_inputs(page: Page) -> list[dict]:
    if page.is_closed():
        return []
    script = """() => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const pattern = /otp|one[ -]?time|verification code|security code|authentication code|passcode/i;
      return [...document.querySelectorAll('input, textarea')]
        .filter(visible)
        .map((el, index) => {
          const context = [
            el.name, el.id, el.placeholder, el.getAttribute('aria-label'),
            el.autocomplete,
            [...(el.labels || [])].map(label => label.innerText).join(' '),
            el.closest('fieldset,[role="group"]')?.innerText || ''
          ].filter(Boolean).join(' ');
          return {
            index,
            maxLength: el.maxLength,
            disabled: el.disabled,
            readOnly: el.readOnly,
            match: el.autocomplete === 'one-time-code' || pattern.test(context)
          };
        })
        .filter(item => item.match && !item.disabled && !item.readOnly);
    }"""
    try:
        return await page.evaluate(script)
    except PlaywrightError as error:
        if page.is_closed() and _is_page_closed_error(error):
            return []
        if _is_navigation_race(error):
            return []
        raise


async def has_one_time_code_input(page: Page) -> bool:
    return bool(await one_time_code_inputs(page))


async def fill_one_time_code(page: Page, code: str) -> bool:
    if not code or page.is_closed():
        return False
    fields = await one_time_code_inputs(page)
    if not fields:
        return False
    inputs = page.locator("input:visible, textarea:visible")
    if len(fields) == 1:
        field = fields[0]
        if field["maxLength"] > 0 and len(code) > field["maxLength"]:
            return False
        await inputs.nth(field["index"]).fill(code)
        return True
    if (
        len(code) == len(fields)
        and all(field["maxLength"] == 1 for field in fields)
    ):
        for field, character in zip(fields, code):
            await inputs.nth(field["index"]).fill(character)
        return True
    return False


async def submit_one_time_code(page: Page) -> bool:
    if page.is_closed() or not await has_one_time_code_input(page):
        return False
    submit_labels = re.compile(
        r"^(?:verify(?: code)?|confirm(?: code)?|continue|next)$",
        re.IGNORECASE,
    )
    controls = page.locator(
        'button, [role="button"], input[type="submit"], input[type="button"]'
    )
    for index in range(await controls.count()):
        control = controls.nth(index)
        try:
            if not await control.is_visible() or not await control.is_enabled():
                continue
            label = (
                await control.get_attribute("aria-label")
                or await control.inner_text()
                or await control.get_attribute("value")
                or ""
            ).strip()
            if submit_labels.fullmatch(label):
                await control.click(timeout=5000)
                return True
        except PlaywrightError as error:
            if page.is_closed() and _is_page_closed_error(error):
                return False
            if _is_navigation_race(error):
                return True
            raise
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
            for frame in list(page.frames):
                if frame.is_detached():
                    continue
                inputs = frame.locator("input")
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
                                await locator.get_attribute("data-automation-id"),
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
                    await locator.dispatch_event("input")
                    await locator.dispatch_event("change")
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


async def fill_registration_password_fields(page: Page, password: str) -> bool:
    if page.is_closed() or not password:
        return False
    filled = False
    for frame in list(page.frames):
        if frame.is_detached():
            continue
        try:
            inputs = frame.locator('input[type="password"]:visible')
            for index in range(await inputs.count()):
                locator = inputs.nth(index)
                if (await locator.input_value()).strip():
                    continue
                await locator.fill(password)
                await locator.dispatch_event("input")
                await locator.dispatch_event("change")
                if (await locator.input_value()).strip() == password:
                    filled = True
        except PlaywrightError:
            continue
    return filled


async def fill_portal_credentials(
    page: Page,
    email: str,
    password: str,
) -> tuple[bool, bool]:
    if page.is_closed() or not email or not password:
        return False, False
    filled_email = await fill_login_email(page, email)
    filled_password = False
    for frame in list(page.frames):
        if frame.is_detached():
            continue
        password_inputs = frame.locator('input[type="password"]:visible')
        count = await password_inputs.count()
        for index in range(count):
            locator = password_inputs.nth(index)
            try:
                if (await locator.input_value()).strip():
                    continue
                await locator.fill(password)
                await locator.dispatch_event("input")
                await locator.dispatch_event("change")
                actual = (await locator.input_value()).strip()
                filled_password = filled_password or actual == password
            except PlaywrightError:
                continue

    return filled_email, filled_password


async def fill_signup_profile_fields(
    page: Page,
    full_name: str = "",
    date_of_birth: str = "",
) -> tuple[bool, bool]:
    if page.is_closed():
        return False, False

    filled_name = False
    if full_name:
        name_input = page.locator(
            '#sl-name:visible, #sl-gname:visible, input[autocomplete="name"]:visible'
        )
        if await name_input.count():
            locator = name_input.first
            try:
                if not (await locator.input_value()).strip():
                    await locator.fill(full_name)
                    filled_name = True
            except PlaywrightError:
                pass

    dob_value = ""
    match = re.match(r"^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s*$", date_of_birth)
    if match:
        day, month, year = match.groups()
        dob_value = f"{year}-{month.zfill(2)}-{day.zfill(2)}"
    elif re.match(r"^\s*\d{4}-\d{1,2}-\d{1,2}\s*$", date_of_birth):
        parts = date_of_birth.strip().split("-")
        dob_value = f"{parts[0]}-{parts[1].zfill(2)}-{parts[2].zfill(2)}"

    filled_dob = False
    if dob_value:
        dob_input = page.locator('#sl-dob:visible, input[type="date"]:visible')
        if await dob_input.count():
            locator = dob_input.first
            try:
                if not (await locator.input_value()).strip():
                    await locator.fill(dob_value)
                    filled_dob = True
            except PlaywrightError:
                pass

    consent = page.locator(
        '#sl-consent:visible, #sl-reconsent-ok:visible'
    )
    if await consent.count():
        for index in range(await consent.count()):
            locator = consent.nth(index)
            try:
                if not await locator.is_checked():
                    await locator.check()
            except PlaywrightError:
                pass

    return filled_name, filled_dob


async def fill_generic_registration_fields(
    page: Page,
    email: str,
    password: str,
    full_name: str = "",
    date_of_birth: str = "",
) -> tuple[bool, bool, bool]:
    if page.is_closed():
        return False, False, False
    filled_email = await fill_login_email(page, email)
    filled_name = False
    filled_password = False

    for frame in list(page.frames):
        if frame.is_detached():
            continue
        script = """(fullName) => {
          const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
          const inputs = [...document.querySelectorAll(
            'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea'
          )].filter(visible);
          const text = el => [
            el.name, el.id, el.placeholder, el.getAttribute('aria-label'), el.autocomplete,
            el.getAttribute('data-automation-id') || '',
            [...(el.labels || [])].map(label => label.innerText).join(' ')
          ].filter(Boolean).join(' ').toLowerCase();
          return inputs.map((el, index) => ({
            index,
            type: (el.type || '').toLowerCase(),
            attrs: text(el)
          }));
        }"""
        try:
            observations = await frame.evaluate(script, full_name)
        except PlaywrightError:
            observations = []

        inputs = frame.locator(
            'input:not([type=hidden]):not([type=checkbox]):not([type=radio]):visible, textarea:visible'
        )
        for item in observations:
            index = item["index"]
            locator = inputs.nth(index)
            try:
                if (await locator.input_value()).strip():
                    continue
                attrs = item["attrs"]
                input_type = item["type"]
                if input_type == "password":
                    await locator.fill(password)
                    await locator.dispatch_event("input")
                    await locator.dispatch_event("change")
                    actual = (await locator.input_value()).strip()
                    if actual == password:
                        filled_password = True
                elif (
                    input_type in {"text", "email"}
                    and re.search(r"(?:full|first|given|name)", attrs, re.I)
                    and full_name
                ):
                    await locator.fill(full_name)
                    if (await locator.input_value()).strip() == full_name:
                        filled_name = True
            except PlaywrightError:
                continue

    if date_of_birth:
        day_month_year = re.match(
            r"^\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s*$",
            date_of_birth,
        )
        value = ""
        if day_month_year:
            day, month, year = day_month_year.groups()
            value = f"{year}-{month.zfill(2)}-{day.zfill(2)}"
        elif re.match(r"^\d{4}-\d{1,2}-\d{1,2}$", date_of_birth.strip()):
            year, month, day = date_of_birth.strip().split("-")
            value = f"{year}-{month.zfill(2)}-{day.zfill(2)}"
        if value:
            dob = page.locator('input[type="date"]:visible')
            try:
                if await dob.count():
                    await dob.first.fill(value)
            except PlaywrightError:
                pass

    consented = False
    consent = page.locator(
        'input[type="checkbox"]:visible'
    )
    try:
        if await consent.count():
            for index in range(await consent.count()):
                locator = consent.nth(index)
                try:
                    attrs = " ".join(filter(None, [
                        await locator.get_attribute("name"),
                        await locator.get_attribute("id"),
                        await locator.get_attribute("aria-label"),
                        await locator.evaluate(
                            "element => [...(element.labels || [])].map(label => label.innerText).join(' ')"
                        ),
                    ])).casefold()
                    if re.search(r"\b(?:privacy|terms|consent|agree|acknowledge|account)\b", attrs):
                        if not await locator.is_checked():
                            await locator.check()
                        consented = True
                except PlaywrightError:
                    continue
    except PlaywrightError:
        pass

    return filled_email, filled_password, consented


async def has_login_failure(page: Page) -> bool:
    if page.is_closed():
        return False
    try:
        text = await page.locator("body").inner_text(timeout=1500)
    except PlaywrightError:
        return False
    return bool(re.search(
        r"\b(?:"
        r"invalid (?:email|password|credentials|username|login)|"
        r"incorrect (?:email|password|credentials|username)|"
        r"email or password is (?:not right|incorrect|wrong)|"
        r"account (?:not found|does not exist|is not registered)|"
        r"user (?:not found|does not exist|is not registered)|"
        r"no account (?:was )?(?:found|exists)|"
        r"we couldn.t find (?:an account|your account)|"
        r"couldn.t find (?:an account|your account)|"
        r"password is (?:incorrect|wrong)|"
        r"login (?:failed|unsuccessful)|"
        r"sign[- ]in (?:failed|unsuccessful)|"
        r"authentication (?:failed|unsuccessful)"
        r")\b",
        text,
        re.I,
    ))


async def click_account_creation_action(page: Page) -> bool:
    if page.is_closed():
        return False
    pattern = re.compile(
        r"\b(?:create (?:an? )?account|sign up|signup|register|join (?:now|free)|"
        r"new (?:user|account)|i don.t have an account)\b",
        re.I,
    )
    for role in ("button", "link"):
        locator = page.get_by_role(role, name=pattern)
        if await locator.count():
            try:
                await locator.first.click(timeout=5000)
                await page.wait_for_timeout(1000)
                return True
            except PlaywrightError:
                continue
    return False


async def submit_registration_form(page: Page) -> bool:
    if page.is_closed():
        return False
    for frame in list(page.frames):
        if frame.is_detached():
            continue
        email = frame.locator(
            '[data-automation-id="email"], input[type="email"], input[autocomplete="email"]'
        )
        password = frame.locator(
            '[data-automation-id="password"], input[type="password"]:not([id*="verify" i]):not([name*="verify" i])'
        )
        verify = frame.locator(
            '[data-automation-id="verifyPassword"], '
            'input[type="password"][id*="verify" i], '
            'input[type="password"][name*="verify" i], '
            'input[type="password"][name*="confirm" i]'
        )
        try:
            email_count = await email.count()
            password_count = await password.count()
            verify_count = await verify.count()
            if email_count and password_count and (
                verify_count or password_count >= 2
            ):
                email_value = (await email.first.input_value()).strip()
                password_value = (
                    await password.first.input_value()
                ).strip()
                verify_value = (
                    await verify.first.input_value()
                ).strip() if verify_count else ""
                if (
                    not email_value
                    or not password_value
                    or (
                        verify_count
                        and verify_value != password_value
                    )
                ):
                    continue

            submit = frame.locator(
                '[data-automation-id="createAccountSubmitButton"], '
                'button:has-text("Create Account")'
            )
            if await submit.count():
                button = submit.first
                if await button.is_visible() and await button.is_enabled():
                    overlay = frame.locator(
                        '[data-automation-id="click_filter"][aria-label="Create Account"]'
                    )
                    if await overlay.count():
                        try:
                            await overlay.first.click(timeout=10000)
                        except PlaywrightError:
                            await button.evaluate("element => element.click()")
                    else:
                        try:
                            await button.click(timeout=10000)
                        except PlaywrightError:
                            await button.evaluate("element => element.click()")
                    await page.wait_for_timeout(1500)
                    return True
        except PlaywrightError:
            continue
    return False


async def click_authentication_submit(page: Page, registration: bool = False) -> bool:
    if page.is_closed():
        return False
    script = """(registration) => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const forms = [...document.querySelectorAll('form')].filter(visible);
      for (const form of forms) {
        if (form.dataset.autoAuthSubmitted === '1') continue;
        const controls = [...form.querySelectorAll('input:not([type=hidden]):not([type=submit]):not([type=button]), textarea, select')]
          .filter(visible);
        const incomplete = controls.some(el =>
          el.required &&
          (el.disabled || el.readOnly ||
           (el.type === 'checkbox' ? !el.checked : !String(el.value || '').trim()))
        );
        if (incomplete) continue;
        const buttons = [
          ...form.querySelectorAll('button, input[type=submit], [role=button]')
        ].filter(visible).filter(el => !el.disabled);
        const text = el => (
          el.innerText || el.value || el.getAttribute('aria-label') || ''
        ).replace(/\\s+/g, ' ').trim();
        const preferred = buttons.find(el =>
          (registration
            ? /create (?:an? )?account|sign up|signup|register|submit|continue|next/i
            : /sign in|log in|submit|continue|next/i
          ).test(text(el))
        ) || buttons[0];
        if (!preferred) continue;
        form.dataset.autoAuthSubmitted = '1';
        preferred.dataset.autoAuthSubmitted = '1';
        preferred.click();
        return true;
      }
      return false;
    }"""
    try:
        submitted = await page.evaluate(script, registration)
        if submitted:
            await page.wait_for_timeout(1500)
            return True
    except PlaywrightError:
        if page.is_closed():
            return False
    try:
        submitted_forms = await page.evaluate(
            """() => [...document.querySelectorAll('form')]
              .filter(form =>
                form.dataset.autoAuthSubmitted === '1'
                && !!(form.offsetWidth || form.offsetHeight || form.getClientRects().length)
              ).length"""
        )
        if submitted_forms:
            return False
    except PlaywrightError:
        if page.is_closed():
            return False
    pattern = (
        r"\b(?:create (?:an? )?account|sign up|signup|register|submit|continue|next)\b"
        if registration
        else r"\b(?:sign in|log in|continue|next)\b"
    )
    for role in ("button", "link"):
        locator = page.get_by_role(role, name=re.compile(pattern, re.I))
        if await locator.count():
            try:
                await locator.first.click(timeout=5000)
                await page.wait_for_timeout(1500)
                return True
            except PlaywrightError:
                continue
    try:
        submit = page.locator('input[type="submit"]:visible')
        if await submit.count():
            await submit.first.click(timeout=5000)
            await page.wait_for_timeout(1500)
            return True
    except PlaywrightError:
        pass
    return False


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


async def accept_data_privacy_agreement(page: Page) -> bool:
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
      if (!/data privacy agreement|paypal privacy statement|privacy agreement/i.test(modalText)) {
        return false;
      }
      const agree = [...document.querySelectorAll(
        'button, [role="button"], a, input[type="button"], input[type="submit"]'
      )].filter(visible).find(el => /^i agree$/i.test(text(el)));
      if (agree) {
        agree.click();
        return true;
      }
      return false;
    }"""

    accepted = False
    for frame in page.frames:
        try:
            accepted = await frame.evaluate(script) or accepted
            if accepted:
                await page.wait_for_timeout(500)
        except PlaywrightError:
            if page.is_closed():
                return False
    return accepted


async def accept_location_permission_prompt(page: Page) -> bool:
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
      if (!/location|geolocation|where you are|use your location/i.test(modalText)) {
        return false;
      }
      const allow = [...document.querySelectorAll(
        'button, [role="button"], a, input[type="button"], input[type="submit"]'
      )].filter(visible).find(el => /^(allow|allow once|yes)$/i.test(text(el)));
      if (allow) {
        allow.click();
        return true;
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


async def accept_terms_checkboxes(page: Page) -> bool:
    if page.is_closed():
        return False

    script = """() => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const labelText = el => {
        const labels = [...(el.labels || [])].map(label => label.innerText || '').join(' ');
        return (
          labels || el.getAttribute('aria-label') || el.name || el.id || ''
        ).replace(/\\s+/g, ' ').trim();
      };
      const termsPattern = /terms|conditions|acknowledge|i agree|i have read|authorization/i;
      const sensitiveConsentPattern = /privacy|consent|data processing|talent network|applicant notice|opt.?in|marketing|sms/i;
      const voluntaryPattern = /disability|gender|race|ethnicity|veteran|voluntary|self-identification|prefer not/i;
      const controls = [...document.querySelectorAll('input[type="checkbox"]')]
        .filter(visible)
        .filter(el => !el.checked);
      let changed = false;
      for (const control of controls) {
        const label = labelText(control);
        if (
          termsPattern.test(label)
          && !sensitiveConsentPattern.test(label)
          && !voluntaryPattern.test(label)
        ) {
          control.click();
          changed = true;
        }
      }
      return changed;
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


async def _action_locator(page: Page, label: str):
    locator = page.get_by_role(
        "button",
        name=re.compile(re.escape(label), re.I),
    ).first
    if await locator.count() == 0:
        locator = page.get_by_role(
            "link",
            name=re.compile(re.escape(label), re.I),
        ).first
    if await locator.count() == 0:
        locator = page.get_by_text(label, exact=False).first
    return locator


async def _set_resume_file(page: Page, resume_path: str) -> bool:
    if not resume_path:
        return False
    file_inputs = page.locator('input[type="file"]')
    count = await file_inputs.count()
    for index in range(count):
        locator = file_inputs.nth(index)
        attributes = " ".join(
            filter(
                None,
                [
                    await locator.get_attribute("name"),
                    await locator.get_attribute("id"),
                    await locator.get_attribute("accept"),
                    await locator.evaluate(
                        "element => [...(element.labels || [])]"
                        ".map(label => label.innerText).join(' ')"
                    ),
                ],
            )
        )
        if re.search(r"\b(?:resume|cv|curriculum vitae|document|file)\b", attributes, re.I):
            await locator.set_input_files(resume_path)
            return True
    if count:
        await file_inputs.first.set_input_files(resume_path)
        return True
    return False


async def _click_autofill_resume(
    page: Page,
    label: str,
    resume_path: str,
) -> bool:
    locator = await _action_locator(page, label)
    if not await locator.count() or not await locator.is_visible():
        return False

    clicked = False
    if resume_path:
        try:
            async with page.expect_file_chooser(timeout=5000) as chooser_info:
                await locator.click(timeout=5000)
                clicked = True
            chooser = await chooser_info.value
            await chooser.set_files(resume_path)
            await page.wait_for_timeout(500)
            return True
        except PlaywrightTimeoutError:
            pass
        except PlaywrightError:
            pass

    if not clicked:
        try:
            await locator.click(timeout=5000)
        except PlaywrightError:
            return False
    await page.wait_for_timeout(500)
    if resume_path:
        return await _set_resume_file(page, resume_path)
    return True


async def _click_sign_in_with_email(page: Page, label: str) -> bool:
    locator = await _action_locator(page, label)
    if not await locator.count() or not await locator.is_visible():
        return False
    try:
        await locator.click(timeout=5000)
        await page.wait_for_timeout(750)
        return True
    except PlaywrightError:
        return False


async def open_application_form(
    page: Page,
    resume_path: str = "",
) -> Page:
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
    await dismiss_chatbot_widget(page)

    async def find_vision_actions() -> list[dict]:
        screenshot = await page.screenshot(full_page=True)
        return await find_page_actions_with_vision(screenshot)

    try:
        dom_action = await page.evaluate(OPEN_APPLICATION_ACTION_SCRIPT)
        body_text = await page.locator("body").inner_text(timeout=1500)
        priority_action_visible = bool(
            PRIORITY_PAGE_ACTION_PATTERN.search(body_text)
        )
        if dom_action and not priority_action_visible:
            actions = []
        else:
            actions = await asyncio.wait_for(
                find_vision_actions(),
                timeout=PAGE_ACTION_VISION_TIMEOUT_SECONDS,
            )
    except (LLMError, asyncio.TimeoutError, PlaywrightError):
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

        elif action["action"] == "autofill_resume":
            await _click_autofill_resume(
                page,
                action["label"],
                resume_path,
            )

        elif action["action"] == "sign_in_with_email":
            await _click_sign_in_with_email(page, action["label"])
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
                is_form_submit = await locator.evaluate(
                    """element => {
                        const control = element.closest(
                            'button, input, [role="button"], a'
                        ) || element;
                        return !!control.closest('form') && (
                            control.matches('button[type="submit"], input[type="submit"]')
                            || control.type === 'submit'
                        );
                    }"""
                )
                if is_form_submit:
                    continue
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

    deadline = time.monotonic() + 10
    for _ in range(3):
        if page.is_closed():
            return page
        try:
            live_page = await find_live_application_page(page)
            if live_page is not page:
                page = live_page
            live_fields = await inspect(page)
            if has_application_fields(live_fields):
                return page
            action = await page.evaluate(OPEN_APPLICATION_ACTION_SCRIPT)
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
            popup_task = page.context.wait_for_event("popup", timeout=1000)
            try:
                await button.evaluate("element => element.click()")
            except PlaywrightError:
                await button.click(timeout=5000, force=True)
            try:
                popup = await popup_task
                await popup.wait_for_load_state("domcontentloaded", timeout=30000)
                popup_fields = await wait_for_application_fields(popup, timeout_ms=5000)
                if has_application_fields(popup_fields):
                    return popup
                return await find_live_application_page(popup)
            except PlaywrightTimeoutError:
                pass
            try:
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
            except PlaywrightError:
                pass
            fields = await wait_for_application_fields(page, timeout_ms=3000)
            if has_application_fields(fields) or await has_authentication_gate(page):
                return page
            await page.wait_for_timeout(300)
        except PlaywrightError:
            continue
    return page


async def find_live_application_page(page: Page) -> Page:
    """Return the most recently opened page that contains the application flow."""
    if page.is_closed():
        return page
    for candidate in reversed(page.context.pages):
        if candidate.is_closed():
            continue
        try:
            if await has_authentication_gate(candidate):
                return candidate
            if has_application_fields(await inspect(candidate)):
                return candidate
        except PlaywrightError as error:
            if candidate.is_closed() or _is_navigation_race(error):
                continue
            raise
    return page


async def handle_live_page_actions(page: Page) -> bool:
    """Apply safe page actions while refusing form submission controls."""
    if page.is_closed():
        return False
    try:
        screenshot = await page.screenshot(full_page=True)
        visible_text = (await page.locator("body").inner_text(timeout=1500))[:12000]
        actions = await find_live_page_actions(screenshot, page.url, visible_text)
    except (LLMError, PlaywrightError):
        return False

    progressed = False
    for action in actions:
        if action.get("action") not in {"click_safe", "open_application"}:
            continue
        label = str(action.get("label") or "").strip()
        if not label:
            continue
        locator = page.get_by_role(
            "button", name=re.compile(re.escape(label), re.I)
        ).first
        if await locator.count() == 0:
            locator = page.get_by_role(
                "link", name=re.compile(re.escape(label), re.I)
            ).first
        if await locator.count() == 0:
            locator = page.get_by_text(label, exact=False).first
        try:
            if not await locator.is_visible():
                continue
            is_submit = await locator.evaluate(
                """element => {
                    const control = element.closest('button, input, [role=\"button\"], a') || element;
                    return control.matches('button[type=\"submit\"], input[type=\"submit\"]')
                        || control.type === 'submit';
                }"""
            )
            if is_submit:
                continue
            await locator.click(timeout=5000)
            progressed = True
            await page.wait_for_timeout(300)
        except PlaywrightError:
            continue
    return progressed
