from decimal import Decimal

from django.core import mail
from django.db import IntegrityError, transaction

from admissions import services as adm
from admissions.models import Admission
from core.models import ApprovalRecord, AuditLog, EmailLog, ImmutableRecordError, Sequence
from finance import metrics, services as fin
from finance.models import LedgerEntry, Payment
from invoices import services as inv_services
from invoices.models import Invoice

from .base import ERPTestCase


class ApprovalWorkflowTests(ERPTestCase):
    def test_submission_enters_manager_queue_and_creates_draft_invoice(self):
        a = self.new_admission()
        self.assertEqual(a.status, Admission.MANAGER_REVIEW)
        self.assertEqual(a.payment_status, Admission.VERIFICATION_PENDING)
        draft = a.invoices.get(doc_type=Invoice.FEE_INVOICE)
        self.assertEqual(draft.status, Invoice.DRAFT)
        self.assertFalse(draft.number)  # no number until the Founder issues it
        self.assertTrue(self.emails_to(self.manager.email, "ADMISSION_SUBMITTED").exists())

    def test_submission_reference_rules_and_optional_screenshot(self):
        # non-cash: reference is required, screenshot is optional
        a = self.new_admission(submit=False)
        a.payment_proof, a.payment_reference = None, ""
        a.save()
        with self.assertRaises(adm.WorkflowError):
            adm.submit_admission(a.pk, self.bde1)
        a.payment_reference = "UPI-REF-OPT-1"
        a.save()
        adm.submit_admission(a.pk, self.bde1)  # no screenshot needed
        # cash: reference and screenshot are both optional
        c = self.new_admission(submit=False, method="CASH")
        c.payment_proof, c.payment_reference = None, ""
        c.save()
        adm.submit_admission(c.pk, self.bde1)

    def test_only_own_admission_can_be_submitted(self):
        a = self.new_admission(submit=False)
        with self.assertRaises(adm.WorkflowError):
            adm.submit_admission(a.pk, self.bde2)

    def test_manager_cannot_give_final_approval(self):
        a = self.new_admission()
        with self.assertRaises(adm.WorkflowError):
            adm.founder_decision(a.pk, self.manager, "APPROVE")
        with self.assertRaises(adm.WorkflowError):  # BDE cannot approve own submission
            adm.manager_decision(a.pk, self.bde1, "APPROVE")
        a.refresh_from_db()
        self.assertEqual(a.status, Admission.MANAGER_REVIEW)

    def test_rejection_and_correction_need_reason_and_are_logged(self):
        a = self.new_admission()
        with self.assertRaises(adm.WorkflowError):
            adm.manager_decision(a.pk, self.manager, "REJECT", "")
        a = adm.manager_decision(a.pk, self.manager, "CORRECTION", "Reference unclear")
        self.assertEqual(a.status, Admission.CORRECTION)
        rec = ApprovalRecord.objects.filter(object_type="admission", object_id=a.pk, action="CORRECTION").first()
        self.assertEqual(rec.comment, "Reference unclear")
        self.assertTrue(self.emails_to(self.bde1.email, "CORRECTION_REQUESTED").exists())

    def test_manager_rejection_is_final(self):
        a = self.new_admission()
        a = adm.manager_decision(a.pk, self.manager, "REJECT", "Fake proof")
        self.assertEqual(a.status, Admission.REJECTED)
        with self.assertRaises(adm.WorkflowError):
            adm.founder_decision(a.pk, self.founder, "APPROVE", confirm_received=True)

    def test_founder_return_for_correction_and_resubmit_supersedes_old_claim(self):
        a = self.to_founder_stage()
        a = adm.founder_decision(a.pk, self.founder, "CORRECTION", "Amount mismatch")
        self.assertEqual(a.status, Admission.CORRECTION)
        a.payment_reference = "NEW-REF-1"
        a.save()
        adm.submit_admission(a.pk, self.bde1)
        self.assertEqual(Payment.objects.filter(admission=a, status=Payment.REPORTED).count(), 1)
        self.assertEqual(Payment.objects.filter(admission=a, status=Payment.REJECTED).count(), 1)

    def test_founder_approval_issues_invoice_and_emails_student(self):
        a = self.to_founder_stage()
        a = adm.founder_decision(a.pk, self.founder, "APPROVE", "Approved", confirm_received=True)
        self.assertEqual(a.status, Admission.APPROVED)
        self.assertEqual(a.founder_approver, self.founder)
        inv = a.invoices.get(doc_type=Invoice.FEE_INVOICE)
        self.assertEqual(inv.status, Invoice.ISSUED)
        self.assertRegex(inv.number, r"^E2E-INV-\d{4}-\d{2}-\d{5}$")
        self.assertTrue(inv.pdf.name.endswith(".pdf"))
        st = a.student.email
        student_mails = self.emails_to(st)
        self.assertTrue(student_mails.filter(email_type="INVOICE", attachments__0__name=f"{inv.number}.pdf").exists())
        self.assertTrue(student_mails.filter(email_type="FOUNDER_APPROVED").exists())
        self.assertTrue(self.emails_to(self.org.admin_email, "INVOICE").exists())  # organisation copy

    def test_invoice_not_sent_before_founder_approval(self):
        a = self.to_founder_stage()
        self.assertFalse(self.emails_to(a.student.email, "INVOICE").exists())
        self.assertEqual(a.invoices.get(doc_type=Invoice.FEE_INVOICE).status, Invoice.DRAFT)
        with self.assertRaises(inv_services.InvoiceError):  # even the Founder cannot issue before final approval
            inv_services.issue_invoice(a.invoices.get(doc_type=Invoice.FEE_INVOICE), self.founder)

    def test_cannot_approve_twice(self):
        a = self.fully_approve()
        with self.assertRaises(adm.WorkflowError):
            adm.founder_decision(a.pk, self.founder, "APPROVE", confirm_received=True)

    def test_discount_over_limit_needs_explicit_authorisation(self):
        a = self.to_founder_stage(discount="9000", initial="5000")  # 20% > 10% default limit
        with self.assertRaises(adm.WorkflowError):
            adm.founder_decision(a.pk, self.founder, "APPROVE", confirm_received=True)
        a = adm.founder_decision(a.pk, self.founder, "APPROVE", discount_ok=True, confirm_received=True)
        self.assertEqual(a.discount_authorized_by, self.founder)

    def test_approval_history_is_immutable(self):
        self.fully_approve()
        rec = ApprovalRecord.objects.first()
        with self.assertRaises(ImmutableRecordError):
            rec.comment = "tampered"
            rec.save()
        with self.assertRaises(ImmutableRecordError):
            rec.delete()
        with self.assertRaises(ImmutableRecordError):
            ApprovalRecord.objects.all().delete()
        self.assertTrue(AuditLog.objects.filter(action="FOUNDER_APPROVE").exists())


