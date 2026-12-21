from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from admissions import client_payments as cp
from admissions import client_services as cs
from admissions.client_forms import ClientForm
from admissions.models import Client
from admissions.services import WorkflowError
from core.models import ApprovalRecord
from core.utils import today
from leads.models import Lead

from .base import ERPTestCase, PASSWORD, png_bytes


def data(n=1, **kw):
    d = {"kind": "COMPANY", "name": f"Acme {n}", "contact_person": "Ravi", "email": f"acme{n}@example.com", "mobile": f"98765{n:05d}", "service_type": "WEBSITE",
         "project_title": "Website", "project_value": "100000", "advance_amount": "20000", "payment_method": "UPI", "payment_reference": f"UTR{n}", "payment_date": str(today())}
    d.update(kw)
    return d


class ClientFlow(ERPTestCase):
    n = 0

    def mk(self, user, **kw):
        ClientFlow.n += 1
        form = ClientForm(data(ClientFlow.n, **kw))
        self.assertTrue(form.is_valid(), form.errors)
        c = form.save(commit=False)
        c.created_by = user
        c.save()
        return c

    def test_bde_to_manager(self):
        c = cs.submit_client(self.mk(self.bde1).pk, self.bde1)
        self.assertEqual((c.status, c.approver_role), ("PENDING", "MANAGER"))
        c = cs.decide_client(c.pk, self.manager, "APPROVE")
        self.assertEqual((c.status, c.approved_by), ("APPROVED", self.manager))

    def test_manager_to_founder(self):
        c = cs.submit_client(self.mk(self.manager).pk, self.manager)
        self.assertEqual(c.approver_role, "FOUNDER")
        with self.assertRaises(WorkflowError):
            cs.decide_client(c.pk, self.manager, "APPROVE")
        self.assertEqual(cs.decide_client(c.pk, self.founder, "APPROVE").status, "APPROVED")

    def test_founder_auto_approved(self):
        c = cs.submit_client(self.mk(self.founder).pk, self.founder)
        self.assertEqual(c.status, "APPROVED")
        self.assertTrue(ApprovalRecord.objects.filter(object_type="client", object_id=c.pk).exists())

    def test_founder_can_approve_manager_queue(self):
        c = cs.submit_client(self.mk(self.bde1).pk, self.bde1)
        self.assertEqual(cs.decide_client(c.pk, self.founder, "APPROVE").status, "APPROVED")

    def test_comment_required_and_double_decision(self):
        c = cs.submit_client(self.mk(self.bde1).pk, self.bde1)
        with self.assertRaises(WorkflowError):
            cs.decide_client(c.pk, self.manager, "REJECT", "")
        cs.decide_client(c.pk, self.manager, "CORRECTION", "fix GST")
        with self.assertRaises(WorkflowError):
            cs.decide_client(c.pk, self.manager, "APPROVE")
        # creator can resubmit after correction
        self.assertEqual(cs.submit_client(c.pk, self.bde1).status, "PENDING")

    def test_validation(self):
        bad = ClientForm(data(9, advance_amount="200000", payment_date=str(today().replace(year=today().year + 1))))
        self.assertFalse(bad.is_valid())
        self.assertIn("advance_amount", bad.errors)
        self.assertIn("payment_date", bad.errors)
        self.assertIn("payment_reference", ClientForm(data(8, payment_reference="")).errors)
        self.assertIn("gst_number", ClientForm(data(7, gst_number="BAD")).errors)

    def test_duplicate_mobile_blocked(self):
        c = self.mk(self.bde1)
        self.assertIn("mobile", ClientForm(data(5, mobile=c.mobile)).errors)

    def test_scope(self):
        c = self.mk(self.bde1)
        self.login(self.bde2)
        self.assertEqual(self.client.get(reverse("admissions:client_detail", args=[c.pk])).status_code, 404)
        self.login(self.head)
        self.assertEqual(self.client.get(reverse("admissions:client_detail", args=[c.pk])).status_code, 200)
        self.login(self.bde3)
        self.assertEqual(self.client.get(reverse("admissions:client_detail", args=[c.pk])).status_code, 404)

    def test_pages_and_upload(self):
        self.login(self.bde1)
        self.assertEqual(self.client.get(reverse("admissions:client_create")).status_code, 200)
        r = self.client.post(reverse("admissions:client_create"), data(3))
        c = Client.objects.get(name="Acme 3")
        self.assertRedirects(r, reverse("admissions:client_detail", args=[c.pk]))
        up = SimpleUploadedFile("agreement.png", png_bytes(), content_type="image/png")
        self.client.post(reverse("admissions:client_upload", args=[c.pk]), {"file": up, "label": "Agreement"})
        self.assertEqual(c.documents.count(), 1)
        self.client.post(reverse("admissions:client_submit", args=[c.pk]))
        c.refresh_from_db()
        self.assertEqual(c.status, "PENDING")
        self.assertEqual(self.client.get(reverse("admissions:client_list")).status_code, 200)
        self.login(self.manager)
        self.assertContains(self.client.get(reverse("admissions:client_list") + "?tab=waiting"), "Acme 3")
        self.assertContains(self.client.get(reverse("admissions:client_detail", args=[c.pk])), "Manager approval")
        self.client.post(reverse("admissions:client_decide", args=[c.pk]), {"decision": "APPROVE"})
        c.refresh_from_db()
        self.assertEqual(c.status, "APPROVED")

    def test_lead_conversion(self):
        lead = Lead.objects.create(line="SERVICES", name="Kumar", phone="9876543210", company="KCo", status="WON", owner=self.bde1, team_lead=self.head, created_by=self.head)
        self.login(self.bde1)
        r = self.client.get(reverse("admissions:client_create") + f"?lead={lead.pk}")
        self.assertContains(r, "KCo")
        self.assertContains(self.client.get(reverse("leads:detail", args=[lead.pk])), "Convert to client")
        self.client.post(reverse("admissions:client_create") + f"?lead={lead.pk}", data(4))
        self.assertEqual(Client.objects.get(name="Acme 4").lead_id, lead.pk)
        self.assertNotContains(self.client.get(reverse("leads:detail", args=[lead.pk])), "Convert to client")
        open_lead = Lead.objects.create(line="SERVICES", name="New", phone="9876543211", status="NEW", owner=self.bde1, created_by=self.head)
        r = self.client.get(reverse("admissions:client_create") + f"?lead={open_lead.pk}")
        self.assertEqual(r.status_code, 302)


