"""CSV / XLSX / PDF rendering of ReportResult objects."""
import csv
import io
from datetime import date, datetime
from decimal import Decimal

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from core import letterhead
from core.branding import brand_rl

from core.models import OrganizationSettings
from core.utils import inr_format
from django.utils import timezone

PDF_MAX_ROWS = 2500
RED, GREEN = colors.HexColor("#C8102E"), colors.HexColor("#1B9E5A")
CONFIDENTIAL = "CONFIDENTIAL - for authorised internal use only"


def _csv_safe(v):
    """Neutralise spreadsheet formula injection (=, +, -, @) in text cells."""
    if isinstance(v, str) and v[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _plain(v):
    if v is None:
        return ""
    if isinstance(v, (datetime, date)):
        return v.isoformat() if isinstance(v, date) and not isinstance(v, datetime) else v.strftime("%Y-%m-%d %I:%M %p")
    return v


def to_csv(rep):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([rep.title])
    w.writerow([rep.subtitle, f"Generated {timezone.localtime():%Y-%m-%d %I:%M %p} IST", CONFIDENTIAL])
    w.writerow(rep.headers)
    for r in rep.rows:
        w.writerow([_csv_safe(_plain(c)) for c in r])
    if rep.totals:
        w.writerow([_csv_safe(_plain(c)) for c in rep.totals])
    for n in rep.notes:
        w.writerow([n])
    if not rep.rows:
        w.writerow(["No records for the selected filters."])
    return buf.getvalue().encode("utf-8-sig")


def fill_sheet(ws, rep, org_name=""):
    ws.append([org_name or rep.title])
    ws.append([rep.title])
    ws.append([f"{rep.subtitle}  |  Generated {timezone.localtime():%Y-%m-%d %I:%M %p} IST  |  {CONFIDENTIAL}"])
    ws.append([])
    ws.append(rep.headers)
    head_row = ws.max_row
    for c in ws[head_row]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1B1F27")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for r in rep.rows:
        ws.append([_csv_safe(_plain(c)) if not isinstance(c, Decimal) else c for c in r])
    if rep.totals:
        ws.append([_csv_safe(_plain(c)) if not isinstance(c, Decimal) else c for c in rep.totals])
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for n in rep.notes:
        ws.append([n])
    if not rep.rows:
        ws.append(["No records for the selected filters."])
    for idx in rep.money_cols:
        for row in ws.iter_rows(min_row=head_row + 1, min_col=idx + 1, max_col=idx + 1):
            for c in row:
                if isinstance(c.value, Decimal):
                    c.number_format = "#,##0.00"
    ws["A1"].font = Font(bold=True, size=14, color="C8102E")
    ws["A2"].font = Font(bold=True, size=12)
    for i, h in enumerate(rep.headers, 1):
        width = max([len(str(h))] + [len(str(_plain(r[i - 1]))) for r in rep.rows[:200] if len(r) >= i]) + 2
        ws.column_dimensions[get_column_letter(i)].width = min(max(width, 10), 48)
    ws.freeze_panes = ws.cell(row=head_row + 1, column=1)


def to_xlsx(reports, summary_rows=None, title="Report"):
    reports = reports if isinstance(reports, (list, tuple)) else [reports]
    org = OrganizationSettings.load().org_name
    wb = Workbook()
    first = wb.active
    if summary_rows is not None:
        first.title = "Summary"
        first.append([org])
        first.append([title])
        first.append([f"Generated {timezone.localtime():%Y-%m-%d %I:%M %p} IST  |  {CONFIDENTIAL}"])
        first.append([])
        first.append(["Metric", "Value"])
        for c in first[5]:
            c.font = Font(bold=True)
        for k, v in summary_rows:
            first.append([k, v])
        first["A1"].font = Font(bold=True, size=14, color="C8102E")
        first.column_dimensions["A"].width = 48
        first.column_dimensions["B"].width = 24
        sheets = [(r, wb.create_sheet()) for r in reports]
    else:
        sheets = [(reports[0], first)] + [(r, wb.create_sheet()) for r in reports[1:]]
    used = set()
    for rep, ws in sheets:
        name = "".join(ch for ch in rep.title if ch not in "[]:*?/\\")[:28] or "Sheet"
        base, n = name, 2
        while name in used:
            name = f"{base[:25]}_{n}"
            n += 1
        used.add(name)
        ws.title = name
        fill_sheet(ws, rep, org)
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _cell(v, money):
    v = _plain(v)
    if isinstance(v, Decimal):
        return inr_format(v) if money else (str(v.normalize()) if v == v.to_integral() else str(v))
    return "" if v is None else str(v)


def _story(rep, styles, org):
    body = ParagraphStyle("cell", parent=styles["Normal"], fontSize=7.5, leading=9)
    head = ParagraphStyle("hcell", parent=body, textColor=colors.white, fontName="Helvetica-Bold")
    s = [Paragraph(rep.title, ParagraphStyle("t", parent=styles["Title"], textColor=RED, alignment=0, fontSize=15)),
         Paragraph(f"{brand_rl(org.org_name)} &nbsp;|&nbsp; {rep.subtitle} &nbsp;|&nbsp; Generated {timezone.localtime():%d %b %Y %I:%M %p} IST", styles["Normal"]),
         Paragraph(CONFIDENTIAL, ParagraphStyle("conf", parent=styles["Normal"], textColor=colors.HexColor("#8a1c1c"), fontSize=8)), Spacer(1, 4 * mm)]
    rows = rep.rows[:PDF_MAX_ROWS]
    data = [[Paragraph(str(h), head) for h in rep.headers]]
    for r in rows:
        data.append([Paragraph(_cell(c, i in rep.money_cols).replace("&", "&amp;").replace("<", "&lt;"), body) for i, c in enumerate(r)])
    if rep.totals:
        data.append([Paragraph(f"<b>{_cell(c, i in rep.money_cols)}</b>".replace("&", "&amp;") if c != "" else "", body) for i, c in enumerate(rep.totals)])
    if not rows:
        s.append(Paragraph("No records for the selected filters.", styles["Normal"]))
    else:
        t = Table(data, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#1b1f27")), ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#c9ced6")),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f2f4f7")]), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("TOPPADDING", (0, 0), (-1, -1), 2), ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        s.append(t)
    if len(rep.rows) > PDF_MAX_ROWS:
        s.append(Paragraph(f"Showing the first {PDF_MAX_ROWS} of {len(rep.rows)} rows. Download the Excel/CSV version for the full data.", styles["Italic"]))
    for n in rep.notes:
        s.append(Paragraph(n.replace("&", "&amp;"), ParagraphStyle("n", parent=styles["Normal"], fontSize=8, textColor=colors.HexColor("#5b6470"))))
    return s


def to_pdf(reports, summary_rows=None, title="Report"):
    reports = reports if isinstance(reports, (list, tuple)) else [reports]
    org = OrganizationSettings.load()
    styles = getSampleStyleSheet()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=letterhead.TOP_MARGIN, bottomMargin=letterhead.BOTTOM_MARGIN, title=title,
                            author=org.org_name)
    story = []
    if summary_rows is not None:
        story += [Paragraph(title, ParagraphStyle("t", parent=styles["Title"], textColor=RED, alignment=0)),
                  Paragraph(f"{brand_rl(org.org_name)} - generated {timezone.localtime():%d %b %Y %I:%M %p} IST", styles["Normal"]),
                  Paragraph(CONFIDENTIAL, styles["Normal"]), Spacer(1, 6 * mm)]
        t = Table([["Metric", "Value"]] + [[k, str(v)] for k, v in summary_rows], colWidths=[120 * mm, 60 * mm])
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), GREEN), ("TEXTCOLOR", (0, 0), (-1, 0), colors.white), ("GRID", (0, 0), (-1, -1), 0.3, colors.grey),
                               ("FONTSIZE", (0, 0), (-1, -1), 9)]))
        story += [t, PageBreak()]
    for i, rep in enumerate(reports):
        story += _story(rep, styles, org)
        if i < len(reports) - 1:
            story.append(PageBreak())

    footer = letterhead.make_page_decorator(org.org_name, landscape(A4), CONFIDENTIAL)  # same top / bottom as the company certificate

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()