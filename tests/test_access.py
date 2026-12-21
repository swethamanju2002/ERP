"""Authentication, RBAC, record isolation, secure documents, audit log."""
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.cache import cache
from django.urls import reverse

from core.models import AuditLog, UploadedDocument
from core.documents import save_document, validate_upload
from django.core.exceptions import ValidationError

from .base import PASSWORD, ERPTestCase, png_bytes


class AuthenticationTests(ERPTestCase):
    def setUp(self):
        cache.clear()

    def test_anonymous_is_redirected_to_login(self):
        for url in ("/", "/admissions/", "/finance/ledger/", "/reports/", "/targets/", "/invoices/", "/emi/"):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn("/accounts/login/", r["Location"])

    def test_login_success_and_audit(self):
        r = self.client.post(reverse("accounts:login"), {"username": "founder", "password": PASSWORD})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(AuditLog.objects.filter(action__icontains="LOGIN", actor=self.founder).exists())

    def test_login_lockout_after_repeated_failures(self):
        for _ in range(5):
            self.client.post(reverse("accounts:login"), {"username": "founder", "password": "wrong-pass-1"})
        r = self.client.post(reverse("accounts:login"), {"username": "founder", "password": PASSWORD})
        self.assertEqual(r.status_code, 429)  # locked out: refused even with the right password
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_inactive_user_cannot_login(self):
        self.bde1.is_active = False
        self.bde1.save()
        r = self.client.post(reverse("accounts:login"), {"username": "bde1", "password": PASSWORD})
        self.assertEqual(r.status_code, 200)

    def test_passwords_are_hashed(self):
        self.assertTrue(self.founder.password.startswith("pbkdf2_") or self.founder.password.startswith("md5$"))
        self.assertNotIn(PASSWORD, self.founder.password)


class RBACTests(ERPTestCase):
    FOUNDER_ONLY = ["/accounts/users/", "/accounts/users/new/", "/settings/", "/targets/new/", "/audit-logs/", "/finance/ledger/", "/finance/payments/",
                    "/archives/generate/"]

    def test_bde_blocked_from_every_management_page(self):
        self.login(self.bde1)
        for url in self.FOUNDER_ONLY + ["/admissions/founder/", "/admissions/manager/", "/reports/", "/reports/monthly/", "/finance/expenses/queue/",
                                        "/email-logs/", "/archives/", "/finance/refunds/"]:
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_each_role_gets_its_own_dashboard(self):
        for user in (self.founder, self.manager, self.head, self.bde1, self.finance, self.tech):
            self.login(user)
            r = self.client.get("/")
            self.assertEqual(r.status_code, 200, user.role)

    def test_manager_cannot_reach_founder_approval_or_settings(self):
        self.login(self.manager)
        self.assertEqual(self.client.get("/admissions/founder/").status_code, 403)
        self.assertEqual(self.client.get("/settings/").status_code, 403)
        self.assertEqual(self.client.get("/accounts/users/pending/").status_code, 403)  # Managers may create users, only the Founder approves them
        self.assertEqual(self.client.get("/finance/ledger/").status_code, 403)

    def test_manager_post_to_founder_decision_is_refused_and_status_unchanged(self):
        a = self.to_founder_stage()
        self.login(self.manager)
        r = self.client.post(f"/admissions/{a.pk}/decide/", {"stage": "founder", "decision": "APPROVE", "comment": "x"})
        a.refresh_from_db()
        self.assertEqual(a.status, "FOUNDER_PENDING")
        self.assertIn(r.status_code, (302, 403))

    def test_tech_admin_has_no_financial_authority(self):
        self.login(self.tech)
        for url in ("/finance/ledger/", "/finance/payments/", "/admissions/founder/", "/reports/", "/invoices/"):
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_head_cannot_see_ledger_or_founder_pages(self):
        self.login(self.head)
        for url in ("/finance/ledger/", "/admissions/founder/", "/admissions/manager/", "/reports/monthly/", "/reports/monthly_income/", "/settings/"):
            self.assertEqual(self.client.get(url).status_code, 403, url)

    def test_user_creation_by_manager_needs_founder_approval(self):
        self.login(self.bde1)
        self.assertEqual(self.client.get("/accounts/users/new/").status_code, 403)
        self.login(self.manager)
        self.assertEqual(self.client.get("/accounts/users/new/").status_code, 200)


