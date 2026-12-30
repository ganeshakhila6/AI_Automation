from pathlib import Path
import re
from pypdf import PdfReader
from docx import Document


SECTION_HEADINGS = {
    "professional summary": "summary",
    "career summary": "summary",
    "summary": "summary",
    "professional profile": "summary",
    "skills": "skills",
    "technical skills": "skills",
    "core skills": "skills",
    "key skills": "skills",
    "competencies": "skills",
    "core competencies": "skills",
    "professional experience": "experience",
    "work experience": "experience",
    "employment history": "experience",
    "career history": "experience",
    "experience": "experience",
    "education": "education",
    "projects": "projects",
    "certifications": "certifications",
    "certification": "certifications",
    "contact": None,
    "languages": None,
    "awards": None,
    "publications": None,
    "volunteering": None,
}
SECTION_HEADING_NAMES = sorted(SECTION_HEADINGS, key=len, reverse=True)


def is_valid_phone_number(value: object) -> bool:
    if not isinstance(value, str):
        return False
    value = value.strip()
    if not re.fullmatch(r"\+?[\d\s().-]+", value):
        return False
    digits = re.sub(r"\D", "", value)
    return 7 <= len(digits) <= 15


def extract(path: Path) -> str:
    if path.suffix.lower()==".pdf": return "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)
    if path.suffix.lower()==".docx":
        document = Document(path)
        sections = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                sections.append(" | ".join(cell.text.strip() for cell in row.cells if cell.text.strip()))
        return "\n".join(sections)
    raise ValueError("Only PDF and DOCX are supported")


def _section_header(line: str) -> tuple[bool, str | None, str]:
    for heading in SECTION_HEADING_NAMES:
        match = re.match(
            rf"^{re.escape(heading)}(?:\s*[:|-]\s*(.*))?$",
            line.strip(),
            re.IGNORECASE,
        )
        if match:
            return True, SECTION_HEADINGS[heading], (match.group(1) or "").strip()
    return False, None, ""


def _sections(text: str) -> dict[str, list[str]]:
    sections: dict[str, list[str]] = {}
    current_section = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        is_heading, section_name, inline_content = _section_header(line)
        if is_heading:
            if current_section == "skills" and section_name is None and inline_content:
                sections.setdefault("skills", []).append(line)
                continue
            current_section = section_name
            if section_name and inline_content:
                sections.setdefault(section_name, []).append(inline_content)
        elif current_section and line:
            sections.setdefault(current_section, []).append(line)
    return sections


INDIAN_STATES = (
    "Andhra Pradesh", "Arunachal Pradesh", "Assam", "Bihar", "Chhattisgarh",
    "Goa", "Gujarat", "Haryana", "Himachal Pradesh", "Jharkhand", "Karnataka",
    "Kerala", "Madhya Pradesh", "Maharashtra", "Manipur", "Meghalaya", "Mizoram",
    "Nagaland", "Odisha", "Orissa", "Punjab", "Rajasthan", "Sikkim",
    "Tamil Nadu", "Telangana", "Tripura", "Uttar Pradesh", "Uttarakhand",
    "West Bengal", "Andaman and Nicobar Islands", "Chandigarh",
    "Dadra and Nagar Haveli", "Daman and Diu", "Delhi", "Jammu and Kashmir",
    "Ladakh", "Lakshadweep", "Puducherry", "Pondicherry",
)


def infer_region(text: str) -> str | None:
    normalized = re.sub(r"\s+", " ", text or "").strip()
    for state in sorted(INDIAN_STATES, key=len, reverse=True):
        if re.search(rf"\b{re.escape(state)}\b", normalized, re.I):
            return "Orissa" if state == "Odisha" else state
    return None


def _clean_section_lines(lines: list[str]) -> list[str]:
    return [
        re.sub(r"^[\s•·*\-–—]+", "", line).strip()[:500]
        for line in lines
        if line.strip()
    ][:100]