class ManualInvoiceEditTests(ERPTestCase):
    def test_manual_edit_survives_and_is_what_gets_issued(self):
        from invoices.models import InvoiceItem

        a = self.to_founder_stage()
        draft = a.invoices.get(doc_type=Invoice.FEE_INVOICE)
        draft.items.all().delete()
        InvoiceItem.objects.create(invoice=draft, description="Python Full Stack - special package", amount=Decimal("40000.00"))
        draft.manually_edited = True
        draft.edit_reason = "Special corporate rate"
        inv_services.recalc(draft)
        draft.save()
        # auto-refresh must not clobber the manual edit
        again = inv_services.ensure_draft_invoice(a, self.bde1)
        self.assertEqual(again.total, Decimal("40000.00"))
        a = adm.founder_decision(a.pk, self.founder, "APPROVE", confirm_received=True)
        issued = a.invoices.get(doc_type=Invoice.FEE_INVOICE)
        self.assertEqual(issued.status, Invoice.ISSUED)
        self.assertEqual(issued.total, Decimal("40000.00"))
        self.assertEqual(issued.amount_received, Decimal("15000.00"))
        self.assertEqual(issued.balance, Decimal("25000.00"))

    def test_edit_view_requires_reason_and_logs_change(self):
        a = self.to_founder_stage()
        draft = a.invoices.get(doc_type=Invoice.FEE_INVOICE)
        self.login(self.finance)
        item = draft.items.first()
        base = {
            "bill_to_name": "Corrected Name", "bill_to_email": a.student.email, "bill_to_mobile": a.student.mobile, "discount": "0",
            "notes": "", "terms": "t", "items-TOTAL_FORMS": "1", "items-INITIAL_FORMS": "1", "items-MIN_NUM_FORMS": "0", "items-MAX_NUM_FORMS": "1000",
            "items-0-id": item.pk, "items-0-invoice": draft.pk, "items-0-description": "Course fee", "items-0-amount": "44000.00",
        }
        r = self.client.post(f"/invoices/{draft.pk}/edit/", base)
        self.assertEqual(r.status_code, 200)  # reason missing -> form re-rendered, nothing saved
        draft.refresh_from_db()
        self.assertFalse(draft.manually_edited)
        r = self.client.post(f"/invoices/{draft.pk}/edit/", {**base, "edit_reason": "Fee corrected after counselling"})
        self.assertEqual(r.status_code, 302)
        draft.refresh_from_db()
        self.assertTrue(draft.manually_edited)
        self.assertEqual(draft.total, Decimal("44000.00"))
        log = AuditLog.objects.filter(action="INVOICE_DRAFT_EDITED").first()
        self.assertEqual(log.comment, "Fee corrected after counselling")

    def test_bde_cannot_edit_or_issue_invoice(self):
        a = self.to_founder_stage()
        draft = a.invoices.get(doc_type=Invoice.FEE_INVOICE)
        self.login(self.bde1)
        self.assertEqual(self.client.get(f"/invoices/{draft.pk}/edit/").status_code, 403)
        self.assertEqual(self.client.post(f"/invoices/{draft.pk}/action/", {"do": "issue"}).status_code, 403)

    def test_issued_invoice_is_never_overwritten_revision_keeps_history(self):
        a = self.fully_approve()
        orig = a.invoices.get(doc_type=Invoice.FEE_INVOICE)
        orig_sha = orig.pdf_sha256
        with self.assertRaises(ImmutableRecordError):  # direct tampering is blocked at model level
            orig.total = Decimal("1.00")
            orig.save()
        rev = inv_services.start_revision(Invoice.objects.get(pk=orig.pk), self.founder, "Name spelling")
        self.assertEqual(rev.status, Invoice.DRAFT)
        rev = inv_services.issue_invoice(rev, self.founder)
        self.assertTrue(rev.number.endswith("-R1"))
        orig = Invoice.objects.get(pk=orig.pk)
        self.assertEqual(orig.status, Invoice.CANCELLED)
        self.assertEqual(orig.pdf_sha256, orig_sha)  # original PDF untouched
        self.assertEqual(Invoice.objects.filter(base_number=orig.base_number).count(), 2)

    def test_invoice_numbers_are_unique_and_sequential(self):
        nums = [self.fully_approve().invoices.get(doc_type=Invoice.FEE_INVOICE).number for _ in range(3)]
        self.assertEqual(len(set(nums)), 3)
        seq = [int(n.rsplit("-", 1)[1]) for n in nums]
        self.assertEqual(seq, list(range(seq[0], seq[0] + 3)))
        with self.assertRaises(IntegrityError), transaction.atomic():
            dup = Invoice.objects.get(number=nums[0])
            Invoice.objects.bulk_create([Invoice(doc_type=dup.doc_type, status="DRAFT", admission=dup.admission, number=nums[0], bill_to_name="x", bill_to_email="x@example.com")])

    def test_sequence_counter_never_repeats(self):
        vals = [Sequence.next("unit-test") for _ in range(25)]
        self.assertEqual(vals, list(range(1, 26)))


