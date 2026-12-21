"""ReportLab PDF rendering for fee invoices, receipts, EMI receipts and credit notes."""
import io
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core.branding import WEBSITE_URL, brand_rl
from core.models import OrganizationSettings
from core.utils import inr_format

RED = colors.HexColor("#C8102E")
GREEN = colors.HexColor("#1B9E5A")
GREY = colors.HexColor("#5B6470")
LIGHT = colors.HexColor("#F2F4F7")

IMG_DIR = Path(__file__).resolve().parent.parent / "static" / "img"
LOGO_PATH, SIGNATURE_PATH = IMG_DIR / "e2e_logo.png", IMG_DIR / "founder_signature.png"


_ONES = "Zero One Two Three Four Five Six Seven Eight Nine Ten Eleven Twelve Thirteen Fourteen Fifteen Sixteen Seventeen Eighteen Nineteen".split()
_TENS = "_ _ Twenty Thirty Forty Fifty Sixty Seventy Eighty Ninety".split()


def _below_100(n):
    return _ONES[n] if n < 20 else _TENS[n // 10] + (" " + _ONES[n % 10] if n % 10 else "")


def amount_in_words(value):
    """Indian numbering: 45,000 -> 'Rupees Forty Five Thousand Only'."""
    n = int(value or 0)
    if n == 0:
        return "Rupees Zero Only"
    parts = []
    for div, label in ((10000000, "Crore"), (100000, "Lakh"), (1000, "Thousand"), (100, "Hundred")):
        q, n = divmod(n, div)
        if q:
            parts.append(f"{_below_100(q)} {label}")
    if n:
        parts.append(_below_100(n))
    return "Rupees " + " ".join(parts) + " Only"


def _brand_image(path, width):
    """Flowable for a branding image. Accepts the .png we ship, or the same name as .jpg/.jpeg/.jfif/.webp
    (Windows keeps the original extension when files are copied by hand). Returns None if nothing is found."""
    import io

    from PIL import Image as PILImage

    for ext in (".png", ".jpg", ".jpeg", ".jfif", ".webp"):
        cand = path.with_suffix(ext)
        if cand.exists():
            try:
                im = PILImage.open(cand).convert("RGBA")
                buf = io.BytesIO()
                im.save(buf, "PNG")
                buf.seek(0)
                return Image(buf, width=width, height=width * im.height / im.width)
            except Exception:
                continue
    return None

TITLES = {
    "FEE_INVOICE": "FEE INVOICE",
    "RECEIPT": "PAYMENT RECEIPT",
    "EMI_RECEIPT": "EMI PAYMENT RECEIPT",
    "CREDIT_NOTE": "CREDIT NOTE / REFUND",
}


def money(v):
    return f"Rs. {inr_format(v)}"


def _watermark(text):
    def draw(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Bold", 80)
        canvas.setFillColor(colors.Color(0.85, 0.85, 0.85, alpha=0.35))
        canvas.translate(A4[0] / 2, A4[1] / 2)
        canvas.rotate(35)
        canvas.drawCentredString(0, 0, text)
        canvas.restoreState()
        canvas.saveState()
        canvas.setFont("Helvetica", 7.5)
        canvas.setFillColor(GREY)
        canvas.drawCentredString(A4[0] / 2, 10 * mm, "This is a computer-generated document.")
        canvas.restoreState()

    return draw


def render_pdf(invoice):
    org = OrganizationSettings.load()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=16 * mm, rightMargin=16 * mm, topMargin=14 * mm, bottomMargin=18 * mm,
                            title=f"{getattr(invoice, 'title_text', None) or TITLES[invoice.doc_type]} {invoice.number or 'DRAFT'}", author=org.org_name)
    ss = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=ss["Normal"], fontSize=8.5, textColor=GREY, leading=11)
    body = ParagraphStyle("body", parent=ss["Normal"], fontSize=9.5, leading=13)
    bold = ParagraphStyle("bold", parent=body, fontName="Helvetica-Bold")
    brand = ParagraphStyle("brand", parent=ss["Title"], fontSize=17, textColor=RED, alignment=0, spaceAfter=0, leading=20)
    title = ParagraphStyle("title", parent=ss["Title"], fontSize=15, textColor=colors.HexColor("#1b1f27"), alignment=0)
    right = ParagraphStyle("right", parent=body, alignment=2)

    link = '<a href="{u}" color="#1a56c4">{t}</a>'
    contact = [org.address.replace("\n", "<br/>")] if org.address else []
    contact.append("Email: " + link.format(u=f"mailto:{org.official_email}", t=org.official_email))  # tap / click opens the mail app with this address in "To"
    if org.phone:
        contact.append("Phone: " + link.format(u=f"tel:{org.phone}", t=org.phone))
    contact.append("Web: " + link.format(u=WEBSITE_URL, t=WEBSITE_URL))  # opens in the browser (works on mobile PDF viewers too)
    if org.registration_note:
        contact.append(org.registration_note)
    if org.tax_enabled and org.tax_registration_number:
        contact.append(f"{org.tax_label} No: {org.tax_registration_number}")

    story = []
    logo = _brand_image(LOGO_PATH, 34 * mm) or ""
    # The logo already spells "ERRORS2EXPERTS", so with a logo only the descriptor ("IT Training & IT Services") sits under it.
    import re as _re

    tagline = _re.sub(r"(?i)errors\s*2\s*experts", "", org.org_name or "").strip(" -–—|,:") or (org.org_name or "")
    brand_cell = [logo, Spacer(1, 1.5 * mm), Paragraph(brand_rl(tagline), ParagraphStyle("b2", parent=brand, fontSize=12, leading=15))] if logo else [Paragraph(brand_rl(org.org_name), brand)]
    header = Table([[brand_cell, Paragraph("<br/>".join(contact), ParagraphStyle("c", parent=small, alignment=2, leading=12))]], colWidths=[95 * mm, 83 * mm])
    header.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 1.5, GREEN), ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                                ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (1, 0), (1, 0), 0)]))
    story += [header, Spacer(1, 6 * mm), Paragraph(getattr(invoice, "title_text", None) or TITLES[invoice.doc_type] + (" (REVISED)" if invoice.revision else ""), title), Spacer(1, 2 * mm)]

    adm = invoice.admission
    meta_rows = [
        [Paragraph("Document No", small), Paragraph(invoice.number or "DRAFT - not issued", bold),
         Paragraph("Issue date", small), Paragraph(f"{invoice.issue_date:%d %b %Y}" if invoice.issue_date else "-", bold)],
        [Paragraph(getattr(invoice, "id_label", "Student ID"), small), Paragraph(adm.student.student_id, bold),
         Paragraph("Due date", small), Paragraph(f"{invoice.due_date:%d %b %Y}" if invoice.due_date else "-", bold)],
    ]
    meta = Table(meta_rows, colWidths=[28 * mm, 62 * mm, 28 * mm, 60 * mm])
    meta.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), LIGHT), ("BOTTOMPADDING", (0, 0), (-1, -1), 4), ("TOPPADDING", (0, 0), (-1, -1), 4)]))
    story += [meta, Spacer(1, 4 * mm)]

    bill = [Paragraph("<b>Billed to</b>", small), Paragraph(invoice.bill_to_name, bold), Paragraph(invoice.bill_to_email, body)]
    if invoice.bill_to_mobile:
        bill.append(Paragraph(f"Mobile: {invoice.bill_to_mobile}", body))
    course = [Paragraph(f"<b>{getattr(invoice, 'item_label', 'Course')}</b>", small), Paragraph(adm.course_name or adm.course.name, bold)]
    if adm.batch_name:
        course.append(Paragraph(f"Batch: {adm.batch_name}", body))
    two = Table([[bill, course]], colWidths=[89 * mm, 89 * mm])
    two.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story += [two, Spacer(1, 5 * mm)]

    rows = [["#", "Description", "Amount"]]
    for i, item in enumerate(invoice.items.all(), 1):
        rows.append([str(i), Paragraph(item.description, body), money(item.amount)])
    items = Table(rows, colWidths=[10 * mm, 126 * mm, 42 * mm])
    items.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1b1f27")), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("ALIGN", (2, 0), (2, -1), "RIGHT"), ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#D0D5DD")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, LIGHT]), ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story += [items, Spacer(1, 3 * mm)]

    sums = [["Subtotal", money(invoice.subtotal)]]
    if invoice.discount:
        sums.append(["Discount", f"- {money(invoice.discount)}"])
    if invoice.tax_percent:
        sums.append([f"{invoice.tax_label or 'Tax'} ({invoice.tax_percent}%)", money(invoice.tax_amount)])
    sums.append(["Total", money(invoice.total)])
    if invoice.doc_type == "FEE_INVOICE":
        sums.append(["Amount received to date", money(invoice.amount_received)])
        sums.append(["Outstanding balance", money(invoice.balance)])
    elif invoice.doc_type in ("RECEIPT", "EMI_RECEIPT"):
        sums.append(["Amount received (verified)", money(invoice.amount_received)])
        sums.append([getattr(invoice, "balance_label", "Remaining balance on admission"), money(invoice.balance)])
    totals = Table(sums, colWidths=[118 * mm, 60 * mm], hAlign="RIGHT")
    last = len(sums) - 1
    totals.setStyle(TableStyle([
        ("ALIGN", (1, 0), (1, -1), "RIGHT"), ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("FONTNAME", (0, 0), (-1, -1), "Helvetica"), ("LINEABOVE", (0, 0), (-1, 0), 0.6, GREY),
        ("FONTNAME", (0, last), (-1, last), "Helvetica-Bold"), ("TEXTCOLOR", (0, last), (-1, last), RED),
        ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
    ]))
    story += [totals, Spacer(1, 2 * mm), Paragraph(f"<b>Amount in words:</b> {amount_in_words(invoice.amount_received if invoice.doc_type in ("RECEIPT", "EMI_RECEIPT") else invoice.total)}", small), Spacer(1, 4 * mm)]

    pay = [["Payment method", invoice.payment_method or "-"], ["Payment reference", invoice.payment_reference or "-"],
           ["Payment status", invoice.payment_status_text or "-"]]
    if getattr(adm, "payment_date", None):
        pay.insert(1, ["Payment date", f"{adm.payment_date:%d %b %Y}"])
    pt = Table(pay, colWidths=[40 * mm, 138 * mm])
    pt.setStyle(TableStyle([("FONTSIZE", (0, 0), (-1, -1), 9), ("TEXTCOLOR", (0, 0), (0, -1), GREY), ("BOTTOMPADDING", (0, 0), (-1, -1), 2), ("TOPPADDING", (0, 0), (-1, -1), 2)]))
    story += [pt]
    if invoice.notes:
        story += [Spacer(1, 3 * mm), Paragraph("<b>Notes</b>", small), Paragraph(invoice.notes.replace("\n", "<br/>"), body)]
    terms = [ln.strip() for ln in invoice.terms_text.splitlines() if ln.strip()]
    story += [Spacer(1, 4 * mm), KeepTogether([Paragraph("<b>Terms &amp; Conditions</b>", small), Spacer(1, 1 * mm)] +
                                              [Paragraph(escape(ln), ParagraphStyle("tc", parent=small, leading=11, spaceAfter=1.5)) for ln in terms])]
    from accounts.models import User
    from core import roles as R

    name = (org.signatory_name or "").strip()
    if not name or name == "Authorized Signatory":  # not customised in Organization Settings: use the Founder's name
        founder = User.objects.filter(role=R.FOUNDER, is_active=True).order_by("pk").first()
        name = (founder.get_full_name() or founder.username) if founder else "Authorized Signatory"
    role_line = org.signatory_title if (org.signatory_title or "").strip() and org.signatory_title != "Errors2Experts" else "Founder"
    sig_img = _brand_image(SIGNATURE_PATH, 42 * mm) or Spacer(1, 14 * mm)
    sign = Table([[Paragraph("Authorised Signatory", ParagraphStyle("f", parent=small, alignment=1))], [sig_img],
                  [Paragraph(f"<b>{name}</b>" + ("" if name.strip().lower() == role_line.strip().lower() else f"<br/>{role_line}") + f"<br/>{brand_rl(org.org_name)}", ParagraphStyle("n", parent=body, alignment=1, leading=12))]], colWidths=[70 * mm], hAlign="RIGHT")
    sign.setStyle(TableStyle([("ALIGN", (0, 0), (-1, -1), "CENTER"), ("LINEABOVE", (0, 2), (0, 2), 0.6, GREY), ("TOPPADDING", (0, 2), (0, 2), 3),
                              ("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 4), ("TOPPADDING", (0, 1), (-1, 1), 2), ("BOTTOMPADDING", (0, 1), (-1, 1), 0)]))
    story += [Spacer(1, 8 * mm), KeepTogether([sign])]

    mark = "DRAFT" if invoice.status == "DRAFT" else ("CANCELLED" if invoice.status == "CANCELLED" else "")
    cb = _watermark(mark)
    doc.build(story, onFirstPage=cb, onLaterPages=cb)
    return buf.getvalue()