"""BDE target emails, monthly archive email, expenses, ledger totals, report exports."""
import csv
import io
from datetime import date
from decimal import Decimal

from django.core import mail
from django.db import IntegrityError, transaction
from openpyxl import load_workbook

from core import roles as R
from core.models import EmailLog
from core.tasks import send_email_task  # noqa: F401
from core.emailing import deliver_email
from core.utils import month_bounds, today
from finance import metrics, services as fin
from finance.models import Expense, ExpenseCategory, LedgerEntry
from reports import archive, builders
from reports.models import MonthlyArchive
from targets import services as tsvc
from targets.models import Target

from .base import ERPTestCase


class TargetEmailTests(ERPTestCase):
    def make_target(self, value="30000", scope=Target.TEAM, **kw):
        s, e = month_bounds(today())
        kw.setdefault("team", self.team) if scope == Target.TEAM else None
        return Target.objects.create(scope=scope, metric=Target.REVENUE, period_type=Target.MONTH, period_start=s, period_end=e,
                                     target_value=Decimal(value), created_by=self.founder, **kw)

    def recipients(self, etype):
        return set(EmailLog.objects.filter(email_type=etype).values_list("recipient", flat=True))

    def test_achieved_email_goes_to_team_founder_and_manager_once(self):
        t = self.make_target("10000")
        self.fully_approve(initial="15000", bde=self.bde1)  # verified 15000 >= 10000
        self.assertEqual(self.recipients("TARGET_ACHIEVED"),
                         {self.bde1.email, self.bde2.email, self.head.email, self.founder.email, self.manager.email})
        t.refresh_from_db()
        self.assertIsNotNone(t.achieved_notified_at)
        n = EmailLog.objects.filter(email_type="TARGET_ACHIEVED").count()
        tsvc.evaluate_targets()
        self.assertEqual(EmailLog.objects.filter(email_type="TARGET_ACHIEVED").count(), n)  # exactly once

    def test_pending_unverified_money_does_not_achieve_target(self):
        self.make_target("10000")
        a = self.to_founder_stage(initial="15000")
        from admissions import services as adm

        adm.founder_decision(a.pk, self.founder, "APPROVE")  # approved but money not verified
        self.assertFalse(EmailLog.objects.filter(email_type="TARGET_ACHIEVED").exists())

    def test_warning_email_when_period_close_and_not_achieved(self):
        t = self.make_target("100000")
        self.fully_approve(initial="15000", hooks=False)  # evaluation is driven explicitly below with a chosen date
        t.refresh_from_db()
        self.assertIsNone(t.achieved_notified_at)
        s, e = month_bounds(today())
        self.assertEqual(tsvc.evaluate_target(t, on=e), "WARNING")  # last day of the month
        self.assertEqual(self.recipients("TARGET_WARNING"),
                         {self.bde1.email, self.bde2.email, self.head.email, self.founder.email, self.manager.email})
        body = EmailLog.objects.filter(email_type="TARGET_WARNING").first().body_text
        self.assertIn("15.0", body)  # achievement percentage is stated
        self.assertIsNone(tsvc.evaluate_target(t, on=e))  # not repeated

    def test_no_warning_early_in_the_period(self):
        t = self.make_target("100000")
        s, _ = month_bounds(today())
        self.assertIsNone(tsvc.evaluate_target(t, on=s))

    def test_missed_email_after_period_end(self):
        t = self.make_target("100000")
        _, e = month_bounds(today())
        from datetime import timedelta

        self.assertEqual(tsvc.evaluate_target(t, on=e + timedelta(days=1)), "MISSED")
        self.assertEqual(self.recipients("TARGET_MISSED"),
                         {self.bde1.email, self.bde2.email, self.head.email, self.founder.email, self.manager.email})

    def test_individual_bde_target_notifies_bde_head_founder_manager(self):
        self.make_target("10000", scope=Target.BDE, bde=self.bde1)
        self.fully_approve(initial="15000", bde=self.bde1)
        self.assertEqual(self.recipients("TARGET_ACHIEVED"), {self.bde1.email, self.head.email, self.founder.email, self.manager.email})

    def test_progress_math_and_zero_target_is_rejected(self):
        t = self.make_target("60000")
        self.fully_approve(initial="15000")
        p = tsvc.progress(t)
        self.assertEqual(p["pct"], Decimal("25.00"))
        self.assertEqual(p["remaining"], Decimal("45000.00"))
        with self.assertRaises(IntegrityError), transaction.atomic():
            Target.objects.create(scope=Target.ORG, metric=Target.REVENUE, period_type=Target.MONTH, period_start=date(2020, 1, 1),
                                  period_end=date(2020, 1, 31), target_value=Decimal("0"))

    def test_bde_sees_only_own_and_team_targets(self):
        mine = self.make_target("1000", scope=Target.BDE, bde=self.bde1)
        other = self.make_target("1000", scope=Target.BDE, bde=self.bde3)
        ids = set(tsvc.visible_targets(self.bde1).values_list("pk", flat=True))
        self.assertIn(mine.pk, ids)
        self.assertNotIn(other.pk, ids)

    def test_target_management_is_founder_only(self):
        # Only Founder / Manager may open the form; BDEs and Finance are refused.
        for u in (self.bde1, self.head, self.finance):
            self.login(u)
            self.assertEqual(self.client.post("/targets/new/", {}).status_code, 403, u.role)

    def test_manager_target_is_only_proposed_and_needs_founder_approval(self):
        from core.models import ChangeRequest

        self.login(self.manager)
        r = self.client.post("/targets/new/", {"scope": "BDE", "bde": self.bde1.pk, "metric": "REVENUE", "period_type": "MONTH", "period_date": str(today()),
                                               "target_value": "100000", "incentive_percent": "0", "incentive_min_achievement": "100"})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(Target.objects.filter(target_value=Decimal("100000")).exists())  # nothing saved until the Founder approves
        self.assertTrue(ChangeRequest.objects.filter(status="PENDING").exists())


