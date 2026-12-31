import logging
import re
import asyncio
import json

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from backend.services.field_mapper import (
    OpenAIError,
    _direct_profile_value,
    _is_calendar_year_experience_value,
    map_fields_with_openai,
    map_fields_with_openai_vision,
)
from backend.browser.form_inspector import (
    accept_terms_checkboxes,
    expand_profile_sections,
    inspect,
)

logger = logging.getLogger(__name__)

FIELD_SELECTOR = (
    "input:not([type=hidden]):not([type=submit]):not([type=button]):"
    "not([type=password]):not([type=checkbox]):"
    "not([type=radio]):not([type=reset]):not([type=image]):"
    "not([type=range]):not([disabled]), textarea:not([disabled]), "
    "input[type=file]:not([disabled]), "
    "select:not([disabled]), [role=combobox]:not([disabled]), "
    "[aria-haspopup=listbox]:not([disabled])"
)


def _field_locator(page: Page, field: dict):
    field_id = str(field.get("id") or "")
    field_name = str(field.get("name") or "")
    if field_id:
        return page.locator(f"[id={json.dumps(field_id)}]").first
    if field_name:
        return page.locator(f"[name={json.dumps(field_name)}]").first
    return page.locator(FIELD_SELECTOR).nth(field["index"])


def _field_text(field: dict) -> str:
    return " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context", "autocomplete")
    ).casefold()


def _is_referral_field(field: dict) -> bool:
    return bool(re.search(r"\breferr(?:al|ed|er)\b", _field_text(field)))


def _is_linkedin_field(field: dict) -> bool:
    return bool(re.search(r"\blinkedin\b", _field_text(field)))


def _is_country_code_field(field: dict) -> bool:
    direct = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "autocomplete")
    )
    direct = re.sub(r"([a-z])([A-Z])", r"\1 \2", direct)
    direct = re.sub(r"[_-]+", " ", direct).casefold()
    pattern = re.compile(
        r"\bcountry\b.*\b(?:code|dial(?:ing|ling)?)\b|"
        r"\b(?:code|dial(?:ing|ling)?)\b.*\b(?:country|phone)\b"
    )
    if pattern.search(direct):
        return True
    if re.search(r"\b(?:phone|telephone|mobile|cell)\b", direct):
        return False
    context = re.sub(
        r"([a-z])([A-Z])",
        r"\1 \2",
        str(field.get("context") or ""),
    )
    context = re.sub(r"[_-]+", " ", context).casefold()
    return bool(pattern.search(context))


async def _safe_input_value(locator) -> str:
    try:
        tag_name = await locator.evaluate("element => element.tagName.toLowerCase()")
        if tag_name not in {"input", "textarea", "select"}:
            return ""
        return (await locator.input_value()).strip()
    except PlaywrightError:
        return ""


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

    for frame in page.frames:
        file_inputs = frame.locator('input[type="file"]')
        for index in range(await file_inputs.count()):
            locator = file_inputs.nth(index)
            input_name = (await locator.get_attribute("name") or "").casefold()
            input_id = (await locator.get_attribute("id") or "").casefold()
            if "_systemfield_resume" in input_name or "_systemfield_resume" in input_id:
                await locator.set_input_files(resume_path)
                try:
                    from backend.browser.form_inspector import accept_data_privacy_agreement
                    await accept_data_privacy_agreement(page)
                except ImportError:
                    pass
                return True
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
                try:
                    from backend.browser.form_inspector import accept_data_privacy_agreement
                    await accept_data_privacy_agreement(page)
                except ImportError:
                    pass
                return True

    resume_browse = page.get_by_role("button", name=re.compile(r"^browse$", re.I))
    if await resume_browse.count():
        for index in range(await resume_browse.count()):
            locator = resume_browse.nth(index)
            try:
                if not await locator.is_visible():
                    continue
                async with page.expect_file_chooser(timeout=3000) as chooser_info:
                    await locator.click()
                await (await chooser_info.value).set_files(resume_path)
                await page.wait_for_timeout(500)
                return True
            except PlaywrightError:
                continue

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


