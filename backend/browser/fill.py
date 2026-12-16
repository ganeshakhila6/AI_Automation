import logging

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from backend.services.field_mapper import map_fields_with_local_llm

logger = logging.getLogger(__name__)

FIELD_SELECTOR = (
    "input:not([type=hidden]):not([type=submit]):not([type=button]):"
    "not([type=file]):not([type=password]):not([type=checkbox]):"
    "not([type=radio]):not([type=reset]):not([type=image]):"
    "not([type=range]):not([disabled]), textarea:not([disabled]), "
    "select:not([disabled])"
)


async def fill_safe(
    page: Page,
    fields: list[dict],
    resume_text: str,
    profile: dict,
) -> list[dict]:
    answers = await map_fields_with_local_llm(fields, resume_text, profile)
    filled = []

    for field in fields:
        answer = answers.get(field["index"])
        if answer is None:
            continue

        locator = page.locator(FIELD_SELECTOR).nth(field["index"])
        if not await locator.is_visible() or not await locator.is_enabled():
            continue
        if (await locator.input_value()).strip():
            continue
        if field["tag"] == "select":
            options = field.get("options", [])
            option = next(
                (
                    candidate
                    for candidate in options
                    if candidate["label"].strip().casefold() == answer.casefold()
                    or (
                        candidate["value"]
                        and candidate["value"].strip().casefold() == answer.casefold()
                    )
                ),
                None,
            )
            if option is None or not option["value"]:
                continue
            try:
                await locator.select_option(value=option["value"])
            except PlaywrightError as error:
                logger.warning("Could not fill select field %r: %s", field["label"], error)
                continue
        else:
            try:
                await locator.fill(answer)
            except PlaywrightError as error:
                logger.warning("Could not fill field %r: %s", field["label"], error)
                continue

        filled.append({"index": field["index"], "label": field["label"]})

    return filled
