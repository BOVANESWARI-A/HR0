from io import BytesIO
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import base64
from xml.sax.saxutils import escape as xml_escape
from django.http import HttpResponse
from reportlab.lib import colors
from reportlab.lib.enums import TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import (
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
    KeepTogether,
    PageBreak,
    Flowable,
)

TEAL = colors.HexColor("#0b7a75")
INK = colors.HexColor("#1f2933")
MUTED = colors.HexColor("#5b6770")
LINE = colors.HexColor("#d9e0e3")
HEADER_BG = colors.HexColor("#eef6f5")
CARD_BG = colors.HexColor("#f8fafb")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
PAGE_WIDTH = 180 * mm
BODY_PAD = 8 * mm
INNER_WIDTH = PAGE_WIDTH - (2 * BODY_PAD)
LOGO_COL = 32 * mm
CONTENT_COL = INNER_WIDTH - LOGO_COL
IMAGES_DIR = Path(__file__).resolve().parent / "static" / "core" / "assets" / "images"


def _text(value, fallback="—"):
    if value is None:
        return fallback
    text = str(value).strip()
    return text if text else fallback


def _escape(value):
    return (
        _text(value)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace("\n", "<br/>")
    )


FILE_LABELS = {
    "personality_test_result": "Personality Test Result",
    "updated_resume": "Updated Resume",
    "identity_document": "MyKad/NRIC/Passport",
    "academic_certificate": "Academic Certificate",
    "payslips": "Pay Slip",
    "payslip": "Pay Slip",
    "payslip_1": "Pay Slip 1",
    "payslip_2": "Pay Slip 2",
    "payslip_3": "Pay Slip 3",
    "applicant_signature": "Applicant's Signatory",
    "pdpa_signature": "PDPA Consent Signatory",
    "macro_doc_1_1": "Passport Size Photo",
    "macro_doc_5_1": "Candidate's Signature",
}


def _pretty_field(name):
    key = (name or "").strip()
    if key in FILE_LABELS:
        return FILE_LABELS[key]
    return _text(key, "Document").replace("_", " ").title()


def _hr_view(ctx):
    """Office Use Only is included only in an explicitly HR/admin PDF."""
    if not isinstance(ctx, dict):
        return False
    role = str(ctx.get("role") or ctx.get("user_role") or ctx.get("request_role") or "").strip().lower()
    return role in {"hr", "human resources", "administration", "admin", "administrator"} or bool(
        ctx.get("is_hr") or ctx.get("is_admin") or ctx.get("hr_view")
    )


def _styles():
    base = getSampleStyleSheet()
    return {
        "brand": ParagraphStyle(
            "PdfBrand",
            parent=base["Title"],
            fontSize=16,
            textColor=TEAL,
            spaceAfter=2,
            alignment=TA_LEFT,
            leading=20,
        ),
        "subtitle": ParagraphStyle(
            "PdfSubtitle",
            parent=base["Normal"],
            fontSize=11,
            textColor=INK,
            spaceAfter=2,
            leading=14,
        ),
        "meta": ParagraphStyle(
            "PdfMeta",
            parent=base["Normal"],
            fontSize=9,
            textColor=MUTED,
            spaceAfter=8,
            leading=12,
        ),
        "section": ParagraphStyle(
            "PdfSection",
            parent=base["Heading2"],
            fontSize=11,
            textColor=TEAL,
            spaceBefore=0,
            spaceAfter=0,
            leading=14,
        ),
        "label": ParagraphStyle(
            "PdfLabel",
            parent=base["Normal"],
            fontSize=7.5,
            textColor=TEAL,
            leading=10,
            spaceAfter=1,
            fontName="Helvetica-Bold",
        ),
        "value": ParagraphStyle(
            "PdfValue",
            parent=base["Normal"],
            fontSize=9,
            textColor=INK,
            leading=12,
        ),
        "body": ParagraphStyle(
            "PdfBody",
            parent=base["Normal"],
            fontSize=8.5,
            textColor=INK,
            leading=12,
            spaceAfter=4,
        ),
        "muted": ParagraphStyle(
            "PdfMuted",
            parent=base["Normal"],
            fontSize=8,
            textColor=MUTED,
            leading=11,
        ),
        "banner": ParagraphStyle(
            "PdfBanner",
            parent=base["Normal"],
            fontSize=8,
            textColor=MUTED,
            leading=11,
        ),
        "table_head": ParagraphStyle(
            "PdfTableHead",
            parent=base["Normal"],
            fontSize=8,
            textColor=colors.white,
            fontName="Helvetica-Bold",
            leading=11,
        ),
    }


def _empty():
    return Paragraph("&nbsp;", ParagraphStyle("PdfEmpty", fontSize=1, leading=1))


def _field(styles, label, value):
    return Paragraph(
        f'<font name="Helvetica-Bold" size="7.5" color="#0b7a75">{_escape(label).upper()}</font><br/>{_escape(value)}',
        styles["value"],
    )


def _static_image(filename, max_width=32 * mm, max_height=32 * mm):
    if not filename:
        return None
    path = IMAGES_DIR / filename
    if not path.exists():
        try:
            from django.contrib.staticfiles import finders

            found = finders.find(f"core/assets/images/{filename}")
            path = Path(found) if found else None
        except Exception:
            path = None
    if not path or not Path(path).exists():
        return None
    try:
        return _scaled_image(str(path), max_width, max_height)
    except Exception:
        return None
def _field_grid(styles, items, columns=3, width=CONTENT_COL):
    if not items:
        return Spacer(1, 1)

    col_width = width / columns

    cells = [
        _field(styles, label, value)
        for label, value in items
    ]

    while len(cells) % columns:
        cells.append(_empty())

    rows = [
        cells[index:index + columns]
        for index in range(0, len(cells), columns)
    ]

    table = Table(
        rows,
        colWidths=[col_width] * columns,
        splitByRow=1,
        repeatRows=0,
    )

    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("BACKGROUND", (0, 0), (-1, -1), colors.white),
    ]))

    return table


def _section(styles, title, *flowables, logo=None, top_logo=None, logo_width=32 * mm, logo_height=32 * mm):
    header = Table(
        [[Paragraph(_escape(title), styles["section"])]],
        colWidths=[PAGE_WIDTH],
    )
    header.keepWithNext = True
    header.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), HEADER_BG),
        ("LEFTPADDING", (0, 0), (-1, -1), 8),
        ("RIGHTPADDING", (0, 0), (-1, -1), 8),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("BOX", (0, 0), (-1, -1), 0.4, LINE),
    ]))
    body_content = []
    for item in flowables:
        if item is None:
            continue
        if isinstance(item, (list, tuple)):
            body_content.extend([[sub] for sub in item if sub is not None])
        else:
            body_content.append([item])
    if not body_content:
        body_content = [[Spacer(1, 2)]]
    content_width = CONTENT_COL if logo else INNER_WIDTH
    content = Table(body_content, colWidths=[content_width], splitByRow=1)
    content.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    logo_img = _static_image(logo, logo_width, logo_height)
    banner_logo = _static_image(top_logo, 120 * mm, 18 * mm) if top_logo else None
    parts = []
    if banner_logo:
        parts.append(banner_logo)
    if logo_img:
        pair = Table([[logo_img, content]], colWidths=[LOGO_COL, CONTENT_COL])
        pair.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (0, 0), 8),
            ("RIGHTPADDING", (1, 0), (1, 0), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        parts.append(pair)
    else:
        parts.append(content)
    inner = Table([[part] for part in parts], colWidths=[INNER_WIDTH])
    inner.setStyle(TableStyle([
        ("ALIGN", (0, 0), (-1, 0), "CENTER"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    body = Table([[inner]], colWidths=[PAGE_WIDTH])
    body.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
        ("BOX", (0, 0), (-1, -1), 0.4, LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), BODY_PAD),
        ("RIGHTPADDING", (0, 0), (-1, -1), BODY_PAD),
        ("TOPPADDING", (0, 0), (-1, -1), 8),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return [header, body, Spacer(1, 8)]


def _banner(styles, text, width=CONTENT_COL):
    table = Table(
        [[Paragraph(_escape(text), styles["banner"])]],
        colWidths=[width],
    )
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#edf1f3")),
        ("LEFTPADDING", (0, 0), (-1, -1), 6),
        ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _qa(styles, question, answer):
    return [
        Paragraph(question, styles["body"]),
        Paragraph(_escape(answer), styles["value"]),
        Spacer(1, 4),
    ]


def _uploaded_path(uploaded):
    if not uploaded or not getattr(uploaded, "file", None):
        return ""
    try:
        path = uploaded.file.path
    except Exception:
        return ""
    return path if path and Path(path).exists() else ""


def _uploaded_name(uploaded):
    if not uploaded or not getattr(uploaded, "file", None):
        return ""
    return Path(getattr(uploaded.file, "name", "") or "").name


class _FixedLogo(Flowable):
    """ReportLab flowable with a hard layout box for company logos.

    ReportLab must never use the source image pixel dimensions to calculate
    the table row height.  The flowable reports only its fixed box size and
    draws the source image proportionally inside that box.
    """
    def __init__(self, path, max_width, max_height):
        super().__init__()
        from PIL import Image as PilImage

        self.path = str(path)
        self.max_width = float(max_width)
        self.max_height = float(max_height)
        with PilImage.open(self.path) as image:
            width, height = image.size
        if not width or not height:
            raise ValueError("Invalid image size")
        scale = min(self.max_width / float(width), self.max_height / float(height))
        self.draw_width = width * scale
        self.draw_height = height * scale
        self.width = self.max_width
        self.height = self.max_height

    def wrap(self, availWidth, availHeight):
        return min(self.width, availWidth), self.height

    def draw(self):
        x = (self.width - self.draw_width) / 2.0
        y = self.height - self.draw_height
        self.canv.drawImage(
            ImageReader(self.path),
            x, y,
            width=self.draw_width,
            height=self.draw_height,
            preserveAspectRatio=True,
            mask="auto",
        )

def _scaled_image(path, max_width, max_height):
    return _FixedLogo(path, max_width, max_height)


def _file_flowable(styles, uploaded, max_width=70 * mm, max_height=40 * mm):
    if not uploaded or not getattr(uploaded, "file", None):
        return Paragraph("No file uploaded", styles["muted"])
    path = _uploaded_path(uploaded)
    name = _uploaded_name(uploaded)
    ext = Path(name).suffix.lower()
    if path and ext in IMAGE_EXTS:
        try:
            return _scaled_image(path, max_width, max_height)
        except Exception:
            pass
    label = _pretty_field(getattr(uploaded, "field_name", "") or "Document")
    kind = ext.replace(".", "").upper() or "FILE"
    return Paragraph(
        f"{_escape(label)}: {_escape(name or 'Uploaded file')} ({_escape(kind)})",
        styles["muted"],
    )


def _file_card(styles, title, uploaded, max_width=62 * mm, max_height=36 * mm):
    inner = Table(
        [
            [Paragraph(_escape(title).upper(), styles["label"])],
            [_file_flowable(styles, uploaded, max_width=max_width, max_height=max_height)],
        ],
        colWidths=[None],
    )
    inner.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 1),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
    ]))
    return inner


def _file_grid(styles, items, columns=3, width=CONTENT_COL, max_height=36 * mm):
    if not items:
        return Spacer(1, 1)
    col_width = width / columns
    cells = [_file_card(styles, title, uploaded, max_width=max(18 * mm, col_width - 10 * mm), max_height=max_height) for title, uploaded in items]
    while len(cells) % columns:
        cells.append(_empty())
    rows = [cells[index:index + columns] for index in range(0, len(cells), columns)]
    table = Table(rows, colWidths=[col_width] * columns)
    table.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _first_file(files, *names):
    for name in names:
        uploaded = files.get(name)
        if uploaded:
            return uploaded
    return None


def _yes_no(first, second):
    return _text(first or second)


def _pdf_readers():
    try:
        from pypdf import PdfReader, PdfWriter
        return PdfReader, PdfWriter
    except ImportError:
        try:
            from PyPDF2 import PdfReader, PdfWriter
            return PdfReader, PdfWriter
        except ImportError:
            return None, None


def _is_inline_only_upload(uploaded):
    """Keep signature and passport-size photos in their designated form fields."""
    field = str(getattr(uploaded, "field_name", "") or "").casefold()
    name = _uploaded_name(uploaded).casefold()
    return any(token in field or token in name for token in (
        "signature", "signatory", "passport_photo", "passport photo", "passport size"
    ))


def _image_upload_as_pdf(path):
    """Render one uploaded image onto one full A4 page without cropping."""
    from PIL import Image as PILImage, ImageOps
    output = BytesIO()
    page_w, page_h = A4
    margin = 12 * mm
    with PILImage.open(path) as original:
        image = ImageOps.exif_transpose(original).convert("RGB")
        iw, ih = image.size
        if not iw or not ih:
            return b""
        scale = min((page_w - 2 * margin) / iw, (page_h - 2 * margin) / ih)
        dw, dh = iw * scale, ih * scale
        x, y = (page_w - dw) / 2, (page_h - dh) / 2
        pdf = pdf_canvas.Canvas(output, pagesize=A4)
        pdf.drawImage(ImageReader(image), x, y, width=dw, height=dh,
                      preserveAspectRatio=True, mask="auto")
        pdf.showPage()
        pdf.save()
    return output.getvalue()