def _profile_answer_for_group(profile: dict, group_context: str) -> str | None:
    context_terms = {
        term
        for term in re.findall(r"[a-z0-9]+", group_context.casefold())
        if len(term) > 2
    }
    ignored_keys = {
        "full_name", "first_name", "last_name", "email", "phone",
        "location", "state", "region", "province", "country",
        "skills", "experience", "education", "projects", "certifications",
        "linkedin_url", "github_url", "portfolio_url", "website_url",
        "supporting_document", "supporting_document_text",
    }
    candidates = []
    for key, value in profile.items():
        if key in ignored_keys or not isinstance(value, str) or not value.strip():
            continue
        key_terms = {
            term
            for term in re.findall(r"[a-z0-9]+", key.casefold())
            if len(term) > 2
        }
        overlap = len(context_terms & key_terms)
        if overlap:
            candidates.append((overlap / max(1, len(key_terms)), overlap, value.strip()))
    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][2]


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
    if _is_country_code_field(field):
        return value

    # Strip a dialing prefix (for example +91 or 91, +44 or 44) before
    # placing the national number in a separate phone-number field.
    stripped = value.strip()
    if stripped.startswith("+91") and len(digits) >= 12:
        digits = digits[2:]
    else:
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
    voluntary_aliases = {
        "no disability": ("i don't wish to answer", "no i don't have a disability"),
        "no": ("no", "no i don't have a disability"),
        "female": ("female", "woman"),
        "male": ("male", "man"),
    }
    answer_aliases = {
        "andhra pradesh": ("andhra pradesh", "ap"),
        "arunachal pradesh": ("arunachal pradesh", "ar"),
        "jammu and kashmir": ("jammu and kashmir", "jammu kashmir", "jk"),
        "odisha": ("odisha", "orissa"),
        "orissa": ("orissa", "odisha"),
        "puducherry": ("puducherry", "pondicherry"),
        "pondicherry": ("pondicherry", "puducherry"),
        "uttar pradesh": ("uttar pradesh", "up"),
    }
    answer_aliases_for_value = answer_aliases.get(answer_normalized, (answer_normalized,))
    answer_aliases_for_value = answer_aliases.get(answer_normalized, (answer_normalized,))
    for candidate in options:
        candidate_label = _normalized_option(candidate.get("label", ""))
        candidate_value = _normalized_option(candidate.get("value", ""))
        if candidate_label in answer_aliases_for_value or candidate_value in answer_aliases_for_value:
            return candidate
    answer_compact = re.sub(r"[^a-z0-9]", "", answer.casefold())
    for candidate in options:
        candidate_label = re.sub(r"[^a-z0-9]", "", str(candidate.get("label") or "").casefold())
        if answer_compact and candidate_label and (
            candidate_label in answer_compact or answer_compact in candidate_label
        ):
            return candidate
    return None


async def _select_native_option_reliably(
    locator,
    option: dict,
    page: Page,
) -> bool:
    for _ in range(3):
        try:
            if not await locator.is_visible() or not await locator.is_enabled():
                await page.wait_for_timeout(500)
                continue
            if option.get("value"):
                await locator.select_option(value=option["value"])
            else:
                await locator.select_option(label=option["label"])
            await locator.evaluate(
                "element => { "
                "element.dispatchEvent(new Event('input',{bubbles:true,composed:true})); "
                "element.dispatchEvent(new Event('change',{bubbles:true,composed:true})); "
                "}"
            )
            await page.wait_for_timeout(500)
            selected_value = await locator.input_value()
            if not option.get("value") or selected_value == option["value"]:
                return True
        except PlaywrightError:
            await page.wait_for_timeout(500)
    return False