def _extract_skills(lines: list[str]) -> list[str]:
    skills = []
    seen = set()
    for line in _clean_section_lines(lines):
        label, separator, values = line.partition(":")
        if separator and len(label.split()) <= 3:
            line = values
        for item in re.split(r"[,;|•]", line):
            skill = item.strip()
            normalized = skill.casefold()
            if skill and len(skill) <= 120 and normalized not in seen:
                skills.append(skill)
                seen.add(normalized)
            if len(skills) == 100:
                return skills
    return skills


def profile(text: str) -> dict:
    email = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text)
    phone = re.search(r"(?:\+?\d[\d ()-]{7,}\d)", text)
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    name_match = re.match(r"^(?:candidate\s+name|full\s+name|name)\s*[:|-]\s*(.+)$", first_line, re.IGNORECASE)
    first_name_match = re.search(
        r"(?im)^\s*(?:first|given|forename)\s+name\s*[:=|-]\s*(.+?)\s*$",
        text,
    )
    last_name_match = re.search(
        r"(?im)^\s*(?:(?:last|family)\s+name|surname)\s*[:=|-]\s*(.+?)\s*$",
        text,
    )
    first_name = first_name_match.group(1).strip() if first_name_match else None
    last_name = last_name_match.group(1).strip() if last_name_match else None
    labeled_name_line = re.match(
        r"^(?:(?:first|given|forename|last|family)\s+name|surname)\s*[:=|-]",
        first_line,
        re.IGNORECASE,
    )
    full_name = name_match.group(1).strip() if name_match else first_line
    if labeled_name_line:
        full_name = None
    if first_name and last_name:
        full_name = f"{first_name} {last_name}"
    if full_name:
        full_name = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "", full_name).strip(" |,")
    name_parts_source = "labeled" if first_name_match or last_name_match else None
    sections = _sections(text)
    location = None
    location_match = re.search(
        r"(?im)^\s*(?:location|address|current location|city)\s*[:\-]\s*(.+?)\s*$",
        text,
    )
    if location_match:
        location = location_match.group(1).strip(" |")
    if not location:
        for line in text.splitlines()[:12]:
            candidate = line.strip(" |,")
            if (
                "," in candidate
                and len(candidate) <= 80
                and not re.search(r"@|https?://|\d{5,}|structured outputs|mcp|skill|project|technology", candidate, re.I)
            ):
                location = candidate
                break
    region = infer_region(location or text)
    return {
        "full_name": full_name or None,
        "first_name": first_name,
        "last_name": last_name,
        "name_parts_source": name_parts_source,
        "email": email.group(0) if email else None,
        "phone": phone.group(0) if phone else None,
        "location": location,
        "state": region,
        "region": region,
        "province": region,
        "summary": "\n".join(_clean_section_lines(sections.get("summary", [])))[:2000] or None,
        "skills": _extract_skills(sections.get("skills", [])),
        "experience": _clean_section_lines(sections.get("experience", [])),
        "education": _clean_section_lines(sections.get("education", [])),
        "certifications": _clean_section_lines(sections.get("certifications", [])),
        "projects": _clean_section_lines(sections.get("projects", [])),
        "portfolio_url": None,
        "linkedin_url": None,
        "github_url": None,
    }


def merge_profile(text: str, saved_profile: dict) -> dict:
    merged = profile(text)
    saved = saved_profile or {}
    saved_name = saved.get("full_name")
    saved_name_parts_source = saved.get("name_parts_source")
    if isinstance(saved_name, str) and saved_name.strip():
        merged["full_name"] = saved_name.strip()

    for key, value in saved.items():
        if (
            key == "name_parts_source"
            and value not in ("labeled", "reviewed")
        ):
            continue
        if (
            key in {"first_name", "last_name"}
            and saved_name_parts_source not in ("labeled", "reviewed")
        ):
            continue
        if isinstance(value, list):
            combined = list(value)
            for item in merged.get(key, []):
                if item not in combined:
                    combined.append(item)
            if combined:
                merged[key] = combined
        elif value not in (None, ""):
            merged[key] = value
    return merged