class PaymentVerificationTests(ERPTestCase):
    def test_screenshot_alone_is_not_income(self):
        a = self.to_founder_stage()
        self.assertEqual(metrics.verified_income(), Decimal("0"))
        self.assertFalse(LedgerEntry.objects.exists())
        a = adm.founder_decision(a.pk, self.founder, "APPROVE", "approve without confirming receipt")  # confirmation off by default
        self.assertEqual(metrics.verified_income(), Decimal("0"))
        self.assertEqual(a.payment_status, Admission.VERIFICATION_PENDING)
        self.assertFalse(a.invoices.filter(doc_type=Invoice.RECEIPT).exists())  # no paid receipt for unverified money

    def test_confirmed_receipt_posts_ledger_and_issues_receipt(self):
        a = self.fully_approve(initial="15000")
        self.assertEqual(metrics.verified_income(), Decimal("15000.00"))
        self.assertEqual(a.payment_status, Admission.PARTIAL)
        rcp = a.invoices.get(doc_type=Invoice.RECEIPT)
        self.assertEqual(rcp.amount_received, Decimal("15000.00"))
        self.assertEqual(rcp.balance, Decimal("30000.00"))
        self.assertTrue(self.emails_to(a.student.email, "RECEIPT").exists())

    def test_separate_verification_later_by_finance(self):
        a = self.to_founder_stage()
        a = adm.founder_decision(a.pk, self.founder, "APPROVE")
        p = a.payments.get(is_initial=True)
        with self.assertRaises(fin.FinanceError):
            fin.verify_payment(p.pk, self.manager)  # manager has no verification right
        with self.assertRaises(fin.FinanceError):
            fin.verify_payment(p.pk, self.bde1)
        fin.verify_payment(p.pk, self.finance, "Bank statement checked")
        self.assertEqual(metrics.verified_income(), Decimal("15000.00"))
        with self.assertRaises(fin.FinanceError):  # no double posting
            fin.verify_payment(p.pk, self.founder)
        self.assertEqual(LedgerEntry.objects.filter(payment=p).count(), 1)

    def test_self_verification_blocked(self):
        a = self.to_founder_stage()
        a = adm.founder_decision(a.pk, self.founder, "APPROVE")
        p = a.payments.get(is_initial=True)
        Payment.objects.filter(pk=p.pk).update(reported_by=self.finance)
        with self.assertRaises(fin.FinanceError):
            fin.verify_payment(p.pk, self.finance)

    def test_duplicate_payment_reference_rejected(self):
        a = self.new_admission(submit=False)
        ref = a.payment_reference
        a2 = self.new_admission(submit=False)
        a2.payment_reference = ref
        a2.save()
        adm.submit_admission(a.pk, self.bde1)
        with self.assertRaises(adm.WorkflowError):
            adm.submit_admission(a2.pk, self.bde1)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Payment.objects.create(admission=a, amount=Decimal("1"), method=a.payment_method, reference=ref, reported_by=self.bde1)

    def test_payment_cannot_exceed_balance(self):
        a = self.fully_approve(initial="45000")
        self.assertEqual(a.payment_status, Admission.PAID)
        p = Payment.objects.create(admission=a, amount=Decimal("1.00"), method="CASH", reported_by=self.bde1)
        with self.assertRaises(fin.FinanceError):
            fin.verify_payment(p.pk, self.founder)

    def test_reversal_and_refund_keep_ledger_accurate(self):
        a = self.fully_approve(initial="15000")
        p = a.payments.get(is_initial=True)
        fin.reverse_payment(p.pk, self.founder, "Cheque bounced")
        self.assertEqual(metrics.net_collections(), Decimal("0.00"))
        a.refresh_from_db()
        self.assertEqual(a.payment_status, Admission.UNPAID)
        b = self.fully_approve(initial="20000")
        ref = fin.request_refund(admission=b, amount=Decimal("5000"), reason="Student request", method="BANK_TRANSFER", reference="RF1", evidence=None, user=self.finance)
        with self.assertRaises(fin.FinanceError):
            fin.decide_refund(ref.pk, self.finance, True)  # only the Founder approves refunds
        fin.decide_refund(ref.pk, self.founder, True, "ok")
        self.assertEqual(metrics.refunds_paid(), Decimal("5000.00"))
        self.assertEqual(metrics.net_collections(), Decimal("15000.00"))
        self.assertTrue(b.invoices.filter(doc_type=Invoice.CREDIT_NOTE).exists())
        with self.assertRaises(ImmutableRecordError):
            LedgerEntry.objects.first().delete()


class AdmissionPaymentFormRules(ERPTestCase):
    def _form(self, method, ref):
        from django.http import QueryDict

        from admissions.forms import AdmissionForm
        from core.utils import today

        d = QueryDict(mutable=True)
        d.update({"full_name": "Form Rule", "email": f"fr{method}{bool(ref)}@example.com", "mobile": "9876500011", "course": str(self.course.pk),
                  "admission_date": str(today()), "discount_amount": "0", "initial_amount": "5000", "payment_method": method,
                  "payment_reference": ref, "payment_date": str(today()), "action": "submit"})
        return AdmissionForm(d, {}, user=self.bde1)  # no screenshot uploaded

    def test_cash_needs_no_reference_or_screenshot(self):
        self.assertTrue(self._form("CASH", "").is_valid())

    def test_non_cash_needs_reference_but_not_screenshot(self):
        f = self._form("UPI", "")
        self.assertFalse(f.is_valid())
        self.assertIn("payment_reference", f.errors)
        self.assertNotIn("payment_proof", f.errors)
        self.assertTrue(self._form("UPI", "UTR-12345").is_valid())