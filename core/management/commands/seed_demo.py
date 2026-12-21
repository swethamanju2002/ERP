"""Create demo users, courses, categories, targets and (optionally) sample admissions for development.

NEVER run against a production database: it creates accounts with a shared demo password.
"""
import io
import secrets
from datetime import timedelta

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from accounts.models import Team, User
from admissions.models import Admission, Course
from core import roles as R
from core.models import OrganizationSettings
from core.utils import add_months, month_bounds, today
from finance.models import ExpenseCategory
from targets.models import Target

USERS = [
    ("founder", "Senthil", "Pandi", R.FOUNDER, "founder@example.com"),
    ("manager", "Meena", "Manager", R.MANAGER, "manager@example.com"),
    ("bdehead", "Hari", "Head", R.BDE_HEAD, "bdehead@example.com"),
    ("bde1", "Akash", "A", R.BDE, "bde1@example.com"),
    ("bde2", "Sathish", "V", R.BDE, "bde2@example.com"),
    ("finance", "Fiona", "Finance", R.FINANCE, "finance@example.com"),
    ("techadmin", "Tara", "Tech", R.TECH_ADMIN, "tech@example.com"),
    ("hr", "Hema", "HR", R.HR, "hr@example.com"),
    ("trainer", "Tarun", "Trainer", R.TRAINER, "trainer@example.com"),
    ("emp1", "Esha", "Employee", R.EMPLOYEE, "emp1@example.com"),
    ("techlead", "Tina", "TechLead", R.TECH_LEAD, "techlead@example.com"),
    ("dev1", "Dev", "Developer", R.DEVELOPER, "dev1@example.com"),
    ("intern1", "Ira", "Intern", R.INTERN, "intern1@example.com"),
    ("testlead", "Tess", "TestLead", R.TEST_LEAD, "testlead@example.com"),
    ("tester1", "Tom", "Tester", R.TESTER, "tester1@example.com"),
    ("trainerlead", "Tara", "TrainerLead", R.TRAINER_LEAD, "trainerlead@example.com"),
    ("officeadmin", "Olga", "Office", R.OFFICE_ADMIN, "office@example.com"),
    ("mktlead", "Mala", "MarketingLead", R.MARKETING_LEAD, "mktlead@example.com"),
    ("teamlead", "Tej", "TeamLead", R.TEAM_LEAD, "teamlead@example.com"),
    ("dme1", "Divya", "DME", R.DME, "dme1@example.com"),
    ("mktintern", "Ishaan", "MktIntern", R.MKT_INTERN, "mktintern@example.com"),
]
REPORTS_TO = {"mktlead": "manager", "teamlead": "mktlead", "dme1": "teamlead", "mktintern": "teamlead", "manager": "founder", "bdehead": "manager", "hr": "manager", "finance": "manager", "techadmin": "manager", "trainer": "trainerlead", "emp1": "manager", "techlead": "manager", "dev1": "techlead", "intern1": "bdehead", "testlead": "manager", "tester1": "testlead",
              "trainerlead": "manager", "officeadmin": "hr",
              "bde1": "bdehead", "bde2": "bdehead"}
SYLLABUS = ["Python basics & setup", "Control flow and functions", "OOP in Python", "Django models & ORM", "Django views & templates", "REST APIs", "Deployment"]
COURSES = [("Python Full Stack", "Development", 45000, 120), ("Data Analytics", "Data", 30000, 90), ("Software Testing", "QA", 20000, 60), ("Web Design Basics", "Design", 12000, 45)]
CATEGORIES = [("Rent", 20000), ("Salary", 150000), ("Internet", 3000), ("Electricity", 5000), ("Marketing", 15000), ("Software Subscriptions", 8000),
              ("Training Materials", 6000), ("Travel", 4000), ("Office Supplies", 3000), ("Maintenance", 4000), ("Other", None)]


def tiny_png():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (240, 120), (27, 158, 90)).save(buf, "PNG")
    return buf.getvalue()


