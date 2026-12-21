"""Round 7: Sick/Casual leave choice and sick-leave rules, lead-role task allocation, email delivery behaviour."""
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from django.core import mail

from accounts.models import User
from core import roles as R
from core.models import EmailLog
from core.tasks import retry_failed_emails
from core.utils import today
from hr import services, workflow
from hr.forms import RequestForm
from hr.models import HRSettings, Request
from taskboard import services as task_services
from taskboard.models import Task

from .base import PASSWORD, ERPTestCase

MON, TUE, WED, THU, FRI, SAT, SUN = range(7)


def next_weekday(weekday, after_days=3, after=None):
    d = (after or today()) + timedelta(days=after_days)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d


def first_weekday_of_month(weekday, months_ahead):
    y, m = today().year, today().month + months_ahead
    y, m = y + (m - 1) // 12, (m - 1) % 12 + 1
    d = date(y, m, 1)
    while d.weekday() != weekday:
        d += timedelta(days=1)
    return d


class LeaveBase(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        mk = lambda u, role, **kw: User.objects.create_user(u, f"{u}@example.com", PASSWORD, role=role, first_name=u.title(), **kw)  # noqa: E731
        cls.hr = mk("hruser", R.HR)
        cls.lead = mk("leaduser", R.TEAM_LEAD)
        cls.emp = mk("empuser", R.EMPLOYEE, reports_to=cls.lead)
        HRSettings.load()

    def form(self, kind=Request.LEAVE, **data):
        base = {"from_date": str(data.get("on")), "to_date": str(data.get("on")), "day_part": data.get("part", "FULL"), "reason": "Not well"}
        if "leave_type" in data:
            base["leave_type"] = data["leave_type"]
        return RequestForm(base, user=data.get("user", self.emp), kind=kind)

    def apply(self, on, leave_type="SICK", user=None, part="FULL"):
        f = self.form(on=on, leave_type=leave_type, user=user or self.emp, part=part)
        self.assertTrue(f.is_valid(), f.errors)
        req = f.save()
        with self.captureOnCommitCallbacks(execute=True):
            workflow.submit(req, req.user)
        return req


class LeaveTypeChoiceTests(LeaveBase):
    def test_form_page_shows_required_sick_and_casual_radio_buttons(self):
        self.login(self.emp)
        r = self.client.get("/hr/requests/new/LEAVE/")
        self.assertContains(r, 'type="radio"')
        self.assertContains(r, "Sick leave")
        self.assertContains(r, "Casual leave")
        self.assertNotContains(r, "checked")  # nothing is pre-selected: the employee must choose

    def test_leave_cannot_be_submitted_without_choosing_a_type(self):
        f = self.form(on=next_weekday(WED))
        self.assertFalse(f.is_valid())
        self.assertIn("Choose Sick leave or Casual leave", str(f.errors["leave_type"]))
        self.login(self.emp)
        r = self.client.post("/hr/requests/new/LEAVE/", {"from_date": str(next_weekday(WED)), "to_date": str(next_weekday(WED)), "day_part": "FULL", "reason": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Request.objects.filter(user=self.emp).exists())

    def test_an_invalid_type_is_refused(self):
        self.assertFalse(self.form(on=next_weekday(WED), leave_type="HOLIDAY").is_valid())

    def test_other_request_kinds_have_no_leave_type(self):
        for kind in (Request.COMP_LEAVE, Request.PERMISSION, Request.WFH, Request.REGULARIZE):
            self.assertNotIn("leave_type", RequestForm(user=self.emp, kind=kind).fields, kind)

    def test_casual_leave_is_allowed_on_any_day_and_saved_with_its_type(self):
        for wd in (MON, FRI, SAT):
            req = self.apply(next_weekday(wd, 3 + 14 * wd), "CASUAL")
            self.assertEqual((req.leave_type, req.type_label), ("CASUAL", "Casual leave"))

    def test_type_is_shown_in_list_detail_and_emails(self):
        req = self.apply(next_weekday(WED), "SICK")
        self.login(self.emp)
        self.assertContains(self.client.get("/hr/requests/"), "Sick leave")
        self.assertContains(self.client.get(f"/hr/requests/{req.pk}/"), "Sick leave request")
        subjects = list(EmailLog.objects.filter(email_type="HR_REQUEST").values_list("subject", flat=True))
        self.assertTrue(any("Approval needed: Sick leave from" in s for s in subjects), subjects)
        self.assertContains(self.client.get("/hr/requests/?leave_type=SICK"), "Sick leave")
        self.assertNotContains(self.client.get("/hr/requests/?leave_type=CASUAL"), "Sick leave</a>")


class SickLeaveRuleTests(LeaveBase):
    def test_sick_leave_is_refused_on_monday_friday_and_saturday(self):
        for wd, name in ((MON, "Monday"), (FRI, "Friday"), (SAT, "Saturday")):
            f = self.form(on=next_weekday(wd), leave_type="SICK")
            self.assertFalse(f.is_valid(), name)
            self.assertIn("Monday, Friday, Saturday", str(f.errors["from_date"]))

    def test_sick_leave_is_allowed_on_tuesday_wednesday_thursday(self):
        for wd in (TUE, WED, THU):
            self.assertTrue(self.form(on=next_weekday(wd), leave_type="SICK", user=self.hr).is_valid(), wd)

    def test_a_range_that_touches_a_blocked_day_is_refused(self):
        thu = next_weekday(THU)
        f = RequestForm({"leave_type": "SICK", "from_date": str(thu), "to_date": str(thu + timedelta(days=2)), "day_part": "FULL", "reason": "x"}, user=self.emp, kind=Request.LEAVE)
        self.assertFalse(f.is_valid())  # Thu -> Sat includes Friday and Saturday

    def test_only_one_sick_leave_per_month(self):
        tue = first_weekday_of_month(TUE, 1)
        self.apply(tue, "SICK")
        again = self.form(on=tue + timedelta(days=1), leave_type="SICK")  # Wednesday of the same month
        self.assertFalse(again.is_valid())
        self.assertIn("Only 1 sick leave per month", str(again.errors["from_date"]))

    def test_sick_leave_in_another_month_is_allowed(self):
        self.apply(first_weekday_of_month(TUE, 1), "SICK")
        self.assertTrue(self.form(on=first_weekday_of_month(WED, 2), leave_type="SICK").is_valid())

    def test_casual_leave_does_not_use_up_the_sick_leave(self):
        tue = first_weekday_of_month(TUE, 1)
        self.apply(tue, "CASUAL")
        self.assertTrue(self.form(on=tue + timedelta(days=1), leave_type="SICK").is_valid())

    def test_another_persons_sick_leave_does_not_count(self):
        tue = first_weekday_of_month(TUE, 1)
        self.apply(tue, "SICK", user=self.lead)
        self.assertTrue(self.form(on=tue, leave_type="SICK").is_valid())

    def test_cancelled_or_rejected_sick_leave_frees_the_month(self):
        tue = first_weekday_of_month(TUE, 1)
        req = self.apply(tue, "SICK")
        self.assertFalse(self.form(on=tue + timedelta(days=1), leave_type="SICK").is_valid())
        workflow.cancel(req.pk, self.emp)
        self.assertTrue(self.form(on=tue + timedelta(days=1), leave_type="SICK").is_valid())
        req2 = self.apply(tue + timedelta(days=1), "SICK")
        req2.status = Request.REJECTED
        req2.save()
        self.assertTrue(self.form(on=tue + timedelta(days=2), leave_type="SICK").is_valid())

    def test_sick_leave_is_limited_to_one_day(self):
        tue = first_weekday_of_month(TUE, 1)
        f = RequestForm({"leave_type": "SICK", "from_date": str(tue), "to_date": str(tue + timedelta(days=1)), "day_part": "FULL", "reason": "x"}, user=self.emp, kind=Request.LEAVE)
        self.assertFalse(f.is_valid())
        self.assertIn("1 day per month", str(f.errors["from_date"]))

    def test_two_half_days_add_up_to_the_one_day_allowed(self):
        tue = first_weekday_of_month(TUE, 1)
        self.apply(tue, "SICK", part="FIRST_HALF")
        self.apply(tue + timedelta(days=1), "SICK", part="FIRST_HALF")
        self.assertFalse(self.form(on=tue + timedelta(days=2), leave_type="SICK", part="FIRST_HALF").is_valid())

    def test_the_same_rules_apply_over_http(self):
        self.login(self.emp)
        mon = next_weekday(MON)
        r = self.client.post("/hr/requests/new/LEAVE/", {"leave_type": "SICK", "from_date": str(mon), "to_date": str(mon), "day_part": "FULL", "reason": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Sick leave cannot be taken on")
        self.assertFalse(Request.objects.filter(user=self.emp).exists())


class AttendanceShowsLeaveTypeTests(LeaveBase):
    def past_leave(self, on, leave_type):
        """An already-approved leave in the past (the form itself refuses requests older than 30 days)."""
        return Request.objects.create(user=self.emp, kind=Request.LEAVE, leave_type=leave_type, from_date=on, to_date=on, days=Decimal("1"), reason="past", status=Request.APPROVED)

    def test_month_grid_marks_sick_and_casual_leave_differently_and_counts_them(self):
        tue = first_weekday_of_month(TUE, -1)  # last month: leave already in the past
        self.past_leave(tue, "SICK")
        self.past_leave(tue + timedelta(days=1), "CASUAL")
        data = services.month_grid(self.emp, tue.year, tue.month)
        codes = {d["date"]: d["code"] for d in data["days"]}
        self.assertEqual((codes[tue], codes[tue + timedelta(days=1)]), ("SL", "L"))
        s = data["summary"]
        self.assertEqual((s["leave"], s["sick_leave"]), (Decimal("2"), Decimal("1")))
        self.assertEqual(services.CODE_LABELS["SL"], "Sick leave")

    def test_pages_and_exports_work_for_hr(self):
        tue = first_weekday_of_month(TUE, -1)
        self.past_leave(tue, "SICK")
        self.login(self.hr)
        month = f"{tue:%Y-%m}"
        page = self.client.get(f"/hr/attendance/?month={month}")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Sick leave")
        csv = self.client.get(f"/hr/attendance/?month={month}&export=csv").content.decode()
        self.assertIn("Sick leave,Casual leave", csv.splitlines()[0])
        self.assertEqual(self.client.get(f"/hr/employees/{self.emp.pk}/attendance/?month={month}").status_code, 200)

    def test_team_report_breaks_out_sick_days(self):
        from hr import teamreport

        tue = first_weekday_of_month(TUE, -1)
        self.past_leave(tue, "SICK")
        start, end = tue.replace(day=1), tue.replace(day=28)
        row = teamreport.build([self.emp], start, end)[0]
        self.assertEqual((row["leave"], row["sick"]), (Decimal("1"), Decimal("1")))

    def test_old_leave_without_a_type_counts_as_casual(self):
        tue = first_weekday_of_month(TUE, -1)
        Request.objects.create(user=self.emp, kind=Request.LEAVE, from_date=tue, to_date=tue, days=Decimal("1"), reason="old", status=Request.APPROVED)
        data = services.month_grid(self.emp, tue.year, tue.month)
        self.assertEqual({d["date"]: d["code"] for d in data["days"]}[tue], "L")
        self.assertEqual(data["summary"]["sick_leave"], 0)


class LeadTaskAllocationTests(ERPTestCase):
    PAIRS = {R.TEAM_LEAD: R.DME, R.TECH_LEAD: R.DEVELOPER, R.TECH_TEAM_LEAD: R.DEVELOPER, R.TEST_LEAD: R.TESTER, R.TRAINER_LEAD: R.TRAINER,
             R.BDE_HEAD: R.BDE, R.MARKETING_LEAD: R.DME}

    def test_every_lead_role_can_allocate_to_their_line_even_with_nobody_reporting_to_them(self):
        self.assertEqual(set(self.PAIRS), set(R.TEAM_LEAD_ROLES))
        for i, (lead_role, member_role) in enumerate(self.PAIRS.items()):
            lead = User.objects.create_user(f"lead{i}", f"lead{i}@example.com", PASSWORD, role=lead_role)
            member = User.objects.create_user(f"mem{i}", f"mem{i}@example.com", PASSWORD, role=member_role)
            outsider = User.objects.create_user(f"out{i}", f"out{i}@example.com", PASSWORD, role=R.FINANCE)
            ids = set(task_services.assignable_users(lead).values_list("pk", flat=True))
            self.assertIn(member.pk, ids, lead_role)
            self.assertNotIn(outsider.pk, ids, lead_role)
            self.assertNotIn(lead.pk, ids)
            self.login(lead)
            self.assertEqual(self.client.get("/tasks/new/").status_code, 200, lead_role)
            r = self.client.post("/tasks/new/", {"title": f"Task {i}", "description": "<p>do it</p>", "assigned_to": str(member.pk), "priority": "MEDIUM"})
            self.assertEqual(r.status_code, 302, (lead_role, getattr(r, "context", None) and r.context["form"].errors))
            self.assertTrue(Task.objects.filter(title=f"Task {i}", assigned_by=lead, assigned_to=member).exists())

    def test_leads_also_get_their_reports_and_cannot_allocate_to_anyone_else(self):
        lead = User.objects.create_user("tl", "tl@example.com", PASSWORD, role=R.TEST_LEAD)
        report = User.objects.create_user("rep", "rep@example.com", PASSWORD, role=R.HR, reports_to=lead)
        other = User.objects.create_user("oth", "oth@example.com", PASSWORD, role=R.HR)
        ids = set(task_services.assignable_users(lead).values_list("pk", flat=True))
        self.assertIn(report.pk, ids)
        self.assertNotIn(other.pk, ids)
        self.login(lead)
        r = self.client.post("/tasks/new/", {"title": "No", "assigned_to": str(other.pk), "priority": "MEDIUM"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Task.objects.filter(title="No").exists())

    def test_non_lead_without_reports_still_cannot_allocate(self):
        u = User.objects.create_user("plain", "plain@example.com", PASSWORD, role=R.DEVELOPER)
        self.login(u)
        self.assertEqual(self.client.get("/tasks/new/").status_code, 403)


class EmailDeliveryTests(ERPTestCase):
    def queue(self):
        from core.emailing import queue_email

        with self.captureOnCommitCallbacks(execute=False):
            return queue_email(to="someone@example.com", subject="Check", heading="Check", lines=["hi"], email_type="TEST")

    def test_failed_send_is_logged_then_retried_successfully(self):
        from core.emailing import deliver_email

        entry = self.queue()
        with mock.patch("django.core.mail.message.EmailMultiAlternatives.send", side_effect=OSError("SMTP unreachable")):
            self.assertFalse(deliver_email(entry.pk))
        entry.refresh_from_db()
        self.assertEqual((entry.status, entry.attempt_count), (EmailLog.FAILED, 1))
        self.assertIn("SMTP unreachable", entry.error_details)
        self.assertEqual(retry_failed_emails(), 1)
        entry.refresh_from_db()
        self.assertEqual((entry.status, entry.attempt_count), (EmailLog.SENT, 2))
        self.assertEqual(len(mail.outbox), 1)

    def test_a_sent_email_is_never_sent_twice(self):
        from core.emailing import deliver_email

        entry = self.queue()
        self.assertTrue(deliver_email(entry.pk))
        self.assertFalse(deliver_email(entry.pk))
        self.assertEqual(len(mail.outbox), 1)

    def test_smtp_settings_have_a_timeout_and_never_enable_tls_and_ssl_together(self):
        from django.conf import settings

        self.assertGreater(settings.EMAIL_TIMEOUT, 0)
        self.assertFalse(settings.EMAIL_USE_TLS and settings.EMAIL_USE_SSL)

    def test_email_test_page_sends_a_message(self):
        self.login(self.founder)
        self.assertEqual(self.client.get("/email-test/").status_code, 405)  # POST only
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post("/email-test/", {"to": "check@example.com"})
        self.assertTrue(EmailLog.objects.filter(email_type="TEST", recipient="check@example.com").exists())
