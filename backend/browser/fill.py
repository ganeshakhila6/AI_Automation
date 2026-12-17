import logging
import re

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from backend.services.field_mapper import (
    LocalLLMError,
    map_fields_with_local_llm,
    map_fields_with_page_vision,
)

logger = logging.getLogger(__name__)

FIELD_SELECTOR = (
    "input:not([type=hidden]):not([type=submit]):not([type=button]):"
    "not([type=password]):not([type=checkbox]):"
    "not([type=radio]):not([type=reset]):not([type=image]):"
    "not([type=range]):not([disabled]), textarea:not([disabled]), "
    "select:not([disabled]), [role=combobox]:not([disabled]), "
    "[aria-haspopup=listbox]:not([disabled])"
)


async def _custom_dropdown_options(page: Page, locator) -> list[dict]:
    try:
        await locator.click(timeout=3000)
        await page.wait_for_timeout(150)
        options = await page.evaluate(
            """() => [...document.querySelectorAll(
                '[role="option"], [role="menuitem"], .MuiMenuItem-root'
            )].filter(el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length))
            .map(el => ({
                label:(el.innerText || el.textContent || '').replace(/\\s+/g,' ').trim(),
                value:el.getAttribute('data-value') || el.getAttribute('value') || ''
            })).filter(option => option.label)"""
        )
        await page.keyboard.press("Escape")
        return options
    except PlaywrightError as error:
        logger.warning("Could not inspect custom dropdown options: %s", error)
        return []


async def upload_resume(page: Page, resume_path: str) -> bool:
    if not resume_path:
        return False

    file_inputs = page.locator('input[type="file"]')
    for index in range(await file_inputs.count()):
        locator = file_inputs.nth(index)
        if not await locator.is_enabled():
            continue
        attributes = " ".join(
            filter(
                None,
                [
                    await locator.get_attribute("name"),
                    await locator.get_attribute("id"),
                    await locator.get_attribute("accept"),
                    await locator.evaluate(
                        "element => [...(element.labels || [])].map(label => label.innerText).join(' ')"
                    ),
                ],
            )
        )
        if re_resume_field(attributes):
            await locator.set_input_files(resume_path)
            return True

    # Some portals hide the native input; use an associated resume/CV button
    # and attach the file through the resulting file chooser.
    resume_button = page.get_by_role(
        "button",
        name=re.compile(r"(upload|attach).*(resume|cv)|(resume|cv).*(upload|attach)", re.I),
    )
    if await resume_button.count():
        try:
            async with page.expect_file_chooser(timeout=3000) as chooser_info:
                await resume_button.first.click()
            await (await chooser_info.value).set_files(resume_path)
            return True
        except PlaywrightError as error:
            logger.warning("Could not upload resume through file chooser: %s", error)
    return False


def re_resume_field(attributes: str) -> bool:
    return not attributes or bool(re.search(r"(resume|cv|curriculum vitae)", attributes, re.I))


def _normalized_option(value: str) -> str:
    return re.sub(r"\W+", " ", value or "", flags=re.UNICODE).strip().casefold()


def _format_phone(value: str, field: dict) -> str:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context")
    ).casefold()
    if "phone" not in description and "telephone" not in description and "mobile" not in description:
        if field.get("type") != "tel":
            return value

    digits = re.sub(r"\D", "", value)
    placeholder = str(field.get("placeholder") or "")
    country_code_field = re.search(r"country.*(?:code|dial)|(?:code|dial).*country", description)
    if country_code_field:
        return value

    # Strip a dialing prefix (for example +91 or 91, +44 or 44) before
    # placing the national number in a separate phone-number field.
    stripped = value.strip()
    international_match = re.match(r"^\+(\d{1,3})", stripped)
    if international_match:
        code = international_match.group(1)
        if digits.startswith(code):
            digits = digits[len(code):]
    elif stripped.startswith("00"):
        digits = re.sub(r"\D", "", stripped)
        known_codes = ("971", "972", "973", "974", "966", "965", "968",
                       "880", "977", "960", "94", "92", "91", "44", "61",
                       "49", "33", "39", "34", "81", "86", "52", "55",
                       "27", "31", "32", "90", "82", "62", "63", "64",
                       "65", "66", "60", "1")
        for code in sorted(known_codes, key=len, reverse=True):
            if digits.startswith("00" + code):
                digits = digits[2 + len(code):]
                break
    elif digits.startswith("91") and len(digits) >= 12:
        digits = digits[2:]
    elif digits.startswith("44") and len(digits) > 10:
        digits = digits[2:]
    elif len(digits) > 15:
        digits = digits[-10:]
    if len(digits) == 10:
        return digits
    if not digits:
        return value
    pattern = str(field.get("pattern") or "")
    maxlength = field.get("maxlength")
    restrict_digits = (
        bool(re.search(r"(?:\\d|0-9)[^)]*(?:\\d|0-9)[^)]*(?:\\d|0-9)", pattern))
        or bool(pattern and "{" in pattern)
    )
    if (restrict_digits or maxlength == 10) and len(digits) > 10:
        digits = digits[-10:]
    if digits and (restrict_digits or maxlength == 10):
        return digits
    return value


