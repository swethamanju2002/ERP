"""Monthly archive: every month's books are generated (XLSX + PDF), stored privately and emailed to the admin email."""
import logging
from decimal import Decimal
from types import SimpleNamespace

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone

from core import roles as R
from core.audit import log_audit
from core.emailing import queue_email, site_url, user_emails
from core.models import OrganizationSettings
from core.utils import add_months, month_bounds, today
from finance import metrics

from . import builders, exports
from .models import MonthlyArchive

log = logging.getLogger(__name__)
ARCHIVE_REPORTS = ["monthly_income", "monthly_expense", "cash_movement", "admissions", "course_revenue", "bde_performance", "pending_payments",
                   "emi_due", "emi_overdue", "emi_collection", "invoice_register", "refunds", "expense_category", "approval_audit", "target_achievement"]


def previous_month(on=None):
    first = (on or today()).replace(day=1)
    prev = add_months(first, -1)
    return prev.year, prev.month


def summary_rows(start, end):
    from admissions.models import Admission
    from emi.models import EMIInstallment

    new_adm = Admission.objects.filter(status=Admission.APPROVED, approved_at__date__gte=start, approved_at__date__lte=end).count()
    return [
        ("Period", f"{start:%d %b %Y} - {end:%d %b %Y}"),
        ("Verified income (gross)", metrics.verified_income(start, end)),
        ("Refunds paid", metrics.refunds_paid(start, end)),
        ("Payment reversals", metrics.reversals(start, end)),
        ("Net collections", metrics.net_collections(start, end)),
        ("EMI collected", metrics.emi_collections(start, end)),
        ("Paid expenses (cash outflow)", metrics.paid_expenses(start, end)),
        ("Net cash movement (not profit)", metrics.net_cash_movement(start, end)),
        ("Approved-but-unpaid expenses (at generation)", metrics.approved_unpaid_expenses()),
        ("Outstanding student receivables (at generation)", metrics.outstanding_receivables()),
        ("Overdue EMI amount (at generation)", metrics.overdue_emi_amount()),
        ("New admissions approved", new_adm),
        ("Active EMI installments", EMIInstallment.objects.filter(plan__status="ACTIVE").exclude(status="PAID").count()),
    ]


def generate_archive(year, month, user=None, send=True):
    """Build, store and (optionally) email the archive for one month. Each run creates a new version; old ones are kept."""
    org = OrganizationSettings.load()
    start, end = month_bounds(__import__("datetime").date(year, month, 1))
    system_user = SimpleNamespace(role=R.FOUNDER, pk=None, is_authenticated=True)
    reps = [builders.run_report(slug, system_user, start, end) for slug in ARCHIVE_REPORTS]
    summary = summary_rows(start, end)
    title = f"{org.org_name} - Monthly Records {start:%B %Y}"
    xlsx = exports.to_xlsx(reps, summary, title)
    pdf = exports.to_pdf(reps, summary, title)
    with transaction.atomic():
        last = MonthlyArchive.objects.filter(year=year, month=month).order_by("-version").first()
        arc = MonthlyArchive(year=year, month=month, version=(last.version + 1) if last else 1, generated_by=user,
                             summary={k: str(v) for k, v in summary})
        base = f"E2E_Monthly_Records_{year}-{month:02d}_v{arc.version}"
        arc.xlsx_file.save(f"{base}.xlsx", ContentFile(xlsx), save=False)
        arc.pdf_file.save(f"{base}.pdf", ContentFile(pdf), save=False)
        arc.save()
        log_audit("MONTHLY_ARCHIVE_GENERATED", actor=user, obj=arc, new={"month": f"{year}-{month:02d}", "version": arc.version})
    if send:
        send_archive(arc)
    return arc


def send_archive(arc):
    org = OrganizationSettings.load()
    recipients = []
    for addr in [org.admin_email] + user_emails(R.FOUNDER):
        if addr and addr.lower() not in [r.lower() for r in recipients]:
            recipients.append(addr)
    month_label = f"{arc.year}-{arc.month:02d}"
    attachments = [{"path": arc.xlsx_file.name, "name": f"E2E_Monthly_Records_{month_label}.xlsx"},
                   {"path": arc.pdf_file.name, "name": f"E2E_Monthly_Records_{month_label}.pdf"}]
    rows = [(k, v) for k, v in list(arc.summary.items())[:8]] + [("Stage", "Month closed and archived"), ("Next action", "Review the attached records and keep them for bookkeeping")]
    for addr in recipients:
        queue_email(to=addr, subject=f"Monthly records {month_label} - {org.org_name}", heading=f"Monthly records for {month_label}",
                    lines=["The complete financial and admission records for the month are attached (Excel workbook and PDF).",
                           "A copy is also stored securely inside the ERP under Monthly Archives."],
                    rows=rows, action_url=site_url("/archives/"), action_label="Open Monthly Archives", email_type="MONTHLY_ARCHIVE",
                    related_type="archive", related_id=arc.pk, related_label=month_label, attachments=attachments)
    arc.emailed_to = ", ".join(recipients)
    arc.emailed_at = timezone.now()
    arc.save(update_fields=["emailed_to", "emailed_at"])
    return recipients