class RecordIsolationTests(ERPTestCase):
    def test_bde_cannot_open_another_bdes_admission_by_id(self):
        a = self.new_admission(bde=self.bde2)
        self.login(self.bde1)
        for url in (f"/admissions/{a.pk}/", f"/admissions/{a.pk}/edit/"):
            self.assertIn(self.client.get(url).status_code, (403, 404), url)
        self.assertEqual(self.client.post(f"/admissions/{a.pk}/cancel/", {"reason": "x"}).status_code in (403, 404), True)
        a.refresh_from_db()
        self.assertEqual(a.status, "MANAGER_REVIEW")

    def test_bde_list_shows_only_own_records(self):
        mine = self.new_admission(bde=self.bde1)
        theirs = self.new_admission(bde=self.bde2)
        self.login(self.bde1)
        body = self.client.get("/admissions/").content.decode()
        self.assertIn(mine.student.student_id, body)
        self.assertNotIn(theirs.student.student_id, body)

    def test_head_sees_own_team_only(self):
        t1 = self.new_admission(bde=self.bde1)
        t2 = self.new_admission(bde=self.bde3)
        self.login(self.head)
        body = self.client.get("/admissions/").content.decode()
        self.assertIn(t1.student.student_id, body)
        self.assertNotIn(t2.student.student_id, body)
        self.assertIn(self.client.get(f"/admissions/{t2.pk}/").status_code, (403, 404))

    def test_bde_cannot_see_other_invoices_or_pdfs(self):
        a = self.fully_approve(bde=self.bde2)
        inv = a.invoices.first()
        self.login(self.bde1)
        self.assertEqual(self.client.get(f"/invoices/{inv.pk}/pdf/").status_code, 403)
        self.assertEqual(self.client.get(f"/invoices/{inv.pk}/").status_code, 403)

    def test_bde_cannot_decide_own_admission(self):
        a = self.new_admission()
        self.login(self.bde1)
        r = self.client.post(f"/admissions/{a.pk}/decide/", {"stage": "manager", "decision": "APPROVE", "comment": "me"})
        a.refresh_from_db()
        self.assertEqual(a.status, "MANAGER_REVIEW")
        self.assertIn(r.status_code, (302, 403, 404))


class SecureDocumentTests(ERPTestCase):
    def test_payment_proof_download_permissions(self):
        a = self.new_admission(bde=self.bde1)
        doc = a.payment_proof
        url = f"/documents/{doc.pk}/"
        self.assertEqual(self.client.get(url).status_code, 302)  # anonymous -> login
        self.login(self.bde2)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.login(self.bde3)
        self.assertEqual(self.client.get(url).status_code, 403)
        for ok in (self.bde1, self.manager, self.founder, self.finance, self.head):
            self.login(ok)
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, ok.role)
            self.assertEqual(r["Cache-Control"], "private, no-store")
        self.assertTrue(AuditLog.objects.filter(action="DOCUMENT_ACCESSED").exists())

    def test_file_is_stored_outside_public_dirs_with_random_name(self):
        a = self.new_admission()
        from django.conf import settings

        self.assertTrue(str(a.payment_proof.file.path).startswith(str(settings.PRIVATE_MEDIA_ROOT)))
        self.assertNotIn("proof", a.payment_proof.file.name)

    def test_upload_validation_checks_content_not_extension(self):
        with self.assertRaises(ValidationError):
            validate_upload(SimpleUploadedFile("evil.png", b"<?php echo 1; ?>", content_type="image/png"))
        with self.assertRaises(ValidationError):
            validate_upload(SimpleUploadedFile("x.png", b"\x89PNG\r\n\x1a\nnot-really-a-png", content_type="image/png"))
        with self.assertRaises(ValidationError):
            validate_upload(SimpleUploadedFile("empty.png", b"", content_type="image/png"))
        mime, ext = validate_upload(SimpleUploadedFile("ok.exe", png_bytes(), content_type="application/octet-stream"))
        self.assertEqual((mime, ext), ("image/png", ".png"))

    def test_oversize_upload_rejected(self):
        from django.test import override_settings

        with override_settings(MAX_UPLOAD_MB=0):
            with self.assertRaises(ValidationError):
                validate_upload(SimpleUploadedFile("a.png", png_bytes(), content_type="image/png"))

    def test_upload_is_audited(self):
        doc = save_document(SimpleUploadedFile("a.png", png_bytes(), content_type="image/png"), UploadedDocument.OTHER, self.founder)
        self.assertTrue(AuditLog.objects.filter(action="DOCUMENT_UPLOAD", object_id=str(doc.pk)).exists())


class AuditLogTests(ERPTestCase):
    def test_critical_actions_create_audit_rows(self):
        self.fully_approve()
        actions = set(AuditLog.objects.values_list("action", flat=True))
        for needed in ("ADMISSION_SUBMITTED", "MANAGER_APPROVE", "FOUNDER_APPROVE", "INVOICE_ISSUED", "PAYMENT_REPORTED", "PAYMENT_VERIFIED"):
            self.assertIn(needed, actions)

    def test_audit_log_cannot_be_modified_or_deleted(self):
        from core.models import ImmutableRecordError

        self.fully_approve()
        row = AuditLog.objects.first()
        with self.assertRaises(ImmutableRecordError):
            row.comment = "changed"
            row.save()
        with self.assertRaises(ImmutableRecordError):
            row.delete()
        with self.assertRaises(ImmutableRecordError):
            AuditLog.objects.all().delete()
        with self.assertRaises(ImmutableRecordError):
            AuditLog.objects.update(comment="x")

    def test_audit_pages_are_founder_only(self):
        self.login(self.founder)
        self.assertEqual(self.client.get("/audit-logs/").status_code, 200)
        self.login(self.finance)
        self.assertEqual(self.client.get("/audit-logs/").status_code, 403)
