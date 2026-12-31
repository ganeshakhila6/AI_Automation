from pathlib import Path
import re
import ast
import json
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


def _clean_password_value(value: str) -> str:
    return value.rstrip("\r\n").rstrip("|")


def extract(path: Path) -> str:
    if path.suffix.lower()==".pdf": return "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)
    if path.suffix.lower()==".docx":
        document = Document(path)
        sections = [p.text for p in document.paragraphs if p.text.strip()]
        for table in document.tables:
            for row in table.rows:
                sections.append(" | ".join(cell.text.strip() for cell in row.cells if cell.text.strip()))
        sections.extend(
            relationship.target_ref
            for relationship in document.part.rels.values()
            if relationship.is_external
            and relationship.reltype.endswith("/hyperlink")
        )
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


def _split_name(full_name: str | None) -> tuple[str | None, str | None]:
    parts = (full_name or "").strip().split()
    if not parts:
        return None, None
    return parts[0], " ".join(parts[1:]) or None


def _structured_name_profile(text: str) -> dict:
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    if not first_line.startswith("{"):
        return {}
    try:
        parsed = json.loads(first_line)
    except (json.JSONDecodeError, TypeError):
        try:
            parsed = ast.literal_eval(first_line)
        except (SyntaxError, ValueError):
            return {}
    if not isinstance(parsed, dict):
        return {}

    aliases = {
        "first_name": ("firstName", "first_name", "given_name"),
        "last_name": ("lastName", "last_name", "surname"),
        "full_name": ("fullName", "full_name", "name"),
        "email": ("email", "emailAddress"),
        "phone": ("phone", "phoneNumber", "mobile"),
    }
    result = {}
    for target, keys in aliases.items():
        for key in keys:
            value = parsed.get(key)
            if isinstance(value, str) and value.strip():
                result[target] = value.strip()
                break
    if result.get("full_name"):
        first, last = _split_name(result["full_name"])
        result.setdefault("first_name", first)
        result.setdefault("last_name", last)
    elif result.get("first_name") or result.get("last_name"):
        result["full_name"] = " ".join(
            part
            for part in (result.get("first_name"), result.get("last_name"))
            if part
        )
    return result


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


def _extract_profile_url(text: str, pattern: str) -> str | None:
    match = re.search(pattern, text, re.IGNORECASE)
    if not match:
        return None
    value = match.group(0).rstrip(".,;:)]}")
    return value if value.lower().startswith(("http://", "https://")) else f"https://{value}"


def profile(text: str) -> dict:
    structured = _structured_name_profile(text)
    email = re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", text)
    phone = re.search(r"(?:\+?\d[\d ()-]{7,}\d)", text)
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    name_match = re.match(r"^(?:candidate\s+name|full\s+name|name)\s*[:|-]\s*(.+)$", first_line, re.IGNORECASE)
    full_name = (name_match.group(1) if name_match else first_line).strip()
    if structured:
        full_name = structured.get("full_name") or full_name
    full_name = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "", full_name).strip(" |,")
    first_name, last_name = _split_name(full_name)
    if structured:
        first_name = structured.get("first_name") or first_name
        last_name = structured.get("last_name") or last_name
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
        "email": structured.get("email") or (email.group(0) if email else None),
        "phone": structured.get("phone") or (phone.group(0) if phone else None),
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
        "linkedin_url": _extract_profile_url(
            text,
            r"(?:https?://)?(?:www\.)?linkedin\.com/(?:in|pub)/[^\s<>'\"]+",
        ),
        "github_url": _extract_profile_url(
            text,
            r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9-]+",
        ),
    }


