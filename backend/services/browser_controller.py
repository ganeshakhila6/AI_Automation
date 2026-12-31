import base64
import io
import json
import re
import asyncio
import time
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

from PIL import Image
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page
from playwright.async_api import TimeoutError as PlaywrightTimeoutError

from backend.config import settings
from backend.services.field_mapper import OpenAIError, _openai_json
from backend.utils.url_validation import validate_job_url


ALLOWED_ACTIONS = {
    "click",
    "fill",
    "select",
    "check",
    "uncheck",
    "upload",
    "scroll",
    "navigate",
    "wait",
    "read",
    "verify",
    "request_input",
    "pause",
    "complete",
}
FINAL_SUBMIT_PATTERN = re.compile(
    r"\b(?:submit|send|finish)\s+(?:the\s+)?(?:application|job application)|"
    r"\b(?:final|complete)\s+(?:submission|submit)\b",
    re.I,
)


@dataclass
class ControllerResult:
    page: Page
    status: str
    instruction: dict | None = None
    history: list[dict] | None = None


async def _page_snapshot(page: Page) -> dict:
    title = await page.title()
    body_text = ""
    try:
        body_text = await page.locator("body").inner_text(timeout=2500)
    except PlaywrightError:
        pass
    controls = await page.evaluate(
        """() => {
          const visible = el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length);
          const controls = [...document.querySelectorAll(
            'button, a, input, textarea, select, [role="button"], [role="link"], '
            + '[role="textbox"], [role="combobox"], [role="checkbox"], [role="radio"]'
          )].filter(visible).map((el, index) => ({
            index,
            tag: el.tagName.toLowerCase(),
            role: el.getAttribute('role') || '',
            type: el.type || '',
            text: (el.innerText || el.value || el.textContent || '').replace(/\\s+/g,' ').trim(),
            aria: el.getAttribute('aria-label') || '',
            name: el.name || '',
            id: el.id || '',
            placeholder: el.placeholder || '',
            href: el.getAttribute('href') || '',
            disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
            required: !!el.required || el.getAttribute('aria-required') === 'true',
            checked: !!el.checked,
            value: el.value || ''
          }));
          return controls.slice(0, 180);
        }"""
    )
    application_fields = await page.evaluate(
        """() => [...document.querySelectorAll(
          'input:not([type=hidden]):not([type=submit]):not([type=button]):'
          + 'not([type=checkbox]):not([type=radio]), textarea, select'
        )].filter(el => !!(el.offsetWidth || el.offsetHeight || el.getClientRects().length)).length"""
    )
    return {
        "url": page.url,
        "title": title,
        "body_text": body_text[:12000],
        "controls": controls,
        "application_fields_count": application_fields,
    }


async def _screenshot_data(page: Page) -> str:
    screenshot = await page.screenshot(full_page=True)
    with Image.open(io.BytesIO(screenshot)) as image:
        image = image.convert("RGB")
        scale = min(900 / image.width, 1600 / image.height, 1)
        if scale < 1:
            image = image.resize(
                (round(image.width * scale), round(image.height * scale)),
                Image.Resampling.LANCZOS,
            )
        encoded = io.BytesIO()
        image.save(encoded, format="JPEG", quality=65)
    return base64.b64encode(encoded.getvalue()).decode("ascii")


async def _decide_instruction(
    page: Page,
    profile: dict,
    resume_text: str,
    history: list[dict],
) -> dict:
    snapshot = await _page_snapshot(page)
    screenshot = await _screenshot_data(page)
    system_prompt = (
        "You are the central controller for a job application browser automation. "
        "Analyze the page screenshot and DOM snapshot. Decide exactly one next action. "
        "Never independently assume a page purpose. Use visible page content and controls. "
        "Never submit the final application. Stop before final submission. "
        "Return JSON with either {\"instruction\": {...}} or {\"complete\": true, "
        "\"status\": \"application_ready|review|waiting_for_candidate_input|paused\"}. "
        "The instruction must contain action, purpose, locator, verify, and optional value. "
        "Allowed actions: click, fill, select, check, uncheck, upload, scroll, navigate, "
        "wait, read, verify, request_input, pause, complete. "
        "Locator must contain strategy and value. Strategies: role, text, css, label, id, "
        "name, control_index. For candidate values use value_ref such as "
        "profile.email or profile.first_name. Password values are never provided "
        "to this model and must be handled by the secure Playwright authentication "
        "workflow outside the controller. "
        "Use upload for resume upload controls. Use click for Apply, Autofill with Resume, "
        "Sign in with email, cookie consent, chatbot close, Next, Continue, Proceed, "
        "Save and Continue, and equivalent semantic wording. "
        "If the page has application fields, fill every visible supported field using "
        "profile values and then click Next/Continue when the page is complete. "
        "On a login page, fill email and password, then always click the Sign In/Login "
        "button after the values are present. Never return complete before that click. "
        "Only return complete with review when the page is a final review page. "
        "If a CAPTCHA, MFA, password change, or ambiguous human decision is required, "
        "return request_input or pause."
    )
    user_payload = {
        "snapshot": snapshot,
        "profile": profile,
        "resume_text": resume_text[:12000],
        "history": history[-8:],
    }
    decoded = await _openai_json(
        settings.openai_vision_model,
        [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(user_payload, ensure_ascii=False),
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": "data:image/jpeg;base64," + screenshot,
                            "detail": "high",
                        },
                    },
                ],
            },
        ],
    )
    if not isinstance(decoded, dict):
        raise OpenAIError("The browser controller returned a non-object response.")
    if decoded.get("complete") is True:
        return {
            "action": "complete",
            "status": str(decoded.get("status") or "complete"),
            "purpose": str(decoded.get("purpose") or "Controller completed."),
        }
    instruction = decoded.get("instruction")
    if not isinstance(instruction, dict):
        raise OpenAIError("The browser controller returned no valid instruction.")
    action = instruction.get("action")
    if action not in ALLOWED_ACTIONS:
        raise OpenAIError(f"Unsupported browser-controller action: {action}")
    return instruction