class Helpers:
    n = 100

    def mkc(self, user, emi=True, **kw):
        from datetime import timedelta

        Helpers.n += 1
        extra = dict(emi_applicable="on", emi_installments="3", emi_frequency="MONTHLY", emi_first_due=str(today() + timedelta(days=30))) if emi else {}
        extra.update(kw)
        form = ClientForm(data(Helpers.n, **extra))
        self.assertTrue(form.is_valid(), form.errors)
        c = form.save(commit=False)
        c.created_by = user
        c.save()
        return c

    def approved(self, creator=None, **kw):
        creator = creator or self.bde1
        c = cs.submit_client(self.mkc(creator, **kw).pk, creator)
        if c.status == "PENDING":
            c = cs.decide_client(c.pk, self.founder if creator == self.manager else self.manager, "APPROVE")
        return c

    def verify_advance(self, c):
        p = c.payments.get(is_advance=True)
        return cp.verify_payment(p.pk, self.finance, "bank ok")


class ClientEMI(Helpers, ERPTestCase):
    def test_schedule_created_on_approval_only(self):
        c = cs.submit_client(self.mkc(self.bde1).pk, self.bde1)
        self.assertEqual(c.installments.count(), 0)
        cs.decide_client(c.pk, self.manager, "APPROVE")
        rows = list(c.installments.all())
        self.assertEqual(len(rows), 3)
        self.assertEqual(sum(r.amount_due for r in rows), Decimal("80000.00"))
        self.assertEqual(rows[0].status, "PENDING")

    def test_founder_created_gets_schedule(self):
        self.assertEqual(self.approved(self.founder).installments.count(), 3)

    def test_validation(self):
        self.assertIn("emi_first_due", ClientForm(data(20, emi_applicable="on", emi_installments="3")).errors)
        self.assertIn("emi_installments", ClientForm(data(21, emi_applicable="on", emi_installments="1", emi_first_due=str(today()))).errors)
        self.assertIn("emi_applicable", ClientForm(data(22, advance_amount="100000", emi_applicable="on", emi_installments="3", emi_first_due=str(today()))).errors)


class ClientPayments(Helpers, ERPTestCase):
    def test_advance_is_reported_on_approval_and_verified_by_finance(self):
        c = self.approved()
        p = c.payments.get(is_advance=True)
        self.assertEqual((p.status, p.amount, p.reported_by), ("REPORTED", Decimal("20000.00"), self.bde1))
        self.assertEqual(c.verified_received(), 0)
        cp.verify_payment(p.pk, self.finance, "ok")
        c.refresh_from_db()
        self.assertEqual((c.verified_received(), c.outstanding()), (Decimal("20000.00"), Decimal("80000.00")))
        self.assertIsNotNone(c.advance_verified_at)
        self.assertEqual(c.bills.filter(doc_type="RECEIPT", is_advance=True).count(), 1)

    def test_verification_rules(self):
        c = self.approved(self.manager)  # the reporter may not verify their own payment
        p = c.payments.get(is_advance=True)
        with self.assertRaises(WorkflowError):
            cp.verify_payment(p.pk, self.manager)
        with self.assertRaises(WorkflowError):
            cp.verify_payment(p.pk, self.bde1)
        with self.assertRaises(WorkflowError):
            cp.verify_payment(p.pk, self.manager)
        cp.verify_payment(p.pk, self.finance)
        with self.assertRaises(WorkflowError):
            cp.verify_payment(p.pk, self.finance)

    def test_reject_needs_reason(self):
        c = self.approved()
        p = c.payments.get(is_advance=True)
        with self.assertRaises(WorkflowError):
            cp.reject_payment(p.pk, self.finance, "")
        self.assertEqual(cp.reject_payment(p.pk, self.finance, "not in bank").status, "REJECTED")
        self.assertEqual(c.verified_received(), 0)

    def test_instalment_payment_partial_then_full_and_receipts(self):
        c = self.approved()
        self.verify_advance(c)
        i = c.installments.first()
        p1 = cp.report_payment(client=c, user=self.bde1, amount=Decimal("10000"), method="CASH", reference="", paid_on=today(), installment=i)
        cp.verify_payment(p1.pk, self.finance)
        i.refresh_from_db()
        self.assertEqual((i.status, i.outstanding), ("PARTIAL", i.amount_due - 10000))
        p2 = cp.report_payment(client=c, user=self.bde1, amount=i.outstanding, method="UPI", reference="U-FULL", paid_on=today(), installment=i)
        cp.verify_payment(p2.pk, self.finance)
        i.refresh_from_db()
        self.assertEqual((i.status, i.outstanding), ("PAID", 0))
        self.assertIsNotNone(i.paid_on)
        self.assertEqual(c.bills.filter(doc_type="RECEIPT").count(), 3)
        with self.assertRaises(WorkflowError):  # more than the instalment still owes
            cp.report_payment(client=c, user=self.bde1, amount=Decimal("1"), method="CASH", reference="", paid_on=today(), installment=i)

    def test_report_rules(self):
        c = self.approved()
        i = c.installments.first()
        kw = dict(client=c, user=self.bde1, paid_on=today(), installment=i)
        with self.assertRaises(WorkflowError):
            cp.report_payment(amount=Decimal("100"), method="UPI", reference="", **kw)
        with self.assertRaises(WorkflowError):
            cp.report_payment(amount=i.amount_due + 1, method="CASH", reference="", **kw)
        cp.report_payment(amount=Decimal("100"), method="UPI", reference="DUP1", **kw)
        with self.assertRaises(WorkflowError):
            cp.report_payment(amount=Decimal("100"), method="UPI", reference="DUP1", **kw)
        draft = self.mkc(self.bde1)
        with self.assertRaises(WorkflowError):
            cp.report_payment(client=draft, user=self.bde1, amount=Decimal("1"), method="CASH", reference="", paid_on=today())

    def test_reverse_is_founder_only_and_reopens_balance(self):
        c = self.approved()
        p = self.verify_advance(c)
        with self.assertRaises(WorkflowError):
            cp.reverse_payment(p.pk, self.finance, "x")
        with self.assertRaises(WorkflowError):
            cp.reverse_payment(p.pk, self.founder, "")
        cp.reverse_payment(p.pk, self.founder, "bounced")
        c.refresh_from_db()
        self.assertEqual(c.verified_received(), 0)
        self.assertIsNone(c.advance_verified_at)
        self.assertTrue(p.receipt.__class__.objects.get(pk=p.receipt.pk).cancelled)

    def test_pages_flow(self):
        c = self.approved()
        i = c.installments.first()
        self.login(self.bde1)
        self.assertEqual(self.client.get(reverse("admissions:client_instalment_pay", args=[c.pk, i.pk])).status_code, 200)
        proof = SimpleUploadedFile("p.png", png_bytes(), content_type="image/png")
        r = self.client.post(reverse("admissions:client_instalment_pay", args=[c.pk, i.pk]), {"amount": "5000", "method": "UPI", "reference": "PG1", "paid_on": str(today()), "proof": proof})
        self.assertRedirects(r, reverse("admissions:client_detail", args=[c.pk]))
        pay = c.payments.get(reference="PG1")
        self.assertIsNotNone(pay.proof_id)
        self.assertEqual(self.client.get(reverse("admissions:client_payment_queue")).status_code, 403)
        self.login(self.finance)
        self.assertContains(self.client.get(reverse("admissions:client_payment_queue")), "PG1")
        self.client.post(reverse("admissions:client_payment_decide", args=[pay.pk]), {"decision": "verify", "note": "ok"})
        pay.refresh_from_db()
        self.assertEqual(pay.status, "VERIFIED")
        self.assertContains(self.client.get(reverse("admissions:client_ledger")), "PG1")
        self.login(self.founder)
        self.assertEqual(self.client.get(reverse("admissions:client_payment_reverse", args=[pay.pk])).status_code, 200)
        self.assertContains(self.client.get(reverse("admissions:client_detail", args=[c.pk])), "Reverse")
        self.login(self.bde2)
        self.assertEqual(self.client.get(reverse("admissions:client_payment_report", args=[c.pk])).status_code, 404)

    def test_non_cash_needs_proof_in_form(self):
        c = self.approved()
        self.login(self.bde1)
        r = self.client.post(reverse("admissions:client_payment_report", args=[c.pk]), {"amount": "100", "method": "UPI", "reference": "X1", "paid_on": str(today())})
        self.assertContains(r, "Upload the payment proof")


