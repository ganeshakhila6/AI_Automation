import logging
import re
import asyncio
import mimetypes
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from backend.services.field_mapper import (
    LLMError,
    _field_is_excluded,
    generate_unmatched_answers,
    map_fields_with_llm,
    map_fields_with_page_vision,
)
from backend.services.resume_parser import is_valid_phone_number
from backend.browser.form_inspector import accept_terms_checkboxes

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
    frames = list(page.frames)
    frame_index = field.get("frame_index", 0)
    if frame_index < 0 or frame_index >= len(frames):
        return page.locator(FIELD_SELECTOR).nth(field.get("locator_index", field["index"]))
    return frames[frame_index].locator(FIELD_SELECTOR).nth(
        field.get("locator_index", field["index"])
    )


def _is_phone_field(field: dict) -> bool:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context")
    )
    if re.search(
        r"(?:country.*(?:code|dial)|(?:code|dial).*(?:country|phone))",
        description,
        re.I,
    ):
        return False
    return field.get("type") == "tel" or bool(
        re.search(r"\b(?:phone|telephone|mobile|cell|contact number)\b", description, re.I)
    )


def _profile_contains_secret(value: str, profile: dict) -> bool:
    secrets = []

    def collect(item):
        if isinstance(item, dict):
            for key, nested in item.items():
                if re.search(r"(?:password|passwd|passcode|secret)", str(key), re.I):
                    if isinstance(nested, str) and nested:
                        secrets.append(nested)
                else:
                    collect(nested)
        elif isinstance(item, list):
            for nested in item:
                collect(nested)

    collect(profile)
    return any(secret in value for secret in secrets)


def _is_website_field(field: dict) -> bool:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context")
    )
    return bool(
        re.search(r"\b(?:website|web site|personal url|portfolio url)\b", description, re.I)
    )


def _is_valid_website(value: str) -> bool:
    candidate = value.strip()
    if not candidate:
        return False
    parsed = urlsplit(
        candidate if re.match(r"^https?://", candidate, re.I)
        else f"https://{candidate}"
    )
    return bool(
        parsed.scheme in {"http", "https"}
        and parsed.hostname
        and "." in parsed.hostname
        and not parsed.username
        and not parsed.password
    )


async def _custom_dropdown_options(page: Page, locator) -> list[dict]:
    try:
        await locator.click(timeout=3000)
        await page.wait_for_timeout(150)
        options = await locator.evaluate(
            """() => [...document.querySelectorAll(
                '[role="option"], [role="menuitem"], .MuiMenuItem-root'
            )].filter(el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length))
            .map(el => ({
                label:(el.innerText || el.textContent || '').replace(/\\s+/g,' ').trim(),
                value:el.getAttribute('data-value') || el.getAttribute('value') || ''
            })).filter(option => option.label)"""
        )
        await locator.press("Escape")
        return options
    except PlaywrightError as error:
        logger.warning("Could not inspect custom dropdown options: %s", error)
        return []