def _resolve_candidate_value(profile: dict, instruction: dict) -> str:
    value_ref = instruction.get("value_ref")
    if isinstance(value_ref, str) and value_ref.startswith("profile."):
        key = value_ref.split(".", 1)[1]
        value = profile.get(key)
        if value not in (None, ""):
            return str(value)
    value = instruction.get("value")
    if isinstance(value, str):
        value_ref_match = re.fullmatch(
            r"\s*(?:\{?\s*[\"']?value_ref[\"']?\s*:\s*)?"
            r"(?:profile\.)?([a-z_][a-z0-9_]*)\s*\}?",
            value,
            re.I,
        )
        if value_ref_match:
            key = value_ref_match.group(1)
            candidate = profile.get(key)
            if candidate not in (None, ""):
                return str(candidate)
    if value not in (None, ""):
        return str(value)
    raise OpenAIError("The browser instruction did not contain a candidate value.")


async def _resolve_locator(page: Page, locator_spec: dict):
    if not isinstance(locator_spec, dict):
        raise OpenAIError("The browser instruction has no locator.")
    strategy = str(locator_spec.get("strategy") or "")
    value = str(locator_spec.get("value") or "")
    control_index = locator_spec.get("control_index")
    if isinstance(control_index, int):
        return page.locator(
            'button, [role="button"], a, input, textarea, select'
        ).nth(control_index)
    if strategy == "role":
        role = str(locator_spec.get("role") or "button")
        return page.get_by_role(role, name=re.compile(re.escape(value), re.I)).first
    if strategy == "text":
        return page.get_by_text(value, exact=False).first
    if strategy == "label":
        return page.get_by_label(value, exact=False).first
    if strategy == "id":
        return page.locator(f"[id={json.dumps(value)}]").first
    if strategy == "name":
        return page.locator(f"[name={json.dumps(value)}]").first
    if strategy == "css":
        return page.locator(value).first
    raise OpenAIError(f"Unsupported locator strategy: {strategy}")


