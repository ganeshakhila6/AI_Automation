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


def extract(path: Path) -> str:
    if path.suffix.lower()==".pdf": return "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)
    if path.suffix.lower()==".docx": return "\n".join(p.text for p in Document(path).paragraphs)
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
    full_name = (name_match.group(1) if name_match else first_line).strip()
    full_name = re.sub(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", "", full_name).strip(" |,")
    first_name, last_name = _split_name(full_name)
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
    return {
        "full_name": full_name or None,
        "first_name": first_name,
        "last_name": last_name,
        "email": email.group(0) if email else None,
        "phone": phone.group(0) if phone else None,
        "location": location,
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
    if isinstance(saved_name, str) and saved_name.strip():
        merged["full_name"] = saved_name.strip()
        derived_first, derived_last = _split_name(saved_name)
        merged["first_name"] = saved.get("first_name") or derived_first
        merged["last_name"] = saved.get("last_name") or derived_last

    for key, value in saved.items():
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