async def upload_resume(
    page: Page,
    resume_path: str = "",
    resume_bytes: bytes | None = None,
    resume_filename: str = "resume.pdf",
) -> bool:
    resume_payload = None
    if resume_bytes:
        resume_payload = {
            "name": resume_filename or "resume.pdf",
            "mimeType": mimetypes.guess_type(resume_filename)[0]
            or "application/pdf",
            "buffer": resume_bytes,
        }
    elif resume_path and Path(resume_path).is_file():
        resume_payload = None
    else:
        logger.warning("Resume upload skipped: file is missing: %s", resume_path)
        return False

    async def set_file_input(locator) -> bool:
        try:
            existing_count = await locator.evaluate(
                "element => element.files?.length || 0"
            )
            if existing_count:
                return False
            if resume_payload:
                await locator.set_input_files(resume_payload)
            else:
                await locator.set_input_files(resume_path)
            await page.wait_for_timeout(300)
            file_count = await locator.evaluate(
                "element => element.files?.length || 0"
            )
            if not file_count:
                return False
            try:
                from backend.browser.form_inspector import accept_data_privacy_agreement
                await accept_data_privacy_agreement(page)
            except ImportError:
                pass
            return True
        except PlaywrightError as error:
            logger.warning("Could not set resume file input: %s", error)
            return False

    frames = list(page.frames)
    for frame in frames:
        if frame.is_detached():
            continue
        file_inputs = frame.locator('input[type="file"]')
        try:
            input_count = await file_inputs.count()
        except PlaywrightError:
            continue

        ranked_inputs = []
        for index in range(input_count):
            locator = file_inputs.nth(index)
            try:
                attributes = " ".join(
                    filter(
                        None,
                        [
                            await locator.get_attribute("name"),
                            await locator.get_attribute("id"),
                            await locator.get_attribute("accept"),
                            await locator.get_attribute("aria-label"),
                            await locator.evaluate(
                                """element => {
                                    const labels = [...(element.labels || [])]
                                        .map(label => label.innerText || '');
                                    const labelledBy = (element.getAttribute('aria-labelledby') || '')
                                        .split(/\\s+/)
                                        .map(id => document.getElementById(id)?.innerText || '')
                                        .filter(Boolean);
                                    const container = element.closest(
                                        'label, dialog, [role="dialog"], section, article, div, fieldset'
                                    );
                                    return [
                                        ...labels,
                                        ...labelledBy,
                                        element.getAttribute('aria-label') || '',
                                        container?.innerText || ''
                                    ].join(' ');
                                }"""
                            ),
                        ],
                    )
                ).casefold()
                in_active_dialog = await locator.evaluate(
                    """element => {
                        const dialog = element.closest('[role="dialog"], dialog');
                        return !!dialog && (
                            dialog.getAttribute('aria-hidden') !== 'true'
                            && !!(dialog.offsetWidth || dialog.offsetHeight || dialog.getClientRects().length)
                        );
                    }"""
                )
                is_resume_autofill = bool(
                    re.search(
                        r"\bautofill\b|easy[\s_-]*apply|easy[\s_-]*resume",
                        attributes,
                    )
                )
                if is_resume_autofill:
                    rank = 5
                elif "_systemfield_resume" in attributes:
                    rank = 0
                elif re.search(r"resume|curriculum vitae|\bcv\b", attributes):
                    rank = 1 if in_active_dialog else 2
                elif re_resume_field(attributes):
                    rank = 1 if in_active_dialog and input_count == 1 else 3
                else:
                    rank = 1 if in_active_dialog and input_count == 1 else 4
                ranked_inputs.append((rank, locator))
            except PlaywrightError:
                continue

        for _, locator in sorted(ranked_inputs, key=lambda item: item[0]):
            if await set_file_input(locator):
                return True

    # Some portals hide the native input; use an associated resume/CV button
    # and attach the file through the resulting file chooser.
    resume_button_pattern = re.compile(
        r"(upload|attach|choose|browse|select|add).*(resume|cv|curriculum vitae|document|file)|"
        r"(resume|cv|curriculum vitae|document|file).*(upload|attach|choose|browse|select|add)|"
        r"^(upload|attach|browse|choose|select)\b",
        re.I,
    )
    for frame in list(page.frames):
        if frame.is_detached():
            continue
        resume_buttons = frame.locator(
            'button, [role="button"], a, input[type="button"], input[type="submit"]'
        )
        try:
            button_count = await resume_buttons.count()
        except PlaywrightError:
            button_count = 0
        for index in range(button_count):
            button = resume_buttons.nth(index)
            try:
                if not await button.is_visible() or not await button.is_enabled():
                    continue
                label = " ".join(
                    filter(
                        None,
                        [
                            await button.inner_text(),
                            await button.get_attribute("aria-label"),
                            await button.get_attribute("title"),
                            await button.get_attribute("value"),
                        ],
                    )
                )
                if not resume_button_pattern.search(label):
                    continue
                async with page.expect_file_chooser(timeout=5000) as chooser_info:
                    await button.click(timeout=5000)
                if resume_payload:
                    await (await chooser_info.value).set_files(resume_payload)
                else:
                    await (await chooser_info.value).set_files(resume_path)
                await page.wait_for_timeout(300)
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
    radio_controls = []
    for frame_index, frame in enumerate(list(page.frames)):
        radios = frame.locator('input[type="radio"]')
        radio_controls.extend(
            (frame_index, index, radios.nth(index))
            for index in range(await radios.count())
        )
    for frame_index, index, locator in radio_controls:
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

        description = label.casefold()
        answer = None
        disability = profile.get("disability")
        gender = profile.get("gender")
        veteran = profile.get("veteran_status")
        previous_employee = profile.get("previous_employee")

        if re.search(r"\bdisability\b", description):
            if isinstance(disability, str):
                normalized = disability.strip().casefold()
                if normalized == "no":
                    answer = "no i don't have a disability"
                elif normalized == "yes":
                    answer = "yes i have a disability"
                elif "wish" in normalized:
                    answer = "i don't wish to answer"
        elif re.search(r"\b(?:gender|sex)\b", description):
            if isinstance(gender, str):
                answer = gender.strip().casefold()
        elif re.search(r"\bveteran\b", description):
            if isinstance(veteran, str):
                answer = veteran.strip().casefold()
        elif re.search(r"\b(?:previous|former)\b.*\b(?:employee|worked)\b", description):
            if isinstance(previous_employee, str):
                answer = previous_employee.strip().casefold()

        if not answer:
            continue
        normalized_answer = _normalized_option(answer)
        if (
            normalized_answer not in _normalized_option(description)
            and not all(
                term in _normalized_option(description)
                for term in re.findall(r"[a-z0-9]+", normalized_answer)
                if len(term) > 2
            )
        ):
            continue
        try:
            await locator.check()
            await locator.dispatch_event("input")
            await locator.dispatch_event("change")
            radio_field = {"label": label, "name": ""}
            _learn_field_answer(radio_field, answer, profile)
            filled.append({
                "index": -1 - frame_index * 100000 - index,
                "label": label,
                "name": "",
                "value": answer,
                "keys": _field_cache_keys(radio_field),
            })
        except PlaywrightError:
            continue
    return filled


