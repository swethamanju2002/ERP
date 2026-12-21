"""Excel and PDF exports of report sections (the same data the HTML report shows)."""
import io

from django.http import HttpResponse


def to_xlsx(title, sections, filename):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    wb = Workbook()
    ws = wb.active
    ws.title = "Report"
    ws.append([title])
    ws["A1"].font = Font(bold=True, size=14)
    ws.append([])
    for sec in sections:
        ws.append([sec["title"]])
        ws.cell(ws.max_row, 1).font = Font(bold=True, size=12)
        ws.append(sec["headers"])
        for c in ws[ws.max_row]:
            c.font, c.fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="C8102E")
            c.alignment = Alignment(wrap_text=True)
        for row in sec["rows"]:
            ws.append([("" if v is None else v) for v in row])
        if sec.get("note"):
            ws.append([sec["note"]])
            ws.cell(ws.max_row, 1).font = Font(italic=True, color="666666")
        ws.append([])
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = min(max((len(str(c.value)) for c in col if c.value is not None), default=10) + 2, 48)
    buf = io.BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}.xlsx"'
    return resp


def to_pdf(title, sections, filename):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    buf = io.BytesIO()
    from core import letterhead
    from core.models import OrganizationSettings

    doc = SimpleDocTemplate(buf, pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=letterhead.TOP_MARGIN, bottomMargin=letterhead.BOTTOM_MARGIN, title=title)
    deco = letterhead.make_page_decorator(OrganizationSettings.load().org_name, landscape(A4), "CONFIDENTIAL - for authorised internal use only")
    st = getSampleStyleSheet()
    cell_style = st["BodyText"]
    cell_style.fontSize = 8
    cell_style.leading = 10
    story = [Paragraph(title, st["Title"])]
    for sec in sections:
        story += [Spacer(1, 6), Paragraph(sec["title"], st["Heading3"])]
        data = [[Paragraph(f"<b>{h}</b>", cell_style) for h in sec["headers"]]] + [[Paragraph(str("" if v is None else v).replace("&", "&amp;").replace("<", "&lt;"), cell_style) for v in r] for r in sec["rows"]]
        if len(data) == 1:
            data.append([Paragraph("No data", cell_style)] + [""] * (len(sec["headers"]) - 1))
        t = Table(data, repeatRows=1)
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f3d4d9")), ("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#cccccc")), ("VALIGN", (0, 0), (-1, -1), "TOP")]))
        story.append(t)
        if sec.get("note"):
            story.append(Paragraph(f"<i>{sec['note']}</i>", cell_style))
    doc.build(story, onFirstPage=deco, onLaterPages=deco)
    resp = HttpResponse(buf.getvalue(), content_type="application/pdf")
    resp["Content-Disposition"] = f'attachment; filename="{filename}.pdf"'
    return resp