class Command(BaseCommand):
    help = "Seed demo data for development (users, courses, expense categories, targets, optional sample admissions)."

    def add_arguments(self, parser):
        parser.add_argument("--password", help="Password for all demo users (default: a random one is generated and printed)")
        parser.add_argument("--with-sample-admissions", action="store_true", help="Also create sample admissions in different workflow stages")
        parser.add_argument("--allow-non-debug", action="store_true", help="Required if DEBUG is off (refuses by default)")

    @transaction.atomic
    def handle(self, *args, **opts):
        from django.conf import settings

        if not settings.DEBUG and not opts["allow_non_debug"]:
            raise CommandError("Refusing to seed demo data with DEBUG off. Use --allow-non-debug only on a throw-away database.")
        password = opts["password"] or secrets.token_urlsafe(10) + "aA1!"
        org = OrganizationSettings.load()
        users = {}
        for username, first, last, role, email in USERS:
            u, created = User.objects.get_or_create(username=username, defaults={"first_name": first, "last_name": last, "role": role, "email": email})
            if created:
                u.set_password(password)
                u.save()
            users[username] = u
        team, _ = Team.objects.get_or_create(name="Team Alpha", defaults={"head": users["bdehead"]})
        team.head = users["bdehead"]
        team.save()
        for k in ("bdehead", "bde1", "bde2"):
            users[k].team = team
            users[k].save()
        for name, cat, fee, days in COURSES:
            Course.objects.get_or_create(name=name, defaults={"category": cat, "standard_fee": fee, "duration_days": days})
        for name, budget in CATEGORIES:
            ExpenseCategory.objects.get_or_create(name=name, defaults={"monthly_budget": budget})
        s, e = month_bounds(today())
        for kwargs in (
            dict(scope=Target.ORG, metric=Target.REVENUE, target_value=200000),
            dict(scope=Target.TEAM, team=team, metric=Target.REVENUE, target_value=120000),
            dict(scope=Target.TEAM, team=team, metric=Target.ADMISSIONS, target_value=10),
            dict(scope=Target.BDE, bde=users["bde1"], metric=Target.REVENUE, target_value=60000),
            dict(scope=Target.BDE, bde=users["bde2"], metric=Target.REVENUE, target_value=60000),
        ):
            Target.objects.get_or_create(period_type=Target.MONTH, period_start=s, defaults={"period_end": e, "created_by": users["founder"]}, **kwargs)
        self.stdout.write(self.style.SUCCESS(f"Users, courses, categories and targets ready. org='{org.org_name}'"))
        self._seed_hr(users, password)
        if opts["with_sample_admissions"]:
            self._sample_admissions(users)
        self.stdout.write("\nDemo logins (username / role):")
        for username, *_rest, role, _email in USERS:
            self.stdout.write(f"  {username:10s} {role}")
        if any(u.last_login is None for u in users.values()):
            self.stdout.write(self.style.WARNING(f"\nPassword for newly created demo users: {password}"))
        self.stdout.write(self.style.WARNING("Demo accounts are for development only - never use them in production."))

    def _seed_hr(self, users, password):
        from decimal import Decimal

        from hr.models import Holiday, HRSettings, SalaryStructure
        from learning.models import Batch, SyllabusTopic

        HRSettings.load()
        for child, boss in REPORTS_TO.items():
            if users[child].reports_to_id != users[boss].pk:
                users[child].reports_to = users[boss]
                users[child].save()
        for name, d in (("Demo Festival Day", today().replace(day=1) + timedelta(days=27)),):
            Holiday.objects.get_or_create(date=d, defaults={"name": name})
        for key, gross in (("manager", 60000), ("hr", 35000), ("bdehead", 40000), ("bde1", 25000), ("bde2", 25000), ("finance", 30000), ("trainer", 38000), ("emp1", 22000)):
            g = Decimal(gross)
            SalaryStructure.objects.get_or_create(user=users[key], defaults={"basic": g * Decimal("0.5"), "hra": g * Decimal("0.2"), "allowances": g * Decimal("0.3"),
                                                                           "pf_deduction": (g * Decimal("0.5") * Decimal("0.12")).quantize(Decimal("0.01")), "updated_by": users["hr"]})
        py = Course.objects.get(name="Python Full Stack")
        for i, title in enumerate(SYLLABUS, 1):
            SyllabusTopic.objects.get_or_create(course=py, title=title, defaults={"order": i})
        Batch.objects.get_or_create(name="Python Weekday Batch", course=py, defaults={"trainer": users["trainer"], "timing": "Mon-Fri 6:00-8:00 PM"})
        self._seed_leads(users)
        self.stdout.write(self.style.SUCCESS("HR demo data ready (reporting lines, salaries, a holiday, a batch with syllabus)."))

    def _seed_leads(self, users):
        from leads.models import Lead, LeadActivity

        if Lead.objects.exists():
            return
        py = Course.objects.filter(name="Python Full Stack").first()
        rows = [(Lead.TRAINING, "Asha K", "9876500101", "bde1", dict(course=py, college="ABC College", qualification="B.E CSE", year_of_study="Final year")),
                (Lead.TRAINING, "Bala S", "9876500102", "bde1", dict(course=py, college="XYZ Arts College", qualification="B.Sc")),
                (Lead.TRAINING, "Charu M", "9876500103", "intern1", dict(course=py, qualification="MCA")),
                (Lead.SERVICES, "Ravi Kumar", "9876500201", "bde2", dict(company="Acme Retail Pvt Ltd", designation="Operations Head", service_type="WEB", requirement="Online ordering website")),
                (Lead.SERVICES, "Meena R", "9876500202", "bde2", dict(company="Sun Textiles", designation="Owner", service_type="SOFTWARE", requirement="Billing + stock software")),
                (Lead.SERVICES, "Nikhil P", "9876500203", None, dict(company="Green Clinic", service_type="MOBILE"))]
        for line, name, phone, owner_key, extra in rows:
            owner = users.get(owner_key) if owner_key else None
            lead = Lead.objects.create(line=line, name=name, phone=phone, owner=owner, team_lead=users["bdehead"] if owner else None, assigned_by=users["manager"] if owner else None,
                                       created_by=users["manager"], next_follow_up=today() + timedelta(days=1 if owner else 0) if owner else None, **extra)
            LeadActivity.objects.create(lead=lead, user=users["manager"], kind=LeadActivity.SYSTEM, summary="Demo lead created")

    def _sample_admissions(self, users):
        from admissions import services
        from admissions.forms import AdmissionForm
        from django.http import QueryDict

        if Admission.objects.exists():
            self.stdout.write("Admissions already exist - skipping samples.")
            return
        png = tiny_png()
        py = Course.objects.get(name="Python Full Stack")
        da = Course.objects.get(name="Data Analytics")
        samples = [
            ("Ravi Kumar", "ravi.demo@example.com", "9876543210", py, 0, 15000, "UPI", "DEMO-UPI-1001", True, "approved", users["bde1"]),
            ("Divya S", "divya.demo@example.com", "9876543211", da, 2000, 10000, "BANK_TRANSFER", "DEMO-NEFT-2002", False, "founder_pending", users["bde1"]),
            ("Karthik M", "karthik.demo@example.com", "9876543212", py, 0, 5000, "CASH", "", False, "manager_review", users["bde2"]),
        ]
        for name, email, mobile, course, disc, init, method, ref, emi, stage, bde in samples:
            data = QueryDict(mutable=True)
            data.update({"full_name": name, "email": email, "mobile": mobile, "course": str(course.pk), "admission_date": str(today()), "discount_amount": str(disc),
                         "initial_amount": str(init), "payment_method": method, "payment_reference": ref, "payment_date": str(today()), "action": "submit"})
            if emi:
                data.update({"emi_applicable": "on", "emi_installments": "3", "emi_frequency": "MONTHLY", "emi_first_due": str(add_months(today(), 1))})
            files = {"payment_proof": SimpleUploadedFile("proof.png", png, content_type="image/png")}
            form = AdmissionForm(data, files, user=bde)
            if not form.is_valid():
                raise CommandError(f"Sample admission invalid: {form.errors.as_json()}")
            adm = form.save()
            services.submit_admission(adm.pk, bde)
            if stage in ("approved", "founder_pending"):
                services.manager_decision(adm.pk, users["manager"], "APPROVE", "Looks good - demo data")
            if stage == "approved":
                services.founder_decision(adm.pk, users["founder"], "APPROVE", "Approved - demo data", confirm_received=True)
        self.stdout.write(self.style.SUCCESS("Sample admissions created (approved / founder pending / manager review)."))
        self._seed_student_login(users)

    def _seed_student_login(self, users):
        from admissions.models import Student
        from learning.models import Batch, BatchStudent

        st = Student.objects.filter(email="ravi.demo@example.com").first()
        if st is None or st.user_id:
            return
        u = User.objects.create_user("student1", st.email, secrets.token_urlsafe(12) + "aA1!", role=R.STUDENT, first_name="Ravi", last_name="Kumar", track_attendance=False)
        st.user = u
        st.save(update_fields=["user"])
        BatchStudent.objects.get_or_create(batch=Batch.objects.get(name="Python Weekday Batch"), student=st)
        self.stdout.write(self.style.WARNING("Student login 'student1' created; reset its password from Users & Roles to try the student portal."))
