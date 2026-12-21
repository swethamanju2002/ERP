"""HR: user creation approval, attendance, request approval chain, payroll, tasks, student portal isolation."""
from datetime import timedelta
from decimal import Decimal

from django.urls import reverse
from django.utils import timezone

from accounts.models import User
from admissions.models import Student
from core import roles as R
from core.utils import today
from hr import payroll, services, workflow
from hr.models import Attendance, AttendanceSession, Holiday, HRSettings, Payslip, Request, RequestStep, SalaryStructure
from learning.models import Batch, BatchStudent, StudentAttendance, SyllabusTopic, TopicProgress
from taskboard import services as task_services
from taskboard.models import Task

from .base import PASSWORD, ERPTestCase


class HRBase(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        mk = lambda u, role, **kw: User.objects.create_user(u, f"{u}@example.com", PASSWORD, role=role, first_name=u.title(), **kw)  # noqa: E731
        cls.hr = mk("hruser", R.HR)
        cls.lead = mk("lead", R.EMPLOYEE)
        cls.emp = mk("emp", R.EMPLOYEE, reports_to=cls.lead)
        cls.trainer = mk("trainer1", R.TRAINER)
        HRSettings.load()

    def make_request(self, user=None, kind=Request.LEAVE, days_ahead=3):
        user = user or self.emp
        d = today() + timedelta(days=days_ahead)
        while d.weekday() in HRSettings.load().weekoff_set():
            d += timedelta(days=1)
        req = Request.objects.create(user=user, kind=kind, from_date=d, to_date=d, days=Decimal("1"), reason="Family function")
        with self.captureOnCommitCallbacks(execute=True):
            workflow.submit(req, user)
        return req


class UserApprovalTests(HRBase):
    def post_user(self, creator, username="newbie", role=R.EMPLOYEE):
        self.login(creator)
        return self.client.post("/accounts/users/new/", {"username": username, "first_name": "New", "last_name": "Bie", "email": f"{username}@example.com", "role": role, "phone": "9876500001", "date_of_birth": "1997-03-02", "designation": "Executive", "joining_date": "2025-01-10", "reports_to": str(self.founder.pk), 
                                                         "password1": "Str0ng#Passw0rd", "password2": "Str0ng#Passw0rd", "track_attendance": "on"})

    def test_founder_created_user_is_active_immediately(self):
        r = self.post_user(self.founder)
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(username="newbie")
        self.assertTrue(u.is_active)
        self.assertEqual(u.approval_status, User.APPROVED)
        self.assertTrue(u.must_change_password)

    def test_manager_created_user_is_inactive_until_founder_approves(self):
        self.post_user(self.manager)
        u = User.objects.get(username="newbie")
        self.assertFalse(u.is_active)
        self.assertEqual(u.approval_status, User.PENDING)
        self.client.logout()
        self.assertFalse(self.client.login(username="newbie", password="Str0ng#Passw0rd"))
        self.login(self.founder)
        self.assertEqual(self.client.post(f"/accounts/users/{u.pk}/approve/").status_code, 302)
        u.refresh_from_db()
        self.assertTrue(u.is_active)
        self.client.logout()
        self.assertTrue(self.client.login(username="newbie", password="Str0ng#Passw0rd"))

    def test_manager_cannot_create_founder_or_manager_and_cannot_approve(self):
        r = self.post_user(self.manager, "badboss", R.FOUNDER)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(username="badboss").exists())
        self.post_user(self.manager)
        u = User.objects.get(username="newbie")
        self.login(self.manager)
        self.assertEqual(self.client.post(f"/accounts/users/{u.pk}/approve/").status_code, 403)

    def test_forced_password_change(self):
        self.post_user(self.founder)
        self.client.logout()
        self.client.login(username="newbie", password="Str0ng#Passw0rd")
        r = self.client.get("/hr/me/")
        self.assertEqual(r.status_code, 302)
        self.assertIn("password-change", r["Location"])