def _select_option_match(options: list[dict], answer: str) -> dict | None:
    answer_normalized = _normalized_option(answer)
    for candidate in options:
        if _normalized_option(candidate.get("label", "")) == answer_normalized:
            return candidate
        if candidate.get("value") and _normalized_option(candidate["value"]) == answer_normalized:
            return candidate
    answer_compact = re.sub(r"[^a-z0-9]", "", answer.casefold())
    for candidate in options:
        candidate_label = re.sub(r"[^a-z0-9]", "", str(candidate.get("label") or "").casefold())
        if answer_compact and candidate_label and (
            candidate_label in answer_compact or answer_compact in candidate_label
        ):
            return candidate
    return None


def _basic_profile_answer(field: dict, profile: dict) -> str | None:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context", "autocomplete")
    ).casefold()
    if re.search(r"\b(?:first|given|forename)\b.*\b(?:name|nombre)\b", description):
        return profile.get("first_name")
    if re.search(r"\b(?:last|family|surname)\b.*\b(?:name|nombre)\b", description):
        return profile.get("last_name")
    if re.search(r"\b(?:preferred|full|candidate|applicant|your)\b.*\bname\b", description):
        return profile.get("full_name")
    if re.search(r"\b(?:e[\s-]?mail|email address)\b", description):
        return profile.get("email")
    if re.search(r"\b(?:phone|telephone|mobile|cell|contact number)\b", description):
        return profile.get("phone")
    if re.search(r"\bcity\b", description):
        location = str(profile.get("location") or "")
        return location.split(",", 1)[0].strip() if location else None
    if re.search(r"\bcountry\b", description) and not re.search(r"(?:code|dial)", description):
        location = str(profile.get("location") or "")
        location_parts = [part.strip() for part in location.split(",") if part.strip()]
        return profile.get("country") or (location_parts[-1] if len(location_parts) >= 2 else None)
    return None


async def _fill_text_control(locator, value: str) -> bool:
    try:
        await locator.fill(value)
    except PlaywrightError:
        try:
            await locator.evaluate(
                """(element, text) => {
                    const setter = Object.getOwnPropertyDescriptor(
                        Object.getPrototypeOf(element), 'value'
                    )?.set;
                    if (setter) setter.call(element, text);
                    else element.value = text;
                    element.dispatchEvent(new Event('input', {bubbles: true}));
                    element.dispatchEvent(new Event('change', {bubbles: true}));
                }""",
                value,
            )
        except PlaywrightError:
            return False

    await locator.dispatch_event("input")
    await locator.dispatch_event("change")
    try:
        actual = (await locator.input_value()).strip()
    except PlaywrightError:
        actual = ""
    return actual == value.strip()


def _country_code_answer(field: dict, profile: dict) -> str | None:
    description = " ".join(
        str(field.get(key) or "") for key in ("label", "name", "placeholder", "context")
    ).casefold()
    if not re.search(r"(?:country.*(?:code|dial)|(?:code|dial).*(?:country|phone))", description):
        return None
    phone = str(profile.get("phone") or "")
    match = re.match(r"^\s*\+(\d{1,3})", phone)
    if match:
        dialing_code = match.group(1)
        location = str(profile.get("location") or "").casefold()
        country = str(profile.get("country") or "").casefold()
        if dialing_code == "91" and ("india" in location or "india" in country or not country):
            return "India (+91)"
        return f"+{dialing_code}"

    location = str(profile.get("location") or "").casefold()
    country = str(profile.get("country") or "").casefold()
    if "india" in location or "india" in country:
        return "India (+91)"
    return None