def _profile_key(label: str) -> str:
    key = re.sub(r"[^a-z0-9]+", "_", label.strip().lower()).strip("_")
    return key[:80]


def supporting_profile(text: str) -> dict:
    """Extract labeled fields and table-like key/value rows from supporting DOCX text."""
    parsed = {}

    dob_match = re.search(
        r"(?is)"
        r"(?:q\d+[.\)]\s*)?"
        r"(?:what\s+is\s+(?:your\s+)?)?"
        r"(?:date\s+of\s+birth|dob|birth\s*date)"
        r"(?:[^?\n]*\?)?"
        r"(?:\s*(?:[:|=-])?\s*(?:dd\s*/\s*mm\s*/\s*yyyy)?\s*)?"
        r"(?:\n\s*A[.:\s]+)?"
        r"(\d{1,2}[/-]\d{1,2}[/-]\d{4}|\d{4}-\d{1,2}-\d{1,2})",
        text,
    )
    if dob_match:
        parsed["date_of_birth"] = dob_match.group(1).strip()

    password_match = re.search(
        r"(?im)^"
        r"\s*(?:q\d+[\.\)]\s*)?"
        r"(?:portal|job\s*(?:portal|application)?|account|login|candidate)?"
        r"\s*(?:password|passwd|passcode)"
        r"\s*(?:[:=\-|]|\bis\b)"
        r"\s*(.+?)\s*$",
        text,
    )
    if password_match:
        password_value = password_match.group(1).strip().strip("|")
        if (
            password_value
            and len(password_value) <= 1024
            and not re.search(
                r"\b(?:fill in|not provided|unknown|n/?a|none|leave blank)\b",
                password_value,
                re.I,
            )
        ):
            parsed["portal_password"] = password_value

    qa_password_match = re.search(
        r"(?im)"
        r"^\s*(?:q\d+[\.\)]\s*)?"
        r"(?:(?:what\s+is|please\s+provide|enter)\s+)?"
        r"(?:(?:your|the)\s+)?"
        r"(?:(?:portal|job\s*(?:portal|application)?|account|login|candidate|google|gmail)\s+)?"
        r"(?:password|passwd|passcode)\b[^\r\n]*"
        r"(?:\r?\n\s*a[.:\s]+|\s+a[.:\s]+)([^\r\n]+)",
        text,
    )
    if qa_password_match and "portal_password" not in parsed:
        password_value = qa_password_match.group(1).strip()
        if password_value and len(password_value) <= 1024 and not re.search(
            r"\b(?:fill in|not provided|unknown|n/?a|none|leave blank)\b",
            password_value,
            re.I,
        ):
            parsed["portal_password"] = password_value
    qa_matches = re.finditer(
        r"(?im)^Q\d+\.\s*(.+?)\s*\nA\.\s*(.+?)\s*(?=\nQ\d+\.\s*|\Z)",
        text,
    )
    for match in qa_matches:
        if re.search(r"\b(?:password|passwd|passcode)\b", match.group(1), re.I):
            continue
        key = _profile_key(match.group(1))
        value = match.group(2).strip()
        if key and value:
            parsed[key] = value

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if re.match(r"^https?://", line, re.I):
            continue

        separator = "|" if "|" in line else ":" if ":" in line else None
        if not separator:
            continue
        label, value = line.split(separator, 1)
        label = label.strip()
        value = value.strip().strip(" |")
        key = _profile_key(label)
        if key and value:
            parsed[key] = value

    aliases = {
        "linkedin": "linkedin_url",
        "linkedin_url": "linkedin_url",
        "linked_in": "linkedin_url",
        "linked_in_url": "linkedin_url",
        "github": "github_url",
        "github_url": "github_url",
        "git_hub": "github_url",
        "git_hub_url": "github_url",
        "current_location": "location",
        "city": "location",
        "address": "location",
        "what_is_your_full_name": "full_name",
        "what_is_your_first_name": "first_name",
        "what_is_your_given_name": "first_name",
        "what_is_your_forename": "first_name",
        "what_is_your_last_name": "last_name",
        "what_is_your_family_name": "last_name",
        "what_is_your_surname": "last_name",
        "what_is_your_email_address": "email",
        "what_is_your_phone_number": "phone",
        "what_is_your_current_total_ctc": "current_ctc",
        "what_is_your_expected_ctc": "expected_ctc",
        "what_is_your_notice_period": "notice_period_days",
        "how_much_relevant_ai_genai_experience_do_you_have": "relevant_experience",
        "how_much_total_experience_do_you_have": "total_experience",
        "what_is_your_current_address": "location",
        "current_address": "location",
        "what_is_your_permanent_address": "permanent_address",
        "state": "state",
        "region": "region",
        "province": "province",
        "what_is_your_gender": "gender",
        "what_is_your_disability": "disability",
        "do_you_have_a_disability": "disability",
        "what_is_your_veteran_status": "veteran_status",
        "what_is_your_race_ethnicity": "race_ethnicity",
        "how_did_you_hear_about_this_job": "how_did_you_hear",
        "have_you_previously_worked_for_this_company_or_its_group": "previous_employee",
        "what_is_your_nationality": "nationality",
        "what_is_your_date_of_birth_dd_mm_yyyy": "date_of_birth",
        "date_of_birth": "date_of_birth",
        "dob": "date_of_birth",
        "portal_password": "portal_password",
        "account_password": "portal_password",
        "login_password": "portal_password",
        "password": "portal_password",
    }
    normalized = {}
    for key, value in parsed.items():
        normalized_key = aliases.get(key, key)
        if (
            normalized_key == key
            and re.search(r"(?:linkedin|linked_in)", key)
            and re.search(r"(?:profile|url|link)", key)
        ):
            normalized_key = "linkedin_url"
        normalized[normalized_key] = value
    parsed = normalized
    if parsed.get("first_name") or parsed.get("last_name"):
        parsed["name_parts_source"] = "labeled"
    def q(pattern: str) -> str | None:
        for key, value in parsed.items():
            if re.search(pattern, key, re.I):
                return value
        return None

    full_name = q(r"(?:what.*full.*name|full_name)")
    current_ctc = q(r"(?:current.*total.*ctc|current_ctc)")
    expected_ctc = q(r"(?:expected.*ctc)")
    notice_period = q(r"(?:notice.*period)")
    if full_name:
        parsed["full_name"] = full_name
    if current_ctc:
        match = re.search(r"[\d,.]+", current_ctc)
        if match:
            rupees = match.group(0).replace(",", "")
            try:
                lakhs = float(rupees) / 100000
                parsed["current_ctc_lpa"] = f"{lakhs:.2f}".rstrip("0").rstrip(".")
            except ValueError:
                parsed["current_ctc_lpa"] = rupees
    if expected_ctc:
        match = re.search(r"[\d,.]+", expected_ctc)
        if match:
            rupees = match.group(0).replace(",", "")
            try:
                lakhs = float(rupees) / 100000
                parsed["expected_ctc_lpa"] = f"{lakhs:.2f}".rstrip("0").rstrip(".")
            except ValueError:
                parsed["expected_ctc_lpa"] = rupees
    if notice_period:
        match = re.search(r"\d+", notice_period)
        if match:
            parsed["notice_period_days"] = match.group(0)
    region = infer_region(
        " ".join(
            str(parsed.get(key) or "")
            for key in ("location", "permanent_address", "state", "region", "province")
        )
        + "\n"
        + text
    )
    if region:
        parsed["state"] = region
        parsed["region"] = region
        parsed["province"] = region
    alias_answers = {
        "gender": parsed.get("what_is_your_gender") or parsed.get("gender"),
        "disability": parsed.get("what_is_your_disability") or parsed.get("disability"),
        "veteran_status": parsed.get("what_is_your_veteran_status") or parsed.get("veteran_status"),
        "race_ethnicity": parsed.get("what_is_your_race_ethnicity") or parsed.get("race_ethnicity"),
        "how_did_you_hear": parsed.get("how_did_you_hear_about_this_job") or parsed.get("how_did_you_hear"),
        "previous_employee": parsed.get("have_you_previously_worked_for_this_company_or_its_group") or parsed.get("previous_employee"),
        "nationality": (
            parsed.get("what_is_your_nationality")
            or parsed.get("nationality")
        ),
    }
    parsed.update({
        key: value
        for key, value in alias_answers.items()
        if value not in (None, "")
    })
    if not is_valid_phone_number(parsed.get("phone")):
        parsed.pop("phone", None)
    return parsed