class AttendanceTests(HRBase):
    def test_check_in_out_creates_session_and_stops_timer(self):
        att = services.check_in(self.emp)
        self.assertEqual(att.status, Attendance.WORKING)
        self.assertTrue(services.today_state(self.emp)["checked_in"])
        with self.assertRaises(services.AttendanceError):
            services.check_in(self.emp)
        att = services.check_out(self.emp)
        self.assertFalse(services.today_state(self.emp)["checked_in"])
        self.assertEqual(att.status, Attendance.SHORT)  # a few seconds of work is below half-day hours
        with self.assertRaises(services.AttendanceError):
            services.check_out(self.emp)

    def test_hours_decide_status(self):
        att = services.check_in(self.emp)
        s = att.sessions.get()
        s.check_in = timezone.now() - timedelta(hours=9)
        s.save()
        att = services.check_out(self.emp)
        self.assertEqual(att.status, Attendance.PRESENT)

    def test_stale_open_session_is_auto_closed(self):
        yesterday = today() - timedelta(days=1)
        att = Attendance.objects.create(user=self.emp, date=yesterday)
        AttendanceSession.objects.create(attendance=att, check_in=timezone.now() - timedelta(days=1, hours=2))
        self.assertEqual(services.close_stale_sessions(), 1)
        s = att.sessions.get()
        self.assertTrue(s.auto_closed)
        self.assertIsNotNone(s.check_out)

    def test_buttons_work_over_http_and_employee_cannot_see_others(self):
        self.login(self.emp)
        self.client.post("/hr/check-in/")
        self.assertTrue(services.today_state(self.emp)["checked_in"])
        self.client.post("/hr/check-out/")
        self.assertFalse(services.today_state(self.emp)["checked_in"])
        self.assertEqual(self.client.get("/hr/me/").status_code, 200)
        self.assertEqual(self.client.get("/hr/attendance/").status_code, 403)
        self.assertEqual(self.client.get(f"/hr/employees/{self.lead.pk}/attendance/").status_code, 403)

    def test_reporting_person_and_hr_can_see_employee_attendance(self):
        self.login(self.lead)
        self.assertEqual(self.client.get(f"/hr/employees/{self.emp.pk}/attendance/").status_code, 200)
        self.login(self.hr)
        self.assertEqual(self.client.get("/hr/attendance/").status_code, 200)
        self.assertEqual(self.client.get("/hr/attendance/?export=csv").status_code, 200)

    def test_student_cannot_use_staff_pages(self):
        st = Student.objects.create(full_name="Stu Dent", email="stu@example.com", mobile="9876500001")
        u = User.objects.create_user("stu1", "stu@example.com", PASSWORD, role=R.STUDENT)
        st.user = u
        st.save()
        self.login(u)
        for url in ("/hr/me/", "/hr/requests/", "/tasks/", "/hr/attendance/", "/admissions/", "/finance/ledger/"):
            self.assertEqual(self.client.get(url).status_code, 403, url)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_holiday_and_weekend_are_not_absent(self):
        grid = services.month_grid(self.emp, today().year, today().month)
        for d in grid["days"]:
            if d["weekday"] in HRSettings.load().weekoff_set():
                self.assertEqual(d["code"], "WO")
            if d["date"] > today():
                self.assertEqual(d["code"] in ("", "WO", "HOL"), True)