async def _execute_instruction(
    page: Page,
    instruction: dict,
    resume_path: str,
    profile: dict,
) -> tuple[Page, str]:
    action = instruction["action"]
    purpose = str(instruction.get("purpose") or "")
    if action == "complete":
        return page, str(instruction.get("status") or "complete")
    if action in {"request_input", "pause"}:
        return page, action
    if action == "wait":
        await page.wait_for_timeout(
            min(10000, max(100, int(instruction.get("milliseconds", 500))))
        )
        return page, "waited"
    if action == "scroll":
        direction = str(instruction.get("direction") or "bottom")
        await page.evaluate(
            "direction => window.scrollTo(0, direction === 'top' ? 0 "
            ": document.documentElement.scrollHeight)",
            direction,
        )
        await page.wait_for_timeout(500)
        return page, "scrolled"
    if action == "navigate":
        target = str(instruction.get("url") or "")
        validated = validate_job_url(target)
        await page.goto(validated, wait_until="domcontentloaded", timeout=30000)
        return page, "navigated"

    locator = await _resolve_locator(page, instruction.get("locator"))
    if await locator.count() == 0:
        raise OpenAIError("The controller locator did not match any element.")
    if action == "click":
        label = str(instruction.get("locator", {}).get("value") or purpose)
        if FINAL_SUBMIT_PATTERN.search(label):
            raise OpenAIError("Final application submission is blocked.")
        popup_task = page.context.wait_for_event("page", timeout=1500)
        try:
            await locator.click(timeout=5000)
        except PlaywrightError:
            await locator.evaluate("element => element.click()")
        try:
            popup = await popup_task
            await popup.wait_for_load_state("domcontentloaded", timeout=30000)
            return popup, "clicked_popup"
        except PlaywrightTimeoutError:
            pass
        await page.wait_for_timeout(750)
        return page, "clicked"
    if action == "fill":
        value = _resolve_candidate_value(profile, instruction)
        await locator.fill(value)
        await locator.dispatch_event("input")
        await locator.dispatch_event("change")
        await locator.dispatch_event("blur")
        await page.wait_for_timeout(250)
        actual = (await locator.input_value()).strip()
        if actual != value:
            await locator.evaluate(
                """(element, text) => {
                  const prototype = Object.getPrototypeOf(element);
                  const setter = Object.getOwnPropertyDescriptor(prototype, 'value')?.set;
                  if (setter) setter.call(element, text);
                  else element.value = text;
                  element.dispatchEvent(new Event('input', {bubbles:true, composed:true}));
                  element.dispatchEvent(new Event('change', {bubbles:true, composed:true}));
                }""",
                value,
            )
            await page.wait_for_timeout(250)
        return page, "filled"
    if action == "select":
        value = _resolve_candidate_value(profile, instruction)
        await locator.select_option(label=value)
        await page.wait_for_timeout(250)
        return page, "selected"
    if action == "check":
        await locator.check()
        return page, "checked"
    if action == "uncheck":
        await locator.uncheck()
        return page, "unchecked"
    if action == "upload":
        if not resume_path:
            raise OpenAIError("No resume path was provided.")
        await locator.set_input_files(resume_path)
        await page.wait_for_timeout(500)
        return page, "uploaded"
    if action in {"read", "verify"}:
        return page, action
    raise OpenAIError(f"Browser-controller action was not executed: {action}")


async def _verify_execution(
    page: Page,
    instruction: dict,
    result: str,
    profile: dict,
) -> bool:
    verify = instruction.get("verify")
    if not isinstance(verify, dict):
        return True
    if verify.get("value_equals") is True:
        locator = await _resolve_locator(page, instruction.get("locator"))
        expected = _resolve_candidate_value(
            profile,
            {
                "value": str(verify.get("expected") or ""),
            },
        )
        actual = (await locator.input_value()).strip()
        if actual != expected:
            return False
    if verify.get("application_fields") is True:
        snapshot = await _page_snapshot(page)
        if snapshot["application_fields_count"] <= 0:
            return False
    if isinstance(verify.get("url_contains"), str):
        if verify["url_contains"].casefold() not in page.url.casefold():
            return False
    if isinstance(verify.get("text_contains"), str):
        body_text = await page.locator("body").inner_text(timeout=2500)
        if verify["text_contains"].casefold() not in body_text.casefold():
            return False
    if verify.get("control_visible") is True:
        locator = await _resolve_locator(page, instruction.get("locator"))
        if await locator.count() == 0 or not await locator.is_visible():
            return False
    return result not in {"controller_error"}


async def run_open_application_controller(
    page: Page,
    resume_path: str,
    profile: dict,
    resume_text: str,
    max_steps: int = 30,
) -> ControllerResult:
    history: list[dict] = []
    current_page = page
    deadline = time.monotonic() + 20
    for _ in range(max_steps):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ControllerResult(
                page=current_page,
                status="controller_unavailable",
                history=history,
            )
        try:
            instruction = await asyncio.wait_for(
                _decide_instruction(
                    current_page,
                    profile,
                    resume_text,
                    history,
                ),
                timeout=max(1, min(10, remaining)),
            )
        except (
            OpenAIError,
            PlaywrightError,
            PlaywrightTimeoutError,
            asyncio.TimeoutError,
        ):
            return ControllerResult(
                page=current_page,
                status="controller_unavailable",
                history=history,
            )
        action = instruction.get("action")
        if action == "complete":
            return ControllerResult(
                page=current_page,
                status=str(instruction.get("status") or "complete"),
                instruction=instruction,
                history=history,
            )
        if action in {"request_input", "pause"}:
            return ControllerResult(
                page=current_page,
                status=action,
                instruction=instruction,
                history=history,
            )
        try:
            current_page, result = await _execute_instruction(
                current_page,
                instruction,
                resume_path,
                profile,
            )
        except (OpenAIError, PlaywrightError, PlaywrightTimeoutError) as error:
            history.append(
                {
                    "instruction": instruction,
                    "error": str(error),
                }
            )
            continue
        verified = await _verify_execution(
            current_page,
            instruction,
            result,
            profile,
        )
        history.append(
            {
                "instruction": instruction,
                "result": result,
                "verified": verified,
                "url": current_page.url,
            }
        )
    return ControllerResult(
        page=current_page,
        status="max_steps_reached",
        history=history,
    )