def _field_cache_keys(field: dict) -> list[str]:
    keys = []
    for key in ("label", "name", "placeholder", "context", "autocomplete"):
        value = re.sub(r"\s+", " ", str(field.get(key) or "")).strip().casefold()
        value = re.sub(r"[^a-z0-9]+", " ", value).strip()
        if value and len(value) >= 3:
            keys.append(value)
    return list(dict.fromkeys(keys))


def _cached_profile_answer(field: dict, profile: dict) -> str | None:
    cache = profile.get("_application_answers")
    if not isinstance(cache, dict):
        return None
    keys = _field_cache_keys(field)
    for key in keys:
        value = cache.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for key in keys:
        key_terms = set(key.split())
        for cache_key, value in cache.items():
            if not isinstance(cache_key, str) or not isinstance(value, str):
                continue
            cache_terms = set(cache_key.split())
            if not key_terms or not cache_terms:
                continue
            overlap = len(key_terms & cache_terms)
            if overlap >= 2 and overlap == min(len(key_terms), len(cache_terms)):
                return value.strip()
    return None


def _learn_field_answer(field: dict, value: str, profile: dict) -> None:
    cache = profile.setdefault("_application_answers", {})
    if not isinstance(cache, dict):
        cache = {}
        profile["_application_answers"] = cache
    value = value.strip()
    if not value or len(value) > 2000:
        return
    for key in _field_cache_keys(field):
        cache[key] = value


def _basic_profile_answer(field: dict, profile: dict) -> str | None:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context", "autocomplete")
    ).casefold()
    if re.search(r"\blinkedin\b", description):
        value = profile.get("linkedin_url")
        if isinstance(value, str) and value.strip():
            return value.strip()
    if re.search(r"\b(?:state|province|region|county|administrative division)\b", description):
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
        phone = profile.get("phone")
        return phone if is_valid_phone_number(phone) else None
    if re.search(r"\bcity\b", description):
        location = str(profile.get("location") or "")
        return location.split(",", 1)[0].strip() if location else None
    if re.search(r"\bcountry\b", description) and not re.search(r"(?:code|dial)", description):
        location = str(profile.get("location") or "")
        location_parts = [part.strip() for part in location.split(",") if part.strip()]
        country = profile.get("country") or (
            location_parts[-1] if len(location_parts) >= 2 else None
        )
        if isinstance(country, str) and country.strip().casefold() == "indian":
            return "India"
        return country
    return None