class ClientBilling(Helpers, ERPTestCase):
    def test_invoice_issued_on_approval_with_pdf(self):
        c = self.approved(self.founder)
        bill = c.bills.get(doc_type="INVOICE")
        self.assertTrue(bill.number.startswith("E2E-CINV-"))
        self.assertEqual(bill.total, Decimal("100000.00"))
        self.assertTrue(bill.pdf.open("rb").read().startswith(b"%PDF"))
        from core.models import EmailLog
        self.assertTrue(EmailLog.objects.filter(email_type="CLIENT_BILL").exists())

    def test_bde_client_invoice_only_after_approval(self):
        c = cs.submit_client(self.mkc(self.bde1).pk, self.bde1)
        self.assertEqual(c.bills.count(), 0)
        cs.decide_client(c.pk, self.manager, "APPROVE")
        self.assertEqual(c.bills.count(), 1)

    def test_pdf_download_scope(self):
        c = self.approved()
        url = reverse("admissions:client_bill_pdf", args=[c.pk, c.bills.first().pk])
        self.login(self.bde1)
        self.assertEqual(self.client.get(url)["Content-Type"], "application/pdf")
        self.login(self.bde2)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_reminders_once_and_stop_when_paid(self):
        from datetime import timedelta
        from admissions.client_reminders import run_client_reminders

        c = self.approved()
        self.verify_advance(c)
        i = c.installments.first()
        day = i.due_date
        self.assertGreaterEqual(run_client_reminders(day)["sent"], 1)
        self.assertEqual(run_client_reminders(day)["sent"], 0)
        p = cp.report_payment(client=c, user=self.bde1, amount=i.amount_due, method="CASH", reference="", paid_on=today(), installment=i)
        cp.verify_payment(p.pk, self.finance)
        self.assertEqual(run_client_reminders(day + timedelta(days=1))["sent"], 0)

    def test_reports_and_target(self):
        from finance import metrics
        from reports import builders
        from targets import services as ts
        from targets.models import Target

        c = self.approved(self.founder)
        self.verify_advance(c)
        for slug in ("client_register", "client_emi_due", "client_emi_overdue", "client_collection"):
            self.assertTrue(builders.run_report(slug, self.founder).headers)
        self.assertEqual(len(builders.run_report("client_collection", self.founder).rows), 1)
        self.assertEqual(len(builders.run_report("client_register", self.head).rows), 0)
        t = Target.objects.create(scope="ORG", metric="CLIENT_REVENUE", period_type="MONTH", period_start=today().replace(day=1), period_end=today(), target_value=Decimal("50000"))
        self.assertEqual(ts.actual_for(t), Decimal("20000.00"))
        self.assertEqual(metrics.collections(today().replace(day=1), today()), 0)  # student money untouched


