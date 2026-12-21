"""Round 2: full role hierarchy, lunch break, attendance corrections, task files + overdue escalation, lead pipeline, weekly targets + incentives, trainer hub."""
import io
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone
from openpyxl import Workbook

from accounts.models import User
from core import roles as R
from core.models import EmailLog
from core.utils import today
from hr import payroll, services, workflow
from hr.models import Attendance, AttendanceSession, HRSettings, Request, SalaryStructure
from leads import services as lead_services
from leads.models import Lead, LeadActivity
from taskboard import services as task_services
from taskboard.models import Task, TaskAttachment
from targets import services as target_services
from targets.models import Target

from .base import PASSWORD, ERPTestCase, png_bytes
from .test_hr import HRBase


def aware(d, h, m=0):
    return timezone.make_aware(datetime.combine(d, time(h, m)))


class RoleHierarchyTests(HRBase):
    NEW_ROLES = [R.TECH_LEAD, R.TEAM_LEAD, R.DEVELOPER, R.INTERN, R.TEST_LEAD, R.TESTER, R.TRAINER_LEAD, R.TRAINER, R.OFFICE_ADMIN, R.EMPLOYEE]

    def test_every_staff_role_gets_a_working_home_page_attendance_and_tasks(self):
        for role in self.NEW_ROLES:
            u = User.objects.create_user(f"u_{role.lower()}", f"{role}@example.com", PASSWORD, role=role)
            self.login(u)
            for url in ("/", "/hr/me/", "/tasks/", "/hr/requests/"):
                self.assertEqual(self.client.get(url).status_code, 200, f"{role} {url}")

    def test_labels_match_the_organisation_chart(self):
        labels = dict(R.CHOICES)
        self.assertEqual(labels[R.BDE_HEAD], "BDE Lead")
        self.assertEqual(labels[R.TRAINER_LEAD], "Technical Trainers Lead")
        self.assertEqual(labels[R.TEST_LEAD], "Testing Team Lead")
        self.assertIn(R.OFFICE_ADMIN, R.STAFF)
        self.assertNotIn(R.STUDENT, R.STAFF)

    def test_manager_can_create_a_new_role_but_still_needs_founder_approval(self):
        self.login(self.manager)
        r = self.client.post("/accounts/users/new/", {"username": "tl1", "first_name": "T", "last_name": "L", "email": "tl1@example.com", "role": R.TECH_LEAD, "phone": "9876500001", "date_of_birth": "1997-03-02", "designation": "Executive", "joining_date": "2025-01-10", "reports_to": str(self.founder.pk), 
                                                      "password1": "Str0ng#Passw0rd", "password2": "Str0ng#Passw0rd", "track_attendance": "on"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(User.objects.get(username="tl1").approval_status, User.PENDING)


class LunchTests(HRBase):
    def test_lunch_button_flow_and_single_lunch_rule(self):
        services.check_in(self.emp)
        self.assertTrue(services.today_state(self.emp)["can_lunch"])
        services.start_lunch(self.emp)
        st = services.today_state(self.emp)
        self.assertEqual(st["state"], "LUNCH")
        self.assertIsNone(st["live_since"])  # the work clock is paused
        with self.assertRaises(services.AttendanceError):
            services.check_in(self.emp)
        services.end_lunch(self.emp)
        self.assertEqual(services.today_state(self.emp)["state"], "WORKING")
        with self.assertRaises(services.AttendanceError):
            services.start_lunch(self.emp)  # one lunch per day
        services.check_out(self.emp)
        kinds = list(Attendance.objects.get(user=self.emp, date=today()).sessions.values_list("kind", flat=True))
        self.assertEqual(kinds, ["WORK", "LUNCH", "WORK"])

    def test_check_out_while_on_lunch_ends_the_day(self):
        services.check_in(self.emp)
        services.start_lunch(self.emp)
        services.check_out(self.emp)
        self.assertEqual(services.today_state(self.emp)["state"], "OUT")

    def test_worked_hours_exclude_recorded_lunch(self):
        d = today()
        att = Attendance.objects.create(user=self.emp, date=d)
        for kind, a, b in (("WORK", (9, 0), (13, 0)), ("LUNCH", (13, 0), (14, 0)), ("WORK", (14, 0), (18, 0))):
            AttendanceSession.objects.create(attendance=att, kind=kind, check_in=aware(d, *a), check_out=aware(d, *b))
        att = services.recompute(att)
        self.assertEqual(att.worked_seconds, 8 * 3600)
        self.assertEqual(att.lunch_seconds, 3600)
        self.assertFalse(att.lunch_auto)
        self.assertEqual(att.status, Attendance.PRESENT)

    def test_lunch_is_deducted_automatically_when_not_recorded(self):
        d = today()
        att = Attendance.objects.create(user=self.emp, date=d)
        AttendanceSession.objects.create(attendance=att, check_in=aware(d, 9), check_out=aware(d, 18))
        att = services.recompute(att)
        self.assertEqual(att.worked_seconds, 8 * 3600)
        self.assertTrue(att.lunch_auto)

    def test_lunch_http_endpoints(self):
        self.login(self.emp)
        self.client.post("/hr/check-in/")
        self.client.post("/hr/lunch/start/")
        self.assertEqual(services.today_state(self.emp)["state"], "LUNCH")
        self.client.post("/hr/lunch/end/")
        self.assertEqual(services.today_state(self.emp)["state"], "WORKING")


class AttendanceCorrectionTests(HRBase):
    def test_missed_check_in_out_goes_to_hr_only_and_is_applied_on_approval(self):
        self.login(self.emp)
        d = today() - timedelta(days=2)
        r = self.client.post("/hr/requests/new/REGULARIZE/", {"from_date": str(d), "start_time": "09:30", "end_time": "18:30", "reason": "Forgot to check in and out"})
        self.assertEqual(r.status_code, 302)
        req = Request.objects.get(user=self.emp, kind=Request.REGULARIZE)
        self.assertEqual([s.stage for s in req.steps.all()], ["HR"])
        self.assertFalse(Attendance.objects.filter(user=self.emp, date=d).exists())  # nothing counts until HR accepts
        workflow.decide(req.steps.get().pk, self.hr, "APPROVE")
        att = Attendance.objects.get(user=self.emp, date=d)
        self.assertEqual(att.status, Attendance.PRESENT)  # 9h minus automatic 1h lunch = 8h
        self.assertEqual(att.sessions.count(), 1)

    def test_duplicate_open_correction_for_same_day_is_refused(self):
        self.login(self.emp)
        d = str(today() - timedelta(days=1))
        data = {"from_date": d, "start_time": "09:30", "end_time": "18:30", "reason": "x"}
        self.client.post("/hr/requests/new/REGULARIZE/", data)
        r = self.client.post("/hr/requests/new/REGULARIZE/", data)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Request.objects.filter(kind=Request.REGULARIZE).count(), 1)

    def test_future_date_and_bad_times_are_refused(self):
        self.login(self.emp)
        r = self.client.post("/hr/requests/new/REGULARIZE/", {"from_date": str(today() + timedelta(days=1)), "start_time": "09:00", "end_time": "18:00", "reason": "x"})
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/hr/requests/new/REGULARIZE/", {"from_date": str(today()), "start_time": "18:00", "end_time": "09:00", "reason": "x"})
        self.assertEqual(r.status_code, 200)

    def test_lead_cannot_approve_a_correction(self):
        req = Request.objects.create(user=self.emp, kind=Request.REGULARIZE, from_date=today() - timedelta(days=1), to_date=today() - timedelta(days=1), start_time=time(9, 30), end_time=time(18, 30), reason="x")
        workflow.build_steps(req)
        with self.assertRaises(workflow.WorkflowError):
            workflow.decide(req.steps.get().pk, self.lead, "APPROVE")


class TaskFileTests(HRBase):
    def voice(self):
        return SimpleUploadedFile("voice-note.webm", b"\x1aE\xdf\xa3" + b"\x00" * 200, content_type="audio/webm")

    def test_voice_note_image_and_document_upload_and_secure_download(self):
        self.login(self.lead)
        pdf = SimpleUploadedFile("brief.pdf", b"%PDF-1.4\n%fake but valid header\n", content_type="application/pdf")
        img = SimpleUploadedFile("shot.png", png_bytes(), content_type="image/png")
        r = self.client.post("/tasks/new/", {"title": "Fix login page", "assigned_to": self.emp.pk, "priority": "HIGH", "voice_note": self.voice(), "attachments": [pdf, img]})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        task = Task.objects.get()
        self.assertEqual(sorted(task.attachments.values_list("kind", flat=True)), ["DOCUMENT", "IMAGE", "VOICE"])
        voice = task.attachments.get(kind="VOICE")
        self.login(self.emp)
        resp = self.client.get(f"/tasks/files/{voice.pk}/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("inline", resp["Content-Disposition"])
        self.assertEqual(resp["X-Content-Type-Options"], "nosniff")
        b"".join(resp.streaming_content)
        doc = task.attachments.get(kind="DOCUMENT")
        self.assertIn("attachment", self.client.get(f"/tasks/files/{doc.pk}/")["Content-Disposition"])
        stranger = User.objects.create_user("nosy", "n@example.com", PASSWORD, role=R.EMPLOYEE)
        self.login(stranger)
        self.assertEqual(self.client.get(f"/tasks/files/{voice.pk}/").status_code, 403)

    def test_dangerous_or_fake_files_are_rejected_by_content(self):
        self.login(self.lead)
        exe = SimpleUploadedFile("run.exe", b"MZ\x90\x00\x03\x00\x00\x00", content_type="application/octet-stream")
        fake_png = SimpleUploadedFile("pic.png", b"<script>alert(1)</script>", content_type="image/png")
        for bad in (exe, fake_png):
            r = self.client.post("/tasks/new/", {"title": "x", "assigned_to": self.emp.pk, "priority": "LOW", "attachments": [bad]})
            self.assertEqual(r.status_code, 200)
        self.assertEqual(Task.objects.count(), 0)

    def test_assignee_can_attach_proof_with_progress(self):
        t = Task.objects.create(title="T", assigned_by=self.lead, assigned_to=self.emp)
        task_services.progress_update(t.pk, self.emp, Task.IN_PROGRESS, 50, "half done", [SimpleUploadedFile("proof.png", png_bytes())], self.voice())
        self.assertEqual(t.attachments.count(), 2)

    def test_hr_cannot_add_files_to_a_task(self):
        t = Task.objects.create(title="T", assigned_by=self.lead, assigned_to=self.emp)
        with self.assertRaises(task_services.TaskError):
            task_services.add_attachments(t.pk, self.hr, [SimpleUploadedFile("a.png", png_bytes())], None)


class OverdueTests(HRBase):
    def test_first_overdue_day_emails_employee_and_reporting_person_then_escalates(self):
        t1 = Task.objects.create(title="Late one", assigned_by=self.lead, assigned_to=self.emp, due_date=today() - timedelta(days=1), status=Task.IN_PROGRESS)
        n1, n2 = task_services.send_overdue_notices()
        self.assertEqual((n1, n2), (1, 0))
        sent = set(EmailLog.objects.filter(email_type="TASK_OVERDUE").values_list("recipient", flat=True))
        self.assertEqual(sent, {self.emp.email, self.lead.email})
        t1.refresh_from_db()
        self.assertEqual(t1.overdue_level, 1)
        self.assertEqual(task_services.send_overdue_notices(), (0, 0))  # not twice on the same day
        t2 = Task.objects.create(title="Very late", assigned_by=self.lead, assigned_to=self.emp, due_date=today() - timedelta(days=5), status=Task.TODO)
        EmailLog.objects.all().delete()
        self.assertEqual(task_services.send_overdue_notices(on=today() + timedelta(days=1)), (1, 1))  # the 2-day-late task gets a reminder, the 6-day-late task is escalated
        sent = set(EmailLog.objects.filter(email_type="TASK_OVERDUE").values_list("recipient", flat=True))
        self.assertTrue({self.hr.email, self.manager.email, self.founder.email, self.emp.email, self.lead.email} <= sent)
        t2.refresh_from_db()
        self.assertEqual(t2.overdue_level, 2)

    def test_submitted_or_done_tasks_are_never_overdue_mail(self):
        Task.objects.create(title="Waiting review", assigned_by=self.lead, assigned_to=self.emp, due_date=today() - timedelta(days=9), status=Task.SUBMITTED)
        Task.objects.create(title="Done", assigned_by=self.lead, assigned_to=self.emp, due_date=today() - timedelta(days=9), status=Task.DONE)
        self.assertEqual(task_services.send_overdue_notices(), (0, 0))

    def test_extending_the_due_date_resets_the_overdue_state(self):
        t = Task.objects.create(title="T", assigned_by=self.lead, assigned_to=self.emp, due_date=today() - timedelta(days=2), status=Task.TODO, overdue_level=2, last_overdue_notice=today())
        task_services.extend_due(t.pk, self.lead, today() + timedelta(days=3), "customer delayed")
        t.refresh_from_db()
        self.assertEqual((t.overdue_level, t.last_overdue_notice), (0, None))
        with self.assertRaises(task_services.TaskError):
            task_services.extend_due(t.pk, self.emp, today() + timedelta(days=9))


class LeadTests(HRBase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.bde1.reports_to = cls.head
        cls.bde1.save()
        cls.bde2.reports_to = cls.head
        cls.bde2.save()

    def sheet(self, rows, header=("Name", "Mobile", "Email", "City", "Course", "College")):
        wb = Workbook()
        ws = wb.active
        ws.append(list(header))
        for r in rows:
            ws.append(list(r))
        buf = io.BytesIO()
        wb.save(buf)
        return SimpleUploadedFile("leads.xlsx", buf.getvalue(), content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")

    def test_sheet_import_maps_columns_skips_duplicates_and_invalid_rows(self):
        f = self.sheet([("Asha", "98765 43210", "a@example.com", "Chennai", "Python Full Stack", "ABC"), ("Asha again", "+91 9876543210", "", "", "", ""), ("Bad", "123", "", "", "", ""),
                        ("Cara", "9876500002", "not-an-email", "", "", ""), ("Dev", "9876500003", "", "Madurai", "Unknown Course", "")])
        parsed = lead_services.parse_sheet(f, Lead.TRAINING)
        self.assertEqual(parsed["counts"], {"valid": 2, "duplicate": 1, "invalid": 2})
        batch = lead_services.import_sheet(self.manager, parsed, line=Lead.TRAINING, name="Nov drive", file_name="leads.xlsx", source="Excel", team_lead=self.head)
        self.assertEqual((batch.imported, batch.duplicates, batch.invalid), (2, 1, 2))
        leads = Lead.objects.filter(batch=batch)
        self.assertEqual(leads.count(), 2)
        self.assertTrue(all(l.team_lead_id == self.head.pk and l.owner_id is None for l in leads))
        self.assertEqual(leads.get(name="Asha").course_id, self.course.pk)
        self.assertIn("Unknown Course", leads.get(name="Dev").notes)  # unmatched course text is kept
        # a second upload of the same numbers imports nothing
        again = lead_services.parse_sheet(self.sheet([("Asha", "9876543210", "", "", "", "")]), Lead.TRAINING)
        self.assertEqual(again["counts"]["duplicate"], 1)

    def test_founder_and_manager_can_be_the_assignee_of_an_uploaded_sheet(self):
        self.assertIn(self.manager, lead_services.assignable_targets(self.founder))
        self.assertIn(self.founder, lead_services.assignable_targets(self.manager))
        self.assertIn(self.founder, lead_services.assignable_targets(self.founder))  # a Founder / Manager can assign leads to themselves
        self.assertIn(self.manager, lead_services.assignable_targets(self.manager))
        self.assertNotIn(self.founder, lead_services.assignable_targets(self.head))  # a BDE Lead still only hands leads to their own team
        parsed = lead_services.parse_sheet(self.sheet([("Mani", "9876522222", "", "", "", "")]), Lead.TRAINING)
        batch = lead_services.import_sheet(self.founder, parsed, line=Lead.TRAINING, name="For manager", file_name="m.xlsx", source="Excel", owner=self.manager)
        lead = Lead.objects.get(batch=batch)
        self.assertEqual((lead.owner, lead.assigned_by), (self.manager, self.founder))
        mine = lead_services.parse_sheet(self.sheet([("Self", "9876533333", "", "", "", "")]), Lead.TRAINING)
        b2 = lead_services.import_sheet(self.founder, mine, line=Lead.TRAINING, name="Mine", file_name="s.xlsx", source="Excel", owner=self.founder)
        self.assertEqual(Lead.objects.get(batch=b2).owner, self.founder)
        self.assertEqual(lead_services.assign(self.founder, [Lead.objects.get(batch=batch).pk], self.founder), 1)  # re-assign an existing lead to myself
        # and the dropdown on the upload page lists them
        self.login(self.founder)
        self.assertIn(self.manager.get_full_name() or self.manager.username, self.client.get("/leads/import/").content.decode())

    def test_same_phone_can_exist_once_per_business_line(self):
        a = lead_services.parse_sheet(self.sheet([("Ravi", "9876511111", "", "", "", "")]), Lead.TRAINING)
        lead_services.import_sheet(self.manager, a, line=Lead.TRAINING, name="t", file_name="a.xlsx", source="Excel")
        b = lead_services.parse_sheet(self.sheet([("Ravi", "9876511111", "", "", "", "")], header=("Name", "Phone", "Email", "City", "Company", "Designation")), Lead.SERVICES)
        self.assertEqual(b["counts"]["valid"], 1)

    def test_sheet_without_name_and_phone_columns_is_refused(self):
        with self.assertRaises(lead_services.LeadError):
            lead_services.parse_sheet(self.sheet([("x", "y")], header=("Foo", "Bar")), Lead.TRAINING)

    def test_only_xlsx_or_csv_are_accepted(self):
        with self.assertRaises(lead_services.LeadError):
            lead_services.parse_sheet(SimpleUploadedFile("leads.exe", b"MZ\x00\x00"), Lead.TRAINING)
        csv_file = SimpleUploadedFile("leads.csv", b"Name,Phone\nAsha,9876544444\n")
        self.assertEqual(lead_services.parse_sheet(csv_file, Lead.TRAINING)["counts"]["valid"], 1)

    def make_leads(self, n=4, **kw):
        return [Lead.objects.create(line=Lead.TRAINING, name=f"L{i}", phone=f"98700{i:05d}", **kw) for i in range(n)]

    def test_assignment_chain_founder_to_lead_to_team_member(self):
        leads = self.make_leads(2)
        ids = [l.pk for l in leads]
        self.assertEqual(lead_services.assign(self.founder, ids, self.head), 2)
        self.assertTrue(all(Lead.objects.get(pk=i).team_lead_id == self.head.pk for i in ids))
        self.assertEqual(lead_services.assign(self.head, ids, self.bde1), 2)
        l = Lead.objects.get(pk=ids[0])
        self.assertEqual((l.owner_id, l.team_lead_id), (self.bde1.pk, self.head.pk))
        with self.assertRaises(lead_services.LeadError):
            lead_services.assign(self.bde1, ids, self.bde2)  # executives cannot hand leads on
        with self.assertRaises(lead_services.LeadError):
            lead_services.assign(self.head, ids, self.bde3)  # bde3 is not in this lead's team (no reports_to)
        self.assertEqual(l.activities.filter(kind=LeadActivity.ASSIGN).count(), 2)

    def test_founder_and_manager_can_assign_straight_to_an_intern_or_employee(self):
        intern = User.objects.create_user("intern", "i@example.com", PASSWORD, role=R.INTERN, reports_to=self.head)
        lead = self.make_leads(1)[0]
        lead_services.assign(self.manager, [lead.pk], intern)
        lead.refresh_from_db()
        self.assertEqual((lead.owner_id, lead.team_lead_id), (intern.pk, self.head.pk))

    def test_share_out_equally_balances_the_team(self):
        leads = self.make_leads(4, team_lead=self.head)
        result = lead_services.distribute_evenly(self.head, [l.pk for l in leads])
        self.assertEqual(sorted(result.values()), [2, 2])

    def test_visibility_is_scoped(self):
        mine, theirs = self.make_leads(2)
        mine.owner = self.bde1
        mine.team_lead = self.head
        mine.save()
        theirs.owner = self.bde2
        theirs.team_lead = self.head
        theirs.save()
        self.login(self.bde1)
        self.assertEqual(self.client.get(f"/leads/{mine.pk}/").status_code, 200)
        self.assertEqual(self.client.get(f"/leads/{theirs.pk}/").status_code, 403)
        self.login(self.head)
        self.assertEqual(self.client.get(f"/leads/{theirs.pk}/").status_code, 200)
        self.login(self.founder)
        self.assertEqual(self.client.get("/leads/list/").status_code, 200)
        self.login(self.finance)
        self.assertEqual(self.client.get("/leads/").status_code, 403)
        self.login(self.bde1)
        self.assertEqual(self.client.get("/leads/import/").status_code, 403)  # only Founder/Manager upload sheets

    def test_conversation_needs_a_next_follow_up_and_moves_new_to_contacted(self):
        lead = self.make_leads(1, owner=self.bde1, team_lead=self.head)[0]
        self.login(self.bde1)
        r = self.client.post(f"/leads/{lead.pk}/log/", {"kind": "CALL", "direction": "OUT", "outcome": "CONNECTED", "summary": "Spoke about the course"})
        self.assertEqual(LeadActivity.objects.filter(lead=lead, kind="CALL").count(), 0)
        nf = today() + timedelta(days=2)
        self.client.post(f"/leads/{lead.pk}/log/", {"kind": "CALL", "direction": "OUT", "outcome": "INTERESTED", "summary": "Spoke about the course", "next_follow_up": str(nf), "new_status": "QUALIFIED"})
        lead.refresh_from_db()
        self.assertEqual((lead.status, lead.next_follow_up), ("QUALIFIED", nf))
        kinds = list(lead.activities.values_list("kind", flat=True))
        self.assertIn("CALL", kinds)
        self.assertIn("STATUS", kinds)

    def test_lost_needs_a_reason_and_won_clears_follow_up(self):
        lead = self.make_leads(1, owner=self.bde1, next_follow_up=today())[0]
        with self.assertRaises(lead_services.LeadError):
            lead_services.change_status(lead, self.bde1, Lead.LOST)
        lead_services.change_status(lead, self.bde1, Lead.WON, deal_value=Decimal("45000"))
        lead.refresh_from_db()
        self.assertEqual((lead.status, lead.next_follow_up, lead.deal_value), ("WON", None, Decimal("45000.00")))

    def test_duplicate_phone_blocks_manual_creation(self):
        self.make_leads(1)
        self.login(self.bde1)
        data = {"name": "Dup", "phone": "9870000000", "source": "WALKIN", "priority": "WARM"}
        r = self.client.post("/leads/new/TRAINING/", data)
        self.assertEqual(r.status_code, 200)
        data["phone"] = "9870099999"
        self.assertEqual(self.client.post("/leads/new/TRAINING/", data).status_code, 302)
        self.assertEqual(Lead.objects.get(phone="9870099999").owner_id, self.bde1.pk)

    def test_followup_digest_is_sent_once_per_day(self):
        self.make_leads(2, owner=self.bde1, team_lead=self.head, next_follow_up=today() - timedelta(days=1))
        sent = lead_services.send_followup_digests()
        self.assertGreaterEqual(sent, 1)
        self.assertEqual(lead_services.send_followup_digests(), 0)

    def test_import_wizard_end_to_end_over_http(self):
        self.login(self.manager)
        f = self.sheet([("Asha", "9876511222", "", "", "Python Full Stack", "ABC")])
        r = self.client.post("/leads/import/", {"line": "TRAINING", "file": f, "batch_name": "Test drive", "assign_to": self.head.pk})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.context["preview"]["counts"]["valid"], 1)
        self.assertEqual(Lead.objects.count(), 0)  # nothing saved until confirmed
        r = self.client.post("/leads/import/confirm/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(Lead.objects.get().team_lead_id, self.head.pk)

    def test_templates_download_for_both_businesses(self):
        self.login(self.founder)
        for line in ("TRAINING", "SERVICES"):
            self.assertEqual(self.client.get(f"/leads/import/template/{line}/").status_code, 200)


class WeeklyTargetIncentiveTests(HRBase):
    def last_week(self):
        return target_services.period_bounds(Target.WEEK, today() - timedelta(days=7))

    def test_week_runs_monday_to_sunday(self):
        from datetime import date

        s, e = target_services.period_bounds(Target.WEEK, date(2026, 11, 12))
        self.assertEqual((s, e), (date(2026, 11, 9), date(2026, 11, 15)))

    def make_target(self, **kw):
        s, e = self.last_week()
        base = dict(scope=Target.BDE, bde=self.bde1, metric=Target.REVENUE, period_type=Target.WEEK, period_start=s, period_end=e, target_value=Decimal("100000"), incentive_percent=Decimal("5"))
        base.update(kw)
        return Target.objects.create(**base)

    def test_incentive_is_percent_of_achieved_revenue_once_target_is_met(self):
        t = self.make_target()
        with mock.patch("targets.services.actual_for", return_value=Decimal("120000")):
            self.assertEqual(target_services.incentive_amount(t), Decimal("6000.00"))
        with mock.patch("targets.services.actual_for", return_value=Decimal("90000")):
            self.assertEqual(target_services.incentive_amount(t), Decimal("0.00"))  # below 100 %
        t.incentive_min_achievement = Decimal("80")
        with mock.patch("targets.services.actual_for", return_value=Decimal("90000")):
            self.assertEqual(target_services.incentive_amount(t), Decimal("4500.00"))

    def test_incentive_lands_in_the_salary_of_the_month_the_week_ended(self):
        t = self.make_target()
        SalaryStructure.objects.create(user=self.bde1, basic=Decimal("30000"))
        y, m = t.period_end.year, t.period_end.month
        with mock.patch("targets.services.actual_for", return_value=Decimal("120000")):
            vals = payroll.compute(self.bde1, y, m)
        self.assertEqual(vals["incentive"], Decimal("6000.00"))
        self.assertIn("5%", vals["incentive_note"])
        self.assertEqual(vals["net"], vals["gross"] + Decimal("6000.00") - vals["pf_deduction"] - vals["tax_deduction"] - vals["other_deduction"])

    def test_team_target_pays_the_bde_lead_and_open_periods_pay_nothing(self):
        s, e = target_services.period_bounds(Target.WEEK, today())
        open_t = self.make_target(period_start=s, period_end=e)
        self.assertEqual(target_services.incentives_for_user(self.bde1, s, e), [])  # the week is not over yet
        team_t = self.make_target(scope=Target.TEAM, bde=None, team=self.team)
        with mock.patch("targets.services.actual_for", return_value=Decimal("200000")):
            items = target_services.incentives_for_user(self.head, *self.last_week())
        self.assertEqual([(x[0].pk, x[1]) for x in items], [(team_t.pk, Decimal("10000.00"))])
        self.assertEqual(open_t.pk is not None, True)

    def test_form_refuses_incentive_on_non_revenue_or_org_targets(self):
        from targets.forms import TargetForm

        base = {"scope": "BDE", "bde": self.bde1.pk, "metric": "ADMISSIONS", "period_type": "WEEK", "period_date": str(today()), "target_value": "5", "incentive_percent": "5", "incentive_min_achievement": "100"}
        self.assertFalse(TargetForm(base).is_valid())
        base.update(metric="REVENUE", scope="ORG", bde="")
        self.assertFalse(TargetForm(base).is_valid())
        base.update(scope="BDE", bde=self.bde1.pk)
        self.assertTrue(TargetForm(base).is_valid(), TargetForm(base).errors)


class TrainerHubTests(HRBase):
    def test_trainer_sees_own_batches_and_lead_sees_all(self):
        from learning.models import Batch

        lead = User.objects.create_user("tlead", "tl@example.com", PASSWORD, role=R.TRAINER_LEAD)
        Batch.objects.create(name="Mine", course=self.course, trainer=self.trainer)
        Batch.objects.create(name="Theirs", course=self.course)
        self.login(self.trainer)
        r = self.client.get("/learn/trainer/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual([x["batch"].name for x in r.context["rows"]], ["Mine"])
        self.login(lead)
        r = self.client.get("/learn/trainer/")
        self.assertEqual(sorted(x["batch"].name for x in r.context["rows"]), ["Mine", "Theirs"])
        self.assertEqual(self.client.get("/learn/batches/new/").status_code, 200)  # the Trainers Lead creates batches
        self.login(self.trainer)
        self.assertEqual(self.client.get("/learn/batches/new/").status_code, 403)  # ordinary trainers do not
        self.login(self.emp)
        self.assertEqual(self.client.get("/learn/trainer/").status_code, 403)

    def test_class_note_reaches_the_student(self):
        from admissions.models import Student
        from learning.models import Batch, BatchStudent

        b = Batch.objects.create(name="B", course=self.course, trainer=self.trainer)
        st = Student.objects.create(full_name="Stu", email="stu@example.com", mobile="9876500777")
        u = User.objects.create_user("stu", "stu@example.com", PASSWORD, role=R.STUDENT)
        st.user = u
        st.save()
        BatchStudent.objects.create(batch=b, student=st)
        self.login(self.trainer)
        self.client.post(f"/learn/batches/{b.pk}/classlog/", {"date": str(today()), "title": "Loops", "summary": "for and while", "homework": "Write 5 programs"})
        self.login(u)
        r = self.client.get("/")
        self.assertContains(r, "Write 5 programs")