async def _fill_text_control(locator, value: str) -> bool:
    try:
        await locator.fill(value)
    except PlaywrightError:
        pass

    await locator.dispatch_event("input")
    await locator.dispatch_event("change")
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
        actual = (await locator.input_value()).strip()
        return actual == value.strip()
    except PlaywrightError:
        return False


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
        if dialing_code == "91":
            return "India (+91)"
        return f"+{dialing_code}"

    location = str(profile.get("location") or "").casefold()
    country = str(profile.get("country") or "").casefold()
    if re.search(r"\bindia\b", location) or country.strip() in {"india", "in"}:
        return "India (+91)"
    return None


def _normalize_country_answer(field: dict, answer: str) -> str:
    description = " ".join(
        str(field.get(key) or "")
        for key in ("label", "name", "placeholder", "context")
    )
    if (
        re.search(r"\bcountry\b", description, re.I)
        and not re.search(r"(?:code|dial)", description, re.I)
        and answer.strip().casefold() == "indian"
    ):
        return "India"
    return answer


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
            if not is_valid_phone_number(phone):
                continue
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
    resume_bytes: bytes | None = None,
    resume_filename: str = "resume.pdf",
    mapping_warnings: list[str] | None = None,
    allow_generated_answers: bool = False,
    job_context: str = "",
) -> list[dict]:
    resume_uploaded = await upload_resume(
        page,
        resume_path,
        resume_bytes=resume_bytes,
        resume_filename=resume_filename,
    )
    if resume_uploaded:
        logger.info("Uploaded resume into the application resume/CV field.")

    deterministic_filled = []
    for field in fields:
        if field.get("kind") != "resume_upload":
            continue
        locator = _field_locator(page, field)
        try:
            attached_filename = await locator.evaluate(
                "element => element.files?.[0]?.name || ''"
            )
        except PlaywrightError:
            continue
        if (
            attached_filename
            and Path(attached_filename).name.casefold()
            == Path(resume_filename).name.casefold()
        ):
            deterministic_filled.append({
                "index": field["index"],
                "label": field["label"],
                "name": field.get("name", ""),
                "value": attached_filename,
                "source": "resume_upload",
            })

    radio_filled = await _fill_verified_radio_answers(page, profile)
    await accept_terms_checkboxes(page)
    deterministic_filled.extend(radio_filled)
    for field in fields:
        if field.get("kind") == "resume_upload":
            continue
        if _field_is_excluded(field):
            continue
        answer = _cached_profile_answer(field, profile)
        if not answer:
            answer = _basic_profile_answer(field, profile)
        country_code_answer = _country_code_answer(field, profile)
        if country_code_answer:
            answer = country_code_answer
        if not isinstance(answer, str) or not answer.strip():
            continue
        answer = _normalize_country_answer(field, answer)
        if _profile_contains_secret(answer, profile):
            continue
        if _is_phone_field(field) and not is_valid_phone_number(answer):
            continue
        if _is_website_field(field) and not _is_valid_website(answer):
            continue
        locator = _field_locator(page, field)
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        try:
            if field["tag"] == "select":
                option = _select_option_match(field.get("options", []), answer)
                if not option:
                    continue
                if not await _select_native_option_reliably(locator, option, page):
                    continue
            else:
                if (await locator.input_value()).strip():
                    continue
                if re.search(r"\b(?:phone|telephone|mobile)\b",
                             " ".join(str(field.get(key) or "") for key in ("label","name","placeholder")), re.I):
                    answer = _format_phone(answer, field)
                if not await _fill_text_control(locator, answer):
                    continue
            _learn_field_answer(field, answer, profile)
            if field["tag"] != "select":
                deterministic_filled.append({
                    "index": field["index"],
                    "label": field["label"],
                    "name": field.get("name", ""),
                    "value": answer,
                    "keys": _field_cache_keys(field),
                })
            else:
                deterministic_filled.append({
                    "index": field["index"],
                    "label": field["label"],
                    "name": field.get("name", ""),
                    "value": answer,
                    "keys": _field_cache_keys(field),
                })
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

    deterministic_indexes = {item["index"] for item in deterministic_filled}
    mapping_fields = [
        field
        for field in fields
        if field["index"] not in deterministic_indexes
        and not _field_is_excluded(field)
        and _cached_profile_answer(field, profile) is None
    ]
    if not mapping_fields:
        return deterministic_filled

    try:
        screenshot = await page.screenshot(full_page=False)
    except PlaywrightError:
        screenshot = b""

    async def vision_mapping():
        if not screenshot:
            return {}
        try:
            return await map_fields_with_page_vision(
                screenshot,
                mapping_fields,
                resume_text,
                profile,
            )
        except LLMError as error:
            logger.warning("Vision mapping unavailable; continuing without it: %s", error)
            if mapping_warnings is not None:
                mapping_warnings.append(f"Vision mapping unavailable: {error}")
            return {}

    async def text_mapping():
        try:
            return await map_fields_with_llm(mapping_fields, resume_text, profile)
        except LLMError as error:
            logger.warning("Text/DOM mapping supplement failed: %s", error)
            if mapping_warnings is not None:
                mapping_warnings.append(f"Text/DOM mapping failed: {error}")
            return {}

    answers, text_answers = await asyncio.gather(
        vision_mapping(),
        text_mapping(),
    )
    for index, value in text_answers.items():
        answers.setdefault(index, value)
    generated_answers = {}
    if allow_generated_answers:
        unmatched_fields = [
            field for field in mapping_fields if field["index"] not in answers
        ]
        try:
            generated_answers = await generate_unmatched_answers(
                unmatched_fields,
                resume_text,
                profile,
                job_context,
            )
        except LLMError as error:
            logger.warning("Generated answer mapping failed: %s", error)
            if mapping_warnings is not None:
                mapping_warnings.append(f"Generated answer mapping failed: {error}")
        for index, generated in generated_answers.items():
            answers.setdefault(index, generated["value"])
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
        if _field_is_excluded(field):
            continue
        answer = _cached_profile_answer(field, profile)
        if answer is None:
            answer = answers.get(field["index"])
        country_code_answer = _country_code_answer(field, profile)
        if country_code_answer:
            answer = country_code_answer
        if answer is None:
            continue
        answer = _normalize_country_answer(field, answer)
        if _profile_contains_secret(answer, profile):
            continue
        if _is_phone_field(field) and not is_valid_phone_number(answer):
            continue
        if _is_website_field(field) and not _is_valid_website(answer):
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
        if field.get("kind") != "custom_dropdown" and (await locator.input_value()).strip():
            continue
        if field.get("kind") == "custom_dropdown":
            options = field.get("options", [])
            option = _select_option_match(options, answer)
            if option is None:
                continue
            try:
                await locator.click(timeout=3000)
                frame_index = field.get("frame_index", 0)
                frames = list(page.frames)
                frame = frames[frame_index] if frame_index < len(frames) else page.main_frame
                option_locator = frame.locator(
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
                if not await _select_native_option_reliably(locator, option, page):
                    continue
            except PlaywrightError as error:
                logger.warning("Could not fill select field %r: %s", field["label"], error)
                continue
        else:
            try:
                if not await _fill_text_control(locator, answer):
                    logger.warning(
                        "Could not verify fill for field %r (index %s)",
                        field["label"],
                        field["index"],
                    )
                    continue
            except PlaywrightError as error:
                logger.warning("Could not fill field %r: %s", field["label"], error)
                continue

        generated = generated_answers.get(field["index"])
        if not generated:
            _learn_field_answer(field, answer, profile)
        answer_record = {
            "index": field["index"],
            "label": field["label"],
            "name": field.get("name", ""),
            "value": answer,
            "keys": _field_cache_keys(field),
        }
        if generated:
            answer_record.update({
                "source": "llm_generated",
                "question": field.get("label") or field.get("context") or field.get("name") or "",
                "evidence": generated["evidence"],
            })
        filled.append(answer_record)

    if all(field.get("frame_index", 0) == 0 for field in fields):
        await _repair_invalid_fields(page, fields, answers, profile)
    return filled


async def page_is_valid(page: Page) -> tuple[bool, list[str]]:
    script = """() => [...document.querySelectorAll(
          'input:not([type=hidden]):not([type=submit]):not([type=button]):not([disabled]),'
          + 'textarea:not([disabled]),select:not([disabled]),[role="combobox"]:not([disabled])'
        )].filter(el => {
          const visible = !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
          const radioGroup = el.type === 'radio'
            ? [...(el.form || document).querySelectorAll('input[type="radio"]')]
                .filter(control => control.name === el.name)
            : [];
          const radioGroupChecked = el.type === 'radio'
            && (el.name ? radioGroup.some(control => control.checked) : el.checked);
          const requiredEmpty = el.required && (
            el.type === 'checkbox' ? !el.checked
            : el.type === 'radio' ? !radioGroupChecked
            : el.tagName === 'SELECT' ? el.selectedIndex <= 0
            : !String(el.value || '').trim()
          );
          const roleRequiredEmpty = el.getAttribute('aria-required') === 'true'
            && (el.type === 'checkbox' ? !el.checked : !String(el.value || el.textContent || '').trim());
          return visible && (requiredEmpty || roleRequiredEmpty || el.matches(':invalid'));
        }).map(el => (el.labels?.[0]?.innerText || el.getAttribute('aria-label')
          || el.name || el.id || el.placeholder || 'Unnamed field').replace(/\\s+/g,' ').trim())"""
    invalid = []
    for frame in list(page.frames):
        if frame.is_detached():
            continue
        try:
            invalid.extend(await frame.evaluate(script))
        except PlaywrightError as error:
            if not frame.is_detached():
                logger.debug("Could not validate a portal frame: %s", error)
    return not invalid, invalid


async def advance_if_page_valid(page: Page) -> bool:
    valid, invalid = await page_is_valid(page)
    if not valid:
        logger.info("Page validation blocked Next/Continue: %s", invalid)
        return False

    script = """() => {
      const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
      const textOf = el => (
        el.getAttribute('aria-label') ||
        el.innerText ||
        el.value ||
        el.textContent ||
        ''
      ).replace(/\\s+/g, ' ').trim();
      const controls = [...document.querySelectorAll(
        'button, a, [role="button"], input[type="button"], input[type="submit"]'
      )].filter(visible).filter(el => !el.disabled && el.getAttribute('aria-disabled') !== 'true');
      const stepPattern = /\\b(next|continue|proceed|go to|save and continue|save & continue|review application|review and continue)\\b/i;
      const finalPattern = /\\b(submit|send application|apply now|confirm and submit|finish)\\b/i;
      const match = controls.find(el => {
        const text = textOf(el);
        return stepPattern.test(text) && !finalPattern.test(text);
      });
      if (!match) return false;
      match.click();
      return true;
    }"""

    for frame in list(page.frames):
        if frame.is_detached():
            continue
        try:
            advanced = await frame.evaluate(script)
        except PlaywrightError as error:
            if frame.is_detached():
                continue
            logger.warning("Could not inspect Next/Continue controls: %s", error)
            advanced = False
        if advanced:
            await page.wait_for_timeout(750)
            return True

        next_button = frame.get_by_role(
            "button",
            name=re.compile(r".*(next|continue|proceed|save.*continue|review).*", re.I),
        )
        if await next_button.count():
            for index in range(await next_button.count()):
                locator = next_button.nth(index)
                try:
                    label = (
                        await locator.inner_text()
                        or await locator.get_attribute("aria-label")
                        or ""
                    )
                    if re.search(r"\b(?:submit|send application|apply now|finish)\b", label, re.I):
                        continue
                    await locator.click(timeout=5000)
                    await page.wait_for_timeout(750)
                    return True
                except PlaywrightError:
                    continue
    return False