class MonthlyArchiveTests(ERPTestCase):
    def setUp(self):
        self.fully_approve(initial="15000")
        exp = ExpenseCategory.objects.create(name="Rent")
        e = Expense.objects.create(category=exp, description="Office rent", amount=Decimal("5000"), submitted_by=self.finance)
        fin.submit_expense(e, self.finance)
        fin.decide_expense(e.pk, self.manager, True)
        fin.decide_expense(e.pk, self.founder, True)
        fin.mark_expense_paid(e.pk, self.founder)
        EmailLog.objects.all().delete()

    def test_archive_generates_xlsx_and_pdf_and_emails_admin(self):
        y, m = today().year, today().month
        arc = archive.generate_archive(y, m)
        self.assertEqual(arc.version, 1)
        self.assertTrue(arc.xlsx_file.name.endswith(".xlsx") and arc.pdf_file.name.endswith(".pdf"))
        with arc.xlsx_file.open("rb") as fh:
            wb = load_workbook(io.BytesIO(fh.read()))
        self.assertIn("Summary", wb.sheetnames)
        mails = EmailLog.objects.filter(email_type="MONTHLY_ARCHIVE")
        self.assertTrue(mails.filter(recipient=self.org.admin_email).exists())
        self.assertTrue(mails.filter(recipient=self.founder.email).exists())
        names = [a["name"] for a in mails.first().attachments]
        self.assertEqual(sorted(n.rsplit(".", 1)[1] for n in names), ["pdf", "xlsx"])
        # actually deliver one and check the attachments are really attached
        mail.outbox.clear()
        deliver_email(mails.filter(recipient=self.org.admin_email).first().pk)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(len(mail.outbox[0].attachments), 2)
        self.assertTrue(mail.outbox[0].attachments[0][1])

    def test_regenerating_keeps_old_versions(self):
        y, m = today().year, today().month
        archive.generate_archive(y, m, send=False)
        arc2 = archive.generate_archive(y, m, send=False)
        self.assertEqual(arc2.version, 2)
        self.assertEqual(MonthlyArchive.objects.filter(year=y, month=m).count(), 2)

    def test_scheduled_task_archives_previous_month_once(self):
        from reports.tasks import monthly_archive_task

        py, pm = archive.previous_month()
        self.assertTrue(monthly_archive_task().startswith("generated"))
        self.assertEqual(monthly_archive_task(), "already-generated")
        self.assertTrue(MonthlyArchive.objects.filter(year=py, month=pm).exists())

    def test_task_respects_disabled_switch(self):
        from reports.tasks import monthly_archive_task

        self.org.monthly_archive_enabled = False
        self.org.save()
        self.assertEqual(monthly_archive_task(), "disabled")

    def test_archive_downloads_are_restricted(self):
        arc = archive.generate_archive(today().year, today().month, send=False)
        self.login(self.bde1)
        self.assertEqual(self.client.get(f"/archives/{arc.pk}/xlsx/").status_code, 403)
        self.login(self.manager)
        self.assertEqual(self.client.get(f"/archives/{arc.pk}/xlsx/").status_code, 403)
        self.login(self.founder)
        r = self.client.get(f"/archives/{arc.pk}/xlsx/")
        self.assertEqual(r.status_code, 200)
        self.login(self.finance)
        self.assertEqual(self.client.get(f"/archives/{arc.pk}/pdf/").status_code, 200)


