from pathlib import Path
import re
from pypdf import PdfReader
from docx import Document

def extract(path: Path) -> str:
    if path.suffix.lower()==".pdf": return "\n".join(p.extract_text() or "" for p in PdfReader(path).pages)
    if path.suffix.lower()==".docx": return "\n".join(p.text for p in Document(path).paragraphs)
    raise ValueError("Only PDF and DOCX are supported")

def profile(text: str) -> dict:
    email=re.search(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}",text)
    phone=re.search(r"(?:\+?\d[\d ()-]{7,}\d)",text)
    return {"full_name": next((x.strip() for x in text.splitlines() if x.strip()), None), "email":email.group(0) if email else None,"phone":phone.group(0) if phone else None,"location":None,"summary":None,"skills":[],"experience":[],"education":[],"certifications":[],"projects":[],"portfolio_url":None,"linkedin_url":None,"github_url":None}
