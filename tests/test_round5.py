"""Round 5: WFH/on-duty, lunch alerts, availability, team report, validation tests, projects, student leave, absence alerts, meetings, call recordings."""
import io
import zipfile
from datetime import date, datetime, time, timedelta
from decimal import Decimal

from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.utils import timezone

from accounts.models import User
from admissions.models import Student
from core import roles as R
from core.models import EmailLog, Notification
from core.utils import today
from hr import onduty, services, workflow
from hr.models import Attendance, AttendanceSession, Holiday, HRSettings, LunchAlert, OnDutyRequest, Request
from leads.models import Lead
from learning import r5_services as ls
from learning.models import AbsenceAlert, Batch, BatchStudent, ProjectReview, ScoreRevision, StudentAttendance, StudentLeave, StudentProject, ValidationScore, ValidationTest
from meetings import services as ms
from meetings.models import Meeting, MeetingParticipant
from recordings import services as rs
from recordings.models import CallRecording, RecordingArchive, RecordingDeletionLog, RecordingSettings

from .base import PASSWORD, ERPTestCase

mk = lambda u, role, **kw: User.objects.create_user(u, f"{u}@example.com", PASSWORD, role=role, first_name=u.title(), **kw)  # noqa: E731


def weekday_on_or_before(d):
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def mp3_bytes(n=3000):
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + bytes(range(256)) * (n // 256 + 1)


def mp3_upload(name="call.mp3", n=3000):
    return SimpleUploadedFile(name, mp3_bytes(n), content_type="audio/mpeg")


class R5Base(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr = mk("hruser", R.HR)
        cls.lead = mk("lead", R.TEAM_LEAD, reports_to=cls.manager)
        cls.emp = mk("emp", R.EMPLOYEE, reports_to=cls.lead)
        cls.other_emp = mk("emp2", R.EMPLOYEE, reports_to=cls.manager)
        cls.trainer = mk("trainer1", R.TRAINER)
        cls.trainer2 = mk("trainer2", R.TRAINER)
        cls.tlead = mk("trainlead", R.TRAINER_LEAD)
        cls.u1 = mk("asha", R.STUDENT)
        cls.u2 = mk("bala", R.STUDENT)
        cls.s1 = Student.objects.create(full_name="Asha", email="asha@example.com", mobile="9876500011", user=cls.u1)
        cls.s2 = Student.objects.create(full_name="Bala", email="bala@example.com", mobile="9876500012", user=cls.u2)
        cls.batch = Batch.objects.create(name="B1", course=cls.course, trainer=cls.trainer)
        cls.batch2 = Batch.objects.create(name="B2", course=cls.course, trainer=cls.trainer2)
        BatchStudent.objects.create(batch=cls.batch, student=cls.s1)
        BatchStudent.objects.create(batch=cls.batch2, student=cls.s2)
        HRSettings.load()

    def setUp(self):
        cache.clear()


# =============================================================================================== profile + birthday
class ProfileTests(R5Base):
    def payload(self, **kw):
        d = {"username": "newemp", "first_name": "New", "last_name": "Emp", "email": "n@example.com", "role": R.EMPLOYEE, "phone": "9876500099", "date_of_birth": "1998-04-01",
             "designation": "Executive", "joining_date": "2025-01-10", "reports_to": str(self.manager.pk), "password1": "Str0ng#Passw0rd", "password2": "Str0ng#Passw0rd",
             "track_attendance": "on", "work_mode": "WFH", "employment_status": "ACTIVE"}
        d.update(kw)
        return d

    def test_staff_account_requires_hr_basics(self):
        self.login(self.founder)
        for missing in ("phone", "date_of_birth", "designation", "joining_date", "reports_to"):
            r = self.client.post("/accounts/users/new/", self.payload(**{missing: ""}))
            self.assertEqual(r.status_code, 200, missing)
            self.assertFalse(User.objects.filter(username="newemp").exists(), missing)

    def test_create_saves_profile_fields_and_employee_id(self):
        self.login(self.founder)
        r = self.client.post("/accounts/users/new/", self.payload())
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(username="newemp")
        self.assertEqual((u.work_mode, str(u.date_of_birth), u.employment_status), ("WFH", "1998-04-01", "ACTIVE"))
        self.assertTrue(u.employee_code)

    def test_employee_id_is_generated_and_cannot_be_typed(self):
        self.login(self.founder)
        self.client.post("/accounts/users/new/", self.payload(employee_code="E-1"))
        self.client.post("/accounts/users/new/", self.payload(username="second", employee_code="E-1"))
        codes = list(User.objects.filter(username__in=["newemp", "second"]).values_list("employee_code", flat=True))
        self.assertEqual(len(set(codes)), 2)
        self.assertNotIn("E-1", codes)

    def test_birthday_banner_shows_name_only(self):
        self.emp.date_of_birth = today().replace(year=1995)
        self.emp.phone = "9999999999"
        self.emp.save()
        self.login(self.other_emp)
        html = self.client.get("/hr/me/").content.decode()
        self.assertIn("Wish Happy Birthday Today!", html)
        self.assertIn("Emp", html)
        self.assertNotIn("9999999999", html)
        self.assertNotIn("1995", html)

    def test_no_banner_when_nobody_has_a_birthday(self):
        self.login(self.other_emp)
        self.assertNotIn("Happy Birthday", self.client.get("/hr/me/").content.decode())


# =============================================================================================== WFH + on duty
class WorkModeTests(R5Base):
    def fence(self):
        cfg = HRSettings.load()
        cfg.enforce_geofence, cfg.office_lat, cfg.office_lng, cfg.geofence_meters = True, Decimal("12.9716"), Decimal("77.5946"), 150
        cfg.save()

    def test_wfo_needs_gps_inside_fence(self):
        self.fence()
        with self.assertRaises(services.AttendanceError):
            services.check_in(self.emp)
        with self.assertRaises(services.AttendanceError):
            services.check_in(self.emp, geo={"lat": 13.5, "lng": 77.9, "acc": 10})
        att = services.check_in(self.emp, geo={"lat": 12.9716, "lng": 77.5946, "acc": 10})
        self.assertEqual(att.work_mode, "WFO")

    def test_permanent_wfh_account_needs_no_gps(self):
        self.fence()
        self.emp.work_mode = "WFH"
        self.emp.save()
        att = services.check_in(self.emp)
        self.assertEqual(att.work_mode, "WFH")
        sess = att.sessions.first()
        self.assertIsNone(sess.lat)
        services.check_out(self.emp)  # also no location

    def make_wfh(self, user=None, ahead=0):
        user = user or self.emp
        d = today() + timedelta(days=ahead)
        req = Request.objects.create(user=user, kind=Request.WFH, from_date=d, to_date=d, days=Decimal("1"), reason="Plumber visit")
        with self.captureOnCommitCallbacks(execute=True):
            workflow.submit(req, user)
        return req

    def approve_all(self, req):
        while True:
            req.refresh_from_db()
            step = req.steps.filter(status="PENDING").order_by("order").first()
            if req.status != Request.PENDING or step is None:
                break
            actor = {"REPORTING": self.lead, "HR": self.hr, "MANAGER": self.manager, "FOUNDER": self.founder}[step.stage]
            workflow.decide(step.pk, actor, "APPROVE", "ok")

    def test_wfh_request_needs_reporting_hr_manager_and_founder(self):
        req = self.make_wfh()
        stages = set(req.steps.values_list("stage", flat=True))
        self.assertEqual(stages, {"REPORTING", "HR", "MANAGER", "FOUNDER"})
        self.fence()
        with self.assertRaises(services.AttendanceError):  # pending: still WFO rules
            services.check_in(self.emp)

    def test_each_approver_is_required(self):
        req = self.make_wfh()
        first = req.steps.get(stage="REPORTING")
        workflow.decide(first.pk, self.lead, "APPROVE", "ok")
        hr_step = req.steps.get(stage="HR")
        workflow.decide(hr_step.pk, self.hr, "REJECT", "No")
        req.refresh_from_db()
        self.assertEqual(req.status, Request.REJECTED)
        self.assertEqual(services.effective_work_mode(self.emp), "WFO")

    def test_approved_wfh_day_skips_gps(self):
        req = self.make_wfh()
        self.approve_all(req)
        req.refresh_from_db()
        self.assertEqual(req.status, Request.APPROVED)
        self.assertEqual(services.effective_work_mode(self.emp), "WFH")
        self.fence()
        self.assertEqual(services.check_in(self.emp).work_mode, "WFH")

    def test_wfh_is_not_leave_in_attendance(self):
        req = self.make_wfh()
        self.approve_all(req)
        res = services.bulk_month([self.emp], today().year, today().month)
        self.assertEqual(res[self.emp.pk]["summary"].get("leave", 0), 0)

    def test_wfh_account_cannot_request_wfh(self):
        self.emp.work_mode = "WFH"
        self.emp.save()
        self.login(self.emp)
        r = self.client.post("/hr/requests/new/WFH/", {"from_date": str(today() + timedelta(days=2)), "to_date": str(today() + timedelta(days=2)), "reason": "x"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Request.objects.filter(user=self.emp, kind="WFH").exists())

    def test_wfh_form_page_opens(self):
        self.login(self.emp)
        self.assertEqual(self.client.get("/hr/requests/new/WFH/").status_code, 200)


class OnDutyTests(R5Base):
    def make(self, user=None, ahead=0, **kw):
        user = user or self.emp
        d = today() + timedelta(days=ahead)
        req = OnDutyRequest.objects.create(user=user, from_date=d, to_date=d, reason="Client demo", location="ABC Traders, Indiranagar", **kw)
        with self.captureOnCommitCallbacks(execute=True):
            onduty.submit(req, user)
        return req

    def test_submit_notifies_approvers_and_hr(self):
        req = self.make()
        for u in (self.lead, self.manager, self.founder, self.hr):
            self.assertTrue(Notification.objects.filter(user=u, url=f"/hr/onduty/{req.pk}/").exists(), u)
        self.assertFalse(Notification.objects.filter(user=self.other_emp, url=f"/hr/onduty/{req.pk}/").exists())

    def test_only_reporting_person_manager_founder_can_decide(self):
        req = self.make()
        self.assertFalse(onduty.can_decide(self.other_emp, req))
        self.assertFalse(onduty.can_decide(self.hr, req))
        self.assertFalse(onduty.can_decide(self.emp, req))
        with self.assertRaises(onduty.OnDutyError):
            onduty.decide(req.pk, self.other_emp, "APPROVE")
        with self.captureOnCommitCallbacks(execute=True):
            onduty.decide(req.pk, self.lead, "APPROVE", "go")
        req.refresh_from_db()
        self.assertEqual(req.status, "APPROVED")
        with self.assertRaises(onduty.OnDutyError):
            onduty.decide(req.pk, self.manager, "REJECT", "late")

    def test_reject_needs_remarks(self):
        req = self.make()
        with self.assertRaises(onduty.OnDutyError):
            onduty.decide(req.pk, self.manager, "REJECT", "")

    def test_approved_onduty_skips_fence_and_is_marked(self):
        req = self.make()
        onduty.decide(req.pk, self.manager, "APPROVE", "")
        cfg = HRSettings.load()
        cfg.enforce_geofence, cfg.office_lat, cfg.office_lng = True, Decimal("12.9716"), Decimal("77.5946")
        cfg.save()
        att = services.check_in(self.emp)  # no GPS needed
        self.assertTrue(att.on_duty)
        self.assertIn("ABC Traders", att.duty_note)

    def test_unapproved_onduty_blocked_when_setting_on(self):
        cfg = HRSettings.load()
        cfg.require_onduty_approval = True
        cfg.save()
        with self.assertRaises(services.AttendanceError):
            services.check_in(self.emp, on_duty=True, duty_note="client visit")

    def test_approved_onduty_without_checkin_is_not_absent(self):
        d = weekday_on_or_before(today() - timedelta(days=1))
        req = OnDutyRequest.objects.create(user=self.emp, from_date=d, to_date=d, reason="Field work", location="Hosur", status="APPROVED")
        res = services.bulk_month([self.emp], d.year, d.month)[self.emp.pk]
        day = next(x for x in res["days"] if x["date"] == d)
        self.assertEqual(day["code"], "OD")

    def test_page_and_idor(self):
        req = self.make()
        self.login(self.other_emp)
        self.assertEqual(self.client.get(f"/hr/onduty/{req.pk}/").status_code, 403)
        self.login(self.emp)
        self.assertEqual(self.client.get(f"/hr/onduty/{req.pk}/").status_code, 200)
        self.login(self.hr)
        self.assertEqual(self.client.get(f"/hr/onduty/{req.pk}/").status_code, 200)
        r = self.client.post(f"/hr/onduty/{req.pk}/decide/", {"decision": "APPROVE"})
        req.refresh_from_db()
        self.assertEqual(req.status, "PENDING")  # HR is monitor only

    def test_document_upload_and_private_download(self):
        from .base import png_bytes

        self.login(self.emp)
        d = str(today() + timedelta(days=1))
        r = self.client.post("/hr/onduty/new/", {"from_date": d, "to_date": d, "duration": "FULL", "location": "Client office", "reason": "Training delivery",
                                                  "document": SimpleUploadedFile("pass.png", png_bytes(), content_type="image/png")})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        req = OnDutyRequest.objects.get(user=self.emp)
        self.assertEqual(self.client.get(f"/hr/onduty/{req.pk}/file/").status_code, 200)
        self.login(self.other_emp)
        self.assertEqual(self.client.get(f"/hr/onduty/{req.pk}/file/").status_code, 404)

    def test_bad_document_rejected(self):
        self.login(self.emp)
        d = str(today() + timedelta(days=1))
        r = self.client.post("/hr/onduty/new/", {"from_date": d, "to_date": d, "duration": "FULL", "location": "x", "reason": "y", "document": SimpleUploadedFile("a.png", b"not an image", content_type="image/png")})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(OnDutyRequest.objects.exists())


# =============================================================================================== lunch
class LunchTests(R5Base):
    def start_lunch(self, minutes_ago, ended=False):
        now = timezone.now()
        att = Attendance.objects.create(user=self.emp, date=timezone.localdate(now), first_in=now - timedelta(hours=4))
        AttendanceSession.objects.create(attendance=att, kind=AttendanceSession.LUNCH, check_in=now - timedelta(minutes=minutes_ago), check_out=now if ended else None)
        return now

    def test_below_threshold_no_alert(self):
        now = self.start_lunch(30)
        st = services.lunch_status(self.emp, now)
        self.assertEqual((st["level"], st["message"]), ("OK", ""))
        self.assertEqual(st["remaining_seconds"], 30 * 60)
        self.assertEqual(services.check_lunch_alerts(self.emp, now), [])

    def test_45_minute_alert_text_and_only_once(self):
        now = self.start_lunch(45)
        st = services.lunch_status(self.emp, now)
        self.assertEqual(st["message"], "You have used 45 minutes of your lunch break. Only 15 minutes remaining.")
        self.assertEqual(services.check_lunch_alerts(self.emp, now), ["WARN"])
        self.assertEqual(services.check_lunch_alerts(self.emp, now), [])
        self.assertEqual(Notification.objects.filter(user=self.emp, title__startswith="Lunch break").count(), 1)
        self.assertEqual(LunchAlert.objects.filter(user=self.emp, kind="WARN").count(), 1)

    def test_remaining_time_is_dynamic(self):
        now = self.start_lunch(50)
        st = services.lunch_status(self.emp, now)
        self.assertEqual(st["remaining_seconds"], 10 * 60)
        self.assertIn("Only 10 minutes remaining", st["message"])

    def test_exceeding_allowance_alerts_user_and_manager(self):
        now = self.start_lunch(65)
        st = services.lunch_status(self.emp, now)
        self.assertEqual(st["level"], "EXCEEDED")
        self.assertEqual(st["remaining_seconds"], 0)
        made = services.check_lunch_alerts(self.emp, now)
        self.assertEqual(set(made), {"WARN", "EXCEEDED"})
        self.assertTrue(Notification.objects.filter(user=self.lead, title__contains="exceeded the lunch allowance").exists())

    def test_scheduler_picks_up_people_on_lunch(self):
        self.start_lunch(46)
        self.assertEqual(services.run_lunch_alerts(), 1)
        self.assertEqual(services.run_lunch_alerts(), 0)

    def test_status_endpoint_and_history_page(self):
        self.start_lunch(46)
        self.login(self.emp)
        j = self.client.get("/hr/lunch/status/").json()
        self.assertEqual(j["level"], "WARN")
        self.assertIn("minutes remaining", j["message"])
        self.assertEqual(self.client.get("/hr/lunch/").status_code, 200)

    def test_history_of_other_person_needs_hr(self):
        self.login(self.other_emp)
        r = self.client.get(f"/hr/lunch/?user={self.emp.pk}")
        self.assertContains(r, "Lunch break history")
        self.assertNotContains(r, "Emp </")  # still shows the caller's own history, not emp's


# =============================================================================================== availability
class AvailabilityTests(R5Base):
    def test_offline_then_available_then_wfh_and_onduty(self):
        users = [self.emp, self.other_emp]
        self.assertEqual(services.availability_map(users)[self.emp.pk]["code"], "OFFLINE")
        services.check_in(self.emp)
        self.assertEqual(services.availability_map(users)[self.emp.pk]["code"], "AVAILABLE")
        self.other_emp.work_mode = "WFH"
        self.other_emp.save()
        services.check_in(self.other_emp)
        self.assertEqual(services.availability_map([self.other_emp])[self.other_emp.pk]["code"], "WFH")

    def test_on_leave_wins(self):
        d = today()
        while d.weekday() in HRSettings.load().weekoff_set():
            d += timedelta(days=1)
        Request.objects.create(user=self.emp, kind=Request.LEAVE, from_date=d, to_date=d, days=Decimal("1"), reason="x", status=Request.APPROVED)
        if d == today():
            self.assertEqual(services.availability_map([self.emp])[self.emp.pk]["code"], "ON_LEAVE")

    def test_manual_busy_and_in_meeting(self):
        services.check_in(self.emp)
        services.set_presence(self.emp, "BUSY")
        self.assertEqual(services.availability_map([self.emp])[self.emp.pk]["code"], "BUSY")
        services.set_presence(self.emp, "ACTIVE")
        now = timezone.localtime()
        m = Meeting.objects.create(title="Sync", date=now.date(), start_time=(now - timedelta(minutes=5)).time(), end_time=(now + timedelta(minutes=25)).time(), organizer=self.manager)
        if (now - timedelta(minutes=5)).date() == now.date() and (now + timedelta(minutes=25)).date() == now.date():
            MeetingParticipant.objects.create(meeting=m, user=self.emp)
            self.assertEqual(services.availability_map([self.emp])[self.emp.pk]["code"], "IN_MEETING")

    def test_employee_updates_own_status_via_page(self):
        services.check_in(self.emp)
        self.login(self.emp)
        r = self.client.post("/hr/status/", {"status": "BUSY", "note": "Client call", "next": "/hr/team-status/"})
        self.assertEqual(r.status_code, 302)
        row = next(x for x in self.client.get("/hr/team-status/").context["rows"] if x["user"].pk == self.emp.pk)
        self.assertEqual((row["code"], row["note"]), ("BUSY", "Client call"))
        self.assertEqual(self.client.post("/hr/status/", {"status": "HACKED"}).status_code, 302)  # unknown value is refused, not saved
        self.assertEqual(services.get_presence(self.emp).status, "BUSY")

    def test_page_scope(self):
        self.login(self.emp)
        r = self.client.get("/hr/team-status/")
        self.assertEqual(r.status_code, 200)
        names = [row["user"].pk for row in r.context["rows"]]
        self.assertIn(self.emp.pk, names)
        self.assertIn(self.lead.pk, names)  # reporting person
        self.assertNotIn(self.bde3.pk, names)  # unrelated team
        self.login(self.hr)
        names = [row["user"].pk for row in self.client.get("/hr/team-status/").context["rows"]]
        self.assertIn(self.bde3.pk, names)
        self.login(self.u1)
        self.assertEqual(self.client.get("/hr/team-status/").status_code, 403)


# =============================================================================================== team report
class TeamReportTests(R5Base):
    def test_lead_sees_only_own_team(self):
        self.login(self.lead)
        r = self.client.get("/hr/team-report/")
        self.assertEqual(r.status_code, 200)
        ids = {row["user"].pk for row in r.context["rows"]}
        self.assertEqual(ids, {self.emp.pk})

    def test_monthly_and_weekly(self):
        self.login(self.lead)
        for p in ("week", "month"):
            r = self.client.get(f"/hr/team-report/?period={p}")
            self.assertEqual(r.status_code, 200)
        r = self.client.get("/hr/team-report/?period=month&date=2025-01-15")
        self.assertContains(r, "January 2025")

    def test_plain_employee_and_student_denied(self):
        for u in (self.emp, self.u1, self.bde1):
            self.login(u)
            self.assertEqual(self.client.get("/hr/team-report/").status_code, 403, u)

    def test_hr_sees_everyone_and_can_export(self):
        self.login(self.hr)
        r = self.client.get("/hr/team-report/")
        ids = {row["user"].pk for row in r.context["rows"]}
        self.assertTrue({self.emp.pk, self.lead.pk, self.bde3.pk} <= ids)
        csv = self.client.get("/hr/team-report/?export=csv")
        self.assertEqual(csv["Content-Type"], "text/csv")
        self.assertIn(b"Attendance %", csv.content)

    def test_team_tasks_download_follows_the_same_filters(self):
        from taskboard.models import Task

        t = today()
        Task.objects.create(title="Mine in period", assigned_by=self.hr, assigned_to=self.emp, due_date=t)
        Task.objects.create(title="Someone else", assigned_by=self.hr, assigned_to=self.bde3, due_date=t)
        Task.objects.create(title="Out of period", assigned_by=self.hr, assigned_to=self.emp, due_date=t - timedelta(days=200))
        self.login(self.hr)
        r = self.client.get(f"/hr/team-report/?period=week&date={t}&export=tasks")
        self.assertEqual(r["Content-Type"], "text/csv")
        body = r.content.decode()
        self.assertIn("Mine in period", body)
        self.assertIn("Someone else", body)
        self.assertNotIn("Out of period", body)
        self.assertIn("Team tasks", self.client.get("/hr/team-report/").content.decode())
        self.login(self.emp)
        self.assertEqual(self.client.get("/hr/team-report/?export=tasks").status_code, 403)

    def test_numbers(self):
        t = today()
        d = weekday_on_or_before(t - timedelta(days=1))
        Attendance.objects.create(user=self.emp, date=d, status=Attendance.PRESENT, first_in=timezone.now(), worked_seconds=8 * 3600)
        from hr import teamreport

        s, e, _ = teamreport.period_bounds("month", d)
        row = teamreport.build([self.emp], s, e)[0]
        self.assertEqual(float(row["present"]), 1.0)
        self.assertEqual(row["hours"], 8.0)

    def test_team_head_sees_team_members(self):
        self.login(self.head)
        ids = {row["user"].pk for row in self.client.get("/hr/team-report/").context["rows"]}
        self.assertTrue({self.bde1.pk, self.bde2.pk} <= ids)
        self.assertNotIn(self.bde3.pk, ids)


# =============================================================================================== validation tests
class ValidationTests(R5Base):
    def make_test(self, publish=False):
        t = ls.create_test(self.trainer, title="Week 1 test", total_marks=Decimal("50"), test_date=today(), batch=self.batch)
        if publish:
            for s in t.scores.all():
                ls.record_score(s, self.trainer, status="GRADED", marks=Decimal("40"), feedback="Good")
            ls.publish_results(t, self.trainer)
        return t

    def test_assign_to_batch_and_individual_students(self):
        with self.captureOnCommitCallbacks(execute=True):
            t = ls.create_test(self.trainer, title="Mixed", total_marks=Decimal("20"), test_date=today(), batch=self.batch, students=[self.s2])
        self.assertEqual(set(t.scores.values_list("student_id", flat=True)), {self.s1.pk, self.s2.pk})
        self.assertTrue(Notification.objects.filter(user=self.u1, title__startswith="New validation test").exists())
        self.assertTrue(EmailLog.objects.filter(recipient="asha@example.com").exists())

    def test_multiple_tests_in_a_week(self):
        for i in range(3):
            ls.create_test(self.trainer, title=f"T{i}", total_marks=Decimal("10"), test_date=today(), batch=self.batch)
        self.assertEqual(ValidationTest.objects.filter(trainer=self.trainer).count(), 3)

    def test_marks_validation_and_publish_rules(self):
        t = self.make_test()
        s = t.scores.get(student=self.s1)
        with self.assertRaises(ls.LearningError):
            ls.record_score(s, self.trainer, status="GRADED", marks=Decimal("51"))
        with self.assertRaises(ls.LearningError):
            ls.publish_results(t, self.trainer)  # still awaiting marks
        with self.assertRaises(ls.LearningError):
            ls.record_score(s, self.trainer2, status="GRADED", marks=Decimal("10"))  # not this trainer's test

    def test_student_sees_marks_only_after_publish(self):
        t = self.make_test()
        s = t.scores.get(student=self.s1)
        ls.record_score(s, self.trainer, status="GRADED", marks=Decimal("42"), feedback="Nice work")
        self.login(self.u1)
        r = self.client.get("/learn/validations/")
        self.assertNotContains(r, "Nice work")
        self.assertNotContains(r, "42")
        with self.captureOnCommitCallbacks(execute=True):
            ls.publish_results(t, self.trainer)
        r = self.client.get("/learn/validations/")
        self.assertContains(r, "Nice work")
        self.assertContains(r, "84.0%")
        self.assertTrue(Notification.objects.filter(user=self.u1, title__startswith="Result published").exists())

    def test_edit_after_publish_keeps_history_and_notifies(self):
        t = self.make_test(publish=True)
        s = t.scores.get(student=self.s1)
        with self.captureOnCommitCallbacks(execute=True):
            ls.record_score(s, self.trainer, status="GRADED", marks=Decimal("45"), feedback="Re-checked")
        self.assertEqual(s.revisions.count(), 2)
        self.assertTrue(Notification.objects.filter(user=self.u1, title__startswith="Validation result updated").exists())
        no_change = ls.record_score(s, self.trainer, status="GRADED", marks=Decimal("45"), feedback="Re-checked")
        self.assertEqual(s.revisions.count(), 2)

    def test_student_isolation(self):
        t = self.make_test(publish=True)
        self.login(self.u2)
        self.assertNotContains(self.client.get("/learn/validations/"), "Week 1 test")
        self.assertEqual(self.client.get(f"/learn/tests/{t.pk}/").status_code, 403)

    def test_trainer_pages_and_isolation(self):
        t = self.make_test()
        self.login(self.trainer)
        self.assertEqual(self.client.get("/learn/tests/").status_code, 200)
        self.assertEqual(self.client.get(f"/learn/tests/{t.pk}/").status_code, 200)
        self.login(self.trainer2)
        self.assertEqual(self.client.get(f"/learn/tests/{t.pk}/").status_code, 403)
        self.assertEqual(self.client.post(f"/learn/tests/{t.pk}/publish/").status_code, 403)

    def test_trainer_saves_marks_via_form(self):
        t = self.make_test()
        self.login(self.trainer)
        s = t.scores.get(student=self.s1)
        r = self.client.post(f"/learn/tests/{t.pk}/marks/", {f"status_{s.pk}": "ASSIGNED", f"marks_{s.pk}": "33.5", f"feedback_{s.pk}": "Fine"})
        self.assertEqual(r.status_code, 302)
        s.refresh_from_db()
        self.assertEqual((s.marks, s.status, s.feedback), (Decimal("33.50"), "GRADED", "Fine"))
        self.client.post("/learn/tests/new/", {"title": "Via form", "test_date": str(today()), "total_marks": "25", "batch": str(self.batch.pk)})
        self.assertTrue(ValidationTest.objects.filter(title="Via form").exists())

    def test_student_cannot_create_tests(self):
        self.login(self.u1)
        self.assertEqual(self.client.get("/learn/tests/new/").status_code, 403)


# =============================================================================================== projects
def zip_upload(name="proj.zip"):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("main.py", "print('hi')")
    return SimpleUploadedFile(name, buf.getvalue(), content_type="application/zip")


class ProjectTests(R5Base):
    def submit(self):
        return ls.submit_project(self.s1, title="Portfolio site", description="HTML/CSS", upload=zip_upload())

    def test_student_submit_notifies_assigned_trainer_only(self):
        with self.captureOnCommitCallbacks(execute=True):
            p = self.submit()
        self.assertEqual(p.trainer, self.trainer)
        self.assertTrue(Notification.objects.filter(user=self.trainer, title__startswith="Project submitted").exists())
        self.assertFalse(Notification.objects.filter(user=self.trainer2, title__startswith="Project submitted").exists())
        self.assertTrue(p.latest.sha256)

    def test_student_cannot_review_or_complete(self):
        p = self.submit()
        with self.assertRaises(ls.LearningError):
            ls.review_project(p, self.u1, "COMPLETE", "")
        self.login(self.u1)
        r = self.client.post(f"/learn/projects/{p.pk}/review/", {"action": "complete"})
        self.assertEqual(r.status_code, 403)
        p.refresh_from_db()
        self.assertEqual(p.status, "SUBMITTED")

    def test_other_trainer_cannot_review(self):
        p = self.submit()
        with self.assertRaises(ls.LearningError):
            ls.review_project(p, self.trainer2, "APPROVE", "")
        self.login(self.trainer2)
        self.assertEqual(self.client.get(f"/learn/projects/{p.pk}/").status_code, 404)

    def test_full_flow_changes_resubmit_approve_complete(self):
        p = self.submit()
        with self.assertRaises(ls.LearningError):
            ls.review_project(p, self.trainer, "COMPLETE")  # must be approved first
        with self.assertRaises(ls.LearningError):
            ls.review_project(p, self.trainer, "CHANGES", "")  # feedback required
        with self.captureOnCommitCallbacks(execute=True):
            ls.review_project(p, self.trainer, "CHANGES", "Add responsive layout")
        self.assertTrue(Notification.objects.filter(user=self.u1, title__startswith="Project changes requested").exists())
        with self.assertRaises(ls.LearningError):
            ls.review_project(p, self.trainer, "APPROVE")  # waiting for the student
        ls.resubmit_project(p, description="Now responsive", upload=zip_upload("v2.zip"))
        p.refresh_from_db()
        self.assertEqual((p.status, p.version), ("SUBMITTED", 2))
        with self.assertRaises(ls.LearningError):
            ls.resubmit_project(p, description="again")  # only after changes were requested
        ls.review_project(p, self.trainer, "APPROVE", "Great")
        ls.review_project(p, self.tlead, "COMPLETE", "Done")  # Trainers Lead may also complete
        p.refresh_from_db()
        self.assertEqual(p.status, "COMPLETED")
        self.assertIsNotNone(p.completed_at)
        self.assertEqual(p.reviews.count(), 3)

    def test_reject_requires_feedback(self):
        p = self.submit()
        with self.assertRaises(ls.LearningError):
            ls.review_project(p, self.trainer, "REJECT", "")
        ls.review_project(p, self.trainer, "REJECT", "Plagiarised")
        p.refresh_from_db()
        self.assertEqual(p.status, "REJECTED")

    def test_idor_on_project_pages_and_files(self):
        p = self.submit()
        self.login(self.u2)
        self.assertEqual(self.client.get(f"/learn/projects/{p.pk}/").status_code, 404)
        self.assertEqual(self.client.get(f"/learn/projects/{p.pk}/file/1/").status_code, 404)
        self.login(self.u1)
        self.assertEqual(self.client.get(f"/learn/projects/{p.pk}/file/1/").status_code, 200)
        self.login(self.trainer)
        self.assertEqual(self.client.get(f"/learn/projects/{p.pk}/file/1/").status_code, 200)
        self.login(self.hr)
        self.assertEqual(self.client.get(f"/learn/projects/{p.pk}/").status_code, 200)  # monitoring
        self.assertEqual(self.client.post(f"/learn/projects/{p.pk}/review/", {"action": "approve"}).status_code, 403)

    def test_upload_via_form_and_unsafe_files(self):
        self.login(self.u1)
        r = self.client.post("/learn/projects/new/", {"title": "Via form", "description": "d", "attachment": zip_upload()})
        self.assertEqual(r.status_code, 302)
        r = self.client.post("/learn/projects/new/", {"title": "Evil", "description": "d", "attachment": SimpleUploadedFile("run.exe", b"MZ....", content_type="application/octet-stream")})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(StudentProject.objects.filter(title="Evil").exists())
        r = self.client.post("/learn/projects/new/", {"title": "FakeZip", "description": "d", "attachment": SimpleUploadedFile("x.zip", b"not a zip", content_type="application/zip")})
        self.assertEqual(r.status_code, 200)

    def test_staff_cannot_submit_projects(self):
        self.login(self.trainer)
        self.assertEqual(self.client.get("/learn/projects/new/").status_code, 403)


# =============================================================================================== student leave + absence alerts
class StudentLeaveTests(R5Base):
    def apply(self, ahead=1):
        d = today() + timedelta(days=ahead)
        with self.captureOnCommitCallbacks(execute=True):
            return ls.apply_leave(self.s1, kind="LEAVE", from_date=d, to_date=d, reason="Fever")

    def test_goes_to_assigned_trainer_and_hr_is_informed(self):
        req = self.apply()
        self.assertEqual(req.trainer, self.trainer)
        self.assertTrue(Notification.objects.filter(user=self.trainer, title__contains="request from Asha").exists())
        self.assertTrue(Notification.objects.filter(user=self.hr, title__startswith="Student leave request").exists())
        self.assertFalse(Notification.objects.filter(user=self.trainer2, title__contains="request from Asha").exists())

    def test_only_assigned_trainer_decides_hr_cannot(self):
        req = self.apply()
        for u in (self.trainer2, self.hr, self.manager, self.u1):
            with self.assertRaises(ls.LearningError):
                ls.decide_leave(req.pk, u, "APPROVE")
        with self.captureOnCommitCallbacks(execute=True):
            ls.decide_leave(req.pk, self.trainer, "APPROVE", "Get well soon")
        req.refresh_from_db()
        self.assertEqual((req.status, req.remarks), ("APPROVED", "Get well soon"))
        self.assertTrue(Notification.objects.filter(user=self.u1, title__contains="approved").exists())
        self.assertTrue(Notification.objects.filter(user=self.hr, title__startswith="Student leave approved").exists())

    def test_reject_needs_remarks_and_student_sees_them(self):
        req = self.apply()
        with self.assertRaises(ls.LearningError):
            ls.decide_leave(req.pk, self.trainer, "REJECT", "")
        ls.decide_leave(req.pk, self.trainer, "REJECT", "Exam week")
        self.login(self.u1)
        self.assertContains(self.client.get(f"/learn/leave/{req.pk}/"), "Exam week")

    def test_views_scope(self):
        req = self.apply()
        self.login(self.u2)
        self.assertEqual(self.client.get(f"/learn/leave/{req.pk}/").status_code, 404)
        self.login(self.trainer2)
        self.assertEqual(self.client.get(f"/learn/leave/{req.pk}/").status_code, 404)
        self.login(self.hr)
        self.assertEqual(self.client.get(f"/learn/leave/{req.pk}/").status_code, 200)
        self.assertEqual(self.client.post(f"/learn/leave/{req.pk}/decide/", {"decision": "APPROVE"}).status_code, 403)
        self.login(self.trainer)
        self.assertEqual(self.client.post(f"/learn/leave/{req.pk}/decide/", {"decision": "APPROVE"}).status_code, 302)

    def test_apply_via_form_with_proof_and_cancel(self):
        from .base import png_bytes

        self.login(self.u1)
        d = str(today() + timedelta(days=2))
        r = self.client.post("/learn/leave/new/", {"kind": "LEAVE", "from_date": d, "to_date": d, "reason": "Wedding", "proof": SimpleUploadedFile("p.png", png_bytes(), content_type="image/png")})
        self.assertEqual(r.status_code, 302)
        req = StudentLeave.objects.get(student=self.s1)
        self.assertEqual(self.client.get(f"/learn/leave/{req.pk}/file/").status_code, 200)
        self.login(self.u2)
        self.assertEqual(self.client.get(f"/learn/leave/{req.pk}/file/").status_code, 404)
        self.login(self.u1)
        self.client.post(f"/learn/leave/{req.pk}/cancel/")
        req.refresh_from_db()
        self.assertEqual(req.status, "CANCELLED")

    def test_no_overlapping_requests(self):
        self.apply(1)
        self.login(self.u1)
        d = str(today() + timedelta(days=1))
        r = self.client.post("/learn/leave/new/", {"kind": "LEAVE", "from_date": d, "to_date": d, "reason": "again"})
        self.assertEqual(r.status_code, 200)

    def test_permission_needs_times(self):
        self.login(self.u1)
        d = str(today() + timedelta(days=1))
        r = self.client.post("/learn/leave/new/", {"kind": "PERMISSION", "from_date": d, "to_date": d, "reason": "Doctor"})
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/learn/leave/new/", {"kind": "PERMISSION", "from_date": d, "to_date": d, "start_time": "10:00", "end_time": "12:00", "reason": "Doctor"})
        self.assertEqual(r.status_code, 302)


class AbsenceAlertTests(R5Base):
    def setUp(self):
        super().setUp()
        cfg = HRSettings.load()
        cfg.weekly_off_days = "5,6"  # Sat + Sun off for these tests
        cfg.save()
        # a fixed Mon..Fri window in the past: Mon 2 Mar 2026 - Fri 6 Mar 2026 (checked "today" = Fri 6 Mar)
        self.mon = date(2026, 3, 2)
        self.on = date(2026, 3, 6)

    def mark(self, d, status="ABSENT", student=None):
        StudentAttendance.objects.update_or_create(batch=self.batch, student=student or self.s1, date=d, defaults={"status": status})

    def days(self, n, start=None):
        d = start or self.mon
        for i in range(n):
            self.mark(d + timedelta(days=i))

    def test_three_consecutive_working_days_alert_trainer_student_and_email(self):
        self.days(3)
        with self.captureOnCommitCallbacks(execute=True):
            created, held = ls.check_absences(self.on)
        self.assertEqual((created, held), (1, 0))
        a = AbsenceAlert.objects.get()
        self.assertEqual((a.trainer, a.start_date, a.end_date, a.trainer_notified, a.student_notified), (self.trainer, self.mon, self.mon + timedelta(days=2), True, True))
        self.assertTrue(Notification.objects.filter(user=self.trainer, title__startswith="Absence alert").exists())
        self.assertTrue(Notification.objects.filter(user=self.u1, title__startswith="You have been absent").exists())
        self.assertTrue(EmailLog.objects.filter(recipient="asha@example.com").exists())
        self.assertTrue(EmailLog.objects.filter(recipient="trainer1@example.com").exists())

    def test_two_days_no_alert(self):
        self.days(2)
        self.assertEqual(ls.check_absences(self.on), (0, 0))

    def test_no_duplicates_on_rerun_or_longer_streak(self):
        self.days(3)
        ls.check_absences(self.on)
        ls.check_absences(self.on)
        self.mark(self.mon + timedelta(days=3))
        ls.check_absences(self.on)
        self.assertEqual(AbsenceAlert.objects.count(), 1)
        self.assertEqual(Notification.objects.filter(user=self.u1, title__startswith="You have been absent").count(), 1)

    def test_weekend_does_not_break_or_count(self):
        # Thu 5, Fri 6 (2026-03-05/06) absent and Mon 9 absent: weekend skipped -> 3 consecutive working days
        self.mark(date(2026, 3, 5))
        self.mark(date(2026, 3, 6))
        self.mark(date(2026, 3, 9))
        created, _ = ls.check_absences(date(2026, 3, 9))
        self.assertEqual(created, 1)

    def test_weekend_days_alone_are_not_working_days(self):
        # Fri 6, Sat 7, Sun 8 marked absent -> only 1 working day
        for d in (date(2026, 3, 6), date(2026, 3, 7), date(2026, 3, 8)):
            self.mark(d)
        self.assertEqual(ls.check_absences(date(2026, 3, 9)), (0, 0))

    def test_holiday_is_skipped(self):
        Holiday.objects.create(date=date(2026, 3, 4), name="Local holiday")
        self.mark(date(2026, 3, 2))
        self.mark(date(2026, 3, 3))
        self.mark(date(2026, 3, 5))  # Wed 4 is a holiday: Mon, Tue, Thu are three consecutive WORKING days
        created, _ = ls.check_absences(self.on)
        self.assertEqual(created, 1)

    def test_approved_leave_suppresses_alert(self):
        self.days(3)
        StudentLeave.objects.create(student=self.s1, batch=self.batch, trainer=self.trainer, kind="LEAVE", from_date=self.mon + timedelta(days=1), to_date=self.mon + timedelta(days=1), reason="Ill", status="APPROVED")
        self.assertEqual(ls.check_absences(self.on), (0, 0))

    def test_pending_leave_holds_alert_until_decided(self):
        self.days(3)
        req = StudentLeave.objects.create(student=self.s1, batch=self.batch, trainer=self.trainer, kind="LEAVE", from_date=self.mon, to_date=self.mon + timedelta(days=2), reason="Ill")
        self.assertEqual(ls.check_absences(self.on), (0, 1))
        self.assertFalse(AbsenceAlert.objects.exists())
        req.status = "REJECTED"
        req.save()
        self.assertEqual(ls.check_absences(self.on), (1, 0))

    def test_unmarked_day_breaks_streak_and_present_breaks(self):
        self.mark(self.mon)
        self.mark(self.mon + timedelta(days=1), "PRESENT")
        self.mark(self.mon + timedelta(days=2))
        self.mark(self.mon + timedelta(days=3))
        self.assertEqual(ls.check_absences(self.on), (0, 0))

    def test_command_and_dashboards(self):
        today_ = today()
        d = weekday_on_or_before(today_)
        # build 3 working days ending on the last working day
        cfg, days = HRSettings.load(), []
        x = d
        while len(days) < 3:
            if services.is_working_day(x, cfg, set(Holiday.objects.values_list("date", flat=True))):
                days.append(x)
            x -= timedelta(days=1)
        for x in days:
            self.mark(x)
        call_command("run_daily_jobs", verbosity=0)
        self.assertEqual(AbsenceAlert.objects.count(), 1)
        self.login(self.u1)
        self.assertContains(self.client.get("/"), "Absence alert")
        self.login(self.trainer)
        self.assertContains(self.client.get("/"), "absent 3 working days in a row")
        self.login(self.trainer2)
        self.assertNotContains(self.client.get("/"), "Asha")


# =============================================================================================== meetings
class MeetingTests(R5Base):
    def make(self, **kw):
        t = today() + timedelta(days=1)
        args = dict(title="Weekly sync", meeting_type="WEEKLY", description="Agenda", date=t, start_time=time(10, 0), end_time=time(11, 0), team=None, company_wide=False, link="https://meet.google.com/abc", reminder_minutes=15)
        args.update(kw)
        people = args.pop("people", [self.emp, self.lead])
        with self.captureOnCommitCallbacks(execute=True):
            return ms.create_meeting(self.manager, participants=ms.resolve_participants(users=people, company_wide=args.get("company_wide"), team=args.get("team"), organizer=self.manager), **args)[0]

    def test_create_notifies_participants(self):
        m = self.make()
        self.assertEqual(m.invites.count(), 3)
        self.assertTrue(Notification.objects.filter(user=self.emp, title="New meeting: Weekly sync").exists())
        self.assertFalse(Notification.objects.filter(user=self.other_emp, title__startswith="New meeting").exists())
        self.assertTrue(EmailLog.objects.filter(recipient="emp@example.com", email_type="MEETING").exists())

    def test_visibility(self):
        m = self.make()
        self.login(self.emp)
        self.assertEqual(self.client.get(f"/meetings/{m.pk}/").status_code, 200)
        self.login(self.other_emp)
        self.assertEqual(self.client.get(f"/meetings/{m.pk}/").status_code, 403)
        self.login(self.hr)
        self.assertEqual(self.client.get(f"/meetings/{m.pk}/").status_code, 200)
        self.login(self.u1)
        self.assertEqual(self.client.get("/meetings/").status_code, 403)

    def test_calendar_shows_only_visible(self):
        self.make(title="Secret board meet", people=[self.lead])
        self.login(self.emp)
        for view in ("calendar", "today", "upcoming", "past"):
            self.assertNotContains(self.client.get(f"/meetings/?view={view}"), "Secret board meet")
        self.login(self.lead)
        self.assertContains(self.client.get("/meetings/?view=upcoming"), "Secret board meet")

    def test_company_wide_meeting_visible_to_all_staff(self):
        m = self.make(company_wide=True, meeting_type="GENERAL", people=[])
        self.assertEqual(m.invites.count(), User.objects.filter(is_active=True, role__in=R.STAFF).count())
        self.login(self.bde3)
        self.assertEqual(self.client.get(f"/meetings/{m.pk}/").status_code, 200)

    def test_only_authorised_can_create_edit_cancel(self):
        self.login(self.emp)
        self.assertEqual(self.client.get("/meetings/new/").status_code, 403)
        m = self.make()
        self.assertEqual(self.client.get(f"/meetings/{m.pk}/edit/").status_code, 403)
        self.assertEqual(self.client.post(f"/meetings/{m.pk}/cancel/").status_code, 302)
        m.refresh_from_db()
        self.assertEqual(m.status, "SCHEDULED")  # the invitee's attempt changed nothing
        self.login(self.lead)
        self.assertEqual(self.client.get("/meetings/new/").status_code, 200)  # team leads may create
        with self.assertRaises(ms.MeetingError):
            ms.cancel_meeting(m, self.lead)

    def test_create_via_form_and_update_and_cancel_notify(self):
        self.login(self.manager)
        d = str(today() + timedelta(days=2))
        r = self.client.post("/meetings/new/", {"title": "Stand-up", "meeting_type": "STANDUP", "date": d, "start_time": "09:30", "end_time": "09:45", "reminder_minutes": "10", "participants_pick": [str(self.emp.pk)],
                                                "repeat": "NONE", "link": "https://zoom.us/j/1"})
        self.assertEqual(r.status_code, 302, r.context["form"].errors if r.context else "")
        m = Meeting.objects.get(title="Stand-up")
        with self.captureOnCommitCallbacks(execute=True):
            ms.update_meeting(m, self.manager, start_time=time(10, 0), end_time=time(10, 15))
        self.assertTrue(Notification.objects.filter(user=self.emp, title="Meeting updated: Stand-up").exists())
        with self.captureOnCommitCallbacks(execute=True):
            ms.cancel_meeting(m, self.manager, "Holiday")
        self.assertTrue(Notification.objects.filter(user=self.emp, title="Meeting cancelled: Stand-up").exists())
        with self.assertRaises(ms.MeetingError):
            ms.update_meeting(m, self.manager, title="x")

    def test_end_before_start_rejected(self):
        self.login(self.manager)
        d = str(today() + timedelta(days=2))
        r = self.client.post("/meetings/new/", {"title": "Bad", "meeting_type": "GENERAL", "date": d, "start_time": "11:00", "end_time": "10:00", "reminder_minutes": "10", "repeat": "NONE"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(Meeting.objects.filter(title="Bad").exists())

    def test_javascript_link_rejected(self):
        self.login(self.manager)
        d = str(today() + timedelta(days=2))
        r = self.client.post("/meetings/new/", {"title": "XSS", "meeting_type": "GENERAL", "date": d, "start_time": "10:00", "end_time": "11:00", "reminder_minutes": "10", "repeat": "NONE", "link": "javascript:alert(1)"})
        self.assertEqual(r.status_code, 200)

    def test_daily_standup_series_skips_weekends(self):
        cfg = HRSettings.load()
        cfg.weekly_off_days = "5,6"
        cfg.save()
        t = today() + timedelta(days=1)
        with self.captureOnCommitCallbacks(execute=True):
            made = ms.create_meeting(self.manager, participants=[self.manager], repeat="DAILY", repeat_until=t + timedelta(days=13), title="Stand-up", meeting_type="STANDUP", description="", date=t, start_time=time(9, 30),
                                     end_time=time(9, 45), team=None, company_wide=False, link="", reminder_minutes=5)
        expected = sum(1 for i in range(14) if (t + timedelta(days=i)).weekday() < 5)
        self.assertEqual(len(made), expected)
        self.assertTrue(all(x.date.weekday() < 5 for x in made))
        self.assertEqual(len({x.series for x in made}), 1)

    def test_attendance_only_after_start_by_organiser(self):
        m = self.make()
        with self.assertRaises(ms.MeetingError):
            ms.mark_attendance(m, self.manager, {self.emp.pk: "PRESENT"})  # not started yet
        past = Meeting.objects.create(title="Done", date=today() - timedelta(days=1), start_time=time(9), end_time=time(10), organizer=self.manager)
        MeetingParticipant.objects.create(meeting=past, user=self.emp)
        with self.assertRaises(ms.MeetingError):
            ms.mark_attendance(past, self.emp, {self.emp.pk: "PRESENT"})
        self.assertEqual(ms.mark_attendance(past, self.manager, {self.emp.pk: "PRESENT"}), 1)
        self.assertEqual(past.invites.get(user=self.emp).attendance, "PRESENT")

    def test_reminder_sent_once(self):
        now = timezone.localtime()
        start = (now + timedelta(minutes=10)).replace(second=0, microsecond=0)
        if start.date() != now.date():
            self.skipTest("too close to midnight")
        m = Meeting.objects.create(title="Soon", date=now.date(), start_time=start.time(), end_time=(start + timedelta(minutes=30)).time(), organizer=self.manager, reminder_minutes=15)
        MeetingParticipant.objects.create(meeting=m, user=self.emp)
        self.assertEqual(ms.send_reminders(), 1)
        self.assertEqual(ms.send_reminders(), 0)
        self.assertTrue(Notification.objects.filter(user=self.emp, title__startswith="Meeting starts in").exists())

    def test_declined_invitee_not_reminded_and_response(self):
        m = self.make()
        ms.respond(m, self.emp, "DECLINED")
        self.assertEqual(MeetingParticipant.objects.get(meeting=m, user=self.emp).response, "DECLINED")
        with self.assertRaises(ms.MeetingError):
            ms.respond(m, self.other_emp, "ACCEPTED")

    def test_calendar_month_navigation(self):
        self.login(self.manager)
        self.assertEqual(self.client.get("/meetings/?month=2026-02").status_code, 200)
        self.assertEqual(self.client.get("/meetings/?month=garbage").status_code, 200)


# =============================================================================================== recordings
class RecordingTests(R5Base):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.mylead = Lead.objects.create(line="TRAINING", name="Ravi", phone="9876511111", owner=cls.bde1, team_lead=cls.head, created_by=cls.head)
        cls.other_lead = Lead.objects.create(line="TRAINING", name="Sita", phone="9876522222", owner=cls.bde3, created_by=cls.founder)
        cls.bde1.reports_to = cls.head
        cls.bde1.save()

    def upload(self, user=None, lead=None, **kw):
        return rs.upload_recording(user or self.bde1, lead or self.mylead, mp3_upload(), call_date=today(), consent=True, **kw)

    def test_upload_requires_consent_and_audio_and_own_lead(self):
        with self.assertRaises(rs.RecordingError):
            rs.upload_recording(self.bde1, self.mylead, mp3_upload(), call_date=today(), consent=False)
        with self.assertRaises(rs.RecordingError):
            rs.upload_recording(self.bde1, self.other_lead, mp3_upload(), call_date=today(), consent=True)
        with self.assertRaises(Exception):
            rs.upload_recording(self.bde1, self.mylead, SimpleUploadedFile("x.mp3", b"just text", content_type="audio/mpeg"), call_date=today(), consent=True)
        rec = self.upload()
        self.assertEqual((rec.uploaded_by, rec.lead, rec.status, rec.consent_confirmed), (self.bde1, self.mylead, "ACTIVE", True))
        self.assertEqual(len(rec.sha256), 64)
        self.assertNotIn("call.mp3", rec.file.name)  # server generated name

    def test_role_based_access_and_idor(self):
        rec = self.upload()
        for user, code in ((self.bde1, 200), (self.head, 200), (self.manager, 200), (self.founder, 200), (self.bde2, 404), (self.bde3, 404), (self.hr, 403), (self.emp, 404), (self.u1, 403)):
            self.login(user)
            self.assertEqual(self.client.get(f"/recordings/{rec.pk}/").status_code, code, user)
            if code == 200:
                self.assertEqual(self.client.get(f"/recordings/{rec.pk}/stream/").status_code, 200, user)
                self.assertEqual(self.client.get(f"/recordings/{rec.pk}/download/").status_code, 200, user)

    def test_list_scoped_and_other_team_head_blind(self):
        self.upload()
        self.upload(user=self.bde3, lead=self.other_lead)
        self.login(self.bde1)
        self.assertEqual(len(self.client.get("/recordings/").context["page_obj"].object_list), 1)
        self.login(self.head)
        self.assertEqual(len(self.client.get("/recordings/").context["page_obj"].object_list), 1)  # own team only
        self.login(self.founder)
        self.assertEqual(len(self.client.get("/recordings/").context["page_obj"].object_list), 2)

    def test_range_request_and_private_headers(self):
        rec = self.upload()
        self.login(self.bde1)
        r = self.client.get(f"/recordings/{rec.pk}/stream/", HTTP_RANGE="bytes=0-9")
        self.assertEqual(r.status_code, 206)
        self.assertEqual(len(b"".join(r.streaming_content)), 10)
        self.assertIn("no-store", r["Cache-Control"])

    def test_upload_form_flow_and_audit(self):
        from core.models import AuditLog

        self.login(self.bde1)
        r = self.client.post("/recordings/upload/", {"lead": str(self.mylead.pk), "call_date": str(today()), "consent": "on", "recording": mp3_upload()})
        self.assertEqual(r.status_code, 302)
        rec = CallRecording.objects.get()
        self.client.get(f"/recordings/{rec.pk}/stream/")
        self.client.get(f"/recordings/{rec.pk}/download/")
        actions = set(AuditLog.objects.values_list("action", flat=True))
        self.assertTrue({"RECORDING_UPLOADED", "RECORDING_PLAYED", "RECORDING_DOWNLOADED"} <= actions)
        r = self.client.post("/recordings/upload/", {"lead": str(self.mylead.pk), "call_date": str(today()), "recording": mp3_upload()})
        self.assertEqual(r.status_code, 200)  # no consent
        self.assertEqual(CallRecording.objects.count(), 1)

    # ---------------- archive
    def last_month(self):
        return (today().replace(day=1) - timedelta(days=1)).replace(day=1)

    def old_recording(self, **kw):
        rec = self.upload(**kw)
        month = self.last_month()
        CallRecording.objects.filter(pk=rec.pk).update(uploaded_at=timezone.make_aware(datetime(month.year, month.month, 10, 11, 0)))
        rec.refresh_from_db()
        return rec

    def test_archive_built_verified_and_originals_flagged_not_deleted(self):
        r1, r2 = self.old_recording(), self.old_recording()
        with self.captureOnCommitCallbacks(execute=True):
            arc = rs.build_monthly_archive(self.last_month())
        self.assertEqual((arc.status, arc.file_count), ("VERIFIED", 2))
        self.assertEqual(len(arc.sha256), 64)
        self.assertTrue(arc.file.storage.exists(arc.file.name))
        for r in (r1, r2):
            r.refresh_from_db()
            self.assertEqual((r.status, r.archive_id), ("ARCHIVED", arc.pk))
            self.assertTrue(r.file.storage.exists(r.file.name))  # original still there
        with zipfile.ZipFile(arc.file.open("rb")) as z:
            self.assertIn("manifest.json", z.namelist())
            self.assertEqual(len(z.namelist()), 3)
        self.assertTrue(Notification.objects.filter(user=self.founder, title__startswith="Recording archive ready").exists())

    def test_current_month_not_archived_and_empty_month_returns_none(self):
        self.upload()
        self.assertIsNone(rs.build_monthly_archive(self.last_month()))

    def test_failed_verification_keeps_originals_and_alerts(self):
        rec = self.old_recording()
        real = rs.verify_archive
        rs.verify_archive = lambda a, e: (False, "simulated checksum mismatch")
        try:
            with self.captureOnCommitCallbacks(execute=True):
                arc = rs.build_monthly_archive(self.last_month())
        finally:
            rs.verify_archive = real
        self.assertEqual(arc.status, "FAILED")
        rec.refresh_from_db()
        self.assertEqual((rec.status, rec.archive_id), ("ACTIVE", None))
        self.assertTrue(rec.file.storage.exists(rec.file.name))
        self.assertTrue(Notification.objects.filter(user=self.founder, title__startswith="Recording archive FAILED").exists())
        again = rs.build_monthly_archive(self.last_month())  # retry works (part 2)
        self.assertEqual((again.status, again.part), ("VERIFIED", 2))

    def test_tampered_original_aborts_archive(self):
        rec = self.old_recording()
        with rec.file.storage.open(rec.file.name, "wb") as fh:
            fh.write(b"tampered")
        arc = rs.build_monthly_archive(self.last_month())
        self.assertEqual(arc.status, "FAILED")
        rec.refresh_from_db()
        self.assertEqual(rec.status, "ACTIVE")

    def test_verify_detects_corrupt_archive(self):
        rec = self.old_recording()
        arc = rs.build_monthly_archive(self.last_month())
        self.assertTrue(rs.verify_archive(arc, [rec])[0])
        with arc.file.storage.open(arc.file.name, "wb") as fh:
            fh.write(b"PK corrupted")
        ok, note = rs.verify_archive(arc, [rec])
        self.assertFalse(ok)

    # ---------------- retention
    def test_retention_off_by_default_never_deletes(self):
        rec = self.old_recording()
        rs.build_monthly_archive(self.last_month())
        CallRecording.objects.update(uploaded_at=timezone.now() - timedelta(days=400))
        self.assertEqual(rs.apply_retention(), (0, 0))
        rec.refresh_from_db()
        self.assertTrue(rec.file.storage.exists(rec.file.name))

    def test_retention_deletes_only_verified_archived_and_old(self):
        cfg = RecordingSettings.load()
        cfg.auto_delete_enabled, cfg.retention_days = True, 30
        cfg.save()
        archived = self.old_recording()
        rs.build_monthly_archive(self.last_month())
        unarchived = self.upload()  # current month, ACTIVE
        CallRecording.objects.filter(pk=unarchived.pk).update(uploaded_at=timezone.now() - timedelta(days=400))
        CallRecording.objects.filter(pk=archived.pk).update(uploaded_at=timezone.now() - timedelta(days=400))
        name = archived.file.name
        deleted, skipped = rs.apply_retention(actor=self.founder)
        self.assertEqual((deleted, skipped), (1, 0))
        archived.refresh_from_db()
        unarchived.refresh_from_db()
        self.assertEqual(archived.status, "DELETED")
        self.assertFalse(archived.file.storage.exists(name))
        self.assertEqual(unarchived.status, "ACTIVE")  # never archived -> never deleted
        self.assertTrue(unarchived.file.storage.exists(unarchived.file.name))
        log = RecordingDeletionLog.objects.get()
        self.assertEqual((log.recording_id, log.archive_id, log.file_removed), (archived.pk, archived.archive_id, True))

    def test_retention_skips_when_archive_file_damaged(self):
        cfg = RecordingSettings.load()
        cfg.auto_delete_enabled, cfg.retention_days = True, 30
        cfg.save()
        rec = self.old_recording()
        arc = rs.build_monthly_archive(self.last_month())
        CallRecording.objects.filter(pk=rec.pk).update(uploaded_at=timezone.now() - timedelta(days=400))
        arc.file.storage.delete(arc.file.name)  # archive vanished
        self.assertEqual(rs.apply_retention(), (0, 1))
        rec.refresh_from_db()
        self.assertEqual(rec.status, "ARCHIVED")
        self.assertTrue(rec.file.storage.exists(rec.file.name))
        self.assertFalse(RecordingDeletionLog.objects.exists())

    def test_recent_recordings_are_kept_even_if_archived(self):
        cfg = RecordingSettings.load()
        cfg.auto_delete_enabled, cfg.retention_days = True, 90
        cfg.save()
        rec = self.old_recording()
        rs.build_monthly_archive(self.last_month())
        self.assertEqual(rs.apply_retention(), (0, 0))  # uploaded ~1 month ago < 90 days

    # ---------------- archive access
    def test_archive_pages_roles(self):
        self.old_recording()
        arc = rs.build_monthly_archive(self.last_month())
        for user, code in ((self.founder, 200), (self.manager, 200), (self.head, 200), (self.bde1, 403), (self.hr, 403)):
            self.login(user)
            self.assertEqual(self.client.get("/recordings/archives/").status_code, code, user)
        self.login(self.founder)
        r = self.client.get(f"/recordings/archives/{arc.pk}/download/")
        self.assertEqual((r.status_code, r["Content-Type"]), (200, "application/zip"))
        self.assertEqual(self.client.get("/recordings/deletions/").status_code, 200)
        self.assertEqual(self.client.get("/recordings/settings/").status_code, 200)
        self.login(self.head)  # BDE Lead monitors but cannot download archives / change settings
        self.assertEqual(self.client.get(f"/recordings/archives/{arc.pk}/download/").status_code, 403)
        self.assertEqual(self.client.get("/recordings/settings/").status_code, 403)
        self.assertEqual(self.client.get("/recordings/deletions/").status_code, 403)

    def test_manual_archive_run(self):
        self.old_recording()
        self.login(self.manager)
        m = self.last_month()
        r = self.client.post("/recordings/archives/run/", {"month": f"{m.year}-{m.month:02d}"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(RecordingArchive.objects.get().status, "VERIFIED")
        self.login(self.bde1)
        self.assertEqual(self.client.post("/recordings/archives/run/", {"month": "2026-01"}).status_code, 403)

    def test_deleted_original_gives_clean_404(self):
        rec = self.old_recording()
        rs.build_monthly_archive(self.last_month())
        CallRecording.objects.filter(pk=rec.pk).update(status="DELETED")
        self.login(self.bde1)
        self.assertEqual(self.client.get(f"/recordings/{rec.pk}/stream/").status_code, 404)
        self.assertEqual(self.client.get(f"/recordings/{rec.pk}/").status_code, 200)


# =============================================================================================== smoke: every new URL
class SmokeTests(R5Base):
    URLS = ["/hr/onduty/", "/hr/onduty/new/", "/hr/onduty/approvals/", "/hr/lunch/", "/hr/team-status/", "/hr/requests/new/WFH/", "/meetings/", "/meetings/?view=today", "/meetings/?view=past", "/meetings/?view=upcoming", "/meetings/?mine=1"]

    def test_staff_urls_open(self):
        for u in (self.emp, self.manager, self.hr):
            self.login(u)
            for url in self.URLS:
                self.assertEqual(self.client.get(url).status_code, 200, (u.username, url))

    def test_lead_pages(self):
        for u in (self.founder, self.manager, self.hr, self.lead, self.head, self.tlead):
            self.login(u)
            self.assertEqual(self.client.get("/hr/team-report/").status_code, 200, u.username)

    def test_learning_urls(self):
        for url in ("/learn/tests/", "/learn/tests/new/", "/learn/projects/", "/learn/leave/"):
            for u in (self.trainer, self.tlead, self.founder, self.hr):
                self.login(u)
                want = 403 if (url.endswith("/new/") and u == self.hr) else 200  # trainers create tests; the Founder (super admin) may too
                self.assertEqual(self.client.get(url).status_code, want, (u.username, url))
        for url in ("/learn/validations/", "/learn/projects/", "/learn/projects/new/", "/learn/leave/", "/learn/leave/new/", "/"):
            self.login(self.u1)
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_recordings_urls(self):
        for u in (self.bde1, self.head, self.founder):
            self.login(u)
            self.assertEqual(self.client.get("/recordings/").status_code, 200)
        self.login(self.bde1)
        self.assertEqual(self.client.get("/recordings/upload/").status_code, 200)

    def test_anonymous_is_redirected_everywhere(self):
        for url in self.URLS + ["/learn/tests/", "/learn/validations/", "/recordings/", "/recordings/archives/", "/hr/team-report/"]:
            self.client.logout()
            r = self.client.get(url)
            self.assertEqual(r.status_code, 302, url)
            self.assertIn("/accounts/login/", r["Location"])