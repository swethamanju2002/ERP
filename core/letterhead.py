"""Company letterhead for downloaded PDF reports - the same top (logo + name box, gold rule) and bottom (gold rule + verification / MSME lines) as the internship certificate."""
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.units import mm

LOGO = Path(__file__).resolve().parent.parent / "static" / "img" / "e2e_logo.png"
MAROON, GOLD, GREEN, INK = colors.HexColor("#8B1A1A"), colors.HexColor("#B8892B"), colors.HexColor("#2E7D4F"), colors.HexColor("#222222")

TAGLINE = "Learn \u2022 Build \u2022 Grow"
ADDRESS = "N.G.O Colony, Trichy\u2013Dindigul Road, Dindigul \u2013 624005, Tamil Nadu | +91 93633 42646"
CONTACT = "errors2experts.official@gmail.com | www.errors2experts.com"
FOOT1 = "Document Verification: To verify this document, please contact us at errors2experts.official@gmail.com."
FOOT2 = "Errors2Experts IT Training & IT Services \u2022 MSME: UDYAM-TN-06-0108008 \u2022 errors2experts.official@gmail.com \u2022 +91 93633 42646"

TOP_MARGIN = 40 * mm  # space the header takes on every page
BOTTOM_MARGIN = 22 * mm
SIDE = 12 * mm


def make_page_decorator(org_name, pagesize, confidential=""):
    """Returns the onFirstPage / onLaterPages callback for a SimpleDocTemplate."""
    width, height = pagesize

    def draw(c, doc):
        c.saveState()
        left, right = SIDE, width - SIDE
        box_h, top = 19 * mm, height - 10 * mm
        bottom = top - box_h
        # header box: logo cell | company details cell
        c.setStrokeColor(INK)
        c.setLineWidth(0.8)
        c.rect(left, bottom, right - left, box_h, stroke=1, fill=0)
        logo_w = 46 * mm
        c.line(left + logo_w, bottom, left + logo_w, top)
        if LOGO.exists():
            lw = logo_w - 8 * mm
            lh = lw * 230 / 407
            if lh > box_h - 4 * mm:
                lh = box_h - 4 * mm
                lw = lh * 407 / 230
            c.drawImage(str(LOGO), left + (logo_w - lw) / 2, bottom + (box_h - lh) / 2, lw, lh, mask="auto")
        tx = right - 4 * mm
        c.setFillColor(MAROON)
        c.setFont("Helvetica-Bold", 11.5)
        c.drawRightString(tx, top - 6 * mm, org_name.upper())
        c.setFillColor(GREEN)
        c.setFont("Helvetica-Oblique", 8)
        c.drawRightString(tx, top - 9.8 * mm, TAGLINE)
        c.setFillColor(INK)
        c.setFont("Helvetica", 7.3)
        c.drawRightString(tx, top - 13.2 * mm, ADDRESS)
        c.drawRightString(tx, top - 16.4 * mm, CONTACT)
        # gold rule under the header
        c.setStrokeColor(GOLD)
        c.setLineWidth(1.8)
        c.line(left, bottom - 5 * mm, right, bottom - 5 * mm)
        # footer
        c.line(left, 17 * mm, right, 17 * mm)
        c.setFillColor(INK)
        c.setFont("Helvetica", 7.2)
        c.drawCentredString(width / 2, 12.5 * mm, FOOT1)
        c.drawCentredString(width / 2, 9 * mm, FOOT2)
        c.setFont("Helvetica", 7)
        c.setFillColor(colors.grey)
        if confidential:
            c.drawString(left, 5 * mm, confidential)
        c.drawRightString(right, 5 * mm, f"Page {doc.page}")
        c.restoreState()

    return draw