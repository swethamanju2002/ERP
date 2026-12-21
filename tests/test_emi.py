from datetime import timedelta
from decimal import Decimal

from emi import services as emi
from emi.models import EMIInstallment, EMIPlan, ReminderLog
from finance import metrics, services as fin
from core.models import EmailLog
from core.utils import today

from .base import ERPTestCase


class ScheduleTests(ERPTestCase):
    def test_schedule_uses_decimals_and_allocates_rounding_to_last(self):
        rows, rem = emi.build_schedule(Decimal("10000.00"), 3, today())
        amounts = [a for _, a in rows]
        self.assertEqual(amounts, [Decimal("3333.33"), Decimal("3333.33"), Decimal("3333.34")])
        self.assertEqual(rem, Decimal("0.01"))
        self.assertEqual(sum(amounts), Decimal("10000.00"))
        self.assertTrue(all(isinstance(a, Decimal) for a in amounts))

    def test_monthly_due_dates_and_month_end_clamping(self):
        from datetime import date

        rows, _ = emi.build_schedule(Decimal("300"), 3, date(2026, 1, 31))
        self.assertEqual([d for d, _ in rows], [date(2026, 1, 31), date(2026, 2, 28), date(2026, 3, 31)])
        rows, _ = emi.build_schedule(Decimal("400"), 4, date(2026, 1, 1), "WEEKLY")
        self.assertEqual(rows[3][0], date(2026, 1, 22))

    def test_totals_must_match_final_fee(self):
        with self.assertRaises(emi.EMIError):
            emi.validate_totals(Decimal("1000"), [Decimal("500"), Decimal("499.99")], Decimal("2000"))
        emi.validate_totals(Decimal("1000"), [Decimal("500"), Decimal("500")], Decimal("2000"))

    def test_plan_created_only_at_founder_approval(self):
        a = self.to_founder_stage(emi=True, initial="15000", installments=3)
        self.assertFalse(EMIPlan.objects.filter(admission=a).exists())
        from admissions import services as adm

        a = adm.founder_decision(a.pk, self.founder, "APPROVE", confirm_received=True)
        plan = a.emi_plan
        self.assertEqual(plan.total_emi_amount, Decimal("30000.00"))
        self.assertEqual(plan.installments.count(), 3)
        self.assertEqual(sum(i.amount_due for i in plan.installments.all()), Decimal("30000.00"))
        self.assertEqual(plan.initial_payment + plan.total_emi_amount, plan.total_fee)

    def test_edit_schedule_validates_sum_and_locks_paid_installments(self):
        a = self.fully_approve(emi=True, initial="15000")
        plan = a.emi_plan
        i1, i2, i3 = list(plan.installments.all())
        with self.assertRaises(emi.EMIError):
            emi.update_schedule(plan, self.founder, [(i1, i1.due_date, Decimal("9000")), (i2, i2.due_date, Decimal("10000")), (i3, i3.due_date, Decimal("10000"))])
        emi.update_schedule(plan, self.founder, [(i1, i1.due_date, Decimal("8000")), (i2, i2.due_date, Decimal("11000")), (i3, i3.due_date, Decimal("11000"))])
        i1.refresh_from_db()
        self.assertEqual(i1.amount_due, Decimal("8000.00"))