async def _repair_invalid_fields(page: Page, fields: list[dict], answers: dict[int, str], profile: dict):
    invalid_indexes = await page.evaluate(
        """selector => [...document.querySelectorAll(selector)].map((el,index)=>({el,index}))
          .filter(({el}) => {
            const visible=!!(el.offsetWidth||el.offsetHeight||el.getClientRects().length);
            if(!visible||el.disabled) return false;
            if(el.tagName==='SELECT') return el.required && el.selectedIndex<=0;
            return (el.required && !String(el.value||el.textContent||'').trim())
              || el.matches(':invalid');
          }).map(({index})=>index)""",
        "input:not([type=hidden]):not([type=submit]):not([type=button]):"
        "not([type=password]):not([type=checkbox]):"
        "not([type=radio]):not([type=reset]):not([type=image]):"
        "not([type=range]):not([disabled]),textarea:not([disabled]),"
        "select:not([disabled]),[role=combobox]:not([disabled]),"
        "[aria-haspopup=listbox]:not([disabled])",
    )
    locator_all = page.locator(FIELD_SELECTOR)
    for index in invalid_indexes:
        if index >= len(fields):
            continue
        field = next((item for item in fields if item["index"] == index), None)
        if not field:
            continue
        locator = locator_all.nth(index)
        description = " ".join(
            str(field.get(key) or "") for key in ("label", "name", "placeholder", "context")
        )
        if field.get("tag") == "select":
            answer = answers.get(field["index"])
            option = _select_option_match(field.get("options", []), str(answer or ""))
            if option:
                try:
                    if option.get("value"):
                        await locator.select_option(value=option["value"])
                    else:
                        await locator.select_option(label=option["label"])
                    await locator.evaluate(
                        "element => { element.dispatchEvent(new Event('input',{bubbles:true})); "
                        "element.dispatchEvent(new Event('change',{bubbles:true})); }"
                    )
                except PlaywrightError:
                    pass
        elif re.search(r"\b(?:phone|telephone|mobile)\b", description, re.I) or field.get("type") == "tel":
            phone = str(profile.get("phone") or answers.get(field["index"]) or "")
            digits = re.sub(r"\D", "", phone)
            candidates = [phone, digits]
            if digits:
                candidates.extend([f"+91{digits[-10:]}", digits[-10:]])
            for candidate in dict.fromkeys(candidates):
                if not candidate:
                    continue
                try:
                    await locator.fill(candidate)
                    await locator.dispatch_event("input")
                    await locator.dispatch_event("change")
                except PlaywrightError:
                    continue
                if not await locator.evaluate("el => el.matches(':invalid')"):
                    break


