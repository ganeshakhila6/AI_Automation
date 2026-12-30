from io import BytesIO
import re
from pathlib import Path
from xml.sax.saxutils import escape

from docx import Document
from pypdf import PdfReader, PdfWriter
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer


def _normalize_question(question: str) -> str:
    return " ".join(question.casefold().split())


def append_application_answers(
    file_data: bytes,
    filename: str,
    answers: list[dict],
    existing_text: str = "",
) -> tuple[bytes, str]:
    extension = Path(filename).suffix.casefold()
    if extension not in {".pdf", ".docx"}:
        raise ValueError("Supporting answers can only be appended to PDF or DOCX files.")

    base_number = max(
        (int(number) for number in re.findall(r"(?im)^Q(\d+)\.\s", existing_text)),
        default=0,
    )
    existing_questions = {
        _normalize_question(question)
        for question in re.findall(r"(?im)^Q\d+\.\s*(.+?)\s*$", existing_text)
    }
    appended_lines = []
    for answer in answers:
        question = str(answer.get("question") or "").strip()
        value = str(answer.get("answer") or "").strip()
        normalized_question = _normalize_question(question)
        if (
            question
            and value
            and normalized_question not in existing_questions
        ):
            base_number += 1
            existing_questions.add(normalized_question)
            appended_lines.extend((f"Q{base_number}. {question}", f"A. {value}", ""))
    if not appended_lines:
        return file_data, ""

    appended_text = "\n".join(appended_lines).rstrip()
    if extension == ".docx":
        document = Document(BytesIO(file_data))
        document.add_page_break()
        document.add_heading("Previously generated application answers", level=1)
        for index in range(0, len(appended_lines), 3):
            if index + 1 >= len(appended_lines):
                break
            document.add_paragraph(appended_lines[index])
            document.add_paragraph(appended_lines[index + 1])
        output = BytesIO()
        document.save(output)
        return output.getvalue(), appended_text

    appendix = BytesIO()
    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "SupportingAnswerTitle",
        parent=styles["Heading1"],
        textColor=colors.HexColor("#17324d"),
        spaceAfter=8 * mm,
    )
    body_style = ParagraphStyle(
        "SupportingAnswerBody",
        parent=styles["BodyText"],
        alignment=TA_LEFT,
        leading=15,
        spaceAfter=3 * mm,
    )
    story = [Paragraph("Previously generated application answers", title_style)]
    for index in range(0, len(appended_lines), 3):
        if index + 1 >= len(appended_lines):
            break
        story.extend((
            Paragraph(f"<b>{escape(appended_lines[index])}</b>", body_style),
            Paragraph(f"<b>A.</b> {escape(appended_lines[index + 1][3:])}", body_style),
            Spacer(1, 2 * mm),
        ))
    SimpleDocTemplate(
        appendix,
        pagesize=A4,
        rightMargin=20 * mm,
        leftMargin=20 * mm,
        topMargin=20 * mm,
        bottomMargin=20 * mm,
        title="Previously generated application answers",
    ).build(story)

    source_reader = PdfReader(BytesIO(file_data))
    appendix_reader = PdfReader(BytesIO(appendix.getvalue()))
    writer = PdfWriter()
    for page in source_reader.pages:
        writer.add_page(page)
    for page in appendix_reader.pages:
        writer.add_page(page)
    output = BytesIO()
    writer.write(output)
    return output.getvalue(), appended_text