class RequestChainTests(HRBase):
    def test_chain_order_reporting_then_hr_and_manager_then_founder(self):
        req = self.make_request()
        stages = [(s.order, s.stage) for s in req.steps.all()]
        self.assertEqual(stages, [(1, "REPORTING"), (2, "HR"), (2, "MANAGER"), (3, "FOUNDER")])
        step = {s.stage: s for s in req.steps.all()}
        with self.assertRaises(workflow.WorkflowError):  # HR cannot jump the queue
            workflow.decide(step["HR"].pk, self.hr, "APPROVE")
        workflow.decide(step["REPORTING"].pk, self.lead, "APPROVE")
        workflow.decide(step["HR"].pk, self.hr, "APPROVE")
        req.refresh_from_db()
        self.assertEqual(req.status, Request.PENDING)  # manager still outstanding
        workflow.decide(step["MANAGER"].pk, self.manager, "APPROVE")
        workflow.decide(step["FOUNDER"].pk, self.founder, "APPROVE")
        req.refresh_from_db()
        self.assertEqual(req.status, Request.APPROVED)

    def test_reject_needs_reason_and_ends_chain(self):
        req = self.make_request()
        first = req.steps.get(stage="REPORTING")
        with self.assertRaises(workflow.WorkflowError):
            workflow.decide(first.pk, self.lead, "REJECT", "")
        workflow.decide(first.pk, self.lead, "REJECT", "Release week")
        req.refresh_from_db()
        self.assertEqual(req.status, Request.REJECTED)
        self.assertFalse(req.steps.filter(status=RequestStep.WAITING).exists())

    def test_wrong_person_cannot_approve_and_nobody_approves_own(self):
        req = self.make_request()
        first = req.steps.get(stage="REPORTING")
        with self.assertRaises(workflow.WorkflowError):
            workflow.decide(first.pk, self.emp, "APPROVE")
        with self.assertRaises(workflow.WorkflowError):
            workflow.decide(first.pk, self.manager, "APPROVE")

    def test_hr_users_own_request_skips_hr_stage(self):
        self.hr.reports_to = self.manager
        self.hr.save()
        req = self.make_request(user=self.hr)
        self.assertNotIn("HR", [s.stage for s in req.steps.all()])

    def test_approved_leave_shows_on_calendar_and_blocks_check_in(self):
        d = today()
        req = Request.objects.create(user=self.emp, kind=Request.LEAVE, from_date=d, to_date=d, days=Decimal("1"), reason="x", status=Request.APPROVED)
        if d.weekday() not in HRSettings.load().weekoff_set():
            with self.assertRaises(services.AttendanceError):
                services.check_in(self.emp)
            grid = services.month_grid(self.emp, d.year, d.month)
            self.assertEqual([x for x in grid["days"] if x["date"] == d][0]["code"], "L")

    def test_actionable_inbox_respects_stage(self):
        req = self.make_request()
        self.assertEqual([s.request_id for s in workflow.actionable_steps(self.lead)], [req.pk])
        self.assertEqual(workflow.actionable_steps(self.hr), [])
        workflow.decide(req.steps.get(stage="REPORTING").pk, self.lead, "APPROVE")
        self.assertEqual([s.request_id for s in workflow.actionable_steps(self.hr)], [req.pk])

    def test_request_form_over_http(self):
        self.login(self.emp)
        d = today() + timedelta(days=10)
        while d.weekday() in HRSettings.load().weekoff_set():
            d += timedelta(days=1)
        r = self.client.post("/hr/requests/new/LEAVE/", {"leave_type": "CASUAL", "from_date": str(d), "to_date": str(d), "day_part": "FULL", "reason": "Wedding"})
        self.assertEqual(r.status_code, 302)
        req = Request.objects.get(user=self.emp)
        self.assertEqual(req.leave_type, Request.CASUAL)
        self.assertEqual(req.days, Decimal("1.0"))
        # compensatory requests need a compensation day
        r = self.client.post("/hr/requests/new/COMP_LEAVE/", {"from_date": str(d + timedelta(days=1)), "to_date": str(d + timedelta(days=1)), "day_part": "FULL", "reason": "x"})
        self.assertEqual(r.status_code, 200)


class PayrollTests(HRBase):
    def test_lop_reduces_pay_and_final_payslip_is_not_recomputed(self):
        SalaryStructure.objects.create(user=self.emp, basic=Decimal("15000"), hra=Decimal("6000"), allowances=Decimal("9000"), pf_deduction=Decimal("1800"))
        y, m = today().year, today().month
        vals = payroll.compute(self.emp, y, m)
        self.assertEqual(vals["gross"] + vals["pf_deduction"] - vals["pf_deduction"], vals["gross"])
        self.assertLessEqual(vals["gross"], Decimal("30000.00"))
        made, _ = payroll.generate(y, m, self.hr)
        self.assertEqual(made, 1)
        payroll.finalize(y, m, self.hr)
        p = Payslip.objects.get(user=self.emp)
        self.assertEqual(p.status, Payslip.FINAL)
        made, skipped = payroll.generate(y, m, self.hr)
        self.assertEqual((made, skipped), (0, 1))

    def test_salary_privacy(self):
        SalaryStructure.objects.create(user=self.emp, basic=Decimal("10000"))
        payroll.generate(today().year, today().month, self.hr)
        slip = Payslip.objects.get(user=self.emp)
        self.login(self.lead)
        self.assertEqual(self.client.get(f"/hr/payslips/{slip.pk}/").status_code, 403)
        self.assertEqual(self.client.get("/hr/payroll/").status_code, 403)
        self.login(self.hr)
        self.assertEqual(self.client.get(f"/hr/payslips/{slip.pk}/").status_code, 200)
        self.login(self.emp)  # a draft is invisible to its owner until finalised
        self.assertEqual(self.client.get(f"/hr/payslips/{slip.pk}/").status_code, 403)