def merge_supporting_profile(text: str, saved_profile: dict) -> dict:
    merged = supporting_profile(text)
    merged.update({
        key: value
        for key, value in saved_profile.items()
        if value not in (None, "")
    })
    if not is_valid_phone_number(merged.get("phone")):
        merged.pop("phone", None)
    return merged


def redact_profile_secrets(
    profile_data: dict,
    secret_values: list[str],
) -> dict:
    secrets = [
        secret for secret in secret_values
        if isinstance(secret, str) and secret
    ]

    def redact(value):
        if isinstance(value, str):
            return None if any(secret in value for secret in secrets) else value
        if isinstance(value, dict):
            return {
                key: redacted
                for key, item in value.items()
                if (redacted := redact(item)) is not None
            }
        if isinstance(value, list):
            return [
                redacted
                for item in value
                if (redacted := redact(item)) is not None
            ]
        return value

    redacted_profile = redact(profile_data)
    return redacted_profile if isinstance(redacted_profile, dict) else {}


def extract_portal_password(profile_data: dict, text: str = "") -> str | None:
    if isinstance(profile_data, str):
        try:
            import json
            profile_data = json.loads(profile_data)
        except Exception:
            profile_data = {}
    for key in ("portal_password", "account_password", "login_password", "password"):
        value = str((profile_data or {}).get(key) or "").strip()
        if value and not re.search(
            r"\b(?:fill in|not provided|unknown|n/?a|none|leave blank)\b",
            value,
            re.I,
        ):
            return value
    direct_password = re.search(
        r"(?im)^"
        r"\s*(?:portal\s*password|job\s*portal\s*password|account\s*password|"
        r"login\s*password|candidate\s*password|password)\s*"
        r"(?:[:=\-|]\s*|\bis\s+)([^\r\n]+)$",
        text,
    )
    if direct_password:
        value = direct_password.group(1).strip().strip("| ")
        if value and not re.search(
            r"\b(?:fill in|not provided|unknown|n/?a|none|leave blank)\b",
            value,
            re.I,
        ):
            return value

    parsed = supporting_profile(text)
    for key in ("portal_password", "account_password", "login_password", "password"):
        value = str(parsed.get(key) or "").strip()
        if value and not re.search(
            r"\b(?:fill in|not provided|unknown|n/?a|none|leave blank)\b",
            value,
            re.I,
        ):
            return value
    return None


def redact_portal_password(text: str, password: str | None = None) -> str:
    """Remove credential values before candidate text is sent to external services."""
    if password:
        text = text.replace(password, "[REDACTED]")
    text = re.sub(
        r"(?im)^(\s*(?:q\d+[\.\)]\s*)?"
        r"(?:portal|job\s*(?:portal|application)?|account|login|candidate|google|gmail)?"
        r"\s*(?:password|passwd|passcode)\s*(?:[:=|\-]|\bis\b)\s*)[^\r\n]+$",
        r"\1[REDACTED]",
        text,
    )
    text = re.sub(
        r"(?im)(^\s*Q\d+[\.\)]\s*[^\r\n]*(?:password|passwd|passcode)[^\r\n]*"
        r"\r?\n\s*A[.:\s]+)[^\r\n]+",
        r"\1[REDACTED]",
        text,
    )
    return text