async def _fill_verified_radio_answers(page: Page, profile: dict) -> list[dict]:
    filled = []
    radios = page.locator('input[type="radio"]')
    count = await radios.count()
    for index in range(count):
        locator = radios.nth(index)
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        try:
            label = await locator.evaluate(
                """element => {
                    const texts = [];
                    if (element.labels) {
                        texts.push(...[...(element.labels)].map(label => label.innerText || ''));
                    }
                    texts.push(element.getAttribute('aria-label') || '');
                    return texts.join(' ').replace(/\\s+/g, ' ').trim();
                }"""
            )
        except PlaywrightError:
            continue

        group_context = await locator.evaluate(
            """element => {
                const container = element.closest('[class*="row"]')
                    || element.closest('fieldset')
                    || element.parentElement;
                return (container?.innerText || '').replace(/\\s+/g, ' ').trim();
            }"""
        )
        option_description = label.casefold()
        description = f"{group_context} {option_description}".casefold()
        answer = None
        disability = profile.get("disability")
        gender = profile.get("gender")
        veteran = profile.get("veteran_status")
        previous_employee = profile.get("previous_employee")
        notice_period = profile.get("notice_period_days") or profile.get("notice_period")
        supporting_answer = _profile_answer_for_group(profile, group_context)

        if re.search(r"\bnotice period\b", description) and isinstance(notice_period, str):
            normalized_notice = notice_period.strip().casefold()
            if re.search(r"\b(?:0|immediate|immediately)\b", normalized_notice):
                answer = "can join immediately"
            else:
                answer = normalized_notice
        elif re.search(r"\bdisability\b", description):
            if isinstance(disability, str):
                normalized = disability.strip().casefold()
                if normalized == "no":
                    answer = "no i don't have a disability"
                elif normalized == "yes":
                    answer = "yes i have a disability"
                elif "wish" in normalized:
                    answer = "i don't wish to answer"
        elif re.search(r"\blegally authorized to work\b", description):
            work_authorization = str(profile.get("work_authorization") or "").casefold()
            if not work_authorization:
                continue
            answer = "yes" if re.search(r"\b(?:yes|eligible|authorized|citizen)\b", work_authorization) else "no"
        elif re.search(r"\bvisa sponsorship\b", description):
            visa_sponsorship = str(profile.get("visa_sponsorship") or "").casefold()
            if not visa_sponsorship:
                continue
            answer = "no" if re.search(r"\b(?:no|not required|none)\b", visa_sponsorship) else "yes"
        elif re.search(r"\b(?:gender|sex)\b", description):
            if isinstance(gender, str):
                answer = gender.strip().casefold()
        elif re.search(r"\bveteran\b", description):
            if isinstance(veteran, str):
                answer = veteran.strip().casefold()
        elif re.search(r"\b(?:previous|former)\b.*\b(?:employee|worked)\b", description):
            if isinstance(previous_employee, str):
                answer = previous_employee.strip().casefold()
        elif supporting_answer:
            answer = supporting_answer

        if not answer:
            continue
        normalized_answer = _normalized_option(answer)
        normalized_option = _normalized_option(option_description)
        if (
            normalized_answer not in normalized_option
            and not all(
                term in normalized_option
                for term in re.findall(r"[a-z0-9]+", normalized_answer)
                if len(term) > 2
            )
        ):
            continue
        try:
            await locator.check()
            await locator.dispatch_event("input")
            await locator.dispatch_event("change")
            filled.append({"index": -1 - index, "label": label})
        except PlaywrightError:
            continue

    custom_controls = page.locator(
        '[role="radio"], [role="option"], [role="button"], button'
    )
    custom_count = await custom_controls.count()
    for index in range(custom_count):
        locator = custom_controls.nth(index)
        try:
            if not await locator.is_visible() or not await locator.is_enabled():
                continue
            text = (await locator.inner_text(timeout=1500)).strip()
            context = await locator.evaluate(
                """element => {
                    const container = element.closest('[role="radiogroup"]')
                        || element.closest('fieldset')
                        || element.closest('[class*="row"]')
                        || element.parentElement;
                    return (container?.innerText || '').replace(/\\s+/g, ' ').trim();
                }"""
            )
        except PlaywrightError:
            continue
        description = f"{context} {text}".casefold()
        expected = None
        if re.search(r"\blegally authorized to work\b", description):
            value = str(profile.get("work_authorization") or "").casefold()
            if not value:
                continue
            expected = "yes" if re.search(r"\b(?:yes|eligible|authorized|citizen)\b", value) else "no"
        elif re.search(r"\bvisa sponsorship\b", description):
            value = str(profile.get("visa_sponsorship") or "").casefold()
            if not value:
                continue
            expected = "no" if re.search(r"\b(?:no|not required|none)\b", value) else "yes"
        if not expected or _normalized_option(text) != expected:
            continue
        try:
            await locator.click(timeout=3000)
            await locator.dispatch_event("input")
            await locator.dispatch_event("change")
            selected = await locator.evaluate(
                """element => element.matches(':checked')
                    || element.getAttribute('aria-checked') === 'true'
                    || element.getAttribute('aria-selected') === 'true'
                    || element.classList.contains('selected')"""
            )
            if selected:
                filled.append({"index": -1 - 10000 - index, "label": text})
        except PlaywrightError:
            continue
    return filled