def merge_profile(text: str, saved_profile: dict) -> dict:
    merged = profile(text)
    saved = saved_profile or {}
    saved_name = saved.get("full_name")
    if isinstance(saved_name, str) and saved_name.strip():
        merged["full_name"] = saved_name.strip()
        derived_first, derived_last = _split_name(saved_name)
        merged["first_name"] = saved.get("first_name") or derived_first
        merged["last_name"] = saved.get("last_name") or derived_last

    for key, value in saved.items():
        if key in {"first_name", "last_name", "full_name"} and not isinstance(value, str):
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
        r"(?im)"
        r"^\s*(?:q\d+[\.\)]\s*)?"
        r"(?:portal|job\s*(?:portal|application)?|account|login|candidate)?"
        r"\s*(?:password|passwd|passcode)"
        r"\s*(?:[:=\-|]|\bis\b)?"
        r"[^\S\r\n]*"
        r"([^\r\n]*)$",
        text,
    )
    if password_match:
        password_value = _clean_password_value(password_match.group(1))
        if not password_value:
            remaining = text[password_match.end():]
            for raw_line in remaining.splitlines():
                candidate = raw_line.strip()
                if not candidate:
                    continue
                if re.match(r"^q\d+[.\)]", candidate, re.I):
                    break
                candidate = re.sub(r"^A[.:]\s*", "", candidate, flags=re.I)
                password_value = _clean_password_value(candidate)
                break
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
        r"(?is)"
        r"(?:q\d+[\.\)]\s*)?"
        r"(?:what\s+is\s+(?:the\s+)?)?"
        r"(?:portal|job\s*(?:portal|application)?|account|login|candidate)?"
        r"\s*(?:password|passwd)\s*\?"
        r"\s*(?:a\.\s*)?([^\n\r]*)",
        text,
    )
    if qa_password_match and "portal_password" not in parsed:
        password_value = _clean_password_value(qa_password_match.group(1))
        if password_value and not re.search(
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
        "website": "portfolio_url",
        "personal_website": "portfolio_url",
        "personal_site": "portfolio_url",
        "portfolio": "portfolio_url",
        "portfolio_url": "portfolio_url",
        "current_location": "location",
        "city": "location",
        "address": "location",
        "phone": "phone",
        "phone_number": "phone",
        "mobile": "phone",
        "mobile_number": "phone",
        "telephone_number": "phone",
        "cell_phone": "phone",
        "contact_number": "phone",
        "country_code": "phone_country_code",
        "phone_country_code": "phone_country_code",
        "dialing_code": "phone_country_code",
        "dialling_code": "phone_country_code",
        "what_is_your_full_name": "full_name",
        "what_is_your_email_address": "email",
        "what_is_your_phone_number": "phone",
        "what_is_your_mobile_number": "phone",
        "what_is_your_current_total_ctc": "current_ctc",
        "what_is_your_expected_ctc": "expected_ctc",
        "what_is_your_notice_period": "notice_period_days",
        "how_much_relevant_ai_genai_experience_do_you_have": "relevant_experience",
        "how_much_total_experience_do_you_have": "total_experience",
        "total_experience": "total_experience",
        "experience_years": "experience_years",
        "experience_months": "experience_months",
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
        "what_is_your_nationality": "country",
        "what_is_your_country": "country",
        "work_authorization": "work_authorization",
        "legal_work_authorization": "work_authorization",
        "are_you_legally_authorized_to_work": "work_authorization",
        "visa_sponsorship": "visa_sponsorship",
        "require_visa_sponsorship": "visa_sponsorship",
        "will_you_require_visa_sponsorship": "visa_sponsorship",
        "preferred_location": "preferred_location",
        "referral": "referral",
        "referral_name": "referral_name",
        "referral_email": "referral_email",
        "country_of_residence": "country",
        "country_region_of_residence": "country",
        "country_region": "country",
        "residence_country": "country",
        "residing_country": "country",
        "current_country": "country",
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
        normalized[normalized_key] = value
    parsed = normalized
    def q(pattern: str) -> str | None:
        for key, value in parsed.items():
            if re.search(pattern, key, re.I):
                return value
        return None

    full_name = q(r"(?:what.*full.*name|full_name)")
    current_ctc = q(r"(?:current.*total.*ctc|current_ctc)")
    expected_ctc = q(r"(?:expected.*ctc)")
    notice_period = q(r"(?:notice.*period)")
    work_authorization = q(
        r"(?:legally.*authorized.*(?:work|employment)|work.*authorization)"
    )
    visa_sponsorship = q(
        r"(?:require.*visa.*sponsorship|visa.*sponsorship)"
    )
    preferred_location = q(r"(?:preferred.*location)")
    if full_name:
        parsed["full_name"] = full_name
        name_parts = full_name.split()
        parsed["first_name"] = name_parts[0]
        parsed["last_name"] = " ".join(name_parts[1:]) if len(name_parts) > 1 else None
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
    total_experience = q(r"(?:total.*experience|experience.*(?:years|months)|experience_years)")
    if total_experience:
        years_match = re.search(r"(\d+(?:\.\d+)?)\s*(?:years?|yrs?)", total_experience, re.I)
        months_match = re.search(r"(\d+)\s*(?:months?|mos?)", total_experience, re.I)
        if years_match:
            parsed["experience_years"] = str(int(float(years_match.group(1)))) if float(years_match.group(1)).is_integer() else years_match.group(1)
        if months_match:
            parsed["experience_months"] = months_match.group(1)
        parsed["total_experience"] = total_experience
    if work_authorization:
        parsed["work_authorization"] = work_authorization
    if visa_sponsorship:
        parsed["visa_sponsorship"] = visa_sponsorship
    if preferred_location:
        parsed["preferred_location"] = preferred_location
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
        "country": (
            parsed.get("what_is_your_country")
            or parsed.get("country_of_residence")
            or parsed.get("country_region_of_residence")
            or parsed.get("country_region")
            or parsed.get("residence_country")
            or parsed.get("residing_country")
            or parsed.get("current_country")
            or parsed.get("what_is_your_nationality")
            or parsed.get("country")
        ),
    }
    parsed.update({
        key: value
        for key, value in alias_answers.items()
        if value not in (None, "")
    })
    return parsed


def extract_portal_password(profile_data: dict, text: str = "") -> str | None:
    if isinstance(profile_data, str):
        try:
            import json
            profile_data = json.loads(profile_data)
        except Exception:
            profile_data = {}
    for key in ("portal_password", "account_password", "login_password", "password"):
        value = _clean_password_value(str((profile_data or {}).get(key) or ""))
        if value and not re.search(
            r"\b(?:fill in|not provided|unknown|n/?a|none|leave blank)\b",
            value,
            re.I,
        ):
            return value

    parsed = supporting_profile(text)
    for key in ("portal_password", "account_password", "login_password", "password"):
        value = _clean_password_value(str(parsed.get(key) or ""))
        if value and not re.search(
            r"\b(?:fill in|not provided|unknown|n/?a|none|leave blank)\b",
            value,
            re.I,
        ):
            return value
    return None
