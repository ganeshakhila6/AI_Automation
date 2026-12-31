import asyncio
import re
import time
from urllib.parse import urljoin, urlparse

from fastapi import HTTPException
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from backend.utils.url_validation import validate_job_url
from backend.services.field_mapper import (
    OpenAIError,
    find_page_actions_with_openai_vision,
)
from backend.services.browser_controller import run_open_application_controller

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
    return await page.locator(selector).evaluate_all(
        "els => els.map((e,i) => ({"
        "index:i, tag:e.tagName.toLowerCase(), type:e.type||'', "
        "name:e.name||'', id:e.id||'', placeholder:e.placeholder||'', "
        "pattern:e.getAttribute('pattern')||'', maxlength:e.maxLength>0?e.maxLength:null, "
        "autocomplete:e.getAttribute('autocomplete')||'', "
        "context:(() => {const ids=(e.getAttribute('aria-describedby')||'').split(/\\s+/);"
        "const described=ids.map(id=>document.getElementById(id)?.innerText||'').filter(Boolean);"
        "const legend=e.closest('fieldset')?.querySelector('legend')?.innerText||'';"
        "const row=e.closest('.row,[class*=\"form-group\" i],[class*=\"field\" i]');"
        "const rowText=row?.innerText||'';"
        "let node=e;let ancestorLabel='';"
        "for(let depth=0;node&&node.tagName!=='FORM'&&depth<8;depth++,node=node.parentElement){"
        "const label=node.matches('label') ? node : node.querySelector('label');"
        "const labelText=label?.innerText||'';"
        "if(labelText.trim()){ancestorLabel=labelText.trim();break;}"
        "}"
        "return [legend,...described,rowText,ancestorLabel].join(' ').trim().slice(0,500);})(), "
        "label:(() => {let text='';if(e.labels?.[0]){const clone=e.labels[0].cloneNode(true);"
        "clone.querySelectorAll('input,textarea,select').forEach(c=>c.remove());"
        "text=clone.innerText||'';}const labelledBy=(e.getAttribute('aria-labelledby')||'')"
        ".split(/\\s+/).map(id=>document.getElementById(id)?.innerText||'').filter(Boolean).join(' ');"
        "let node=e;let ancestorLabel='';"
        "for(let depth=0;node&&node.tagName!=='FORM'&&depth<8;depth++,node=node.parentElement){"
        "const label=node.matches('label') ? node : node.querySelector('label');"
        "const labelText=label?.innerText||'';"
        "if(labelText.trim()){ancestorLabel=labelText.trim();break;}"
        "}"
        "return (text||labelledBy||e.getAttribute('aria-label')||"
        "ancestorLabel||"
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


async def expand_profile_sections(page: Page, profile: dict) -> bool:
    requested = []
    for key in ("experience", "education"):
        value = profile.get(key)
        if isinstance(value, str):
            has_value = bool(value.strip())
        elif isinstance(value, list):
            has_value = any(str(item).strip() for item in value)
        else:
            has_value = bool(value)
        if has_value:
            requested.append(key)
    if page.is_closed() or not requested:
        return False

    controls = page.locator(
        'button:not([disabled]), [role="button"]:not([aria-disabled="true"])'
    )
    expanded = False
    for category in requested:
        try:
            candidate = await controls.evaluate_all(
                """(elements, targetCategory) => {
                  const visible = el => !!(
                    el.offsetWidth || el.offsetHeight || el.getClientRects().length
                  );
                  const categoryPattern = {
                    experience: /\\b(?:experience|employment|work history|job history)\\b/i,
                    education: /\\b(?:education|academic|qualification|degree)\\b/i
                  }[targetCategory];
                  const categoryIn = value => categoryPattern.test(value || '');
                  return elements.map((el, index) => {
                    const label = [
                      el.getAttribute('aria-label'),
                      el.getAttribute('title'),
                      el.innerText,
                      el.textContent
                    ].filter(Boolean).join(' ').replace(/\\s+/g, ' ').trim();
                    if (
                      !visible(el)
                      || !(/\\badd\\b/i.test(label) || /^[+＋]$/.test(label))
                      || el.matches('button[type="submit"]')
                      || (el.closest('form') && el.matches('button:not([type])'))
                    ) return null;

                    let section = null;
                    let node = el.parentElement;
                    for (let depth = 0; node && depth < 8; depth++, node = node.parentElement) {
                      const marker = [
                        node.id,
                        typeof node.className === 'string' ? node.className : ''
                      ].join(' ');
                      const text = (node.innerText || '').replace(/\\s+/g, ' ').trim();
                      if (
                        categoryIn(marker)
                        || node.matches('fieldset, section, [role="group"]')
                        || (categoryIn(text) && (/\\badd\\b/i.test(label) || /^[+＋]$/.test(label)))
                      ) {
                        section = node;
                        if (categoryIn(marker) || categoryIn(text)) break;
                      }
                    }
                    if (!section) return null;
                    const sectionText = [
                      section.id,
                      typeof section.className === 'string' ? section.className : '',
                      section.innerText || ''
                    ].join(' ');
                    if (!categoryIn(sectionText)) return null;
                    const hasFields = [...section.querySelectorAll(
                      'input:not([type="hidden"]):not([type="button"]):not([type="submit"]), textarea, select, [role="combobox"]'
                    )].some(visible);
                    return !hasFields ? {index, category: targetCategory} : null;
                  }).find(Boolean);
                }""",
                category,
            )
            if not candidate:
                continue
            await controls.nth(candidate["index"]).click(timeout=5000)
            await page.wait_for_timeout(250)
            expanded = True
        except PlaywrightError:
            if page.is_closed():
                return expanded
            raise
    return expanded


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
      const consentContainer = el => {
        let node = el;
        while (node) {
          const marker = `${node.id || ''} ${node.className || ''}`;
          if (/cookie|consent|gdpr|privacy/i.test(marker)) return true;
          node = node.parentElement;
        }
        return false;
      };
      const action = /^(?:accept|reject|allow)(?:\\s+all)?(?:\\s+cookies)?$|^i\\s+agree$|^agree$|^got\\s+it$/i;
      return [...document.querySelectorAll(
        'button, [role="button"], a, input[type="button"], input[type="submit"]'
      )].filter(visible).some(el => {
        const text = [
          el.getAttribute('aria-label'),
          el.innerText,
          el.value
        ].filter(Boolean).join(' ').replace(/\\s+/g, ' ').trim();
        return action.test(text) && (
          consentContainer(el)
          || /cookies?|consent|privacy|agree/i.test(text)
        );
      });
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
        /^allow\\s+(?:all\\s+)?cookies$/i,
        /^accept$/i,
        /^allow$/i,
        /^allow\\s+all$/i,
        /^i\\s+accept(?:\\s+all)?$/i,
        /^accept\\s+(?:and\\s+)?continue$/i,
        /^allow\\s+(?:and\\s+)?continue$/i,
        /^accept\\s+(?:required\\s+)?cookies$/i,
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
    if accepted:
        return True

    for frame in page.frames:
        try:
            controls = frame.locator(
                'button, [role="button"], a, input[type="button"], input[type="submit"]'
            )
            for index in range(await controls.count()):
                locator = controls.nth(index)
                try:
                    if not await locator.is_visible():
                        continue
                    text = (
                        await locator.inner_text(timeout=1000)
                        or await locator.get_attribute("aria-label")
                        or await locator.get_attribute("value")
                        or ""
                    )
                except PlaywrightError:
                    continue
                if re.search(
                    r"\b(?:accept|allow)\s+(?:all\s+)?cookies?\b|"
                    r"\b(?:accept|allow)\s+(?:and\s+)?continue\b|"
                    r"^(?:accept|allow|agree|i\s+agree)$",
                    text,
                    re.I,
                ):
                    try:
                        await locator.click(timeout=3000)
                        await page.wait_for_timeout(300)
                        return True
                    except PlaywrightError:
                        continue
        except PlaywrightError:
            if page.is_closed():
                return False
    return accepted


async def has_navigation_error(page: Page) -> bool:
    if page.is_closed():
        return False
    if page.url.startswith(("chrome-error://", "edge-error://")):
        return True
    try:
        body_text = await page.locator("body").inner_text(timeout=1500)
    except PlaywrightError:
        return False
    return bool(re.search(
        r"\b(?:this site (?:can't|cannot) be reached|"
        r"dns_probe_finished_nxdomain|err_name_not_resolved|"
        r"server dns address could not be found)\b",
        body_text,
        re.I,
    ))


async def has_automation_challenge(page: Page) -> bool:
    if page.is_closed():
        return False
    try:
        body_text = await page.locator("body").inner_text(timeout=1500)
    except PlaywrightError:
        return False
    return bool(re.search(
        r"\b(?:performing security verification|verify you are human|"
        r"checking your browser|security challenge|cloudflare|"
        r"enable javascript and cookies to continue)\b",
        body_text,
        re.I,
    ))


async def has_captcha_challenge(page: Page) -> bool:
    if page.is_closed():
        return False
    try:
        if await page.locator(
            'iframe[src*="recaptcha" i], iframe[src*="captcha" i], '
            '[data-sitekey], .g-recaptcha, .h-captcha'
        ).count():
            return True
        body_text = await page.locator("body").inner_text(timeout=1500)
    except PlaywrightError:
        return False
    return bool(re.search(
        r"\b(?:captcha|recaptcha|human verification|verify that you are human)\b",
        body_text,
        re.I,
    ))


async def has_unavailable_job_message(page: Page) -> bool:
    if page.is_closed():
        return False
    try:
        body_text = await page.locator("body").inner_text(timeout=1500)
    except PlaywrightError:
        return False
    return bool(re.search(
        r"\b(?:job (?:you are trying to apply for )?has been filled|"
        r"job (?:that you were looking for )?(?:does not exist|is no longer open|is no longer available)|"
        r"job that you were looking for (?:either )?does not exist or is no longer open|"
        r"this job is (?:no longer available|not available)|"
        r"requisition (?:does not exist|is no longer available))\b",
        body_text,
        re.I,
    ))


async def dismiss_chatbot_overlay(page: Page) -> bool:
    if page.is_closed():
        return False
    script = """() => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const text = el => (
        el.innerText || el.getAttribute('aria-label') || el.textContent || ''
      ).replace(/\\s+/g, ' ').trim();
      const containers = [...document.querySelectorAll(
        'iframe[id*="chatbot" i], iframe[class*="chatbot" i], '
        + 'iframe[id*="chat" i], iframe[class*="chat" i], '
        + 'iframe[id*="intercom" i], iframe[class*="intercom" i], '
        + 'iframe[id*="drift" i], iframe[class*="drift" i], '
        + 'iframe[id*="zendesk" i], iframe[class*="zendesk" i], '
        + 'iframe[id*="tawk" i], iframe[class*="tawk" i], '
        + '[id*="chatbot" i], [class*="chatbot" i], '
        + '[id*="livechat" i], [class*="livechat" i], '
        + '[id*="intercom" i], [class*="intercom" i], '
        + '[id*="drift" i], [class*="drift" i], '
        + '[id*="zendesk" i], [class*="zendesk" i], '
        + '[id*="tawk" i], [class*="tawk" i], '
        + '[id*="phenomChatbotWrapper" i]'
      )].filter(visible);
      let changed = false;
      for (const container of containers) {
        const close = [...container.querySelectorAll(
          'button, [role="button"], a'
        )].filter(visible).find(el =>
          /^(?:x|×|close|cancel|dismiss|hide)$/i.test(text(el))
          || /close|cancel|dismiss/i.test(el.getAttribute('aria-label') || '')
        );
        if (close) {
          close.click();
          changed = true;
        } else {
          container.style.display = 'none';
          changed = true;
        }
      }
      return changed;
    }"""
    dismissed = False
    for frame in page.frames:
        try:
            dismissed = await frame.evaluate(script) or dismissed
        except PlaywrightError:
            if page.is_closed():
                return False
    return dismissed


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
                current_value = (await locator.input_value()).strip()
                if current_value == email:
                    return True
                await locator.fill(email)
                await locator.dispatch_event("input")
                await locator.dispatch_event("change")
                await locator.dispatch_event("blur")
                await page.wait_for_timeout(100)
                return (await locator.input_value()).strip() == email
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
) -> tuple[bool, bool]:
    if page.is_closed() or not email or not password:
        return False, False
    filled_email = await fill_login_email(page, email)
    filled_password = False
    password_inputs = page.locator(
        'input[type="password"]:visible'
    )
    count = await password_inputs.count()
    for index in range(count):
        locator = password_inputs.nth(index)
        try:
            await locator.fill(password)
            await locator.dispatch_event("input")
            await locator.dispatch_event("change")
            filled_password = True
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

    script = """(fullName) => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const inputs = [...document.querySelectorAll(
        'input:not([type=hidden]):not([type=checkbox]):not([type=radio]), textarea'
      )].filter(visible);
      const text = el => [
        el.name, el.id, el.placeholder, el.getAttribute('aria-label'), el.autocomplete,
        [...(el.labels || [])].map(label => label.innerText).join(' ')
      ].filter(Boolean).join(' ').toLowerCase();
      return inputs.map((el, index) => ({
        index,
        type: (el.type || '').toLowerCase(),
        attrs: text(el)
      }));
    }"""
    try:
        observations = await page.evaluate(script, full_name)
    except PlaywrightError:
        observations = []

    inputs = page.locator(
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
                filled_password = True
            elif (
                input_type in {"text", "email"}
                and re.search(r"(?:full|first|given|name)", attrs, re.I)
                and full_name
            ):
                await locator.fill(full_name)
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

    return filled_email, filled_name or filled_password, consented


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
        r"(?:email|username|user id|password)(?:\s+or\s+(?:email|username|password))*"
        r"(?:\s+may\s+be)?\s+incorrect|"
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


async def has_account_exists_message(page: Page) -> bool:
    if page.is_closed():
        return False
    try:
        text = await page.locator("body").inner_text(timeout=1500)
    except PlaywrightError:
        return False
    return bool(re.search(
        r"\b(?:account|user|email).*(?:already (?:exists|registered)|"
        r"(?:exists|registered) already)|"
        r"(?:already (?:exists|registered)|already have an account)",
        text,
        re.I,
    ))


async def click_forgot_password_action(page: Page) -> bool:
    if page.is_closed():
        return False
    pattern = re.compile(
        r"\b(?:forgot (?:your )?password|reset password|password reset|"
        r"trouble signing in)\b",
        re.I,
    )
    for role in ("link", "button"):
        locator = page.get_by_role(role, name=pattern)
        if await locator.count():
            try:
                await locator.first.click(timeout=5000)
                await page.wait_for_timeout(1000)
                return True
            except PlaywrightError:
                continue
    locator = page.locator("a, button").filter(has_text=pattern)
    if await locator.count():
        try:
            await locator.first.click(timeout=5000)
            await page.wait_for_timeout(1000)
            return True
        except PlaywrightError:
            pass
    return False


async def fill_password_recovery_email(page: Page, email: str) -> bool:
    if page.is_closed() or not email:
        return False
    inputs = page.locator(
        'input[type="email"]:visible, input[autocomplete="email"]:visible, '
        'input[autocomplete="username"]:visible'
    )
    for index in range(await inputs.count()):
        locator = inputs.nth(index)
        try:
            await locator.fill(email)
            await locator.dispatch_event("input")
            await locator.dispatch_event("change")
            await locator.dispatch_event("blur")
            if (await locator.input_value()).strip() == email:
                return True
        except PlaywrightError:
            continue
    return False


async def submit_password_recovery(page: Page) -> bool:
    if page.is_closed():
        return False
    pattern = re.compile(
        r"\b(?:send (?:a )?(?:verification |reset )?(?:code|link)|"
        r"send code|continue|next|reset password|recover password|submit)\b",
        re.I,
    )
    for role in ("button", "link"):
        locator = page.get_by_role(role, name=pattern)
        for index in range(await locator.count()):
            candidate = locator.nth(index)
            try:
                if await candidate.is_visible() and await candidate.is_enabled():
                    await candidate.click(timeout=5000)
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


async def click_account_creation_action(page: Page) -> bool:
    if page.is_closed():
        return False
    pattern = re.compile(
        r"\b(?:create (?:an? )?account|sign up|signup|register|join (?:now|free)|"
        r"new (?:user|account)|i don.t have an account|start application)\b",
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
    text_locator = page.locator(
        'a, button, [role="button"]'
    ).filter(has_text=re.compile(pattern))
    if await text_locator.count():
        try:
            await text_locator.first.click(timeout=5000)
            await page.wait_for_timeout(1000)
            return True
        except PlaywrightError:
            pass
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
      if (!/data privacy agreement|paypal privacy statement|privacy agreement|privacy policy|privacy notice|terms (?:and|&) (?:conditions|privacy)|consent/i.test(modalText)) {
        return false;
      }
      const agree = [...document.querySelectorAll(
        'button, [role="button"], a, input[type="button"], input[type="submit"]'
      )].filter(visible).find(el => /^(?:i\\s+)?(?:agree|accept)(?:\\s+(?:all|continue))?$/i.test(text(el)));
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
      const sensitiveConsentPattern = /privacy|consent|data processing|talent network|applicant notice|opt.?in|marketing|sms|cookies/i;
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


async def _scroll_to_bottom(page: Page) -> None:
    try:
        await page.evaluate(
            """async () => {
              const initialHeight = document.documentElement.scrollHeight;
              window.scrollTo(0, document.documentElement.scrollHeight);
              await new Promise(resolve => setTimeout(resolve, 500));
              if (document.documentElement.scrollHeight > initialHeight) {
                window.scrollTo(0, document.documentElement.scrollHeight);
                await new Promise(resolve => setTimeout(resolve, 300));
              }
            }"""
        )
    except PlaywrightError:
        pass


async def open_application_form(
    page: Page,
    resume_path: str = "",
    profile: dict | None = None,
    resume_text: str = "",
) -> Page:
    if await has_navigation_error(page):
        raise RuntimeError(
            "The job URL host could not be resolved. Check the URL and DNS."
        )
    if await has_automation_challenge(page):
        return page
    try:
        for _ in range(2):
            body_text = (await page.locator("body").inner_text(timeout=1500)).strip()
            if re.search(r"\b0\s+jobs?\b", body_text, re.I):
                return page
            await page.wait_for_timeout(250)
    except PlaywrightError:
        pass

    apply_dropdown = page.locator(
        'button[data-toggle="dropdown"][aria-haspopup="true"]'
    ).filter(has_text=re.compile(r"^apply now$", re.I))
    if await apply_dropdown.count():
        try:
            await apply_dropdown.first.click(timeout=5000)
            await page.wait_for_timeout(500)
            option = page.get_by_role(
                "menuitem",
                name=re.compile(r"apply now|apply manually|start application", re.I),
            )
            if await option.count():
                href = await option.first.get_attribute("href")
                if href and href.startswith(("http://", "https://")):
                    target_url = validate_job_url(href)
                    await page.goto(
                        target_url,
                        wait_until="domcontentloaded",
                        timeout=30000,
                    )
                    await page.wait_for_timeout(500)
                else:
                    await option.first.click(timeout=5000)
                    await page.wait_for_timeout(1000)
        except PlaywrightError:
            pass
    await accept_cookie_consent(page)
    await dismiss_chatbot_overlay(page)
    if profile is not None:
        controller_result = await run_open_application_controller(
            page,
            resume_path,
            profile,
            resume_text,
            max_steps=3,
        )
        page = controller_result.page
        await accept_cookie_consent(page)
        await dismiss_chatbot_overlay(page)
        if controller_result.status not in {
            "controller_unavailable",
            "max_steps_reached",
        }:
            return page

    try:
        if has_application_fields(await inspect(page)):
            return page
    except PlaywrightError:
        if page.is_closed():
            return page

    async def find_vision_actions() -> list[dict]:
        await _scroll_to_bottom(page)
        screenshot = await page.screenshot(full_page=True)
        return await find_page_actions_with_openai_vision(screenshot)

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
    except (OpenAIError, asyncio.TimeoutError, PlaywrightError):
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
    await dismiss_chatbot_overlay(page)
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
            if has_application_fields(await inspect(page)):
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
            href = await button.get_attribute("href")
            if href and urlparse(href).scheme in {"http", "https"}:
                target_url = validate_job_url(urljoin(page.url, href))
                await page.goto(
                    target_url,
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                await page.wait_for_timeout(500)
                continue

            popup_task = page.context.wait_for_event("popup", timeout=1000)
            try:
                await button.click(timeout=5000)
            except PlaywrightError:
                await button.evaluate("element => element.click()")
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
            if await page.evaluate("location.hostname.endsWith('myworkdayjobs.com')"):
                try:
                    await page.wait_for_function(
                        """() => {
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
            else:
                fields = await wait_for_application_fields(page, timeout_ms=3000)
                if has_application_fields(fields):
                    return page
            await page.wait_for_timeout(300)
        except PlaywrightError:
            continue
    return page