async def _fill_verified_checkbox_answers(page: Page, profile: dict) -> list[dict]:
    filled = []
    checkboxes = page.locator('input[type="checkbox"]')
    count = await checkboxes.count()
    for index in range(count):
        locator = checkboxes.nth(index)
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        try:
            label = await locator.evaluate(
                """element => {
                    const texts = [];
                    if (element.labels) {
                        texts.push(...[...(element.labels)].map(label => label.innerText || ''));
                    }
                    texts.push(element.getAttribute('aria-label') || '');
                    return texts.join(' ').replace(/\\s+/g, ' ').trim();
                }"""
            )
            group_context = await locator.evaluate(
                """element => {
                    const container = element.closest('[class*="row"]')
                        || element.closest('fieldset')
                        || element.parentElement;
                    return (container?.innerText || '').replace(/\\s+/g, ' ').trim();
                }"""
            )
        except PlaywrightError:
            continue

        supporting_answer = _profile_answer_for_group(profile, group_context)
        if not supporting_answer:
            continue
        normalized_answer = _normalized_option(supporting_answer)
        normalized_label = _normalized_option(label)
        answer_terms = {
            term
            for term in re.findall(r"[a-z0-9]+", normalized_answer)
            if len(term) > 2
        }
        label_terms = set(re.findall(r"[a-z0-9]+", normalized_label))
        matches = (
            normalized_label in normalized_answer
            or normalized_answer in normalized_label
            or bool(answer_terms and answer_terms.issubset(label_terms))
        )
        if not matches:
            continue
        try:
            await locator.check()
            await locator.dispatch_event("input")
            await locator.dispatch_event("change")
            filled.append({"index": -1 - index, "label": label})
        except PlaywrightError:
            continue
    return filled