def _convert_office_upload(path, output_dir):
    office = shutil.which("libreoffice") or shutil.which("soffice")
    if not office:
        return b""
    try:
        result = subprocess.run(
            [office, "--headless", "--convert-to", "pdf", "--outdir", output_dir, path],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90, check=False,
        )
        converted = Path(output_dir) / (Path(path).stem + ".pdf")
        if result.returncode == 0 and converted.exists():
            return converted.read_bytes()
    except Exception:
        pass
    return b""


def _append_uploaded_pdfs(form_pdf_bytes, uploaded_files):
    """Append every supporting upload after the form, with one A4 page per image."""
    PdfReader, PdfWriter = _pdf_readers()
    if not PdfReader or not PdfWriter or not uploaded_files:
        return form_pdf_bytes
    writer = PdfWriter()
    temp_root = tempfile.mkdtemp(prefix="candidate_uploads_")
    try:
        for page in PdfReader(BytesIO(form_pdf_bytes)).pages:
            writer.add_page(page)
        for index, uploaded in enumerate(uploaded_files):
            if _is_inline_only_upload(uploaded):
                continue
            path = _uploaded_path(uploaded)
            if not path:
                continue
            ext = Path(_uploaded_name(uploaded)).suffix.casefold()
            attachment = b""
            try:
                if ext == ".pdf":
                    attachment = Path(path).read_bytes()
                elif ext in IMAGE_EXTS:
                    attachment = _image_upload_as_pdf(path)
                elif ext in {".doc", ".docx", ".odt", ".rtf", ".txt"}:
                    item_dir = tempfile.mkdtemp(prefix=f"upload_{index}_", dir=temp_root)
                    attachment = _convert_office_upload(path, item_dir)
                if attachment:
                    for page in PdfReader(BytesIO(attachment)).pages:
                        writer.add_page(page)
            except Exception:
                # Ignore a corrupt individual upload without failing the application PDF.
                continue
        output = BytesIO()
        writer.write(output)
        return output.getvalue()
    except Exception:
        return form_pdf_bytes
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def _on_page(canvas, doc):
    """Draw a neutral page footer without Stalwart branding."""
    canvas.saveState()
    canvas.setStrokeColor(LINE)
    canvas.setLineWidth(0.4)
    canvas.line(15 * mm, 10 * mm, A4[0] - 15 * mm, 10 * mm)
    canvas.setFillColor(MUTED)
    canvas.setFont("Helvetica", 8)
    canvas.drawRightString(A4[0] - 15 * mm, 6.5 * mm, f"Page {doc.page}")
    canvas.restoreState()