class StatusAndReminderTests(ERPTestCase):
    def setUp(self):
        self.adm = self.fully_approve(emi=True, initial="15000")
        self.plan = self.adm.emi_plan
        self.inst = self.plan.installments.first()
        EmailLog.objects.all().delete()

    def _set_due(self, delta):
        EMIInstallment.objects.filter(pk=self.inst.pk).update(due_date=today() + timedelta(days=delta))
        self.inst.refresh_from_db()

    def test_status_transitions(self):
        self._set_due(5)
        self.assertEqual(self.inst.refresh(), EMIInstallment.UPCOMING)
        self._set_due(0)
        self.assertEqual(self.inst.refresh(), EMIInstallment.DUE_TODAY)
        self._set_due(-2)
        self.assertEqual(self.inst.refresh(), EMIInstallment.OVERDUE)
        self.assertEqual(metrics.overdue_emi_amount(), self.inst.amount_due)

    def test_reminder_goes_to_student_and_admin_then_not_duplicated(self):
        self._set_due(3)
        self.assertEqual(emi.run_reminders()["SENT"], 1)
        self.assertTrue(self.emails_to(self.adm.student.email, "EMI_UPCOMING").exists())
        self.assertTrue(self.emails_to(self.org.admin_email, "EMI_UPCOMING").exists())
        self.assertEqual(emi.run_reminders()["SENT"], 0)  # idempotent: same day, same key
        self.assertEqual(ReminderLog.objects.filter(installment=self.inst, reminder_key="B3").count(), 1)

    def test_reminder_schedule_is_configurable_not_hardcoded(self):
        self._set_due(5)
        self.assertEqual(emi.run_reminders()["SENT"], 0)  # 5 is not in "3,1,0"
        self.org.reminder_days_before = "5"
        self.org.save()
        self.assertEqual(emi.run_reminders()["SENT"], 1)

    def test_overdue_notifications_include_bde(self):
        self._set_due(-1)
        emi.run_reminders()
        self.assertTrue(self.emails_to(self.adm.student.email, "EMI_OVERDUE").exists())
        self.assertTrue(self.emails_to(self.bde1.email, "EMI_OVERDUE").exists())

    def test_reminder_suppressed_after_verified_full_payment(self):
        from finance.models import Payment

        self._set_due(1)
        p = fin.report_payment(admission=self.adm, amount=self.inst.amount_due, method="UPI", reference="EMI-PAY-1", paid_on=today(), proof=None,
                               user=self.bde1, installment=self.inst)
        self.inst.refresh_from_db()
        self.assertEqual(self.inst.status, EMIInstallment.VERIFICATION_PENDING)
        fin.verify_payment(p.pk, self.finance, "checked")
        self.inst.refresh_from_db()
        self.assertEqual(self.inst.status, EMIInstallment.PAID)
        self.assertEqual(self.inst.outstanding, Decimal("0.00"))
        self.assertTrue(self.emails_to(self.adm.student.email, "RECEIPT").exists())  # verified money -> receipt to the student
        EmailLog.objects.all().delete()
        self.assertEqual(emi.process_reminder(self.inst.pk, "B1"), "SUPPRESSED")
        self.assertFalse(EmailLog.objects.filter(email_type__startswith="EMI_").exists())
        self.assertTrue(ReminderLog.objects.filter(installment=self.inst, outcome=ReminderLog.SUPPRESSED).exists())

    def test_pending_verification_reminder_suppressed_by_policy(self):
        self._set_due(1)
        fin.report_payment(admission=self.adm, amount=self.inst.amount_due, method="UPI", reference="EMI-PAY-2", paid_on=today(), proof=None,
                           user=self.bde1, installment=self.inst)
        self.assertEqual(emi.process_reminder(self.inst.pk, "B1"), "SUPPRESSED")
        self.assertFalse(self.emails_to(self.adm.student.email, "EMI_UPCOMING").exists())  # unverified is never shown as paid

    def test_partial_payment_reminder_uses_remaining_balance(self):
        self._set_due(1)
        p = fin.report_payment(admission=self.adm, amount=Decimal("4000"), method="CASH", reference="", paid_on=today(), proof=None,
                               user=self.bde1, installment=self.inst)
        fin.verify_payment(p.pk, self.finance)
        self.inst.refresh_from_db()
        self.assertEqual(self.inst.status, EMIInstallment.PARTIAL)
        self.assertEqual(self.inst.outstanding, self.inst.amount_due - Decimal("4000.00"))
        self.assertEqual(emi.process_reminder(self.inst.pk, "B1"), "SENT")
        mail_row = self.emails_to(self.adm.student.email, "EMI_UPCOMING").first()
        self.assertIn(f"Rs. {self.inst.outstanding}", mail_row.body_text)
        self.assertIn("Rs. 4000.00", mail_row.body_text)

    def test_cannot_overpay_installment(self):
        with self.assertRaises(fin.FinanceError):
            fin.report_payment(admission=self.adm, amount=self.inst.amount_due + 1, method="CASH", reference="", paid_on=today(), proof=None,
                               user=self.bde1, installment=self.inst)

    def test_plan_completes_when_all_installments_paid(self):
        for n, inst in enumerate(self.plan.installments.all()):
            p = fin.report_payment(admission=self.adm, amount=inst.amount_due, method="CASH", reference="", paid_on=today(), proof=None,
                                   user=self.bde1, installment=inst)
            fin.verify_payment(p.pk, self.finance)
        self.plan.refresh_from_db()
        self.adm.refresh_from_db()
        self.assertEqual(self.plan.status, "COMPLETED")
        self.assertEqual(self.adm.payment_status, "PAID")
        # EMI money counted once: initial 15000 FEE + 30000 EMI = 45000 total, no double counting
        self.assertEqual(metrics.verified_income(), Decimal("45000.00"))
        self.assertEqual(metrics.emi_collections(), Decimal("30000.00"))
        self.assertEqual(metrics.outstanding_receivables(), Decimal("0.00"))

    def test_retry_of_failed_email_is_bounded(self):
        from django.conf import settings
        from core.tasks import retry_failed_emails

        e = EmailLog.objects.create(recipient="a@example.com", email_type="X", subject="s", status=EmailLog.FAILED, attempt_count=settings.EMAIL_MAX_ATTEMPTS)
        self.assertEqual(retry_failed_emails(), 0)
        e.refresh_from_db()
        self.assertEqual(e.status, EmailLog.FAILED)