def _basic_profile_answer(field: dict, profile: dict) -> str | None:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context", "autocomplete")
    ).casefold()
    if (
        re.search(r"\b(?:state|province|region|county|administrative division)\b", description)
        and not re.search(r"\b(?:residence|residential|live|living)\b", description)
    ):
        return (
            profile.get("state")
            or profile.get("region")
            or profile.get("province")
        )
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
    if re.search(r"\b(?:country|region)\b.*\b(?:residence|residential|live|living)\b", description):
        country = profile.get("country")
        if isinstance(country, str) and country.strip():
            return country.strip()
        country_of_residence = profile.get("country_of_residence")
        if isinstance(country_of_residence, str) and country_of_residence.strip():
            return country_of_residence.strip()
        location = str(profile.get("location") or "")
        parts = [part.strip() for part in location.split(",") if part.strip()]
        return parts[-1] if parts else None
    if re.search(r"\b(?:date of birth|birth date|dob)\b", description):
        value = profile.get("date_of_birth")
        if isinstance(value, str) and value.strip():
            match = re.match(r"\s*(\d{1,2})[/-](\d{1,2})[/-](\d{4})\s*", value)
            if match:
                day, month, year = match.groups()
                return f"{year}-{month.zfill(2)}-{day.zfill(2)}"
            match = re.match(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*", value)
            if match:
                year, month, day = match.groups()
                return f"{year}-{month.zfill(2)}-{day.zfill(2)}"
            return value.strip()
    if re.search(r"(?:expected|desired).*(?:ctc|salary|compensation)", description):
        return profile.get("expected_ctc_lpa") or profile.get("expected_ctc")
    if re.search(r"(?:current|present).*(?:ctc|salary|compensation)", description):
        return profile.get("current_ctc_lpa") or profile.get("current_ctc")
    experience_answer = _experience_profile_answer(field, profile)
    if experience_answer:
        return experience_answer
    if re.search(r"\blinkedin\b", description):
        return profile.get("linkedin_url")
    if re.search(r"\b(?:github|git hub)\b", description):
        return profile.get("github_url")
    if re.search(r"\b(?:portfolio|personal\s+(?:site|website)|website|web\s*site)\b", description):
        return profile.get("portfolio_url") or profile.get("website_url")
    if re.search(r"\bcity\b", description):
        location = str(profile.get("preferred_location") or profile.get("location") or "")
        return location.split(",", 1)[0].strip() if location else None
    if re.search(r"\bcountry\b", description) and not re.search(r"(?:code|dial)", description):
        location = str(profile.get("location") or "")
        location_parts = [part.strip() for part in location.split(",") if part.strip()]
        return profile.get("country") or (location_parts[-1] if len(location_parts) >= 2 else None)
    return _direct_profile_value(field, profile)


async def _fill_text_control(page: Page, locator, value: str) -> bool:
    try:
        await locator.fill(value)
    except PlaywrightError:
        pass

    await locator.dispatch_event("input")
    await locator.dispatch_event("change")
    await locator.dispatch_event("blur")
    await page.wait_for_timeout(250)
    try:
        actual = (await locator.input_value()).strip()
    except PlaywrightError:
        actual = ""
    if actual == value.strip():
        return True

    try:
        await locator.evaluate(
            """(element, text) => {
                const prototype = Object.getPrototypeOf(element);
                const setter = Object.getOwnPropertyDescriptor(prototype, 'value')?.set;
                if (setter) setter.call(element, text);
                else element.value = text;
                element.dispatchEvent(new Event('input', {bubbles: true, composed: true}));
                element.dispatchEvent(new Event('change', {bubbles: true, composed: true}));
            }""",
            value,
        )
        await locator.dispatch_event("input")
        await locator.dispatch_event("change")
        await locator.dispatch_event("blur")
        await page.wait_for_timeout(250)
        actual = (await locator.input_value()).strip()
        return actual == value.strip()
    except PlaywrightError:
        return False


async def _verify_filled_field(
    page: Page,
    locator,
    field: dict,
    expected: str,
) -> bool:
    if field.get("kind") == "custom_dropdown":
        return True
    async def matches() -> bool:
        await page.wait_for_timeout(250)
        try:
            actual = (await locator.input_value()).strip()
        except PlaywrightError:
            return False
        if field["tag"] == "select":
            selected = await locator.evaluate(
                "element => element.options[element.selectedIndex]?.text || ''"
            )
            return _normalized_option(actual) == _normalized_option(expected) or (
                _normalized_option(selected) == _normalized_option(expected)
            )
        return actual == expected.strip()

    if await matches():
        return True
    if field["tag"] != "select" and field.get("kind") != "custom_dropdown":
        if await _fill_text_control(page, locator, expected):
            return await matches()
    return False


def _country_code_answer(field: dict, profile: dict) -> str | None:
    if not _is_country_code_field(field):
        return None
    explicit_code = str(
        profile.get("phone_country_code") or profile.get("country_code") or ""
    ).strip()
    phone = str(profile.get("phone") or "").strip()
    explicit_match = re.search(r"\+?(\d{1,3})", explicit_code)
    phone_digits = re.sub(r"\D", "", phone)
    if explicit_match:
        dialing_code = explicit_match.group(1)
    elif phone.startswith("+91") and len(phone_digits) >= 12:
        dialing_code = "91"
    else:
        match = re.match(r"^\s*\+(\d{1,3})(?:\D|$)", phone)
        dialing_code = match.group(1) if match else None
    if dialing_code:
        if dialing_code == "91":
            return "India (+91)"
        return f"+{dialing_code}"

    location = str(profile.get("location") or "").casefold()
    country = str(profile.get("country") or "").casefold()
    if "india" in location or "india" in country:
        return "India (+91)"
    return None


def _country_code_option_match(options: list[dict], answer: str) -> dict | None:
    answer_digits = re.sub(r"\D", "", answer)
    if not answer_digits:
        return None
    answer_is_india = answer_digits == "91" and "india" in answer.casefold()
    for option in options:
        label = str(option.get("label") or "")
        value = str(option.get("value") or "")
        option_digits = re.sub(r"\D", "", f"{label} {value}")
        if option_digits == answer_digits or option_digits.endswith(answer_digits):
            return option
        if answer_is_india and "india" in f"{label} {value}".casefold():
            return option
    return None


def _experience_parts(profile: dict) -> tuple[str | None, str | None]:
    years = profile.get("experience_years")
    months = profile.get("experience_months")
    if years is not None or months is not None:
        years_value = str(years).strip() if years is not None else None
        months_value = str(months).strip() if months is not None else None
        return years_value, months_value

    value = profile.get("total_experience")
    if not isinstance(value, str):
        value = profile.get("experience_years")
    if not isinstance(value, str):
        return None, None
    years_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", value, re.I)
    months_match = re.search(r"(\d+)\s*(?:months?|mos?)", value, re.I)
    years = years_match.group(1) if years_match else None
    months = months_match.group(1) if months_match else None
    if years is None and re.fullmatch(r"\s*\d+(?:\.\d+)?\s*", value):
        years = value.strip()
    return years, months


def _experience_profile_answer(field: dict, profile: dict) -> str | None:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context")
    ).casefold()
    years, months = _experience_parts(profile)
    if re.search(r"\b(?:experience|years?\s+of\s+experience)\b", description):
        if re.search(r"\bmonths?\b", description):
            return months or ("0" if years is not None else None)
        if re.search(r"\byears?\b", description) and years is not None:
            answer = str(int(float(years))) if float(years).is_integer() else years
            if _is_calendar_year_experience_value(field, answer):
                return None
            return answer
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
                    await _select_native_option_reliably(locator, option, page)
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
    credential_values = [
        str(profile.get(key) or "")
        for key in ("portal_password", "account_password", "login_password", "password")
        if str(profile.get(key) or "")
    ]
    model_safe_resume_text = resume_text
    for credential_value in credential_values:
        model_safe_resume_text = model_safe_resume_text.replace(
            credential_value,
            "[REDACTED]",
        )
    model_profile = {
        key: value
        for key, value in profile.items()
        if key not in {
            "portal_password",
            "account_password",
            "login_password",
            "password",
        }
    }
    resume_uploaded = await upload_resume(page, resume_path)
    if resume_uploaded:
        logger.info("Uploaded resume into the application resume/CV field.")
    if await expand_profile_sections(page, profile):
        fields = await inspect(page)

    deterministic_filled = []
    radio_filled = await _fill_verified_radio_answers(page, profile)
    checkbox_filled = await _fill_verified_checkbox_answers(page, profile)
    await accept_terms_checkboxes(page)
    deterministic_filled.extend(radio_filled)
    deterministic_filled.extend(checkbox_filled)
    for field in fields:
        if field.get("kind") == "resume_upload":
            continue
        if field.get("kind") == "custom_dropdown":
            continue
        locator = _field_locator(page, field)
        if _is_referral_field(field):
            try:
                if await locator.is_visible() and await locator.is_enabled():
                    await _fill_text_control(page, locator, "")
                    if not await _safe_input_value(locator):
                        deterministic_filled.append(
                            {"index": field["index"], "label": field["label"]}
                        )
            except PlaywrightError:
                pass
            continue
        answer = _basic_profile_answer(field, profile)
        country_code_answer = _country_code_answer(field, profile)
        if country_code_answer:
            answer = country_code_answer
        if not isinstance(answer, str) or not answer.strip():
            continue
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        try:
            if field["tag"] == "select":
                option = _select_option_match(field.get("options", []), answer)
                if country_code_answer:
                    option = _country_code_option_match(field.get("options", []), answer)
                if not option:
                    continue
                if not await _select_native_option_reliably(locator, option, page):
                    continue
            else:
                existing = await _safe_input_value(locator)
                if existing and not _is_linkedin_field(field):
                    continue
                if re.search(r"\b(?:phone|telephone|mobile)\b",
                             " ".join(str(field.get(key) or "") for key in ("label","name","placeholder")), re.I):
                    answer = _format_phone(answer, field)
                if not await _fill_text_control(page, locator, answer):
                    continue
            if not await _verify_filled_field(page, locator, field, answer):
                logger.warning(
                    "Deterministic fill did not persist for field %r",
                    field["label"],
                )
                continue
            deterministic_filled.append({"index": field["index"], "label": field["label"]})
        except PlaywrightError as error:
            logger.warning("Could not deterministically fill field %r: %s", field["label"], error)

    for field in fields:
        if field.get("kind") == "resume_upload":
            continue
        if field.get("kind") != "custom_dropdown":
            continue
        locator = _field_locator(page, field)
        if await locator.is_visible() and await locator.is_enabled():
            field["options"] = await _custom_dropdown_options(page, locator)

    try:
        screenshot = await page.screenshot(full_page=False)
    except PlaywrightError:
        screenshot = b""

    async def vision_mapping():
        if not screenshot:
            return {}
        try:
            return await map_fields_with_openai_vision(
                screenshot,
                fields,
                model_safe_resume_text,
                model_profile,
            )
        except OpenAIError as error:
            logger.warning("Vision mapping unavailable; continuing without it: %s", error)
            return {}

    async def text_mapping():
        try:
            return await map_fields_with_openai(fields, model_safe_resume_text, model_profile)
        except OpenAIError as error:
            logger.warning("Text/DOM mapping supplement failed: %s", error)
            return {}

    answers, text_answers = await asyncio.gather(
        vision_mapping(),
        text_mapping(),
    )
    for index, value in text_answers.items():
        answers.setdefault(index, value)
    logger.info(
        "Field mapping completed: %d of %d fields mapped",
        len(answers),
        len(fields),
    )
    deterministic_indexes = {item["index"] for item in deterministic_filled}
    filled = deterministic_filled

    for field in fields:
        if field.get("kind") == "resume_upload":
            continue
        if field["index"] in deterministic_indexes:
            continue
        answer = answers.get(field["index"]) or _basic_profile_answer(field, profile)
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

        locator = _field_locator(page, field)
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        if _is_referral_field(field):
            try:
                await _fill_text_control(page, locator, "")
            except PlaywrightError:
                pass
            continue
        existing = await _safe_input_value(locator)
        if field.get("kind") != "custom_dropdown" and existing and not _is_linkedin_field(field):
            continue
        if field.get("kind") == "custom_dropdown":
            options = field.get("options", [])
            option = _select_option_match(options, answer)
            if country_code_answer:
                option = _country_code_option_match(options, answer)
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
            if country_code_answer:
                option = _country_code_option_match(options, answer)
            if option is None:
                continue
            try:
                if not await _select_native_option_reliably(locator, option, page):
                    continue
            except PlaywrightError as error:
                logger.warning("Could not fill select field %r: %s", field["label"], error)
                continue
        else:
            try:
                if not await _fill_text_control(page, locator, answer):
                    logger.warning(
                        "Could not verify fill for field %r (index %s)",
                        field["label"],
                        field["index"],
                    )
                    continue
            except PlaywrightError as error:
                logger.warning("Could not fill field %r: %s", field["label"], error)
                continue

        if not await _verify_filled_field(page, locator, field, answer):
            logger.warning(
                "OpenAI fill did not persist for field %r (index %s)",
                field["label"],
                field["index"],
            )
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

    next_pattern = re.compile(
        r"\b(?:"
        r"next|continue|proceed|advance|move forward|go forward|"
        r"next page|next step|continue to (?:the )?(?:application|next step)|"
        r"continue application|save and continue|save & continue|"
        r"save and proceed|save & proceed|"
        r"proceed to (?:the )?(?:next|application)|"
        r"forward|onward"
        r")\b",
        re.I,
    )
    candidates = page.get_by_role("button", name=next_pattern)
    if await candidates.count():
        for index in range(await candidates.count()):
            locator = candidates.nth(index)
            try:
                if not await locator.is_visible() or not await locator.is_enabled():
                    continue
                await locator.click(timeout=5000)
                await page.wait_for_timeout(750)
                return True
            except PlaywrightError:
                continue

    links = page.get_by_role("link", name=next_pattern)
    if await links.count():
        for index in range(await links.count()):
            locator = links.nth(index)
            try:
                if not await locator.is_visible() or not await locator.is_enabled():
                    continue
                await locator.click(timeout=5000)
                await page.wait_for_timeout(750)
                return True
            except PlaywrightError:
                continue
    return False