class LedgerAndExpenseTests(ERPTestCase):
    def _expense(self, amount="2000"):
        cat, _ = ExpenseCategory.objects.get_or_create(name="Internet")
        e = Expense.objects.create(category=cat, description="Broadband", amount=Decimal(amount), submitted_by=self.finance)
        return fin.submit_expense(e, self.finance)

    def test_expense_needs_manager_then_founder_and_is_cash_only_when_paid(self):
        e = self._expense()
        self.assertEqual(e.status, Expense.SUBMITTED)
        with self.assertRaises(fin.FinanceError):
            fin.decide_expense(e.pk, self.founder, True)  # founder cannot skip the manager stage under default policy
        with self.assertRaises(fin.FinanceError):
            fin.decide_expense(e.pk, self.finance, True)  # nobody approves their own expense
        fin.decide_expense(e.pk, self.manager, True, "ok")
        e.refresh_from_db()
        self.assertEqual(e.status, Expense.MANAGER_APPROVED)
        fin.decide_expense(e.pk, self.founder, True)
        e.refresh_from_db()
        self.assertEqual(e.status, Expense.APPROVED)
        self.assertEqual(metrics.paid_expenses(), Decimal("0"))  # approved but unpaid is NOT a cash outflow
        self.assertEqual(metrics.approved_unpaid_expenses(), Decimal("2000.00"))
        with self.assertRaises(fin.FinanceError):
            fin.mark_expense_paid(e.pk, self.finance)  # separation of duties: submitter cannot mark own expense paid
        fin.mark_expense_paid(e.pk, self.founder)
        self.assertEqual(metrics.paid_expenses(), Decimal("2000.00"))
        self.assertEqual(metrics.approved_unpaid_expenses(), Decimal("0.00"))
        with self.assertRaises(fin.FinanceError):
            fin.mark_expense_paid(e.pk, self.founder)  # no double posting

    def test_rejected_or_pending_expenses_never_counted(self):
        e = self._expense("999")
        fin.decide_expense(e.pk, self.manager, False, "not needed")
        e.refresh_from_db()
        self.assertEqual(e.status, Expense.REJECTED)
        self._expense("111")
        self.assertEqual(metrics.paid_expenses(), Decimal("0"))
        with self.assertRaises(fin.FinanceError):
            fin.decide_expense(e.pk, self.manager, False, "")

    def test_net_cash_movement_definition(self):
        self.fully_approve(initial="20000")
        e = self._expense("3000")
        fin.decide_expense(e.pk, self.manager, True)
        fin.decide_expense(e.pk, self.founder, True)
        fin.mark_expense_paid(e.pk, self.founder)
        self.assertEqual(metrics.net_cash_movement(), Decimal("17000.00"))
        self.assertEqual(metrics.verified_income() - metrics.paid_expenses(), metrics.net_cash_movement())

    def test_receivables_are_fee_minus_verified(self):
        self.fully_approve(initial="15000")  # fee 45000
        self.assertEqual(metrics.outstanding_receivables(), Decimal("30000.00"))

    def test_manual_entries_founder_only_and_need_reason(self):
        with self.assertRaises(fin.FinanceError):
            fin.post_manual_entry(user=self.finance, entry_type=LedgerEntry.OTHER_INCOME, direction="IN", amount=Decimal("10"), notes="x")
        with self.assertRaises(fin.FinanceError):
            fin.post_manual_entry(user=self.founder, entry_type=LedgerEntry.OTHER_INCOME, direction="IN", amount=Decimal("10"), notes="")
        fin.post_manual_entry(user=self.founder, entry_type=LedgerEntry.OTHER_INCOME, direction="IN", amount=Decimal("10.50"), notes="Workshop sponsorship")
        self.assertEqual(metrics.verified_income(), Decimal("10.50"))

    def test_decimal_precision_no_float_drift(self):
        for _ in range(3):
            fin.post_manual_entry(user=self.founder, entry_type=LedgerEntry.OTHER_INCOME, direction="IN", amount=Decimal("0.10"), notes="n")
        self.assertEqual(metrics.verified_income(), Decimal("0.30"))