def _brand_header(styles, company, form_slug, position_applied=""):
    """Render the correct company logo/name and a clean application title."""
    slug = (form_slug or "").lower()
    company_lower = (company or "").lower()
    is_tecforte = slug == "tecforte" or "tecforte" in company_lower

    if is_tecforte:
        logo_name = "company-tecforte.png"
        logo_width, logo_height = 62 * mm, 22 * mm
        company_name = "Tecforte Sdn Bhd (680593-P)"
        address = (
            "B-8-3 Block B, West, PJ8 Office,<br/>"
            "No. 23 Jalan Barat, Seksyen 8,<br/>"
            "46050 Petaling Jaya, Selangor, Malaysia<br/>"
            "Tel: 603-7960 5009 &nbsp; Fax: 603-7960 5010<br/>"
            "info@tecforte.com &nbsp; | &nbsp; www.tecforte.com"
        )
        company_style = ParagraphStyle(
            "TecforteCompanyName", parent=styles["subtitle"],
            fontName="Helvetica-Bold", fontSize=11, leading=14,
            textColor=INK, alignment=TA_RIGHT,
        )
        address_style = ParagraphStyle(
            "TecforteAddress", fontName="Helvetica", fontSize=7.5,
            leading=9.5, textColor=INK, alignment=TA_RIGHT,
        )
        # Keep the existing logo on the left and push the full address block
        # to the far right edge of the header.
        # The TecForte logo already provides the company branding.
        # Keep only the address block on the right so the company name is
        # not rendered a second time in the PDF header.
        right = Table([
            [Paragraph(address, address_style)],
        ], colWidths=[112 * mm])
        right.setStyle(TableStyle([
            ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        logo = _static_image(logo_name, logo_width, logo_height)
        header_row = Table(
            [[logo or Paragraph("TEC FORTE", styles["brand"]), right]],
            colWidths=[68 * mm, 112 * mm],
        )
    else:
        if slug == "insitemy" or "insite" in company_lower:
            logo_name = "company-insitemy.jpg"
            logo_width, logo_height = 43 * mm, 18 * mm
            display_name = "InsiteMY Sdn Bhd"
        else:
            logo_name = "company-macrokiosk.png"
            logo_width, logo_height = 55 * mm, 15 * mm
            display_name = "MacroKiosk Sdn Bhd"
        logo = _static_image(logo_name, logo_width, logo_height)
        name_style = ParagraphStyle(
            "CompanyName", parent=styles["subtitle"],
            fontName="Helvetica-Bold", fontSize=12, leading=15,
            alignment=TA_LEFT, textColor=INK,
        )
        # Company name is intentionally placed immediately beside the logo;
        # no duplicate right-aligned company text is shown.
        header_row = Table(
            [[logo or Paragraph(display_name, styles["brand"]),
              Paragraph(_escape(display_name), name_style)]],
            colWidths=[65 * mm, 105 * mm],
        )

    header_row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    title_style = ParagraphStyle(
        "EmploymentApplicationTitle", fontName="Helvetica-Bold",
        fontSize=13, leading=16, alignment=1, textColor=INK,
        spaceBefore=5, spaceAfter=9,
    )
    title = Paragraph("EMPLOYMENT APPLICATION FORM", title_style)
    elements = []
    is_macro = not is_tecforte and not (slug == "insitemy" or "insite" in company_lower)
    if is_macro:
        confidential_style = ParagraphStyle(
            "MacroKioskConfidential", fontName="Helvetica-Bold",
            fontSize=8, leading=10, alignment=TA_RIGHT, textColor=MUTED,
        )
        confidential_row = Table(
            [[Paragraph("Private &amp; Confidential", confidential_style)]],
            colWidths=[PAGE_WIDTH],
        )
        confidential_row.setStyle(TableStyle([
            ("ALIGN", (0, 0), (-1, -1), "RIGHT"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        elements.append(confidential_row)
    elements.extend([header_row, title])

    if not is_tecforte and str(position_applied or "").strip():
        position_style = ParagraphStyle(
            "PositionAppliedValue", parent=styles["value"],
            fontSize=9, leading=12, textColor=INK,
        )
        position_label = Paragraph(
            '<font name="Helvetica-Bold" color="#0b7a75">POSITION APPLIED FOR</font>',
            styles["label"],
        )
        position_value = Paragraph(_escape(position_applied), position_style)
        position_box = Table([[position_label, position_value]], colWidths=[PAGE_WIDTH / 2, PAGE_WIDTH / 2])
        position_box.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.6, LINE),
            ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
        ]))
        elements.append(position_box)
    elements.append(Spacer(1, 4))
    return KeepTogether(elements)


def _build_insite(styles, app, ctx):
    pi = ctx.get("pi") or {}
    iq = ctx.get("iq") or {}
    consent = ctx.get("consent") or {}
    emp = ctx.get("emp") or {}
    ref = ctx.get("ref") or {}
    decl = ctx.get("decl") or {}
    files = ctx.get("files_by_field") or {}
    story = []
    story.extend(_section(styles, "Personal Information", _field_grid(styles, [
        ("Name", pi.get("name") or (app.candidate.full_name if app.candidate else "")),
        ("NRIC/Passport No", pi.get("passportnumber")),
        ("Nationality", pi.get("nationality")),
        ("Date of Birth", pi.get("dob")),
        ("Age", pi.get("age")),
        ("Gender", pi.get("gender")),
        ("Marital Status", pi.get("marital_status")),
    ], 3), logo="personal-details.png"))
    story.extend(_section(
        styles,
        "Address Information",
        _banner(styles, "Residential Address"),
        _field_grid(styles, [
            ("Address", pi.get("residential_address")),
            ("City", pi.get("residential_city")),
            ("State", pi.get("residential_state")),
            ("Country", pi.get("residential_country")),
            ("Pincode", pi.get("residential_pincode")),
        ], 3),
        _banner(styles, "Permanent Address"),
        _field_grid(styles, [
            ("Address", pi.get("permanent_address")),
            ("City", pi.get("permanent_city")),
            ("State", pi.get("permanent_state")),
            ("Country", pi.get("permanent_country")),
            ("Pincode", pi.get("permanent_pincode")),
        ], 3),
        logo="address.png",
    ))
    story.extend(_section(styles, "Personal Health Metrics", _field_grid(styles, [
        ("Height (CMS)", f"{pi.get('height')} CMS" if pi.get("height") else "—"),
        ("Weight (KG)", f"{pi.get('weight')} KG" if pi.get("weight") else "—"),
        ("BMS (Body Mass Index)", pi.get("bms")),
    ]), logo="personal-health-metrics.png"))
    story.extend(_section(styles, "Contact Information", _field_grid(styles, [
        ("Email Address", pi.get("email") or (app.candidate.email if app.candidate else "")),
        ("Phone Number", pi.get("phone") or (app.candidate.phone if app.candidate else "")),
    ], 2), logo="contact-information.png"))
    story.extend(_section(styles, "Others", _field_grid(styles, [
        ("Do you have any special medical condition?", pi.get("medical_display")),
        ("Have you been convicted of a criminal offence (felony or mis-demeanour)?", pi.get("criminal_display")),
    ], 2), logo="others.png"))
    story.extend(_section(
        styles,
        "IQ Test",
        Paragraph(
            "Participation in the IQ test is part of our evaluation process to assess cognitive abilities and problem-solving skills relevant to the position.",
            styles["muted"],
        ),
    ))
    story.extend(_section(styles, "Part A: IQ Test",
        _qa(styles, "<b>1.</b> At a conference, 12 members shook hands with each other before &amp; after the meeting. How many total numbers of handshakes occurred?", iq.get("iq_q1")),
        _qa(styles, "<b>2 (a).</b> A fisherman has 5 fishes (namely A, B, C, D, E) each having a different weight.", iq.get("iq_q2")),
        _qa(styles, "<b>2 (b).</b> Which of the following is the lightest?", iq.get("iq_q3")),
        _qa(styles, "<b>3.</b> Which number should come next in the series 1, 3, 6, 10, 15, ......", iq.get("iq_q4")),
        _qa(styles, "<b>4.</b> If 10 people can do a piece of work in 5 days, working 2 hours a day; how long will 2 people take to do the same work, working 5 hours a day?", iq.get("iq_q5")),
        _qa(styles, "<b>5.</b> 87 kg of potatoes are distributed in two boxes. One box weighs 11 kg less than the other one. How many kilograms of potatoes does the lighter box contain?", iq.get("iq_response_1")),
        logo="iq-test-1.png",
    ))
    story.extend(_section(styles, "Part B: Programming Test",
        _qa(styles, '<b>1.</b> Please write a simple module using "do while…. Loop" to display the following result:', iq.get("iq_response_2")),
        logo="iq-test-2.png",
    ))
    story.extend(_section(styles, "Part C: SQL Test",
        _qa(styles, '<b>1.</b> Please write the SQL statement to display record with "Title" as "Pn".', iq.get("iq_response_3")),
        _qa(styles, '<b>2.</b> Please write the SQL statement to display "Customer" name start with "H".', iq.get("iq_response_4")),
        _qa(styles, '<b>3.</b> Please write the SQL statement to find the sum of all "OrderPrice" fields group individual customer.', iq.get("iq_response_5")),
        _qa(styles, '<b>4.</b> Please write the SQL statement to display the records for "OrderDate" is belong to year 2009 only.', iq.get("iq_response_6")),
        _qa(styles, '<b>5.</b> Please write the SQL statement to display "Customer" name only and this query must avoid retrieving duplicate "Customer" name.', iq.get("iq_response_7")),
        logo="iq-test-3.png",
    ))
    story.extend(_section(styles, "Consent Form",
        Paragraph(
            f'I <b>{_escape(consent.get("consentname") or (app.candidate.full_name if app.candidate else ""))}</b> hereby authorize Insite MY Systems Sdn Bhd (the "Company") of Unit 17-11, Level 17, Tower A, Vertical Business Suite, Avenue 3 Bangsar South, No 8 Jalan Kerinchi, 59200 Kuala Lumpur. A telephone facsimile (fax) or scan copies of this consent shall be considered as valid as the original consent.',
            styles["body"],
        ),
        Paragraph("I hereby consent to the Company's verification of all the information I have provided on my application form, medical histories, background records, and CTOS checks on a continuing basis.", styles["body"]),
        _field_grid(styles, [
            ("Applicant Name", consent.get("appname") or (app.candidate.full_name if app.candidate else "")),
            ("Applicant NRIC", consent.get("nric") or pi.get("passportnumber")),
            ("Dated", consent.get("date")),
        ]),
        logo="consent-form.png",
        top_logo="insitemy-consent-logo.png",
    ))
    story.extend(_section(
        styles,
        "Documents Submission",
        _file_grid(styles, [
            ("Personality Test Result", files.get("personality_test_result")),
            ("Updated Resume", files.get("updated_resume")),
            ("MyKad/NRIC/Passport", files.get("identity_document")),
            ("Academic Certificate", files.get("academic_certificate")),
        ], 3, width=CONTENT_COL),
        _banner(styles, "Last 3 Months Payslip", width=CONTENT_COL),
        _file_grid(styles, [
            ("Pay Slip 1", files.get("payslips") or files.get("payslip") or files.get("payslip_1")),
            ("Pay Slip 2", files.get("payslip_2") or files.get("payslips_2")),
            ("Pay Slip 3", files.get("payslip_3") or files.get("payslips_3")),
        ], 3, width=CONTENT_COL),
    ))
    story.extend(_section(styles, "Employment Expectations", _field_grid(styles, [
        ("Willing to Travel", emp.get("willing_to_travel")),
        ("Willing to Relocate", emp.get("willing_to_relocate")),
        ("Possess Own Transport", emp.get("own_transport")),
        ("Last Drawn Salary (RM)", emp.get("lastsalary")),
        ("Expected Salary (RM)", emp.get("expectedsalary")),
        ("Notice Period / Availability", emp.get("notice_period")),
        ("If you are refer by an Stalwart Business Solutions staff, please state his/her name", emp.get("stalwart_referral")),
    ]), logo="employment-expectations.png"))
    story.extend(_section(
        styles,
        "References Details",
        _banner(styles, "Reference 1"),
        _field_grid(styles, [
            ("Name", ref.get("ref1name")),
            ("Position", ref.get("ref1pos")),
            ("Company", ref.get("ref1com")),
            ("Email Address", ref.get("ref1email")),
            ("Phone Number", ref.get("ref1phn")),
        ]),
        _banner(styles, "Reference 2"),
        _field_grid(styles, [
            ("Name", ref.get("ref2name")),
            ("Position", ref.get("ref2pos")),
            ("Company", ref.get("ref2com")),
            ("Email Address", ref.get("ref2email")),
            ("Phone Number", ref.get("ref2phn")),
        ]),
        logo="reference-details.png",
    ))
    story.extend(_section(styles, "Applicant Declaration",
        Paragraph("I certify that information contained in this application is true and complete. I understand that false information may be grounds for not hiring me or for immediate termination of the employment at any point in the future if I am hired. I authorize the verification of any or all information listed above.", styles["body"]),
        _field_grid(styles, [
            ("Applicant's Name", decl.get("declaration_appname") or decl.get("appname") or (app.candidate.full_name if app.candidate else "")),
            ("Applicant's Place", decl.get("appplace")),
            ("Date Applied", decl.get("dateapplied")),
        ], width=CONTENT_COL),
        _file_card(styles, "Applicant's Signatory", files.get("applicant_signature")),
    ))
    return story


def _build_tecforte(styles, app, ctx):
    """Render TecForte's own submitted fields instead of the Macro Kiosk layout."""
    data = app.data if isinstance(app.data, dict) else {}
    fields = data.get("tecforte_application")
    if not isinstance(fields, dict):
        fields = data  # legacy submissions saved before the dedicated section existed
    files = ctx.get("files_by_field") or {}

    labels = {
        "position_applied_for": "Position Applied For",
        "date": "Application Date",
        "employee_referral_employee_name_and_work_location": "Employee Referral",
        "direct_job_portal_newspaper_e_mail_hr_recruiter": "Direct Source",
        "third_party_agency_name": "Third Party Agency Name",
        "others_please_specify": "Other Source",
        "full_name": "Full Name", "birthdate": "Birthdate",
        "birthplace_city_state": "Birthplace (City, State)", "age": "Age",
        "i_c_no_new": "I/C No. (New)", "i_c_no_old": "I/C No. (Old)",
        "race": "Race", "marital_status": "Marital Status",
        "name_of_spouse": "Name of Spouse", "no_of_children": "No. of Children",
        "epf_no": "EPF No.", "socso_no": "SOCSO No.", "income_tax_no": "Income Tax No.",
        "address": "Contact Address", "permanent_tel_home": "Contact Home Telephone",
        "tel_office": "Office Telephone", "tel_mobile": "Mobile Telephone",
        "permanent_fax_number": "Contact Fax", "e_mail": "Email",
        "home_address": "Permanent Address", "tel_home": "Permanent Home Telephone ",
        "fax_number": "Permanent Fax",
        "driving_licence_classes_a_b_b1_b2_c_d_e_e1_e2_f_g_h_i": "Driving Licence Classes",
        "expected_salary": "Expected Salary", "date_of_commencement": "Date of Commencement",
        "notice_of_termination": "Notice of Termination",
        "signature_of_applicant": "Signature of Applicant", "declaration_date": "Declaration Date",
        "health_job_denied": "Job on Health Grounds", "health_job_denied_details": "Job on Health Grounds - Details & Date",
        "health_heart": "Heart Conditions / Blood Pressure", "health_heart_details": "Heart Conditions - Details & Date",
        "health_migraine": "Migraine / Persistent Headaches", "health_migraine_details": "Migraine - Details & Date",
        "health_eye": "Eye Conditions", "health_eye_details": "Eye Conditions - Details & Date",
        "health_ear": "Ear Conditions", "health_ear_details": "Ear Conditions - Details & Date",
        "health_alcohol_drug": "Alcohol / Drug Problems", "health_alcohol_drug_details": "Alcohol / Drug Problems - Details & Date",
        "health_mental_stress": "Mental Illness / Stress Related Problems", "health_mental_stress_details": "Mental / Stress Problems - Details & Date",
        "health_specialist_operation": "Specialist / Operations", "health_specialist_operation_details": "Specialist / Operations - Details & Date",
        "health_hospital": "Hospitalisation", "health_hospital_details": "Hospitalisation - Details & Date",
        "health_treatment": "Current Medical Treatment", "health_treatment_details": "Current Treatment - Details & Date",
        "health_medication": "Regular Medication", "health_medication_details": "Regular Medication - Details & Date",
        "health_covid_vaccine": "2 Covid-19 Vaccine Dosages", "health_covid_vaccine_date": "Covid-19 Vaccine Date",
        "health_other_issues": "Other Health Issues", "health_other_issues_details": "Other Health Issues - Details & Date",
        "health_pregnant": "Pregnancy", "health_pregnant_months": "Pregnancy - Months",
        "health_medical_leave_last_year": "Medical Leave - Last Year (Days)", "health_medical_leave_year_before": "Medical Leave - Year Before Last Year (Days)",
        "health_declaration_full_name": "Health Declaration Full Name", "health_declaration_signature": "Health Declaration Signature", "health_declaration_date": "Health Declaration Date",
    }

    def value_for(key):
        value = fields.get(key)
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(item) for item in value if str(item).strip())
        return value

    def group_items(keys):
        result = []
        for key in keys:
            value = value_for(key)
            if value is None or not str(value).strip():
                continue
            label = labels.get(key, key.replace("___", " / ").replace("_", " ").title())
            result.append((label, value))
        return result

    def matching(prefixes):
        keys = []
        for key in fields:
            if any(key.startswith(prefix) for prefix in prefixes):
                keys.append(key)
        return sorted(keys, key=lambda item: (
            int(re.search(r"_(\d+)$", item).group(1))
            if re.search(r"_(\d+)$", item) else 0,
            item,
        ))

    story = []

    story.extend(_section(styles, "Position Applied", _field_grid(styles, group_items([
        "position_applied_for", "date",
        "employee_referral_employee_name_and_work_location",
        "direct_job_portal_newspaper_e_mail_hr_recruiter",
        "third_party_agency_name", "others_please_specify",
    ]), columns=2, width=CONTENT_COL), logo="position-applied.png"))

    story.extend(_section(styles, "Personal Information", _field_grid(styles, group_items([
        "full_name", "birthdate", "birthplace_city_state", "age",
        "i_c_no_new", "i_c_no_old", "race", "marital_status",
        "name_of_spouse", "no_of_children", "epf_no", "socso_no",
        "income_tax_no", "address", "permanent_tel_home", "tel_office",
        "tel_mobile", "permanent_fax_number", "e_mail", "home_address",
        "tel_home", "fax_number",
    ]), columns=3, width=CONTENT_COL), logo="personal-details.png"))

    # TecForte PDF tables: follow the application's tabular layout instead of
    # flattening repeated rows into generic field cards.  This is TecForte-only.
    def _cell(value, style="value"):
        return Paragraph(_escape(value), styles[style])

    tec_table_head_style = ParagraphStyle(
        "TecForteTableHeadDark", parent=styles["table_head"],
        textColor=INK, fontName="Helvetica-Bold", fontSize=8, leading=11,
    )

    def _tec_table(headers, rows, widths=None):
        data = [[_cell(h, "value") for h in headers]]
        data[0] = [Paragraph(_escape(h), tec_table_head_style) for h in headers]
        for row in rows:
            data.append([_cell(v) for v in row])
        if len(data) == 1:
            data.append([_cell("—") for _ in headers])
        if widths is None:
            widths = [CONTENT_COL / len(headers)] * len(headers)
        table = Table(data, colWidths=widths, repeatRows=1, hAlign="LEFT")
        table.setStyle(TableStyle([
            ("GRID", (0, 0), (-1, -1), 0.45, LINE),
            ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 5),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
        ]))
        return table

    def _indexed_rows(prefixes, columns):
        # Build repeated-row records by suffix index, preserving blank cells.
        keys = list(fields.keys())
        indices = set()
        for prefix in prefixes:
            for key in keys:
                if key.startswith(prefix):
                    match = re.search(r"_(\d+)$", key)
                    if match:
                        indices.add(int(match.group(1)))
        rows = []
        for idx in sorted(indices):
            row = []
            for prefix in prefixes:
                key = f"{prefix}{idx}"
                val = value_for(key)
                row.append(_text(val, "") if val is not None else "")
            if any(cell.strip() for cell in row):
                rows.append(row)
        return rows

    academic_school_rows = _indexed_rows([
        "tec_name_of_school_", "tec_period_", "tec_certificates_obtained_"
    ], 3)
    academic_uni_rows = _indexed_rows([
        "tec_name_of_institute___computer___software_",
        "tec_period_of_institute___computer___software_",
        "tec_degree___diploma___certificate_",
    ], 3)
    academic_content = [
        _banner(styles, "SECONDARY / VOCATIONAL / POLYTECHNIC"),
        _tec_table(["Name of School", "Period", "Certificates Obtained"], academic_school_rows,
                  [CONTENT_COL * .46, CONTENT_COL * .22, CONTENT_COL * .32]),
        Spacer(1, 5),
        _banner(styles, "UNIVERSITY / PROFESSIONAL / TECHNICAL QUALIFICATIONS"),
        _tec_table(["Name of Institute / Computer / Software", "Period", "Degree / Diploma / Certificate"], academic_uni_rows,
                  [CONTENT_COL * .46, CONTENT_COL * .22, CONTENT_COL * .32]),
    ]
    story.extend(_section(styles, "Academic Qualifications", *academic_content, logo="education.png"))

    language_rows = _indexed_rows([
        "tec_language___computer___software_", "tec_good_", "tec_fair_", "tec_medium_"
    ], 4)
    story.extend(_section(styles, "Skills / Language", 
        Paragraph("Includes Bahasa Malaysia, English and other languages / software.", styles["meta"]),
        _tec_table(["Language / Computer / Software", "Good", "Fair", "Medium"], language_rows,
                  [CONTENT_COL * .31, CONTENT_COL * .23, CONTENT_COL * .23, CONTENT_COL * .23]),
        logo="language.png"))

    driving_items = group_items(matching(("driving_licence_classes_",)))
    if driving_items:
        story.extend(_section(styles, "Driving Licence", _field_grid(styles, driving_items, columns=1, width=CONTENT_COL), logo="driving-license.png"))

    english_rows = _indexed_rows(["tec_year_", "tec_exam_", "tec_course_title_", "tec_grade_received_"], 4)
    story.extend(_section(styles, "Highest Level English Language Test",
        _tec_table(["Year", "Exam", "Course Title", "Grade Received"], english_rows,
                  [CONTENT_COL * .20, CONTENT_COL * .23, CONTENT_COL * .34, CONTENT_COL * .23]),
        logo="language.png"))

    activity_rows = _indexed_rows(["tec_activities_", "tec_rank___position_", "tec_year_activities_"], 3)
    # If activity years are stored in the shared tec_year_ fields, use those
    # only when there are no dedicated activity-year keys.
    if not any(row[0] for row in activity_rows):
        activity_rows = _indexed_rows(["tec_year_", "tec_activities_", "tec_rank___position_"], 3)
    story.extend(_section(styles, "Extra Curricular Activities in College / University",
        _tec_table(["Year", "Activities", "Rank / Position"], activity_rows,
                  [CONTENT_COL * .24, CONTENT_COL * .46, CONTENT_COL * .30]),
        logo="hobbies.png"))

    technical_groups = [
        ("Skills – Database", "database_", "driving-license.png"),
        ("Skills – Programming", "programming_", "computer.png"),
        ("Skills – Operating Systems", "operating_systems_", "computer.png"),
        ("Skills – Security Tools", "security_tools_", "security.png"),
        ("Skills – Network Components", "network_components_", "network.png"),
        ("Skills – Server Brands", "server_brands_", "server.png"),
        ("Skills – Other Hardware", "other_hardware_", "computer.png"),
    ]
    for section_title, prefix, section_icon in technical_groups:
        keys = matching((prefix,))
        values = group_items(keys)
        if values:
            story.extend(_section(styles, section_title, _field_grid(styles, values, columns=2, width=CONTENT_COL), logo=section_icon))

    employment_keys = [
        "present_position", "present_since", "present_to", "present_organisation",
        "present_salary", "present_duties", "previous_position", "previous_since",
        "previous_to", "previous_organisation", "previous_salary", "previous_duties",
    ]
    story.extend(_section(styles, "Employment Experience", _field_grid(
        styles, group_items(employment_keys), columns=2, width=CONTENT_COL
    ), logo="experience.png"))

    reference_rows = []
    for ref_no in (1, 2):
        row = [value_for(f"tec_name_{ref_no}"), value_for(f"tec_address_{ref_no}"), value_for(f"tec_tel_no_{ref_no}")]
        if any(v is not None and str(v).strip() for v in row):
            reference_rows.append([_text(v, "") for v in row])
    story.extend(_section(styles, "References", 
        Paragraph("At least two persons not related to you.", styles["meta"]),
        _tec_table(["Name", "Address", "Tel No."], reference_rows,
                  [CONTENT_COL * .36, CONTENT_COL * .40, CONTENT_COL * .24]),
        logo="reference-details.png"))

    story.extend(_section(styles, "Employment Particulars and Declaration", _field_grid(styles, group_items([
        "expected_salary", "date_of_commencement", "notice_of_termination",
        "signature_of_applicant", "declaration_date",
    ]), columns=2, width=CONTENT_COL), logo="declaration.png"))

    if _hr_view(ctx):  # This builder is called only for TecForte applications.
        # HR-only TecForte office-use fields are stored alongside the applicant's
        # TecForte application JSON and are included in the PDF for office review.
        office_use_fields = data.get("tecforte_application")
        if not isinstance(office_use_fields, dict):
            office_use_fields = data
        office_use_labels = [
            ("Interviewed By", "office_use_interviewed_by"),
            ("Probationary Period", "office_use_probationary_period"),
            ("Interview Date", "office_use_interview_date"),
            ("Salary Awarded (RM)", "office_use_salary_awarded"),
            ("Job Grade", "office_use_job_grade"),
            ("Allowance (RM)", "office_use_allowance"),
            ("Job Title", "office_use_job_title"),
            ("Department / Section", "office_use_department_section"),
            ("Date of Employment Commences", "office_use_employment_commencement_date"),
            ("Approved by Head of Department", "office_use_approved_by_head_of_department"),
            ("Remarks", "office_use_remarks"),
            ("Approved By", "office_use_approved_by"),
            ("Verified By", "office_use_verified_by"),
            ("Assessed By", "office_use_assessed_by"),
        ]
        office_use_items = []
        for office_label, office_key in office_use_labels:
            office_value = office_use_fields.get(office_key)
            if isinstance(office_value, (list, tuple)):
                office_value = ", ".join(str(item) for item in office_value if str(item).strip())
            office_use_items.append((office_label, office_value if office_value is not None and str(office_value).strip() else "—"))
        # Compact, clean Office Use layout: 3 columns for the short fields,
        # with Remarks given a full-width row to avoid wasted white space.
        office_compact_items = [(label, value) for label, value in office_use_items if label != "Remarks"]
        office_remarks = next((value for label, value in office_use_items if label == "Remarks"), "—")
        office_cells = [_field(styles, label, value) for label, value in office_compact_items]
        office_col_width = CONTENT_COL / 3
        while len(office_cells) % 3:
            office_cells.append(_empty())
        office_rows = [office_cells[i:i + 3] for i in range(0, len(office_cells), 3)]
        office_grid = Table(office_rows, colWidths=[office_col_width] * 3, splitByRow=1)
        office_grid.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 5),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        office_remarks_block = Table([[ _field(styles, "Remarks", office_remarks) ]], colWidths=[CONTENT_COL])
        office_remarks_block.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 3),
            ("RIGHTPADDING", (0, 0), (-1, -1), 3),
            ("TOPPADDING", (0, 0), (-1, -1), 1),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        story.extend(_section(
            styles, "FOR OFFICE USE ONLY",
            office_grid, office_remarks_block,
            logo="interview.png",
            logo_width=20 * mm, logo_height=20 * mm,
        ))

    health_questions = [
        ("health_job_denied", "health_job_denied_details", "Have you ever left, or been denied a job on health grounds?"),
        ("health_heart", "health_heart_details", "Conditions of the heart? High blood pressure? Heart attacks? Angina?"),
        ("health_migraine", "health_migraine_details", "Migraine or persistent headaches?"),
        ("health_eye", "health_eye_details", "Eye conditions? Restricted vision? Glaucoma? Iritis? Others?"),
        ("health_ear", "health_ear_details", "Ear conditions? Restricted hearing? Tinnitus? Ear infections?"),
        ("health_alcohol_drug", "health_alcohol_drug_details", "Alcohol or drug problems?"),
        ("health_mental_stress", "health_mental_stress_details", "Mental illness and/or stress-related problems?"),
        ("health_specialist_operation", "health_specialist_operation_details", "Consulted a specialist or needed operations?"),
        ("health_hospital", "health_hospital_details", "Spent time in hospital?"),
        ("health_treatment", "health_treatment_details", "Receiving medical treatment at present?"),
        ("health_medication", "health_medication_details", "Do you take regular medication?"),
        (("health_covid_vaccine", "health_covid_vaccine_date"), "", "Have you taken 2 dosages of Covid-19 vaccine?"),
        ("health_other_issues", "health_other_issues_details", "Any other health issues not mentioned above?"),
        ("health_pregnant", "health_pregnant_months", "Are you pregnant? If yes, how many months?"),
    ]
    health_rows = []
    for answer_key, detail_key, question in health_questions:
        if isinstance(answer_key, tuple):
            answer_val = value_for(answer_key[0])
            detail_val = value_for(answer_key[1])
        else:
            answer_val = value_for(answer_key)
            detail_val = value_for(detail_key) if detail_key else None
        if (answer_val is not None and str(answer_val).strip()) or (detail_val is not None and str(detail_val).strip()):
            health_rows.append([question, _text(answer_val, "—"), _text(detail_val, "")])
    leave_values = [value_for("health_medical_leave_last_year"), value_for("health_medical_leave_year_before")]
    if any(v is not None and str(v).strip() for v in leave_values):
        health_rows.append(["Medical leave days (last year / year before)", _text(leave_values[0], "—"), _text(leave_values[1], "")])
    story.extend(_section(styles, "Pre-Employment Health Checkup",
        Paragraph("Please circle/select your answers. If you answer Yes, provide details and date where requested.", styles["meta"]),
        _tec_table(["Health History", "Answer", "Details & Date"], health_rows,
                  [CONTENT_COL * .52, CONTENT_COL * .18, CONTENT_COL * .30]),
        _banner(styles, "Declaration - To be completed by applicant"),
        _field_grid(styles, group_items(["health_declaration_full_name", "health_declaration_signature", "health_declaration_date"]), columns=3, width=CONTENT_COL),
        logo="personal-health-metrics.png"))

    uploaded_items = []
    for uploaded in app.files.all().order_by("uploaded_at", "id"):
        field_name = getattr(uploaded, "field_name", "") or "document"
        title = labels.get(field_name, field_name.replace("_", " ").title())
        uploaded_items.append((title, uploaded))
    if uploaded_items:
        story.extend(_section(
            styles, "Documents Submission",
            _file_grid(styles, uploaded_items, columns=3, width=CONTENT_COL),
            logo="document-submission.png",
        ))

    return story