class BusinessSwitch(Helpers, ERPTestCase):
    def labels(self, resp):
        return {sec: [i["label"] for i in items] for sec, items in resp.context["nav_sections"].items()}

    def switch(self, to):
        return self.client.post(reverse("core:switch_business"), {"business": to}, follow=True)

    def test_default_is_training_and_switch_changes_sidebar(self):
        self.login(self.founder)
        r = self.client.get(reverse("core:home"))
        nav = self.labels(r)
        self.assertEqual(r.context["business"], "TRAINING")
        self.assertIn("IT Training", nav)
        self.assertNotIn("IT Services", nav)
        r = self.switch("SERVICES")
        nav = self.labels(r)
        self.assertEqual(r.context["business"], "SERVICES")
        self.assertIn("IT Services", nav)
        self.assertNotIn("IT Training", nav)
        self.assertEqual(nav["IT Services"], ["Clients", "New Client", "Founder Approval Center"])  # the Founder has no Manager Queue entry
        self.assertEqual(nav["Services Fees & EMI"], ["Payment Verification", "Financial Ledger", "Invoices & Receipts", "EMI Plans", "Upcoming EMI", "Overdue EMI", "Reminder History"])
        self.assertContains(r, "Active clients")  # services dashboard on the same dashboard link
        self.switch("TRAINING")
        self.assertNotContains(self.client.get(reverse("core:home")), "Active clients")

    def test_switch_keeps_the_same_page(self):
        self.login(self.founder)
        post = lambda to, nxt: self.client.post(reverse("core:switch_business"), {"business": to, "next": nxt})
        pairs = [("/emi/upcoming/", "/admissions/clients/emi/upcoming/"), ("/emi/overdue/", "/admissions/clients/emi/overdue/"), ("/finance/payments/", "/admissions/clients/payments/"),
                 ("/finance/ledger/", "/admissions/clients/ledger/"), ("/invoices/", "/admissions/clients/bills/"), ("/admissions/", "/admissions/clients/"),
                 ("/admissions/new/", "/admissions/clients/new/"), ("/reports/", "/reports/"), ("/targets/", "/targets/"), ("/", "/")]
        for tr, sv in pairs:
            self.assertRedirects(post("SERVICES", tr), sv, fetch_redirect_response=False)
            self.assertRedirects(post("TRAINING", sv), tr, fetch_redirect_response=False)
        self.assertRedirects(post("SERVICES", "/admissions/12/"), "/admissions/clients/", fetch_redirect_response=False)  # detail -> list of same area
        self.assertRedirects(post("TRAINING", "/admissions/clients/5/"), "/admissions/", fetch_redirect_response=False)
        self.assertRedirects(post("SERVICES", "//evil.example/"), "/", fetch_redirect_response=False)  # no open redirect
        self.assertRedirects(post("SERVICES", "https://evil.example/"), "/", fetch_redirect_response=False)

    def test_selector_only_on_business_pages(self):
        self.login(self.founder)
        for path, shown in (("/", True), ("/admissions/clients/", True), ("/admissions/", True), ("/emi/upcoming/", True), ("/finance/ledger/", True), ("/reports/", True),
                            ("/targets/", True), ("/hr/", False), ("/leads/", False), ("/finance/expenses/", False), ("/notifications/", False)):
            r = self.client.get(path, follow=True)
            self.assertEqual(r.context["show_business_switch"], shown, path)
            self.assertEqual("biz-switch" in r.content.decode().split("</style>")[-1], shown, path)

    def test_roles_and_menus_mirror_training(self):
        self.login(self.manager)
        nav = self.labels(self.switch("SERVICES"))
        self.assertEqual(nav["IT Services"], ["Clients", "New Client", "Manager Queue"])
        self.login(self.finance)
        nav = self.labels(self.switch("SERVICES"))
        self.assertNotIn("New Client", nav["IT Services"])
        self.assertIn("Payment Verification", nav["Services Fees & EMI"])

    def test_non_sales_roles_cannot_switch(self):
        self.login(self.tech)
        self.switch("SERVICES")
        r = self.client.get(reverse("core:home"))
        self.assertEqual(r.context["business"], "TRAINING")
        self.assertFalse(r.context["show_business_switch"])

    def test_queues_render(self):
        c = cs.submit_client(self.mkc(self.bde1).pk, self.bde1)
        self.login(self.manager)
        self.assertContains(self.client.get(reverse("admissions:client_manager_queue")), c.name)
        self.login(self.founder)
        self.assertContains(self.client.get(reverse("admissions:client_founder_center")), c.name)
        self.login(self.bde1)
        self.assertEqual(self.client.get(reverse("admissions:client_manager_queue")).status_code, 403)

    def test_emi_pages_and_scope(self):
        c = self.approved()
        for name in ("client_plans", "client_upcoming", "client_overdue", "client_bills"):
            self.login(self.bde1)
            self.assertEqual(self.client.get(reverse(f"admissions:{name}")).status_code, 200)
        self.login(self.bde1)
        self.assertContains(self.client.get(reverse("admissions:client_plans")), c.name)
        self.login(self.bde2)
        self.assertNotContains(self.client.get(reverse("admissions:client_plans")), c.name)
        self.login(self.finance)
        self.assertEqual(self.client.get(reverse("admissions:client_reminders")).status_code, 200)
        self.login(self.bde1)
        self.assertEqual(self.client.get(reverse("admissions:client_reminders")).status_code, 403)

    def test_reports_targets_follow_selection(self):
        from targets.models import Target
        Target.objects.create(scope="ORG", metric="CLIENT_REVENUE", period_type="MONTH", period_start=today().replace(day=1), period_end=today(), target_value=Decimal("1000"))
        self.login(self.founder)
        self.assertEqual(list(self.client.get(reverse("reports:index")).context["groups"].keys()), ["IT Training", "Finance & cash"])
        self.assertNotContains(self.client.get(reverse("targets:list")), "Client revenue")
        self.switch("SERVICES")
        self.assertEqual(list(self.client.get(reverse("reports:index")).context["groups"].keys()), ["IT Services", "Finance & cash"])
        self.assertContains(self.client.get(reverse("targets:list")), "Client revenue")

    def test_dashboard_has_payments_to_verify(self):
        self.approved()
        self.login(self.finance)
        self.switch("SERVICES")
        r = self.client.get(reverse("core:home"))
        self.assertContains(r, "Payments to verify")
        self.assertContains(r, "Payments waiting for verification")


class SidebarHighlight(ERPTestCase):
    def active(self, user, path, biz="TRAINING"):
        from django.test import RequestFactory
        from core.context import erp_context
        req = RequestFactory().get(path)
        req.user = user
        req.session = {"business": biz}
        ctx = erp_context(req)
        return [i["label"] for items in ctx["nav_sections"].values() for i in items if i["active"]]

    def test_exactly_one_link_per_page(self):
        from accounts.models import User
        from core import roles as R
        from core.context import NAV
        from core import business as B

        users = [User.objects.create_user(f"x_{code.lower()}", f"{code}@example.com", "Test#Pass12345", role=code) for code, _ in R.CHOICES]
        for biz in ("TRAINING", "SERVICES"):
            hidden = B.SERVICES_ONLY if biz == "TRAINING" else B.TRAINING_ONLY
            for user in users:
                for section, label, name, icon, roles in NAV:
                    if user.role not in roles or name in hidden:
                        continue
                    act = self.active(user, reverse(name), biz)
                    self.assertEqual(len(act), 1, f"{biz} {user.role} {name}: {act}")
                    self.assertEqual(act[0], label, f"{biz} {user.role} {name}")

    def test_child_pages_light_the_right_link(self):
        f = lambda p, b="SERVICES": self.active(self.founder, p, b)
        self.assertEqual(f("/admissions/clients/5/"), ["Clients"])
        self.assertEqual(f("/admissions/clients/5/edit/"), ["Clients"])
        self.assertEqual(f("/admissions/clients/new/"), ["New Client"])
        self.assertEqual(f("/admissions/clients/emi/"), ["EMI Plans"])
        self.assertEqual(f("/admissions/clients/emi/upcoming/"), ["Upcoming EMI"])
        self.assertEqual(f("/admissions/clients/payments/"), ["Payment Verification"])
        self.assertEqual(f("/admissions/12/", "TRAINING"), ["Admissions"])
        self.assertEqual(f("/admissions/new/", "TRAINING"), ["New Admission"])
        self.assertEqual(f("/", "TRAINING"), ["Dashboard"])