class ReportTests(ERPTestCase):
    def setUp(self):
        self.fully_approve(initial="15000", bde=self.bde1)
        self.fully_approve(initial="10000", bde=self.bde2)

    def test_report_totals_match_ledger(self):
        s, e = month_bounds(today())
        rep = builders.run_report("monthly_income", self.founder, s, e)
        self.assertEqual(len(rep.rows), 2)  # one ledger line per verified payment
        amounts = [Decimal(str(c)) for row in rep.rows for c in row if isinstance(c, Decimal)]
        self.assertEqual(sum(amounts), Decimal("25000.00"))
        self.assertEqual(metrics.verified_income(s, e), Decimal("25000.00"))

    def test_all_reports_run_and_empty_period_is_handled(self):
        s, e = date(2001, 1, 1), date(2001, 1, 31)
        for slug in archive.ARCHIVE_REPORTS:
            rep = builders.run_report(slug, self.founder, s, e)
            self.assertIsNotNone(rep)

    def test_csv_xlsx_pdf_downloads_for_founder(self):
        self.login(self.founder)
        for fmt, ctype in (("csv", "text/csv"), ("xlsx", "spreadsheetml"), ("pdf", "application/pdf")):
            r = self.client.get("/reports/monthly_income/", {"format": fmt, "start": str(today().replace(day=1)), "end": str(today())})
            self.assertEqual(r.status_code, 200, fmt)
            self.assertIn(ctype, r["Content-Type"], fmt)
        r = self.client.get("/reports/monthly_income/", {"format": "csv", "start": str(today().replace(day=1)), "end": str(today())})
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        self.assertGreater(len(rows), 1)

    def test_reports_forbidden_for_bde_and_tech_admin(self):
        for u in (self.bde1, self.tech, self.head):
            self.login(u)
            self.assertEqual(self.client.get("/reports/monthly_income/").status_code, 403, u.role)

    def test_admission_export_restricted(self):
        for u in (self.bde1, self.head, self.tech):
            self.login(u)
            self.assertEqual(self.client.get("/admissions/export/csv/").status_code, 403, u.role)
        self.login(self.manager)
        r = self.client.get("/admissions/export/csv/")
        self.assertEqual(r.status_code, 200)
        rows = list(csv.reader(io.StringIO(r.content.decode())))
        head = next(i for i, row in enumerate(rows) if row[:3] == ["Student ID", "Name", "Email"])
        data = [row for row in rows[head + 1:] if row and row[0].startswith("E2E-")]
        self.assertEqual(len(data), 2)  # the two admissions created in setUp
        self.assertTrue(any("CONFIDENTIAL" in " ".join(row) for row in rows[:head]))  # confidentiality label present