# ---------------------------------------------------------------------------
# Raddish / Nevigate PDF renderers
# ---------------------------------------------------------------------------
# These two forms are stored in their own application-data sections.  Do not
# send them through the MacroKiosk renderer: that renderer intentionally uses
# Macro-specific labels and fields.

RADDISH_ADDRESS = (
    "1-15-13A, Plaza Bukit Jalil (Aurora SOVO),<br/>"
    "No. 1 Persiaran Jalil 1, Bandar Bukit Jalil,<br/>"
    "57000 Kuala Lumpur, Malaysia"
)

NEVIGATE_ADDRESS = (
    "A-15-16 Menara UOA,<br/>"
    "No. 5, Jalan Bangsar Utama 1,<br/>"
    "59000 Kuala Lumpur, Malaysia"
)


def _company_logo_wordmark(styles, kind):
    """Render the dedicated Raddish/Nevigate logo asset in the PDF header."""
    logo_name = (
        "nevigate_connecting_you_globally_logo.png"
        if kind == "nevigate"
        else "raddish_technology_logo.png"
    )
    logo_path = IMAGES_DIR / logo_name
    if logo_path.exists():
        # Always rasterize and proportionally scale the uploaded logo before
        # putting it into the header table.  Passing the source image directly
        # to ReportLab can make the table use the image's intrinsic pixel
        # height, which causes a huge row and a LayoutError.
        max_width = 62 * mm if kind == "nevigate" else 68 * mm
        max_height = 24 * mm
        return _scaled_image(str(logo_path), max_width, max_height)

    # Fallback if the asset is temporarily missing.
    if kind == "nevigate":
        name_style = ParagraphStyle(
            "NevigateLogoName", parent=styles["brand"], fontName="Helvetica-Bold",
            fontSize=22, leading=21, textColor=colors.HexColor("#1769aa"),
            alignment=TA_LEFT, spaceAfter=0,
        )
        tagline_style = ParagraphStyle(
            "NevigateTagline", parent=styles["muted"], fontName="Helvetica-Oblique",
            fontSize=8.5, leading=10, textColor=colors.HexColor("#6b7280"),
            alignment=TA_LEFT,
        )
        return Table(
            [[Paragraph("NEVIGATE", name_style)],
             [Paragraph("Connecting You Globally", tagline_style)]],
            colWidths=[58 * mm],
        )

    name_style = ParagraphStyle(
        "RaddishLogoName", parent=styles["brand"], fontName="Helvetica-Bold",
        fontSize=15, leading=17, textColor=colors.HexColor("#1f4e79"),
        alignment=TA_LEFT, spaceAfter=0,
    )
    sub_style = ParagraphStyle(
        "RaddishLogoSub", parent=styles["muted"], fontName="Helvetica-Bold",
        fontSize=7.5, leading=9, textColor=colors.HexColor("#6b7280"),
        alignment=TA_LEFT,
    )
    return Table(
        [[Paragraph("RADDISH TECHNOLOGY", name_style)],
         [Paragraph("SDN BHD", sub_style)]],
        colWidths=[68 * mm],
    )

def _brand_header_raddish_nevigate(styles, kind, position_applied=""):
    if kind == "nevigate":
        left = _company_logo_wordmark(styles, "nevigate")
        right = Paragraph(NEVIGATE_ADDRESS, ParagraphStyle(
            "NevigateAddress", parent=styles["muted"], fontSize=7.5,
            leading=9.5, alignment=TA_RIGHT, textColor=INK,
        ))
        row = Table([[left, right]], colWidths=[75 * mm, 105 * mm])
        row.setStyle(TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]))
        title_style = ParagraphStyle(
            "NevigatePdfTitle", fontName="Helvetica-Bold", fontSize=13,
            leading=16, alignment=1, textColor=INK, spaceBefore=5, spaceAfter=2,
        )
        confidential_style = ParagraphStyle(
            "NevigateConfidential", fontName="Helvetica-Bold", fontSize=8.5,
            leading=11, alignment=1, textColor=MUTED, spaceAfter=8,
        )
        header_parts = [
            row,
            Paragraph("EMPLOYMENT APPLICATION FORM", title_style),
            Paragraph("Strictly Private and Confidential", confidential_style),
        ]
        if str(position_applied or "").strip():
            label_style = ParagraphStyle(
                "NevigatePositionLabel", parent=styles["label"],
                fontName="Helvetica-Bold", fontSize=8.5, leading=10,
                textColor=colors.HexColor("#0b7a75"),
            )
            value_style = ParagraphStyle(
                "NevigatePositionValue", parent=styles["value"],
                fontSize=9, leading=12, textColor=INK,
            )
            position_box = Table(
                [[Paragraph("POSITION APPLIED FOR", label_style),
                  Paragraph(_escape(position_applied), value_style)]],
                colWidths=[42 * mm, 128 * mm],
            )
            position_box.setStyle(TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.6, LINE),
                ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 7),
                ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                ("TOPPADDING", (0, 0), (-1, -1), 6),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
            ]))
            header_parts.append(position_box)
        return KeepTogether(header_parts)

    left = _company_logo_wordmark(styles, "raddish")
    right = Paragraph(RADDISH_ADDRESS, ParagraphStyle(
        "RaddishAddress", parent=styles["muted"], fontSize=7.5,
        leading=9.5, alignment=TA_RIGHT, textColor=INK,
    ))
    row = Table([[left, right]], colWidths=[78 * mm, 102 * mm])
    row.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
    ]))
    title_style = ParagraphStyle(
        "RaddishPdfTitle", fontName="Helvetica-Bold", fontSize=13,
        leading=16, alignment=1, textColor=INK, spaceBefore=5, spaceAfter=9,
    )
    header_parts = [
        row,
        Paragraph("EMPLOYMENT APPLICATION FORM", title_style),
    ]
    if str(position_applied or "").strip():
        label_style = ParagraphStyle(
            "RaddishPositionLabel", parent=styles["label"],
            fontName="Helvetica-Bold", fontSize=8.5, leading=10,
            textColor=colors.HexColor("#0b7a75"),
        )
        value_style = ParagraphStyle(
            "RaddishPositionValue", parent=styles["value"],
            fontSize=9, leading=12, textColor=INK,
        )
        position_box = Table(
            [[Paragraph("POSITION APPLIED FOR", label_style),
              Paragraph(_escape(position_applied), value_style)]],
            colWidths=[42 * mm, 128 * mm],
        )
        position_box.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.6, LINE),
            ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 7),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))
        header_parts.append(position_box)
    return KeepTogether(header_parts)


