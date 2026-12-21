"""Shared fixtures for the test-suite."""
import io
import itertools
from datetime import timedelta
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.http import QueryDict
from django.test import TestCase

from accounts.models import Team, User
from admissions import services as adm_services
from admissions.forms import AdmissionForm
from admissions.models import Course
from core import roles as R
from core.models import EmailLog, OrganizationSettings
from core.utils import add_months, today

PASSWORD = "Test#Pass12345"


def png_bytes():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (60, 40), (10, 120, 60)).save(buf, "PNG")
    return buf.getvalue()


_COUNTER = itertools.count(1)


class ERPTestCase(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.org = OrganizationSettings.load()
        mk = lambda u, role, **kw: User.objects.create_user(u, f"{u}@example.com", PASSWORD, role=role, first_name=u.title(), **kw)  # noqa: E731
        cls.founder = mk("founder", R.FOUNDER)
        cls.manager = mk("manager", R.MANAGER)
        cls.head = mk("head", R.BDE_HEAD)
        cls.finance = mk("finance", R.FINANCE)
        cls.tech = mk("tech", R.TECH_ADMIN)
        cls.team = Team.objects.create(name="Alpha", head=cls.head)
        cls.other_team = Team.objects.create(name="Beta")
        cls.head.team = cls.team
        cls.head.save()
        cls.bde1 = mk("bde1", R.BDE, team=cls.team)
        cls.bde2 = mk("bde2", R.BDE, team=cls.team)
        cls.bde3 = mk("bde3", R.BDE, team=cls.other_team)
        cls.course = Course.objects.create(name="Python Full Stack", category="Dev", standard_fee=Decimal("45000"))

    # ---------------------------------------------------------------- helpers
    def login(self, user):
        self.client.logout()
        assert self.client.login(username=user.username, password=PASSWORD)

    def new_admission(self, bde=None, *, initial="15000", discount="0", emi=False, installments=3, method="UPI", submit=True, fee_course=None):
        """Create (and by default submit) an admission through the real form + service."""
        bde = bde or self.bde1
        n = next(_COUNTER)
        course = fee_course or self.course
        data = QueryDict(mutable=True)
        data.update({
            "full_name": f"Student {n}", "email": f"student{n}@example.com", "mobile": f"98765{n:05d}", "course": str(course.pk),
            "admission_date": str(today()), "discount_amount": discount, "initial_amount": initial, "payment_method": method,
            "payment_reference": f"REF-{n}-{bde.pk}" if method != "CASH" else "", "payment_date": str(today()),
            "action": "submit" if submit else "draft",
        })
        if Decimal(discount) > 0:
            data["discount_reason"] = "Early-bird offer agreed with the student"
        if emi:
            data.update({"emi_applicable": "on", "emi_installments": str(installments), "emi_frequency": "MONTHLY",
                         "emi_first_due": str(add_months(today(), 1))})
        files = {"payment_proof": SimpleUploadedFile("proof.png", png_bytes(), content_type="image/png")}
        form = AdmissionForm(data, files, user=bde)
        assert form.is_valid(), form.errors.as_json()
        adm = form.save()
        if submit:
            adm = adm_services.submit_admission(adm.pk, bde)
        return adm

    def to_founder_stage(self, **kw):
        adm = self.new_admission(**kw)
        return adm_services.manager_decision(adm.pk, self.manager, "APPROVE", "ok")

    def fully_approve(self, confirm=True, hooks=True, **kw):
        """hooks=False skips the after-commit callbacks (target evaluation) so a test can control 'today' itself."""
        adm = self.to_founder_stage(**kw)
        with self.captureOnCommitCallbacks(execute=hooks):  # run the after-commit hooks (target evaluation, email dispatch)
            adm_services.founder_decision(adm.pk, self.founder, "APPROVE", "final", confirm_received=confirm)
        adm.refresh_from_db()
        return adm

    def emails_to(self, address, email_type=None):
        qs = EmailLog.objects.filter(recipient__iexact=address)
        return qs.filter(email_type=email_type) if email_type else qs