class MarketingSheetUpload(ERPTestCase):
    def _sheet(self, phone="9000011111"):
        import io
        from django.core.files.uploadedfile import SimpleUploadedFile
        return SimpleUploadedFile("l.csv", f"Name,Phone,Company\nAsha,{phone},Acme\n".encode(), content_type="text/csv")

    def test_marketing_uploads_services_sheet(self):
        from accounts.models import User
        from core import roles as R
        from leads.models import Lead
        mk = User.objects.create_user(username="mkl", password=PASSWORD, role=R.MARKETING_LEAD, first_name="Mk")
        self.login(mk)
        r = self.client.get("/marketing/leads/import/")
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/marketing/leads/import/", {"line": "SERVICES", "source": "INSTAGRAM", "batch_name": "Dec ads", "file": self._sheet()})
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/marketing/leads/import/confirm/")
        self.assertEqual(r.status_code, 302)
        l = Lead.objects.get(phone="9000011111")
        self.assertEqual((l.line, l.source, l.created_by), ("SERVICES", "INSTAGRAM", mk))
        self.assertIsNone(l.owner)
        self.assertEqual(self.client.get("/marketing/leads/").status_code, 200)
        self.assertContains(self.client.get("/marketing/leads/"), "Asha")

    def test_bde_cannot_upload(self):
        self.login(self.bde1)
        self.assertEqual(self.client.get("/marketing/leads/import/").status_code, 403)


class FounderSuperAdmin(ERPTestCase):
    def test_founder_admission_is_auto_approved(self):
        from admissions.models import Admission
        from finance.models import Payment
        adm = self.new_admission(bde=self.founder, initial="5000", method="CASH")
        adm.refresh_from_db()
        self.assertEqual(adm.status, Admission.APPROVED)
        self.assertEqual(adm.founder_approver, self.founder)
        self.assertEqual(adm.payments.filter(status=Payment.VERIFIED).count(), 1)

    def test_founder_hr_request_self_approved(self):
        from hr.models import Request
        from hr import workflow
        import datetime
        req = Request.objects.create(user=self.founder, kind=Request.LEAVE, leave_type="CASUAL", from_date=datetime.date.today(), to_date=datetime.date.today(), reason="x")
        workflow.submit(req, self.founder)
        req.refresh_from_db()
        self.assertEqual(req.status, Request.APPROVED)
        self.assertFalse(req.steps.exists())

    def test_founder_can_open_every_sidebar_page(self):
        from django.urls import reverse
        from core.context import NAV
        self.login(self.founder)
        bad = []
        for _s, _l, name, *_ in [n for n in NAV if n[0] != "My Learning"]:
            r = self.client.get(reverse(name))
            if r.status_code >= 400:
                bad.append((name, r.status_code))
        self.assertEqual(bad, [], bad)