def _human_pdf_label(key):
    key = str(key or "").strip()
    # The application forms use DOM-order suffixes for repeated controls.
    # Keep the original field meaning while making the stored key readable.
    key = re.sub(r"__(\d+)$", r" (\1)", key)
    key = re.sub(r"_(\d+)$", r" \1", key)
    key = key.replace("___", " / ").replace("__", " / ").replace("_", " ")
    return key.strip().title()


def _raddish_nevigate_data(app, slug):
    raw = app.data if isinstance(app.data, dict) else {}
    section = raw.get(f"{slug}_application")
    return section if isinstance(section, dict) else raw


def _build_raddish_nevigate(styles, app, ctx, slug):
    """Render Raddish/Nevigate PDFs using the source HTML section structure."""
    fields = _raddish_nevigate_data(app, slug)
    story = []
    section_width = 170 * mm
    field_labels = fields.get("_field_labels", {}) if isinstance(fields.get("_field_labels", {}), dict) else {}

    raddish_sections = [
        ("Personal Information", "personal-details.png"),
        ("Family Information (Parents, Brothers. Sisters, Spouse, Children)", "family.png"),
        ("Education", "college.png"),
        ("Other Academic or Professional Qualifications (Including training courses attended)", "education.png"),
        ("Professional Memberships (Technical, Professional or Occupation Training etc...)", "membership.png"),
        ("Language Proficiency", "language.png"),
        ("Employment History", "experience.png"),
        ("Briefly Describe Your Current / Most Recent Job Role & Responsibilities", "project-briefing.png"),
        ("Leisure Acivities", "jogging.png"),
        ("Additional Information", "information.png"),
        ("Other Information", "others.png"),
        ("Applicant Declaration", "declaration.png"),
    ]
    nevigate_sections = [
        ("Personal Information", "personal-details.png"),
        ("Family Information (Parents, Brothers. Sisters, Spouse, Children)", "family.png"),
        ("Education", "college.png"),
        ("Technical / Professional Qualification", "education.png"),
        ("Computer / Software Skills", "computer.png"),
        ("Membership of Professional Bodies, Societies, Clubs, Associations, Resident's and Other Committees.", "membership.png"),
        ("Activities / Interest / Hobbies", "hobbies.png"),
        ("Language / Dialects", "language.png"),
        ("Awards", "trophy.png"),
        ("Employment History", "experience.png"),
        ("Notice Period", "calendar.png"),
        ("References Details", "reference-details.png"),
        ("Additional Information", "others.png"),
        ("Applicant Declaration", "declaration.png"),
        ("Nevigate Personal Data Consent for Job Applicants", "backgroundcheck.png"),
    ]
    sections = nevigate_sections if slug == "nevigate" else raddish_sections

    def norm(value):
        return re.sub(r"[^a-z0-9]+", " ", str(value or "").lower()).strip()

    def value_for(key):
        value = fields.get(key)
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(item) for item in value if str(item).strip())
        return value

    def label_for(key):
        return str(field_labels.get(key) or _human_pdf_label(key)).strip()

    def section_for(label, key):
        label_norm, key_norm = norm(label), norm(key)
        combined = f"{label_norm} {key_norm}"

        # Explicit section prefixes in the saved labels take priority over
        # generic words such as "qualification", "name", or "address".
        for idx, (title, _) in enumerate(sections):
            title_norm = norm(title)
            if title_norm and (label_norm == title_norm or label_norm.startswith(title_norm + " ")):
                return idx

        if slug == "nevigate" and any(x in combined for x in ("pdpa", "consent signature", "consent name", "consent date")):
            return len(sections) - 1
        if any(x in combined for x in ("applicant declaration", "declaration date", "declaration signature")):
            return sections.index(("Applicant Declaration", "declaration.png"))

        if any(x in combined for x in ("family information", "father", "mother", "spouse", "siblings", "brother", "sister", "children")):
            return 1
        if any(x in combined for x in ("computer", "software", "usage level", "software experience")):
            return 4 if slug == "nevigate" else 0
        if slug == "nevigate":
            if any(x in combined for x in ("membership", "society", "association", "committee")): return 5
            if any(x in combined for x in ("activity", "interest", "hobbies", "leisure")): return 6
            if any(x in combined for x in ("language", "dialect", "proficiency")): return 7
            if "award" in combined or "scholarship" in combined or "prize" in combined: return 8
            if any(x in combined for x in ("employment history", "employer", "job designation", "date from", "date to", "reasons for leaving")): return 9
            if any(x in combined for x in ("notice period", "availability", "notice")): return 10
            if any(x in combined for x in ("reference", "referee", "acquaintance")): return 11
            if any(x in combined for x in ("additional information", "salary expected", "career goal", "transport", "travel", "criminal record", "warning letter", "medical treatment")): return 12
            if any(x in combined for x in ("technical professional qualification", "qualification", "training course", "certificate")): return 3
            if any(x in combined for x in ("education", "college", "university", "school", "academic")): return 2
        else:
            if any(x in combined for x in ("professional membership", "membership", "society", "association", "committee")): return 4
            # Raddish language fields may store Oral/Written proficiency under
            # labels or keys that do not repeat the word "Language".
            if any(x in combined for x in ("language", "dialect", "proficiency")) or (
                slug == "raddish" and any(x in combined for x in ("oral", "spoken", "speaking", "written", "writing"))
            ): return 5
            if any(x in combined for x in ("employment history", "employer", "job designation", "date from", "date to", "reasons for leaving")): return 6
            if any(x in combined for x in ("job role", "responsibilities", "current most recent job")): return 7
            if any(x in combined for x in ("leisure", "hobbies", "interest", "activities")): return 8
            if any(x in combined for x in ("additional information", "additional info")): return 9
            if any(x in combined for x in ("other information", "salary expected", "career goal", "transport", "travel", "criminal record", "warning letter", "medical treatment")): return 10
            if any(x in combined for x in ("other academic", "training course", "professional qualification")): return 3
            if any(x in combined for x in ("education", "college", "university", "school", "academic")): return 2

        if any(x in combined for x in (
            "personal information", "name as in nric", "nric", "passport",
            "date of birth", "place of birth", "email address", "nationality",
            "home address", "residence address", "residence contact", "mobile number",
            "gender", "religion", "race", "marital status",
        )):
            return 0
        # Do not silently dump an unrecognised field into Personal Information.
        return None

    grouped = [[] for _ in sections]
    language_table = None
    language_keys = set()

    if slug == "nevigate":
        # Reproduce the HTML's five-row Language / Dialects matrix. The source
        # page stores language names in `others*` keys and Oral/Written levels
        # in `field_*` keys labelled Good, Average, or Limited.
        ordered = [
            (key, str(field_labels.get(key) or ""), value_for(key))
            for key in fields
            if not str(key).startswith("_")
        ]
        lang_names = [
            (key, value) for key, label, value in ordered
            if key.startswith("others") and norm(label).startswith("language dialects")
        ]
        levels = ("good", "average", "limited")
        level_pools = {}
        for level in levels:
            level_pools[level] = [
                (key, value) for key, label, value in ordered
                if key.startswith("field_") and norm(label) == f"language dialects {level}"
            ]
        for key, _, _ in ordered:
            label = norm(field_labels.get(key) or "")
            if (key.startswith("others") and label.startswith("language dialects")) or (
                key.startswith("field_") and label in {f"language dialects {lv}" for lv in levels}
            ):
                language_keys.add(key)

        language_rows = [[
            Paragraph("Language / Dialects", styles["table_head"]),
            Paragraph("Oral", styles["table_head"]),
            Paragraph("Written", styles["table_head"]),
        ]]
        for row_index in range(5):
            language_name = lang_names[row_index][1] if row_index < len(lang_names) else ""
            cells = []
            for col_index in range(2):
                chosen = []
                for level in levels:
                    pool = level_pools[level]
                    pool_index = row_index * 2 + col_index
                    if pool_index < len(pool) and str(pool[pool_index][1] or "").strip():
                        chosen.append(level.title())
                cells.append(", ".join(chosen) if chosen else "—")
            language_rows.append([
                Paragraph(_escape(language_name), styles["value"]),
                Paragraph(_escape(cells[0]), styles["value"]),
                Paragraph(_escape(cells[1]), styles["value"]),
            ])
        language_table = Table(language_rows, colWidths=[section_width * 0.46, section_width * 0.27, section_width * 0.27], repeatRows=1)
        language_table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), TEAL),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("BOX", (0, 0), (-1, -1), 0.55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, LINE),
            ("BACKGROUND", (0, 1), (-1, -1), colors.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 6),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ]))


    def family_matrix(items):
        """Build the four-column Family Information grid used by the web form."""
        relations = {"spouse", "father", "mother", "children", "child", "siblings", "sibling", "brother", "sister"}
        rows = []
        current = None
        for label, answer in items:
            label_n = norm(label)
            # A relation starts a new family-member row.
            relation = next((r for r in relations if re.search(rf"\b{r}\b", label_n)), None)
            if relation:
                if current:
                    rows.append(current)
                display = "Children" if relation in {"child", "children"} else (
                    "Siblings" if relation in {"sibling", "siblings", "brother", "sister"} else relation.title())
                current = [display, "—", "—", "—"]
                # A field can itself be a relation value or a named family member.
                if label_n in relations:
                    current[0] = str(answer) if answer and str(answer).strip() else display
                continue
            if current:
                if "age" in label_n:
                    current[1] = str(answer)
                elif "occupation" in label_n or "profession" in label_n:
                    current[2] = str(answer)
                elif any(x in label_n for x in ("contact", "phone", "mobile", "telephone")):
                    current[3] = str(answer)
                elif current[1] == "—":
                    current[1] = str(answer)
                elif current[2] == "—":
                    current[2] = str(answer)
                elif current[3] == "—":
                    current[3] = str(answer)
        if current:
            rows.append(current)

        # If the labels are not the expected form labels, retain all data rather
        # than silently dropping any applicant answers.
        if not rows:
            return qa_table(items, width=section_width)

        header = [
            Paragraph("Family Member", styles["table_head"]),
            Paragraph("Age", styles["table_head"]),
            Paragraph("Occupation", styles["table_head"]),
            Paragraph("Contact Number", styles["table_head"]),
        ]
        data = [header] + [[Paragraph(_escape(v), styles["value"]) for v in row] for row in rows]
        table = Table(data, colWidths=[section_width * .22, section_width * .12,
                                      section_width * .27, section_width * .39],
                      repeatRows=1, hAlign="LEFT")
        commands = [
            ("BACKGROUND", (0, 0), (-1, 0), TEAL),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("BOX", (0, 0), (-1, -1), .55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 2),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ]
        for row_no in range(2, len(data), 2):
            commands.append(("BACKGROUND", (0, row_no), (-1, row_no), colors.HexColor("#f1f1f1")))
        table.setStyle(TableStyle(commands))
        return table

    def raddish_language_matrix(items):
        """Render Raddish language matrix using saved checkbox key ordinals."""
        fixed_languages = ["Bahasa Malaysia", "English", "Mandarin"]
        custom_languages = []
        checked = {}
        # In this Raddish form, checkbox names are automatically generated as
        # field_fair_1, field_good_1, field_excellent_1, etc. There are no
        # checkboxes before this matrix, so each level's ordinal maps to the
        # oral/written slots in order (1=oral, 2=written, then next language).
        for item in items:
            label, answer = item[0], item[1]
            key = str(item[2]) if len(item) > 2 else ""
            full_label = str(item[3]) if len(item) > 3 else label
            match = re.fullmatch(r"field_(fair|good|excellent)_(\d+)", key, re.I)
            if match:
                level, ordinal = match.group(1).lower(), int(match.group(2))
                row_index = (ordinal - 1) // 2
                col_index = (ordinal - 1) % 2
                if row_index < 5 and str(answer).strip().lower() not in {"", "—", "false", "0", "none"}:
                    checked.setdefault((row_index, col_index), set()).add(level.title())
            # The two "Others" text inputs identify custom language names.
            if key.startswith("others") and "others (if any" in norm(full_label):
                name = str(answer).strip()
                if name and name != "—":
                    custom_languages.append(name)

        languages = fixed_languages + custom_languages[:2]
        # If the candidate's saved labels differ, retain the prior parser as a
        # fallback instead of losing those values.
        if len(items) and not any(str(item[2] if len(item) > 2 else "").startswith("field_") for item in items):
            legacy = []
            current = None
            for item in items:
                label, answer = item[0], item[1]
                ln = norm(label)
                if ("language" in ln or "dialect" in ln) and not any(w in ln for w in ("oral", "written", "spoken")):
                    if current: legacy.append(current)
                    current = [str(answer), "—", "—"]
                elif current and "oral" in ln: current[1] = str(answer)
                elif current and "written" in ln: current[2] = str(answer)
            if current: legacy.append(current)
            if legacy:
                data_rows = legacy
            else:
                data_rows = []
        else:
            data_rows = []
        if not data_rows:
            data_rows = []
            for row_index in range(5):
                name = languages[row_index] if row_index < len(languages) else ""
                oral = ", ".join(sorted(checked.get((row_index, 0), set()), key=lambda x: ["Fair", "Good", "Excellent"].index(x))) or "—"
                written = ", ".join(sorted(checked.get((row_index, 1), set()), key=lambda x: ["Fair", "Good", "Excellent"].index(x))) or "—"
                data_rows.append([name, oral, written])
        header = [
            Paragraph("Languages", styles["table_head"]),
            Paragraph("Oral", styles["table_head"]),
            Paragraph("Written", styles["table_head"]),
        ]
        data = [header] + [[Paragraph(_escape(str(v)), styles["value"]) for v in row] for row in data_rows]
        table = Table(data, colWidths=[section_width * .34, section_width * .33, section_width * .33],
                      repeatRows=1, hAlign="LEFT")
        commands = [
            ("BACKGROUND", (0, 0), (-1, 0), TEAL),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("BOX", (0, 0), (-1, -1), .55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]
        for row_no in range(2, len(data), 2):
            commands.append(("BACKGROUND", (0, row_no), (-1, row_no), colors.HexColor("#f1f1f1")))
        table.setStyle(TableStyle(commands))
        return table

    def nevigate_language_matrix():
        """Render Nevigate Language / Dialects with the form's Spoken/Written columns."""
        header = [
            Paragraph("Languages / Dialects", styles["table_head"]),
            Paragraph("Spoken", styles["table_head"]),
            Paragraph("Written", styles["table_head"]),
        ]
        rows = [header]
        for row_index in range(5):
            language_name = lang_names[row_index][1] if row_index < len(lang_names) else ""
            ratings = []
            for col_index in range(2):
                pool_index = row_index * 2 + col_index
                selected = []
                for level in levels:
                    pool = level_pools[level]
                    if pool_index < len(pool) and str(pool[pool_index][1] or "").strip().casefold() not in {"", "0", "false", "no", "none"}:
                        selected.append(level.title())
                ratings.append(" / ".join(selected) if selected else "—")
            rows.append([
                Paragraph(_escape(language_name), styles["value"]),
                Paragraph(_escape(ratings[0]), styles["value"]),
                Paragraph(_escape(ratings[1]), styles["value"]),
            ])
        table = Table(rows, colWidths=[section_width * .34, section_width * .33, section_width * .33],
                      repeatRows=1, hAlign="LEFT")
        commands = [
            ("BACKGROUND", (0, 0), (-1, 0), TEAL),
            ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
            ("BOX", (0, 0), (-1, -1), .55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), .4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]
        for row_no in range(2, len(rows), 2):
            commands.append(("BACKGROUND", (0, row_no), (-1, row_no), colors.HexColor("#f1f1f1")))
        table.setStyle(TableStyle(commands))
        return table

    for key, value in fields.items():
        if key in {"documents", "saved_sections", "completed_sections", "action"} or str(key).startswith("_"):
            continue
        if key in language_keys or isinstance(value, dict):
            continue
        if isinstance(value, list):
            value = ", ".join(str(v) for v in value if str(v).strip())
        label = label_for(key)
        idx = section_for(label, key)
        if idx is None:
            continue
        # Header descriptions/subheadings are presentation text, not applicant
        # answers. Never let them become Question / Answer table rows.
        label_norm = norm(label)
        if slug == "nevigate" and idx == 0 and label_norm.endswith("residence address"):
            # This is a visual subsection label in the HTML, not an answer field.
            continue
        if label_norm in {
            "computer software skills please indicate level of competency in computer usage",
            "awards scholarships awards prizes special recognition designations sports achievements etc",
            "additional information please provide any additional information relevant to your job application including your background employment history availability and salary expectations",
        }:
            continue
        # `_field_labels` stores values as "Section - Field". Show only the
        # field label in the table; the section heading is already printed.
        short_label = label.rsplit(" - ", 1)[-1].strip() if " - " in label else label
        display_value = str(value) if value is not None and str(value).strip() else "—"
        if slug == "raddish" and idx == 5:
            # Keep original saved key and full label for reconstructing the
            # Language Proficiency checkbox matrix (Oral vs Written).
            grouped[idx].append((short_label, display_value, key, label))
        else:
            grouped[idx].append((short_label, display_value))

    def section_header(title, icon_filename, subtitle=None):
        icon = _static_image(icon_filename, 18 * mm, 18 * mm)
        title_para = Paragraph(_escape(title), styles["section"])
        header_text = [title_para]
        if subtitle:
            sub_style = ParagraphStyle(
                f"{re.sub(r'[^A-Za-z0-9]', '', title)[:24]}Subheading",
                parent=styles["muted"], fontSize=8, leading=10,
                textColor=MUTED, spaceBefore=2, spaceAfter=0,
            )
            header_text.append(Paragraph(_escape(subtitle), sub_style))
        title_cell = Table([[item] for item in header_text], colWidths=[section_width - (21 * mm if icon else 0)])
        title_cell.setStyle(TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        hdr = Table([[icon, title_cell]] if icon else [[title_cell]],
                    colWidths=[21 * mm, section_width - 21 * mm] if icon else [section_width])
        hdr.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), HEADER_BG),
            ("BOX", (0, 0), (-1, -1), 0.4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        return hdr

    def qa_table(items, width=section_width, min_body_height=None, compact=False):
        """Uniform Q&A table; optionally expand sparse page rows to use the A4 page."""
        rows = [[
            Paragraph("Question", styles["table_head"]),
            Paragraph("Answer", styles["table_head"]),
        ]]
        for question, answer in items:
            rows.append([
                Paragraph(_escape(question), styles["label"]),
                Paragraph(_escape(answer), styles["value"]),
            ])
        row_heights = None
        if min_body_height and items:
            # A standalone section (for example Activities with one short answer)
            # should not occupy only a small strip at the top of an otherwise empty page.
            # Keep all rows equal so the table remains balanced and professional.
            each = float(min_body_height) / len(items)
            row_heights = [26] + [each] * len(items)
        table = Table(rows, colWidths=[width * 0.46, width * 0.54],
                      rowHeights=row_heights, repeatRows=1, hAlign="LEFT")
        # Nevigate table padding is tuned for compact page grouping; other forms
        # retain their original table styling and spacing.
        table.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, 0), TEAL),
            ("BOX", (0, 0), (-1, -1), 0.55, LINE),
            ("INNERGRID", (0, 0), (-1, -1), 0.4, LINE),
            ("BACKGROUND", (0, 1), (-1, -1), colors.white),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE" if min_body_height else "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 4 if compact else 7),
            ("RIGHTPADDING", (0, 0), (-1, -1), 4 if compact else 7),
            ("TOPPADDING", (0, 0), (-1, -1), 2 if compact else (4 if slug == "nevigate" else 6)),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2 if compact else (4 if slug == "nevigate" else 6)),
        ]))
        return table

    def documents_block():
        # Supporting files are appended after the form as separate full-page attachments.
        return []
        doc_icon = _static_image("document-submission.png", 18 * mm, 18 * mm)
        doc_title = Paragraph("Documents Submission", styles["section"])
        doc_header = Table([[doc_icon, doc_title]] if doc_icon else [[doc_title]],
                           colWidths=[21 * mm, section_width - 21 * mm] if doc_icon else [section_width])
        doc_header.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), HEADER_BG), ("BOX", (0, 0), (-1, -1), 0.4, LINE),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6), ("TOPPADDING", (0, 0), (-1, -1), 7),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
        ]))
        block = [doc_header]
        uploaded_items = []
        for uploaded in app.files.all().order_by("uploaded_at", "id"):
            field_name = getattr(uploaded, "field_name", "") or "document"
            uploaded_items.append((_human_pdf_label(field_name), uploaded))
        block.append(_file_grid(styles, uploaded_items, columns=2, width=section_width, max_height=65 * mm) if uploaded_items else Paragraph("No files were uploaded with this application.", styles["muted"]))
        block.append(Spacer(1, 8))
        return block

    subtitles = {}
    if slug == "nevigate":
        subtitles = {
            "Computer / Software Skills": "Please indicate level of competency in computer usage.",
            "Awards": "Scholarships / Awards / Prizes / Special Recognition / Designations / Sports Achievements etc",
            "Additional Information": "Please provide any additional information relevant to your job application, including your background, employment history, availability, and salary expectations.",
        }

    docs_insert_title = "Other Information" if slug == "raddish" else "Additional Information"
    docs_inserted = False
    # Nevigate uses the requested five-page section grouping. Raddish remains
    # naturally flowing and is not affected by these explicit page boundaries.
    for idx, (title, icon) in enumerate(sections):
        if slug == "nevigate" and idx in {2, 5}:
            story.append(PageBreak())
        if title == docs_insert_title and not docs_inserted:
            story.extend(documents_block())
            docs_inserted = True

        if not (slug == "raddish" and title == "Language Proficiency") and not (slug == "nevigate" and title == "Personal Information"):
            story.append(section_header(title, icon, subtitles.get(title)))
        if title == "Family Information (Parents, Brothers. Sisters, Spouse, Children)":
            section_content = family_matrix(grouped[idx])
        elif slug == "nevigate" and title == "Language / Dialects":
            section_content = nevigate_language_matrix()
        elif slug == "raddish" and title == "Language Proficiency":
            section_content = raddish_language_matrix(grouped[idx])
        elif slug == "nevigate" and title == "Personal Information":
            # In the Nevigate HTML, "Residence Address" is a standalone
            # subsection between identity details and the address fields.
            items = grouped[idx]
            address_at = next((i for i, (label, _) in enumerate(items) if "address" in norm(label)), None)
            if address_at is not None:
                section_parts = []
                if address_at:
                    section_parts.append(qa_table(items[:address_at], width=section_width, compact=True))
                sub_style = ParagraphStyle("NevigateResidenceAddress", parent=styles["muted"], fontSize=8, leading=10, textColor=MUTED)
                subhead = Table([[Paragraph("Residence Address", sub_style)]], colWidths=[section_width])
                subhead.setStyle(TableStyle([
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#edf1f3")),
                    ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                    ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                ]))
                section_parts.extend([subhead, qa_table(items[address_at:], width=section_width, compact=True)])
                section_content = Table([[part] for part in section_parts], colWidths=[section_width])
                section_content.setStyle(TableStyle([
                    ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]))
            else:
                section_content = qa_table(items, width=section_width, compact=True) if items else Paragraph("—", styles["muted"])
        elif slug == "nevigate" and title == "References Details":
            # Keep Reference 1 / Reference 2 as subsection labels above their
            # respective Q&A tables, never as question rows.
            items = grouped[idx]
            ref_groups = {1: [], 2: []}
            other_items = []
            for question, answer in items:
                match = re.search(r"reference\s*([12])\s*[-:/]\s*(.+)$", question, re.I)
                if match:
                    ref_groups[int(match.group(1))].append((match.group(2).strip(), answer))
                else:
                    other_items.append((question, answer))
            # The HTML repeats the same six field labels for Reference 1 and
            # Reference 2. If the saved labels omit the reference number,
            # split the ordered values into the two matching six-field groups.
            if not ref_groups[1] and not ref_groups[2] and len(other_items) >= 2 and len(other_items) % 2 == 0:
                half = len(other_items) // 2
                first_labels = [norm(item[0]) for item in other_items[:half]]
                second_labels = [norm(item[0]) for item in other_items[half:]]
                if first_labels == second_labels:
                    ref_groups[1] = other_items[:half]
                    ref_groups[2] = other_items[half:]
                    other_items = []
            parts = []
            if other_items:
                parts.append(qa_table(other_items, width=section_width))
            for ref_no in (1, 2):
                if ref_groups[ref_no]:
                    sub_style = ParagraphStyle(f"NevigateReference{ref_no}", parent=styles["muted"], fontSize=8, leading=10, textColor=MUTED)
                    subhead = Table([[Paragraph(f"Reference {ref_no}", sub_style)]], colWidths=[section_width])
                    subhead.setStyle(TableStyle([
                        ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#edf1f3")),
                        ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
                    ]))
                    parts.extend([subhead, qa_table(ref_groups[ref_no], width=section_width)])
            section_content = Table([[part] for part in parts], colWidths=[section_width]) if parts else Paragraph("—", styles["muted"])
            if isinstance(section_content, Table):
                section_content.setStyle(TableStyle([
                    ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]))
        else:
            # Keep section tables compact so multiple related Nevigate
            # sections can fit together on their assigned page without large
            # artificial blank rows or forced page overflow.
            section_content = qa_table(grouped[idx], width=section_width) if grouped[idx] else Paragraph("—", styles["muted"])
        # One exact-width outer frame for every section. Keep padding at zero
        # so the inner Question/Answer grid and the heading borders line up.
        content_box = Table([[section_content]], colWidths=[section_width])
        content_box.setStyle(TableStyle([
            ("BACKGROUND", (0, 0), (-1, -1), colors.white),
            ("BOX", (0, 0), (-1, -1), 0.55, LINE),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
        ]))
        # Do not KeepTogether the whole section. Large tables are allowed
        # to flow/split naturally, preventing artificial blank areas at the
        # bottom of pages while preserving every question and answer.
        if slug == "raddish" and title == "Language Proficiency":
            # Keep the Language Proficiency heading and table together.
            story.append(KeepTogether([section_header(title, icon, subtitles.get(title)), content_box]))
        elif slug == "nevigate" and title == "Personal Information":
            # Page 1 must contain the complete Personal Information table.
            story.append(KeepTogether([section_header(title, icon, subtitles.get(title)), content_box]))
        else:
            story.append(content_box)

        if title == "Applicant Declaration":
            signature = _first_file(ctx.get("files_by_field") or {}, "applicant_signature")
            if signature:
                sig_card = Table([[_file_card(styles, "Applicant Signature", signature, max_width=62 * mm, max_height=32 * mm)]], colWidths=[section_width])
                sig_card.setStyle(TableStyle([
                    ("BOX", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]))
                story.append(sig_card)
            if slug == "raddish":
                story.append(Paragraph("I hereby confirm that the information stated above is true and accurate. I understand that false information may be grounds for not hiring me or for immediate termination of employment at any point in the future if I am hired.", styles["body"]))
            else:
                story.append(Paragraph("I certify that the above information is correct and can be treated as part of any subsequent contract of my employment made between the employer and me. I understand that should I have willfully suppressed or falsely stated any material information, my application would be disqualified, or if I am employed by the Company, I would be liable to dismissal immediately without any reason assigned. I understand to inform the employer should there be any change in the above information after my employment.", styles["body"]))

        if title == "Nevigate Personal Data Consent for Job Applicants":
            story.append(Paragraph(
                'The purpose of this letter are explicitly inform you and to obtain your express consent to the collection of your personal data including your sensitive personal data (as defined under the Personal Data Protection Act 2010 ("PDPA") ("Personal Data") by NEVIGATE GLOBAL NETWORK SDN.BHD. from third parties in the course of or in relation to your application for recruitment by employment with us ("Collection"). NEVIGATE GLOBAL NETWORK SDN.BHD. may obtain your Personal Data by conducting searches and verification on your background information, which may include employment details and history, civil and criminality records, local language media information, credit records, driving license offence records, driving license verification, education, credential verification, and other background information required for evaluation of your application. You hereby authorize NEVIGATE GLOBAL NETWORK SDN.BHD. and/or agents to contact government agencies, corporations, former employers, educational institutions, consumer credit information agencies, law enforcement agencies, courts and other contributors to obtain such information. The consent form may be released to these contributors for the purpose of performing such searches and verification. In signing this form, you confirm that your consent is given voluntarily and remains valid until withdrawn by written notice. You are advised to obtain independent legal advice on your rights under the PDPA and the legal effect of this letter.',
                ParagraphStyle("NevigateConsentBody", parent=styles["body"], fontSize=8.5, leading=12, spaceBefore=5, spaceAfter=8),
            ))
            pdpa_signature = _first_file(ctx.get("files_by_field") or {}, "pdpa_signature")
            if pdpa_signature:
                pdpa_card = Table([[_file_card(styles, "PDPA Consent Signature", pdpa_signature, max_width=62 * mm, max_height=32 * mm)]], colWidths=[section_width])
                pdpa_card.setStyle(TableStyle([
                    ("BOX", (0, 0), (-1, -1), 0.5, LINE), ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
                    ("LEFTPADDING", (0, 0), (-1, -1), 8), ("RIGHTPADDING", (0, 0), (-1, -1), 8),
                    ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                ]))
                story.append(pdpa_card)
        story.append(Spacer(1, 2))

    if not docs_inserted:
        story.extend(documents_block())
    return story


def build_application_pdf(app, ctx):
    buffer = BytesIO()

    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        leftMargin=15 * mm,
        rightMargin=15 * mm,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=f"Employment Application - {app.id}",
    )

    styles = _styles()
    company = (app.company.name if app.company else "Application").strip()
    form_slug = (ctx.get("form_slug") or "").lower()

    pdf_fields = ctx.get("fields") or {}
    position_applied = (
        ctx.get("occupation_label")
        or pdf_fields.get("position_applied")
        or pdf_fields.get("position")
        or pdf_fields.get("job_position")
        or pdf_fields.get("applied_position")
        or ""
    )
    if form_slug == "raddish" or "raddish" in company.casefold():
        story = [_brand_header_raddish_nevigate(styles, "raddish", position_applied)]
        story.extend(_build_raddish_nevigate(styles, app, ctx, "raddish"))
    elif form_slug == "nevigate" or "nevigate" in company.casefold():
        story = [_brand_header_raddish_nevigate(styles, "nevigate", position_applied)]
        story.extend(_build_raddish_nevigate(styles, app, ctx, "nevigate"))
    else:
        story = [_brand_header(styles, company, form_slug, position_applied)]
        if form_slug == "tecforte" or "tecforte" in company.casefold():
            story.extend(_build_tecforte(styles, app, ctx))
        elif form_slug == "insitemy" or "insite" in company.lower():
            story.extend(_build_insite(styles, app, ctx))
        else:
            story.extend(_build_macro(styles, app, ctx))

    # HR-only Office Use tables for Macro Kiosk and InsiteMy. Candidate PDFs
    # never include these sections. The stored values are read from their
    # dedicated namespaces (InsiteMy) or root keys (Macro Kiosk).
    if _hr_view(ctx):
        company_key = re.sub(r"[^a-z0-9]", "", company.casefold())
        data = app.data if isinstance(app.data, dict) else {}
        if form_slug == "macro_kiosk" or "macrokiosk" in company_key:
            macro_office_keys = [
                "office_additional_comments", "office_affirmed_by", "office_age",
                "office_appointment_benefits", "office_appointment_company",
                "office_appointment_department", "office_appointment_designation",
                "office_appointment_grade", "office_appointment_salary",
                "office_appointment_start_date", "office_approved_by",
                "office_current_address", "office_dob", "office_email",
                "office_executive_approval", "office_first_comments",
                "office_first_interviewed_by", "office_first_result",
                "office_full_name", "office_handphone", "office_house_phone",
                "office_human_capital", "office_identity_card",
                "office_major_shortcomings", "office_marital_status",
                "office_nationality", "office_office_phone",
                "office_permanent_address", "office_place_of_birth",
                "office_reference_comments", "office_reference_company",
                "office_reference_date", "office_reference_relationship",
                "office_reference_spoken_to", "office_second_comments",
                "office_second_interviewed_by", "office_second_result",
                "office_sex", "office_verbal_police_vetting",
                "office_vetting_conducted_by", "office_vetting_date",
            ]
            macro_office_keys += [f"office_interview_{n}_{suffix}" for n in range(1, 7) for suffix in ("rating", "remarks")]
            macro_office_keys += [f"office_family_{kind}_{n}" for n in range(1, 8) for kind in ("age", "name", "occupation", "work", "relationship")]
            office_data = data
            office_title = "FOR OFFICE USE ONLY"
            office_logo = "interview.png"
            office_pairs = [(key.replace("office_", "").replace("_", " ").title(), office_data.get(key, "")) for key in macro_office_keys]
        elif form_slug == "insitemy" or "insitemy" in company_key:
            office_data = data.get("insitemy_office_use", {})
            office_data = office_data if isinstance(office_data, dict) else {}
            insite_keys = [
                "company_insite_my_com", "company_insite_my_innovations",
                "company_insite_my_systems", "company_orangefin_asia",
                "iq_it_test_score", "disc_d", "disc_i", "disc_s", "disc_c",
                "interviewer_1", "interviewer_2", "to_hire", "position_offered",
                "salary_offered", "reporting_to_team", "basic_salary", "start_date",
                "salary_others", "hiring_manager_interviewer_1_name",
                "hiring_manager_interviewer_1_date", "hiring_manager_interviewer_2_name",
                "hiring_manager_interviewer_2_date", "ceo_coo_signature",
                "ceo_coo_name", "ceo_coo_date", "salary_comparison_current_staff",
                "hr_suggestion", "candidate_bmi", "hr_signature", "hr_name",
                "hr_date", "hr_manager_signature", "hr_manager_name", "hr_manager_date",
            ]
            office_title = "FOR OFFICE USE ONLY"
            office_logo = "interview.png"
            office_pairs = [(key.replace("_", " ").title(), office_data.get(key, "")) for key in insite_keys]
        else:
            office_pairs = []
        if office_pairs:
            populated = [(label, value) for label, value in office_pairs if value is not None and str(value).strip()]
            # Display saved HR entries, while retaining a clean blank table when
            # the office section has not yet been completed. Split into manageable
            # table chunks so ReportLab can paginate long HR sections safely.
            display_pairs = populated or office_pairs
            office_chunks = [display_pairs[i:i + 12] for i in range(0, len(display_pairs), 12)]
            # Each chunk is a separate section/card. The original one-card layout
            # nests a 30+ row table inside multiple one-row tables, preventing
            # ReportLab from splitting it and causing LayoutError on long HR PDFs.
            for chunk_index, chunk in enumerate(office_chunks):
                chunk_title = office_title if chunk_index == 0 else f"{office_title} (CONTINUED)"
                office_table = _field_grid(styles, chunk, columns=3, width=CONTENT_COL)
                story.extend(_section(styles, chunk_title, office_table, logo=office_logo,
                                     logo_width=20 * mm, logo_height=20 * mm))

    doc.build(
        story,
        onFirstPage=_on_page,
        onLaterPages=_on_page,
    )

    try:
        uploaded_files = list(app.files.all().order_by("uploaded_at", "id"))
    except Exception:
        uploaded_files = list(ctx.get("uploaded_files") or [])
    final_pdf = _append_uploaded_pdfs(buffer.getvalue(), uploaded_files)

    response = HttpResponse(final_pdf, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="application_{app.id}.pdf"'
    return response

def _build_macro(styles, app, ctx):
    fields = ctx.get("fields") or {}
    files = ctx.get("files_by_field") or {}
    candidate_name = app.candidate.full_name if app.candidate else ""
    story = []
    photo = _file_flowable(
        styles,
        _first_file(files, "macro_doc_1_1", "passport_photo"),
        28 * mm,
        36 * mm,
    )
    photo_block = Table(
        [
            [Paragraph("PASSPORT SIZE PHOTO", styles["label"])],
            [photo],
        ],
        colWidths=[CONTENT_COL],
    )
    photo_block.setStyle(TableStyle([
        ("LEFTPADDING", (0, 0), (-1, -1), 0),
        ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ("TOPPADDING", (0, 0), (-1, -1), 0),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (0, 0), (-1, -1), "LEFT"),
    ]))
    story.extend(_section(
        styles,
        "Personal Particulars",
        photo_block,
        _field_grid(styles, [
            ("Name", fields.get("name") or candidate_name),
        ], 1),
        _field_grid(styles, [
            ("Permanent Home Address", fields.get("address")),
        ], 1),
        _field_grid(styles, [
            ("Current Home Address", fields.get("address_2")),
        ], 1),
        _field_grid(styles, [
            ("Date of Birth", fields.get("dob")),
            ("Age", fields.get("age")),
            ("Gender", fields.get("gender")),
            ("Place of Birth", fields.get("dob_2")),
        ], 4),
        _field_grid(styles, [
            ("Email Address", fields.get("email") or (app.candidate.email if app.candidate else "")),
        ], 1),
        _field_grid(styles, [
            ("Identity Card No.", fields.get("passportnumber")),
            ("Marital Status", fields.get("marital")),
            ("Nationality", fields.get("nationality")),
        ], 3),
        _field_grid(styles, [
            ("House Phone No.", fields.get("nationality_2")),
            ("Office Phone No.", fields.get("nationality_3")),
            ("Handphone No.", fields.get("nationality_4")),
        ], 3),
        logo="personal-details.png",
    ))
    story.extend(_section(styles, "Family Information (Parents, Brothers, Sisters, Spouse, Children)", _field_grid(styles, [
        ("Father", fields.get("father")),
        ("Mother", fields.get("mother")),
        ("Spouse", fields.get("spouse")),
        ("Children", fields.get("children")),
        ("Brothers", fields.get("brothers")),
        ("Sisters", fields.get("sisters")),
        ("How do you stay?", ctx.get("residence_label")),
    ]), logo="family.png"))
    story.extend(_section(styles, "Employment History", _field_grid(styles, [
        ("Date From", fields.get("datefrom")),
        ("Date To", fields.get("dateto")),
        ("Name of Employer", fields.get("height")),
        ("Location", fields.get("location")),
        ("Name of Immediate Superior", fields.get("superior")),
        ("Position", fields.get("position")),
        ("Start Salary", fields.get("ssalary")),
        ("End Salary", fields.get("esalary")),
        ("Reasons For Leaving", fields.get("reasons")),
        ("Brief Job Description", fields.get("macro_2_text_1") or fields.get("reasons")),
    ], 2), logo="experience.png"))
    story.extend(_section(styles, "Education", _field_grid(styles, [
        ("College / University", fields.get("height_2")),
        ("Location", fields.get("location_2") or fields.get("location")),
        ("Year From", fields.get("yearfrom")),
        ("Year To", fields.get("yearto")),
        ("Qualification", fields.get("qualification")),
    ]), logo="college.png"))
    story.extend(_section(styles, "Continuing education you are currently attending (If any)", _field_grid(styles, [
        ("College / University", fields.get("height_2")),
        ("Year Start", fields.get("yearfrom_2")),
        ("Year End", fields.get("yearto_2")),
        ("Qualification", fields.get("qualification_2") or fields.get("qualification")),
    ]), logo="education.png"))
    story.extend(_section(styles, "Membership", _field_grid(styles, [
        ("Membership (Professional Bodies, Social, Sport etc)", fields.get("height_3")),
    ], 1), logo="membership.png"))
    story.extend(_section(styles, "Courses", _field_grid(styles, [
        ("Major Courses Attended (with date)", fields.get("height_4")),
    ], 1), logo="certificate.png"))
    language_rows = [
        [
            Paragraph("Language / Dialect", styles["table_head"]),
            Paragraph("Speak", styles["table_head"]),
            Paragraph("Read", styles["table_head"]),
            Paragraph("Write", styles["table_head"]),
        ],
        [Paragraph("English", styles["value"]), Paragraph(_escape(fields.get("lang")), styles["value"]), Paragraph(_escape(fields.get("lang_2")), styles["value"]), Paragraph(_escape(fields.get("lang_3")), styles["value"])],
        [Paragraph("Malay", styles["value"]), Paragraph(_escape(fields.get("lang_4")), styles["value"]), Paragraph(_escape(fields.get("lang_5")), styles["value"]), Paragraph(_escape(fields.get("lang_6")), styles["value"])],
        [Paragraph("Chinese", styles["value"]), Paragraph(_escape(fields.get("lang_7")), styles["value"]), Paragraph(_escape(fields.get("lang_8")), styles["value"]), Paragraph(_escape(fields.get("lang_9")), styles["value"])],
        [Paragraph("Tamil", styles["value"]), Paragraph(_escape(fields.get("lang_10")), styles["value"]), Paragraph(_escape(fields.get("lang_11")), styles["value"]), Paragraph(_escape(fields.get("lang_12")), styles["value"])],
        [Paragraph(_escape(fields.get("lang_other") or fields.get("others") or "Others"), styles["value"]), Paragraph(_escape(fields.get("lang_13")), styles["value"]), Paragraph(_escape(fields.get("lang_14")), styles["value"]), Paragraph(_escape(fields.get("lang_15")), styles["value"])],
        [Paragraph(_escape(fields.get("lang_other_2") or "Others"), styles["value"]), Paragraph(_escape(fields.get("lang_16")), styles["value"]), Paragraph(_escape(fields.get("lang_17")), styles["value"]), Paragraph(_escape(fields.get("lang_18")), styles["value"])],
    ]
    language_col = CONTENT_COL / 4
    language_table = Table(language_rows, colWidths=[language_col] * 4)
    language_table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), TEAL),
        ("BACKGROUND", (0, 1), (-1, -1), colors.white),
        ("BOX", (0, 0), (-1, -1), 0.3, LINE),
        ("INNERGRID", (0, 0), (-1, -1), 0.2, LINE),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
    ]))
    story.extend(_section(styles, "Language / Dialect", language_table, logo="language.png"))
    story.extend(_section(styles, "Activities / Interest / Hobbies", _field_grid(styles, [
        ("Activities / Interest / Hobbies", fields.get("height_5")),
    ], 1), logo="hobbies.png", logo_width=22 * mm, logo_height=22 * mm))
    story.extend(_section(styles, "General Information", _field_grid(styles, [
        ("Do you have any physical impairment?", _yes_no(fields.get("macro_4_checkbox_1"), fields.get("macro_4_checkbox_2"))),
        ("Have you had any serious or contagious illness prior to this application?", _yes_no(fields.get("macro_4_checkbox_3"), fields.get("macro_4_checkbox_4"))),
        ("Have you ever been in the service of this Company or its subsidiaries?", _yes_no(fields.get("macro_4_checkbox_5"), fields.get("macro_4_checkbox_6"))),
        ("Are you related to anyone working in this Company or its subsidiaries?", _yes_no(fields.get("macro_4_checkbox_7"), fields.get("macro_4_checkbox_8"))),
        ("Have you ever been dismissed or suspended from any position?", _yes_no(fields.get("macro_4_checkbox_9"), fields.get("macro_4_checkbox_10"))),
        ("Have you ever been convicted of criminal offences in the Court of Law?", _yes_no(fields.get("macro_4_checkbox_11"), fields.get("macro_4_checkbox_12"))),
        ("Have you ever been declared bankrupt?", _yes_no(fields.get("macro_4_checkbox_13"), fields.get("macro_4_checkbox_14"))),
        ("Are you currently engaged in any private businesses?", _yes_no(fields.get("macro_4_checkbox_15"), fields.get("macro_4_checkbox_16"))),
        ("Have you ever been involved with the use of any illegal drugs?", _yes_no(fields.get("macro_4_checkbox_17"), fields.get("macro_4_checkbox_18"))),
        ("Do you have a valid driving licence? What class?", _yes_no(fields.get("macro_4_checkbox_19"), fields.get("macro_4_checkbox_20"))),
    ], 2), logo="others.png"))
    story.extend(_section(styles, "Availability", _field_grid(styles, [
        ("By which date would you be available to take up this new appointment?", fields.get("lastsalary")),
        ("Expected Salary", fields.get("lastsalary_2")),
        ("Expected Benefits", fields.get("expectedsalary")),
    ], 2), logo="interview.png"))
    story.extend(_section(
        styles,
        "References Details",
        _banner(styles, "Reference 1"),
        _field_grid(styles, [
            ("Name of Referee", fields.get("ref1name")),
            ("Occupation", fields.get("ref1pos")),
            ("Name of Company", fields.get("ref1com")),
            ("Email Address", fields.get("ref1email")),
            ("Phone Number", fields.get("ref1phn")),
        ]),
        _banner(styles, "Reference 2"),
        _field_grid(styles, [
            ("Name of Referee", fields.get("ref1name_2")),
            ("Occupation", fields.get("ref1pos_2")),
            ("Name of Company", fields.get("ref1com_2")),
            ("Email Address", fields.get("ref1email_2")),
            ("Phone Number", fields.get("ref1phn_2")),
        ]),
        logo="reference-details.png",
    ))
    story.extend(_section(styles, "Applicant Declaration",
        Paragraph("The particulars which I have stated are true and correct to the best of my knowledge and made on my own behalf. Any false or inaccurate information given will render any subsequent employment contract null and void.", styles["body"]),
        _field_grid(styles, [
            ("Signature of Applicant", fields.get("appname") or candidate_name),
            ("Date", fields.get("dateapplied") or fields.get("date")),
        ], 2, width=CONTENT_COL),
    ))
    story.extend(_section(styles, "MACROKIOSK Personal Data Consent for Job Applicants",
        Paragraph(
            f'I <b>{_escape(fields.get("macro_5_yourname") or fields.get("name") or candidate_name)}</b>, NRIC/Passport <b>{_escape(fields.get("macro_5_nric") or fields.get("passportnumber"))}</b> hereby grant consent to VENOVOX SDN BHD to conduct background screening as part of the recruitment process.',
            styles["body"],
        ),
        _field_grid(styles, [
            ("Candidate's Name", fields.get("macro_5_name") or fields.get("name") or candidate_name),
            ("Date", fields.get("macro_5_date") or fields.get("dateapplied") or fields.get("date")),
            ("NRIC/Passport No.", fields.get("nric") or fields.get("passportnumber")),
        ], width=CONTENT_COL),
        _file_card(
            styles,
            "Candidate's Signature",
            _first_file(files, "macro_doc_5_1", "applicant_signature"),
        ),
    ))
    story.extend(_section(styles, "General Assignment",
        Paragraph("If you are selected for the applied position, please share with us on what you can contribute to MACROKIOSK.", styles["body"]),
        Paragraph(_escape(fields.get("macro_6_text_1")), styles["value"]),
        logo="writing.png",
    ))
    story.extend(_section(styles, "HR PDPA Consent Form",
        Paragraph("The information you provide will be used and processed by MACROKIOSK for purposes related to your registration of interest and the processing of your application for employment. By giving your consent, you agree to your data being used in conjunction with recruitment and employment purposes.", styles["body"]),
        _field_grid(styles, [
            ("Name", fields.get("macro_7_name") or fields.get("name") or candidate_name),
            ("NRIC/ID No.", fields.get("macro_7_nric") or fields.get("nric") or fields.get("passportnumber")),
            ("Date", fields.get("macro_7_date") or fields.get("dateapplied") or fields.get("date")),
        ]),
        logo="contract.png",
    ))

    # MacroKiosk HR-only fields from the HTML "OFFICE USE ONLY" panel.
    office_heading_style = ParagraphStyle(
        "MacroOfficeHeading", parent=styles["section"],
        fontName="Helvetica-Bold", fontSize=11, leading=14,
    )
    story.append(PageBreak())
    story.append(Paragraph("OFFICE USE ONLY", office_heading_style))
    story.append(Spacer(1, 4))

    # The outer office box is 164 mm wide with 6 mm padding on each side;
    # nested content must therefore be 152 mm wide to keep every border aligned.
    office_content_width = INNER_WIDTH - 12 * mm

    def office_subheading(label):
        story.append(_banner(styles, label, width=INNER_WIDTH))
        story.append(Spacer(1, 3))

    def office_box(flowable):
        boxed = Table([[flowable]], colWidths=[INNER_WIDTH], splitByRow=1)
        boxed.setStyle(TableStyle([
            ("BOX", (0, 0), (-1, -1), 0.5, LINE),
            ("BACKGROUND", (0, 0), (-1, -1), CARD_BG),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
            ("TOPPADDING", (0, 0), (-1, -1), 5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ]))
        return boxed

    office_subheading("PERSONAL PARTICULARS")
    story.append(office_box(_field_grid(styles, [
        ("Full Name (as in Identity Card)", fields.get("office_full_name")),
        ("Permanent Home Address", fields.get("office_permanent_address")),
        ("Current Home Address", fields.get("office_current_address")),
        ("Date of Birth", fields.get("office_dob")),
        ("Age", fields.get("office_age")),
        ("Sex", fields.get("office_sex")),
        ("Place of Birth", fields.get("office_place_of_birth")),
        ("Email", fields.get("office_email")),
        ("Identity Card No.", fields.get("office_identity_card")),
        ("Marital Status", fields.get("office_marital_status")),
        ("Nationality", fields.get("office_nationality")),
        ("House Phone No.", fields.get("office_house_phone")),
        ("Office Phone No.", fields.get("office_office_phone")),
        ("Handphone No.", fields.get("office_handphone")),
    ], 2, width=office_content_width)))

    office_subheading("FAMILY INFORMATION (PARENTS, BROTHERS, SISTERS, SPOUSE, CHILDREN)")
    family_rows = [[Paragraph(x, styles["label"]) for x in
                    ["Name", "Relationship", "Age", "Occupation", "Place of Work"]]]
    for i, relation in enumerate(["Father", "Mother", "Spouse", "", "", "", ""], 1):
        family_rows.append([
            Paragraph(_escape(fields.get(f"office_family_name_{i}") or "—"), styles["value"]),
            Paragraph(_escape(relation or fields.get(f"office_family_relationship_{i}") or "—"), styles["value"]),
            Paragraph(_escape(fields.get(f"office_family_age_{i}") or "—"), styles["value"]),
            Paragraph(_escape(fields.get(f"office_family_occupation_{i}") or "—"), styles["value"]),
            Paragraph(_escape(fields.get(f"office_family_work_{i}") or "—"), styles["value"]),
        ])
    family_table = Table(family_rows, colWidths=[30*mm, 24*mm, 12*mm, 40*mm, 46*mm],
                         repeatRows=1, splitByRow=1)
    family_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(office_box(family_table))

    office_subheading("INTERVIEW ASSESSMENT")
    interview_rows = [[Paragraph(x, styles["label"]) for x in ["Criteria", "Rating", "Remarks"]]]
    criteria = ["General Appearance & Impression", "Personality & Attitude",
                "Language Proficiency", "Qualifications", "Working Experience",
                "Overall Assessment"]
    for i, criterion in enumerate(criteria, 1):
        interview_rows.append([
            Paragraph(f"{i}. {_escape(criterion)}", styles["value"]),
            Paragraph(_escape(fields.get(f"office_interview_{i}_rating") or "—"), styles["value"]),
            Paragraph(_escape(fields.get(f"office_interview_{i}_remarks") or "—"), styles["value"]),
        ])
    interview_table = Table(interview_rows, colWidths=[68*mm, 25*mm, 59*mm],
                            repeatRows=1, splitByRow=1)
    interview_table.setStyle(TableStyle([
        ("GRID", (0, 0), (-1, -1), 0.4, LINE),
        ("BACKGROUND", (0, 0), (-1, 0), HEADER_BG),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(office_box(interview_table))
    story.append(office_box(_field_grid(styles, [
        ("Additional Comments", fields.get("office_additional_comments")),
        ("Major Shortcomings", fields.get("office_major_shortcomings")),
    ], 2, width=office_content_width)))

    office_subheading("1ST INTERVIEW")
    story.append(office_box(_field_grid(styles, [
        ("Interviewed By", fields.get("office_first_interviewed_by")),
        ("Comments", fields.get("office_first_comments")),
        ("Result", fields.get("office_first_result")),
    ], 2, width=office_content_width)))

    office_subheading("2ND INTERVIEW")
    story.append(office_box(_field_grid(styles, [
        ("Interviewed By", fields.get("office_second_interviewed_by")),
        ("Comments", fields.get("office_second_comments")),
        ("Result", fields.get("office_second_result")),
    ], 2, width=office_content_width)))

    office_subheading("REFERENCE CHECK")
    story.append(office_box(_field_grid(styles, [
        ("Spoken to By", fields.get("office_reference_spoken_to")),
        ("Company", fields.get("office_reference_company")),
        ("Relationship", fields.get("office_reference_relationship")),
        ("Date", fields.get("office_reference_date")),
        ("Verbal Police Vetting", fields.get("office_verbal_police_vetting")),
        ("Comments", fields.get("office_reference_comments")),
        ("Conducted By", fields.get("office_vetting_conducted_by")),
        ("Date", fields.get("office_vetting_date")),
    ], 2, width=office_content_width)))

    office_subheading("APPOINTMENT")
    story.append(office_box(_field_grid(styles, [
        ("Date of Commencement", fields.get("office_appointment_start_date")),
        ("Company", fields.get("office_appointment_company")),
        ("Department", fields.get("office_appointment_department")),
        ("Designation", fields.get("office_appointment_designation")),
        ("Grade", fields.get("office_appointment_grade")),
        ("Basic Salary", fields.get("office_appointment_salary")),
        ("Other Benefits / Allowance", fields.get("office_appointment_benefits")),
        ("Approved By", fields.get("office_approved_by")),
        ("Affirmed By", fields.get("office_affirmed_by")),
        ("HOC / HOD / CEO / COO", fields.get("office_executive_approval")),
        ("Human Capital Department", fields.get("office_human_capital")),
    ], 2, width=office_content_width)))

    return story