"""Round 6 changes: admission create for Founder/Manager, CKEditor task description, view-only courses for BDE Lead/HR, Technical Team Lead role."""
from accounts.models import User
from admissions.models import Admission
from core import roles as R
from core.richtext import clean_rich_text, render_rich_text
from taskboard.forms import TaskForm
from taskboard.models import Task

from .base import PASSWORD, ERPTestCase


class AdmissionCreateRolesTests(ERPTestCase):
    def test_founder_manager_and_bde_can_open_the_create_page(self):
        for u in (self.founder, self.manager, self.bde1):
            self.login(u)
            self.assertEqual(self.client.get("/admissions/new/").status_code, 200, u.role)

    def test_other_roles_still_get_403(self):
        for u in (self.head, self.finance, self.tech):
            self.login(u)
            self.assertEqual(self.client.get("/admissions/new/").status_code, 403, u.role)

    def test_founder_and_manager_can_submit_and_edit_their_own_admission(self):
        for u in (self.founder, self.manager):
            adm = self.new_admission(u, submit=False)
            self.login(u)
            self.assertEqual(self.client.get(f"/admissions/{adm.pk}/edit/").status_code, 200)
            adm = self.new_admission(u)
            self.assertEqual(adm.status, Admission.APPROVED if u == self.founder else Admission.MANAGER_REVIEW)  # Founder: no approval cycle
            self.assertEqual(adm.bde_id, u.id)

    def test_admission_edit_stays_private_to_the_creator(self):
        adm = self.new_admission(self.manager, submit=False)
        self.login(self.bde1)
        self.assertEqual(self.client.get(f"/admissions/{adm.pk}/edit/").status_code, 404)
        self.login(self.founder)  # the Founder (super admin) may edit any unsubmitted admission
        self.assertEqual(self.client.get(f"/admissions/{adm.pk}/edit/").status_code, 200)

    def test_creator_can_cancel_own_draft(self):
        adm = self.new_admission(self.manager, submit=False)
        self.login(self.manager)
        self.client.post(f"/admissions/{adm.pk}/cancel/", {"reason": "entered by mistake"})
        adm.refresh_from_db()
        self.assertEqual(adm.status, Admission.CANCELLED)


class CourseAccessTests(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr = User.objects.create_user("hr1", "hr1@example.com", PASSWORD, role=R.HR)

    def test_bde_lead_and_hr_can_view_but_not_change_courses(self):
        for u in (self.head, self.hr):
            self.login(u)
            r = self.client.get("/admissions/courses/")
            self.assertEqual(r.status_code, 200, u.role)
            self.assertNotContains(r, "/admissions/courses/new/")
            self.assertNotContains(r, f"/admissions/courses/{self.course.pk}/")
            self.assertEqual(self.client.get("/admissions/courses/new/").status_code, 403)
            self.assertEqual(self.client.get(f"/admissions/courses/{self.course.pk}/").status_code, 403)
            self.assertEqual(self.client.post(f"/admissions/courses/{self.course.pk}/", {"name": "x", "standard_fee": "1"}).status_code, 403)

    def test_courses_menu_item_is_shown_to_them(self):
        for u in (self.head, self.hr):
            self.login(u)
            self.assertContains(self.client.get("/"), "/admissions/courses/")

    def test_founder_and_manager_can_still_edit_and_bde_still_blocked(self):
        for u in (self.founder, self.manager):
            self.login(u)
            self.assertContains(self.client.get("/admissions/courses/"), "/admissions/courses/new/")
            self.assertEqual(self.client.get("/admissions/courses/new/").status_code, 200)
        self.login(self.bde1)
        self.assertEqual(self.client.get("/admissions/courses/").status_code, 403)


class TechnicalTeamLeadRoleTests(ERPTestCase):
    def test_role_exists_with_label_and_is_staff(self):
        self.assertEqual(dict(R.CHOICES)[R.TECH_TEAM_LEAD], "Technical Team Lead")
        self.assertIn(R.TECH_TEAM_LEAD, R.STAFF)
        self.assertIn(R.TECH_TEAM_LEAD, R.MANAGER_CAN_CREATE)

    def test_founder_can_create_a_user_with_the_role_and_it_works(self):
        self.login(self.founder)
        r = self.client.post("/accounts/users/new/", {
            "username": "ttl1", "first_name": "T", "last_name": "L", "email": "ttl1@example.com", "role": R.TECH_TEAM_LEAD, "phone": "9876500001",
            "date_of_birth": "1997-03-02", "designation": "Lead", "joining_date": "2025-01-10", "reports_to": str(self.founder.pk),
            "password1": "Str0ng#Passw0rd!", "password2": "Str0ng#Passw0rd!"})
        u = User.objects.filter(username="ttl1").first()
        self.assertIsNotNone(u, getattr(r, "context", None) and r.context["form"].errors)
        self.assertEqual(u.role, R.TECH_TEAM_LEAD)

    def test_home_page_attendance_and_tasks_work_for_the_role(self):
        u = User.objects.create_user("ttl2", "ttl2@example.com", PASSWORD, role=R.TECH_TEAM_LEAD)
        self.login(u)
        for url in ("/", "/hr/me/", "/tasks/", "/hr/requests/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_leads_their_team_like_other_team_leads(self):
        self.assertIn(R.TECH_TEAM_LEAD, R.TEAM_LEAD_ROLES)


class TaskDescriptionEditorTests(ERPTestCase):
    def test_form_page_loads_ckeditor_and_marks_the_description(self):
        self.login(self.founder)
        r = self.client.get("/tasks/new/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "vendor/ckeditor5/ckeditor.js")
        self.assertContains(r, "js-ckeditor")

    def test_html_is_sanitised_on_save(self):
        evil = '<p>Hi <strong>there</strong></p><script>alert(1)</script><img src=x onerror=alert(1)><a href="javascript:alert(1)" onclick="x()">l</a>'
        out = clean_rich_text(evil)
        for bad in ("<script", "onerror", "onclick", "javascript:", "<img"):
            self.assertNotIn(bad, out)
        self.assertIn("<strong>there</strong>", out)

    def test_empty_editor_is_stored_as_empty(self):
        self.assertEqual(clean_rich_text("<p>&nbsp;</p>"), "")
        self.assertEqual(clean_rich_text(""), "")

    def test_task_can_be_allocated_with_rich_description_and_is_shown(self):
        self.login(self.founder)
        r = self.client.post("/tasks/new/", {"title": "Prepare notes", "description": "<h3>Plan</h3><ul><li>one</li></ul><script>x</script>",
                                             "assigned_to": str(self.manager.pk), "priority": "MEDIUM"})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["form"].errors)
        t = Task.objects.get(title="Prepare notes")
        self.assertIn("<li>one</li>", t.description)
        self.assertNotIn("<script", t.description)
        page = self.client.get(f"/tasks/{t.pk}/")
        self.assertContains(page, "<li>one</li>", html=False)
        self.assertNotContains(page, "<script>x")

    def test_old_plain_text_descriptions_still_render_with_line_breaks_and_escaping(self):
        out = str(render_rich_text("line1\nline2 <not a tag"))
        self.assertIn("line1<br>line2", out)
        self.assertIn("&lt;not a tag", out)

    def test_form_field_cleaning(self):
        f = TaskForm({"title": "t", "description": "<p>ok</p><script>bad</script>", "assigned_to": str(self.manager.pk), "priority": "MEDIUM"}, assigner=self.founder)
        self.assertTrue(f.is_valid(), f.errors)
        self.assertEqual(f.cleaned_data["description"], "<p>ok</p>")