class DailyReportsBothTeams(ERPTestCase):
    def test_bde_submits_and_scopes(self):
        from leads.models import SalesDailyReport
        self.login(self.bde1)
        self.assertEqual(self.client.get("/leads/daily/new/").status_code, 200)
        r = self.client.post("/leads/daily/new/", {"date": str(__import__("datetime").date.today()), "summary": "Called 20 leads", "calls_made": 20, "conversations": 8,
                                                   "meetings_demos": 1, "leads_won": 0, "admissions_submitted": 0, "blockers": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(SalesDailyReport.objects.count(), 1)
        self.login(self.bde2)
        self.assertNotContains(self.client.get("/leads/daily/"), "Called 20 leads")
        self.login(self.manager)
        self.assertContains(self.client.get("/leads/daily/"), "Called 20 leads")
        self.assertContains(self.client.get("/leads/daily/?person=" + str(self.bde1.pk)), "Called 20 leads")
        self.assertContains(self.client.get("/leads/daily/?person=" + str(self.bde2.pk)), "No reports match")  # (the bell menu also mentions the report, so check the empty table)

    def test_downloads_for_both_roles(self):
        from marketing.models import DailyReport
        from accounts.models import User
        from core import roles as R
        import datetime
        mk = User.objects.create_user(username="mkd", password=PASSWORD, role=R.MARKETING_LEAD, first_name="Mk")
        DailyReport.objects.create(user=mk, summary="Made reels", date=datetime.date.today())
        self.login(self.founder)
        for url in ("/marketing/daily/", "/leads/daily/"):
            self.assertEqual(self.client.get(url).status_code, 200)
            for fmt, ct in (("csv", "text/csv"), ("xlsx", "spreadsheetml")):
                r = self.client.get(f"{url}?export={fmt}")
                self.assertEqual(r.status_code, 200, (url, fmt))
                self.assertIn(ct, r["Content-Type"])
        self.assertIn("Made reels", self.client.get("/marketing/daily/?export=csv").content.decode())
        self.assertEqual(self.client.get("/marketing/daily/?date_from=2020-01-01&person=" + str(mk.pk)).status_code, 200)
        self.login(self.finance)
        self.assertEqual(self.client.get("/leads/daily/").status_code, 403)


class DailyReportMail(ERPTestCase):
    def test_submit_sends_mail_to_boss_for_both_teams(self):
        import datetime
        from django.core import mail
        from core.models import EmailLog
        from accounts.models import User
        from core import roles as R
        self.bde1.reports_to = self.head
        self.bde1.save()
        self.login(self.bde1)
        before = EmailLog.objects.count()
        self.client.post("/leads/daily/new/", {"date": str(datetime.date.today()), "summary": "Sales day", "calls_made": 3, "conversations": 1, "meetings_demos": 0, "leads_won": 0, "admissions_submitted": 0})
        self.assertEqual(EmailLog.objects.filter(email_type="DAILY_REPORT", recipient=self.head.email).count(), 1)
        mk = User.objects.create_user(username="mkx", password=PASSWORD, role=R.MARKETING_LEAD, first_name="M", email="mk@x.com")
        self.login(mk)
        self.client.post("/marketing/daily/new/", {"date": str(datetime.date.today()), "summary": "Mkt day", "posts_created": 1, "reels_created": 0, "tasks_completed": 0, "leads_generated": 0})
        self.assertTrue(EmailLog.objects.filter(email_type="DAILY_REPORT", recipient=self.founder.email).exists() or EmailLog.objects.filter(email_type="DAILY_REPORT").count() >= 2)

    def test_manager_can_open_submit_form(self):
        self.login(self.manager)
        r = self.client.get("/leads/daily/new/")
        self.assertContains(r, "Submit report")
        self.assertContains(self.client.get("/leads/daily/"), "Submit today")


class FounderAutoCheckoutAndTaskFileDelete(ERPTestCase):
    def test_founder_closed_at_9pm_only(self):
        import datetime
        from django.utils import timezone
        from hr import services as hs
        from hr.models import Attendance, AttendanceSession
        d = timezone.localdate()
        tz = timezone.get_current_timezone()
        aware = lambda h, m=0: timezone.make_aware(datetime.datetime.combine(d, datetime.time(h, m)), tz)  # noqa: E731
        att = Attendance.objects.create(user=self.founder, date=d)
        s = AttendanceSession.objects.create(attendance=att, check_in=aware(10))
        att2 = Attendance.objects.create(user=self.manager, date=d)
        s2 = AttendanceSession.objects.create(attendance=att2, check_in=aware(10))
        self.assertEqual(hs.close_founder_sessions(aware(20, 59)), 0)
        self.assertEqual(hs.close_founder_sessions(aware(21, 1)), 1)
        s.refresh_from_db(); s2.refresh_from_db()
        self.assertEqual(timezone.localtime(s.check_out).hour, 21)
        self.assertTrue(s.auto_closed)
        self.assertIsNone(s2.check_out)  # only the Founder

    def test_task_file_delete_permissions(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from taskboard import services as ts
        from taskboard.models import Task, TaskAttachment
        t = Task.objects.create(title="T", assigned_by=self.manager, assigned_to=self.bde1)
        ts.add_attachments(t.pk, self.bde1, [SimpleUploadedFile("a.png", png_bytes(), content_type="image/png")], None)
        a = t.attachments.get()
        self.login(self.bde2)
        self.assertEqual(self.client.post(f"/tasks/files/{a.pk}/delete/").status_code in (302, 403, 404), True)
        self.assertEqual(TaskAttachment.objects.count(), 1)
        self.login(self.bde1)
        self.assertContains(self.client.get(f"/tasks/{t.pk}/"), "Delete")
        self.assertEqual(self.client.post(f"/tasks/files/{a.pk}/delete/").status_code, 302)
        self.assertEqual(TaskAttachment.objects.count(), 0)
        self.assertTrue(t.updates.filter(kind="REMOVED").exists())


class WfoGeofenceAutoCheckout(ERPTestCase):
    def setUp(self):
        super().setUp()
        from decimal import Decimal
        from hr.models import HRSettings
        c = HRSettings.load()
        c.office_lat, c.office_lng, c.geofence_meters, c.enforce_geofence = Decimal("10.366700"), Decimal("77.980300"), 100, True
        c.save()

    def test_leaving_the_radius_checks_out_after_two_readings(self):
        from hr import services as hs
        from hr.models import AttendanceSession
        inside = {"lat": 10.3667, "lng": 77.9803, "accuracy": 20}
        far = {"lat": 10.3700, "lng": 77.9803, "accuracy": 20}  # ~365 m away
        hs.check_in(self.bde1, geo=inside)
        self.assertTrue(hs.today_state(self.bde1)["geo_watch"])
        self.assertEqual(hs.geo_ping(self.bde1, inside, 1), "IN")
        self.assertEqual(hs.geo_ping(self.bde1, far, 1), "OUTSIDE")  # one reading never ends the day
        self.assertEqual(hs.geo_ping(self.bde1, far, 2), "OUTSIDE")
        self.assertEqual(hs.geo_ping(self.bde1, {**far, "accuracy": 900}, 3), "IGNORED")  # too rough to trust
        self.assertEqual(hs.geo_ping(self.bde1, {**far, "accuracy": 500}, 3), "IGNORED")
        self.assertEqual(hs.geo_ping(self.bde1, far, 3, mobile=False), "IGNORED")  # a laptop's location is only a guess
        self.assertEqual(hs.geo_ping(self.bde1, {"lat": 10.3675, "lng": 77.9803, "accuracy": 90}, 3), "IN")  # ~89 m +- 90 m: not clearly outside
        self.assertTrue(hs.open_session(self.bde1))
        self.assertEqual(hs.geo_ping(self.bde1, far, 3), "OUT")
        self.assertIsNone(hs.open_session(self.bde1))
        s = AttendanceSession.objects.filter(attendance__user=self.bde1).latest("check_in")
        self.assertTrue(s.auto_closed)
        self.assertFalse(s.out_in_office)

    def test_not_applied_on_lunch_or_on_duty(self):
        from hr import services as hs
        inside = {"lat": 10.3667, "lng": 77.9803, "accuracy": 20}
        far = {"lat": 10.3700, "lng": 77.9803, "accuracy": 20}
        hs.check_in(self.bde2, geo=inside)
        hs.start_lunch(self.bde2)
        self.assertEqual(hs.geo_ping(self.bde2, far, 5), "IGNORED")
        hs.check_in(self.bde3, on_duty=True, duty_note="client visit")
        self.assertEqual(hs.geo_ping(self.bde3, far, 5), "IGNORED")

    def test_assets_are_versioned_and_test_sound_gone(self):
        self.login(self.bde1)
        r = self.client.get("/")
        self.assertRegex(r.content.decode(), r"js/app\.js\?v=\d+")
        self.assertNotContains(r, "Test sound")


class StaffCodesTeamHeadAndNav(ERPTestCase):
    def test_codes_employee_and_intern(self):
        from accounts.forms import UserCreateForm

        def make(username, role, st):
            f = UserCreateForm(data={"username": username, "email": f"{username}@x.com", "role": role, "staff_type": st, "password1": "Zq9!vLm2#pRt", "password2": "Zq9!vLm2#pRt",
                                     "first_name": "A", "designation": "x", "joining_date": "2026-01-01", "phone": "9876543210",
                                     "date_of_birth": "1998-01-01", "reports_to": self.manager.pk}, creator=self.founder)
            self.assertTrue(f.is_valid(), f.errors)
            return f.save().employee_code

        a, b = make("nu1", "EMPLOYEE", "EMPLOYEE"), make("nu2", "EMPLOYEE", "EMPLOYEE")
        i1 = make("nu3", "BDE", "INTERN")
        i2 = make("nu4", "INTERN", "INTERN")
        e3 = make("nu5", "INTERN", "EMPLOYEE")  # the choice decides, not the role
        self.assertRegex(a, r"^E2E-\d\d$")
        self.assertNotEqual(a, b)
        self.assertRegex(i1, r"^E2E-I\d\d$")
        self.assertRegex(i2, r"^E2E-I\d\d$")
        self.assertRegex(e3, r"^E2E-\d\d$")
        self.assertNotEqual(i1, i2)

    def test_team_head_choices_match_reports_to(self):
        from accounts.forms import TeamForm, reports_to_queryset

        self.assertEqual(set(TeamForm().fields["head"].queryset), set(reports_to_queryset()))

    def test_founder_nav_hides_manager_queue(self):
        self.login(self.founder)
        self.assertNotContains(self.client.get("/accounts/users/"), "Manager Queue")
        self.login(self.manager)
        self.assertContains(self.client.get("/"), "Manager Queue")

    def test_codes_continue_from_existing(self):
        from accounts.models import next_employee_code

        self.hr = self.finance
        self.hr.employee_code = "E2E-EMP-0050"
        self.hr.save()
        self.tech.employee_code = "E2E-I14"
        self.tech.save()
        self.assertEqual(next_employee_code(), "E2E-51")
        self.assertEqual(next_employee_code(intern=True), "E2E-I15")

    def test_id_field_locked_and_preview_endpoint(self):
        from accounts.forms import UserCreateForm

        f = UserCreateForm(creator=self.founder)
        self.assertTrue(f.fields["employee_code"].disabled)
        self.login(self.founder)
        d = self.client.get("/accounts/users/next-code/?type=INTERN").json()
        self.assertRegex(d["code"], r"^E2E-I\d\d$")
        self.assertRegex(self.client.get("/accounts/users/next-code/").json()["code"], r"^E2E-\d\d$")
        page = self.client.get("/accounts/users/new/")
        self.assertContains(page, "data-code-url")
        self.login(self.bde1)
        self.assertEqual(self.client.get("/accounts/users/next-code/").status_code, 403)

    def test_typed_id_is_ignored(self):
        from accounts.forms import UserCreateForm

        f = UserCreateForm(data={"username": "nu9", "email": "n9@x.com", "role": "EMPLOYEE", "staff_type": "INTERN", "employee_code": "HACK-1", "first_name": "A",
                                 "password1": "Zq9!vLm2#pRt", "password2": "Zq9!vLm2#pRt", "designation": "x", "joining_date": "2026-01-01", "phone": "9876543210",
                                 "date_of_birth": "1998-01-01", "reports_to": self.manager.pk}, creator=self.founder)
        self.assertTrue(f.is_valid(), f.errors)
        self.assertRegex(f.save().employee_code, r"^E2E-I\d\d$")


class DailyProductivitySheet(ERPTestCase):
    def setUp(self):
        super().setUp()
        from accounts.models import User

        self.lead = User.objects.create_user("tlead", password=PASSWORD, email="tlead@x.com", role="TECH_LEAD", is_active=True)
        self.dev = User.objects.create_user("dev1", password=PASSWORD, email="dev1@x.com", role="DEVELOPER", first_name="Dev", last_name="One",
                                            designation="Software Developer", is_active=True)
        self.tl2 = User.objects.create_user("tl2", password=PASSWORD, email="tl2@x.com", role="TECH_TEAM_LEAD", is_active=True, reports_to=self.lead)
        self.dev.reports_to = self.tl2
        self.dev.save()
        self.hr = User.objects.create_user("hrx", password=PASSWORD, email="h@x.com", role="HR", is_active=True)
        for u, e in ((self.founder, "f@x.com"), (self.manager, "m@x.com"), (self.hr, "h@x.com")):
            u.email = e
            u.save()

    def _post(self, user, **kw):
        self.login(user)
        data = {"date": __import__("core.utils", fromlist=["today"]).today().isoformat(), "tasks_planned": "Fix login\nWrite tests", "tasks_completed": "Fixed login", "blockers": "None",
                "hours_worked": "8", "tomorrow_plan": "Continue testing"}
        data.update(kw)
        return self.client.post("/hr/daily/new/", data)

    def test_recipients_for_employee_and_lead(self):
        from hr.productivity import recipients

        to, cc = recipients(self.dev)
        self.assertEqual([u.pk for u in to], [self.tl2.pk])
        self.assertEqual({u.pk for u in cc}, {self.founder.pk, self.manager.pk, self.hr.pk, self.lead.pk})  # department lead (Technical Lead) is copied
        to, cc = recipients(self.tl2)  # a lead role: reports_to in To, only Founder / Manager / HR in CC
        self.assertEqual([u.pk for u in to], [self.lead.pk])
        self.assertEqual({u.pk for u in cc}, {self.founder.pk, self.manager.pk, self.hr.pk})
        self.tl2.reports_to = self.founder
        self.tl2.save()
        to, cc = recipients(self.tl2)  # already in To: not repeated in CC
        self.assertEqual([u.pk for u in to], [self.founder.pk])
        self.assertNotIn(self.founder.pk, {u.pk for u in cc})

    def test_submit_sends_sheet_mail(self):
        from core.models import EmailLog

        r = self._post(self.dev)
        self.assertEqual(r.status_code, 302)
        m = EmailLog.objects.get(email_type="DAILY_REPORT")
        self.assertEqual(m.subject, "DAILY PRODUCTIVITY SHEET - Dev One")
        self.assertEqual(m.recipient, "tl2@x.com")
        self.assertIn("tlead@x.com", m.cc)
        self.assertIn("h@x.com", m.cc)
        for t in ("Tasks Planned:", "Tasks Completed:", "Blockers:", "Hours Worked: 8 Hours", "Tomorrow's Plan:", "Software Developer", "Fix login"):
            self.assertIn(t, m.body_text)
        self.assertIn("<li>Write tests</li>", m.body_html)

    def test_one_report_per_day_and_visibility(self):
        self._post(self.dev)
        self.assertEqual(self._post(self.dev).status_code, 200)  # duplicate date refused
        self.login(self.tl2)
        self.assertContains(self.client.get("/hr/daily/"), "Fixed login")  # his team's report
        self.login(self.bde1)
        self.assertEqual(self.client.get("/hr/daily/new/").status_code, 403)  # sales / marketing have their own pages
        self.login(self.hr)
        self.assertContains(self.client.get("/hr/daily/?export=csv"), "Fixed login")

    def test_reply_flow_and_real_mail(self):
        from core.models import EmailLog
        from hr.models import ProductivityReport

        self._post(self.dev)
        rep = ProductivityReport.objects.get()
        self.assertEqual(rep.to_ids, [self.tl2.pk])
        self.assertTrue(rep.awaiting_reply())
        self.login(self.tl2)
        self.assertContains(self.client.get("/hr/daily/"), "Reply needed")
        self.assertContains(self.client.get(f"/hr/daily/{rep.pk}/"), "required")
        self.assertEqual(self.client.post(f"/hr/daily/{rep.pk}/", {"message": "   "}).status_code, 200)  # empty reply refused
        self.assertTrue(self.client.post(f"/hr/daily/{rep.pk}/", {"message": "Good work, finish the tests."}).status_code == 302)
        rep.refresh_from_db()
        self.assertFalse(rep.awaiting_reply())
        m = EmailLog.objects.get(email_type="DAILY_REPORT_REPLY")
        self.assertEqual(m.subject, "Re: DAILY PRODUCTIVITY SHEET - Dev One")
        self.assertEqual(m.recipient, "dev1@x.com")
        self.assertIn("f@x.com", m.cc)  # the thread is copied
        self.assertNotIn("tl2@x.com", m.cc)  # not the replier
        self.assertEqual(m.headers["In-Reply-To"], rep.message_id)
        self.assertIn("> Tasks Planned:", m.body_text)
        self.assertIn("Good work", m.body_text)
        # a CC person may reply, a person outside the thread may not
        self.login(self.hr)
        self.assertEqual(self.client.post(f"/hr/daily/{rep.pk}/", {"message": "Noted."}).status_code, 302)
        self.login(self.dev)
        self.assertContains(self.client.get(f"/hr/daily/{rep.pk}/"), "Good work")

    def test_old_sheet_without_saved_recipients_still_works(self):
        from hr.models import ProductivityReport

        self._post(self.dev)
        rep = ProductivityReport.objects.get()
        ProductivityReport.objects.filter(pk=rep.pk).update(to_ids=[], cc_ids=[])  # a sheet filed before the lists were stored
        self.login(self.tl2)
        self.assertContains(self.client.get("/hr/daily/"), "Reply needed")
        page = self.client.get(f"/hr/daily/{rep.pk}/")
        self.assertContains(page, "You are in To")
        self.assertContains(page, "Send reply")
        self.login(self.founder)  # in CC: the form works, replying is optional
        page = self.client.get(f"/hr/daily/{rep.pk}/")
        self.assertContains(page, "You are in CC")
        self.assertEqual(self.client.post(f"/hr/daily/{rep.pk}/", {"message": "Seen."}).status_code, 302)

    def test_founder_in_to_must_reply(self):
        from hr.models import ProductivityReport

        self.tl2.reports_to = self.founder
        self.tl2.save()
        self._post(self.tl2)
        rep = ProductivityReport.objects.get()
        self.assertEqual(rep.to_ids, [self.founder.pk])
        self.login(self.founder)
        self.assertContains(self.client.get(f"/hr/daily/{rep.pk}/"), "A reply is <b>required</b>")
        self.client.post(f"/hr/daily/{rep.pk}/", {"message": "Approved."})
        rep.refresh_from_db()
        self.assertFalse(rep.awaiting_reply())


class ProfilePermissionExpenseDashboard(ERPTestCase):
    def test_profile_page_shows_details_and_still_edits(self):
        self.login(self.bde1)
        page = self.client.get("/accounts/profile/")
        self.assertEqual(page.status_code, 200)
        for t in ("Employee ID", "Reporting person", "Work mode", "Tasks completed", "Active tasks", "Team size", "Edit profile"):
            self.assertContains(page, t)
        r = self.client.post("/accounts/profile/", {"first_name": "Newname", "last_name": "X", "email": "n@x.com", "phone": "9876543210"})
        self.assertEqual(r.status_code, 302)
        self.bde1.refresh_from_db()
        self.assertEqual(self.bde1.first_name, "Newname")

    def test_manager_dashboard_has_income_cards(self):
        self.login(self.manager)
        page = self.client.get("/")
        for t in ("Verified income", "Paid expenses", "Net cash movement", "Outstanding receivables"):
            self.assertContains(page, t)

    def test_permission_over_limit_warns_but_is_allowed(self):
        from datetime import time

        from hr.models import HRSettings, Request

        cfg = HRSettings.load()
        cfg.monthly_permission_hours = 2
        cfg.save()
        self.login(self.bde1)
        day = __import__("core.utils", fromlist=["today"]).today()
        for i, (s, e) in enumerate(((time(10, 0), time(12, 0)), (time(15, 0), time(16, 0)))):
            from datetime import timedelta

            d = day + timedelta(days=i + 1)
            r = self.client.post("/hr/requests/new/PERMISSION/", {"from_date": d.isoformat(), "start_time": s.strftime("%H:%M"), "end_time": e.strftime("%H:%M"), "reason": "personal work"}, follow=True)
            self.assertEqual(r.status_code, 200)
        self.assertEqual(Request.objects.filter(user=self.bde1, kind="PERMISSION").count(), 2)  # the second one was allowed
        self.assertContains(r, "loss of pay")

    def test_expense_business_splits_dashboards(self):
        from datetime import date
        from decimal import Decimal

        from finance import metrics
        from finance.models import Expense, ExpenseCategory, LedgerEntry

        cat = ExpenseCategory.objects.create(name="Rent")
        t = __import__("core.utils", fromlist=["today"]).today()
        for biz, amt in (("TRAINING", "300"), ("SERVICES", "700")):
            e = Expense.objects.create(business=biz, category=cat, description="x", amount=Decimal(amt), submitted_by=self.founder, status="APPROVED", payment_status="PAID", paid_on=t, expense_id=f"EX-{biz}")
            LedgerEntry.objects.create(txn_id=f"T-{biz}", entry_type="EXPENSE", direction="OUT", amount=Decimal(amt), expense=e, txn_date=t)
        self.assertEqual(metrics.paid_expenses(t, t), Decimal("300"))
        self.assertEqual(metrics.services_expenses(t, t), Decimal("700"))

    def test_profile_photo_upload(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        self.login(self.bde1)
        r = self.client.post("/accounts/profile/photo/", {"photo": SimpleUploadedFile("me.png", png_bytes(), content_type="image/png")})
        self.assertEqual(r.status_code, 302)
        self.bde1.refresh_from_db()
        self.assertIsNotNone(self.bde1.photo_id)
        self.login(self.bde2)  # every signed-in colleague may see a profile picture
        self.assertEqual(self.client.get(f"/documents/{self.bde1.photo_id}/").status_code, 200)
        r = self.client.post("/accounts/profile/photo/", {"photo": SimpleUploadedFile("x.pdf", b"%PDF-1.4 x", content_type="application/pdf")})
        self.bde2.refresh_from_db()
        self.assertIsNone(self.bde2.photo_id)  # PDFs are not accepted as a picture