async def fill_safe(
    page: Page,
    fields: list[dict],
    resume_text: str,
    profile: dict,
    resume_path: str = "",
) -> list[dict]:
    resume_uploaded = await upload_resume(page, resume_path)
    if resume_uploaded:
        logger.info("Uploaded resume into the application resume/CV field.")

    deterministic_filled = []
    for field in fields:
        if field.get("kind") == "resume_upload":
            continue
        answer = _basic_profile_answer(field, profile)
        country_code_answer = _country_code_answer(field, profile)
        if country_code_answer:
            answer = country_code_answer
        if not isinstance(answer, str) or not answer.strip():
            continue
        locator = page.locator(FIELD_SELECTOR).nth(field["index"])
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        try:
            if field["tag"] == "select":
                option = _select_option_match(field.get("options", []), answer)
                if not option:
                    continue
                if option.get("value"):
                    await locator.select_option(value=option["value"])
                else:
                    await locator.select_option(label=option["label"])
                await locator.evaluate(
                    "element => { element.dispatchEvent(new Event('input',{bubbles:true})); "
                    "element.dispatchEvent(new Event('change',{bubbles:true})); }"
                )
            else:
                if (await locator.input_value()).strip():
                    continue
                if re.search(r"\b(?:phone|telephone|mobile)\b",
                             " ".join(str(field.get(key) or "") for key in ("label","name","placeholder")), re.I):
                    answer = _format_phone(answer, field)
                if not await _fill_text_control(locator, answer):
                    continue
            if field["tag"] != "select":
                deterministic_filled.append({"index": field["index"], "label": field["label"]})
            else:
                deterministic_filled.append({"index": field["index"], "label": field["label"]})
        except PlaywrightError as error:
            logger.warning("Could not deterministically fill field %r: %s", field["label"], error)

    for field in fields:
        if field.get("kind") == "resume_upload":
            continue
        if field.get("kind") != "custom_dropdown":
            continue
        locator = page.locator(FIELD_SELECTOR).nth(field["index"])
        if await locator.is_visible() and await locator.is_enabled():
            field["options"] = await _custom_dropdown_options(page, locator)

    try:
        screenshot = await page.screenshot(full_page=True)
        answers = await map_fields_with_page_vision(
            screenshot,
            fields,
            resume_text,
            profile,
        )
    except LocalLLMError as error:
        logger.warning("Vision mapping unavailable; continuing without it: %s", error)
        answers = {}
    try:
        text_answers = await map_fields_with_local_llm(fields, resume_text, profile)
    except LocalLLMError as error:
        logger.warning("Text/DOM mapping supplement failed: %s", error)
        text_answers = {}
    for index, value in text_answers.items():
        answers.setdefault(index, value)
    deterministic_indexes = {item["index"] for item in deterministic_filled}
    filled = deterministic_filled

    for field in fields:
        if field.get("kind") == "resume_upload":
            continue
        if field["index"] in deterministic_indexes:
            continue
        answer = answers.get(field["index"])
        country_code_answer = _country_code_answer(field, profile)
        if country_code_answer:
            answer = country_code_answer
        if answer is None:
            continue
        if field.get("type") == "tel" or re.search(
            r"\b(?:phone|telephone|mobile)\b",
            " ".join(str(field.get(key) or "") for key in ("label", "name", "placeholder")),
            re.I,
        ):
            answer = _format_phone(answer, field)

        locator = page.locator(FIELD_SELECTOR).nth(field["index"])
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        if field.get("kind") != "custom_dropdown" and (await locator.input_value()).strip():
            continue
        if field.get("kind") == "custom_dropdown":
            options = field.get("options", [])
            option = _select_option_match(options, answer)
            if option is None:
                continue
            try:
                await locator.click(timeout=3000)
                option_locator = page.locator(
                    '[role="option"], [role="menuitem"], .MuiMenuItem-root'
                ).filter(has_text=option["label"])
                if await option_locator.count():
                    await option_locator.first.click(timeout=3000)
                else:
                    continue
            except PlaywrightError as error:
                logger.warning("Could not fill dropdown field %r: %s", field["label"], error)
                continue
        elif field["tag"] == "select":
            options = field.get("options", [])
            option = _select_option_match(options, answer)
            if option is None:
                continue
            try:
                selected = False
                if option.get("value"):
                    try:
                        await locator.select_option(value=option["value"])
                        selected = True
                    except PlaywrightError:
                        pass
                if not selected:
                    await locator.select_option(label=option["label"])
                await locator.evaluate(
                    "element => { element.dispatchEvent(new Event('input', {bubbles:true})); "
                    "element.dispatchEvent(new Event('change', {bubbles:true})); }"
                )
            except PlaywrightError as error:
                logger.warning("Could not fill select field %r: %s", field["label"], error)
                continue
        else:
            try:
                if not await _fill_text_control(locator, answer):
                    continue
            except PlaywrightError as error:
                logger.warning("Could not fill field %r: %s", field["label"], error)
                continue

        filled.append({"index": field["index"], "label": field["label"]})

    await _repair_invalid_fields(page, fields, answers, profile)
    return filled


async def page_is_valid(page: Page) -> tuple[bool, list[str]]:
    invalid = await page.evaluate(
        """() => [...document.querySelectorAll(
          'input:not([type=hidden]):not([type=submit]):not([type=button]):not([disabled]),'
          + 'textarea:not([disabled]),select:not([disabled]),[role="combobox"]:not([disabled])'
        )].filter(el => {
          const visible = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
          const requiredEmpty = el.required && (
            el.tagName === 'SELECT' ? el.selectedIndex <= 0 : !String(el.value || '').trim()
          );
          const roleRequiredEmpty = el.getAttribute('aria-required') === 'true'
            && !String(el.value || el.textContent || '').trim();
          return visible && (requiredEmpty || roleRequiredEmpty || el.matches(':invalid'));
        }).map(el => (el.labels?.[0]?.innerText || el.getAttribute('aria-label')
          || el.name || el.id || el.placeholder || 'Unnamed field').replace(/\\s+/g,' ').trim())"""
    )
    return not invalid, invalid


async def advance_if_page_valid(page: Page) -> bool:
    valid, invalid = await page_is_valid(page)
    if not valid:
        logger.info("Page validation blocked Next/Continue: %s", invalid)
        return False

    next_button = page.get_by_role(
        "button",
        name=re.compile(r"^(next|continue|save and continue|save & continue)$", re.I),
    )
    if await next_button.count():
        await next_button.first.click(timeout=5000)
        await page.wait_for_timeout(500)
        return True
    return False