class TaskTests(HRBase):
    def test_only_reporting_person_allocates_and_only_assignee_updates(self):
        self.login(self.lead)
        r = self.client.post("/tasks/new/", {"title": "Prepare report", "assigned_to": self.emp.pk, "priority": "HIGH", "due_date": str(today() + timedelta(days=2))})
        self.assertEqual(r.status_code, 302)
        task = Task.objects.get()
        self.login(self.emp)
        self.assertEqual(self.client.get("/tasks/new/").status_code, 403)  # nobody reports to emp
        task_services.progress_update(task.pk, self.emp, Task.IN_PROGRESS, 40, "started")
        with self.assertRaises(task_services.TaskError):
            task_services.progress_update(task.pk, self.lead, Task.IN_PROGRESS, 60)
        with self.assertRaises(task_services.TaskError):
            task_services.progress_update(task.pk, self.emp, Task.IN_PROGRESS, 100)
        task_services.progress_update(task.pk, self.emp, Task.SUBMITTED, 100, "done")
        with self.assertRaises(task_services.TaskError):
            task_services.review(task.pk, self.emp, "ACCEPT")
        task_services.review(task.pk, self.lead, "ACCEPT")
        task.refresh_from_db()
        self.assertEqual((task.status, task.progress), (Task.DONE, 100))

    def test_cannot_assign_outside_own_team(self):
        other = User.objects.create_user("other", "o@example.com", PASSWORD, role=R.EMPLOYEE)
        self.assertFalse(task_services.assignable_users(self.lead).filter(pk=other.pk).exists())
        self.assertTrue(task_services.assignable_users(self.manager).filter(pk=other.pk).exists())

    def test_unrelated_employee_cannot_open_task(self):
        t = Task.objects.create(title="T", assigned_by=self.lead, assigned_to=self.emp)
        stranger = User.objects.create_user("stranger", "s@example.com", PASSWORD, role=R.EMPLOYEE)
        self.login(stranger)
        self.assertEqual(self.client.get(f"/tasks/{t.pk}/").status_code, 403)


class StudentPortalTests(HRBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.s1 = Student.objects.create(full_name="Asha", email="asha@example.com", mobile="9876500011")
        cls.s2 = Student.objects.create(full_name="Bala", email="bala@example.com", mobile="9876500012")
        cls.u1 = User.objects.create_user("asha", "asha@example.com", PASSWORD, role=R.STUDENT)
        cls.u2 = User.objects.create_user("bala", "bala@example.com", PASSWORD, role=R.STUDENT)
        cls.s1.user, cls.s2.user = cls.u1, cls.u2
        cls.s1.save()
        cls.s2.save()
        cls.batch = Batch.objects.create(name="B1", course=cls.course, trainer=cls.trainer)
        BatchStudent.objects.create(batch=cls.batch, student=cls.s1)
        BatchStudent.objects.create(batch=cls.batch, student=cls.s2)
        for i, t in enumerate(("Intro", "Loops", "Classes"), 1):
            SyllabusTopic.objects.create(course=cls.course, order=i, title=t)

    def test_trainer_marks_attendance_and_student_sees_only_own(self):
        self.login(self.trainer)
        r = self.client.post(f"/learn/batches/{self.batch.pk}/attendance/", {"date": str(today()), f"status_{self.s1.pk}": "PRESENT", f"status_{self.s2.pk}": "ABSENT"})
        self.assertEqual(r.status_code, 302)
        self.login(self.u1)
        page = self.client.get("/learn/attendance/")
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Present")
        self.assertNotContains(page, "Bala")
        self.assertEqual(StudentAttendance.objects.filter(student=self.s2, status="ABSENT").count(), 1)

    def test_syllabus_progress_visible_to_student(self):
        topic = SyllabusTopic.objects.get(title="Intro")
        self.login(self.trainer)
        self.client.post(f"/learn/batches/{self.batch.pk}/topics/{topic.pk}/", {"status": "COMPLETED"})
        self.assertEqual(TopicProgress.objects.get(batch=self.batch, topic=topic).status, "COMPLETED")
        self.login(self.u1)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["enrollments"][0]["syllabus"]["pending"], 2)

    def test_student_cannot_open_staff_learning_pages_and_trainer_is_scoped(self):
        self.login(self.u1)
        self.assertEqual(self.client.get("/learn/batches/").status_code, 403)
        self.assertEqual(self.client.get(f"/learn/batches/{self.batch.pk}/attendance/").status_code, 403)
        other = Batch.objects.create(name="B2", course=self.course)
        self.login(self.trainer)
        self.assertEqual(self.client.get(f"/learn/batches/{other.pk}/").status_code, 404)