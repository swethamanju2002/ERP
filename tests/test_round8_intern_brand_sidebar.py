"""Round 8: Technical Intern role (My Tasks only), tri-colour Errors2Experts wordmark, sidebar scroll persistence."""
from accounts.models import User
from core import roles as R
from core.branding import brand_html, brand_rl
from taskboard.models import Task

from .base import PASSWORD, ERPTestCase


class TechInternTests(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.ti = User.objects.create_user("ti1", "ti1@example.com", PASSWORD, role=R.TECH_INTERN)

    def test_role_exists_and_is_staff_without_team_tasks(self):
        self.assertEqual(dict(R.CHOICES)[R.TECH_INTERN], "Technical Intern")
        self.assertIn(R.TECH_INTERN, R.STAFF)
        self.assertNotIn(R.TECH_INTERN, R.TEAM_TASK_VIEWERS)

    def test_menu_has_my_tasks_and_other_pages_but_not_team_tasks(self):
        self.login(self.ti)
        r = self.client.get("/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, 'href="/tasks/"')
        self.assertContains(r, 'href="/hr/me/"')
        self.assertNotContains(r, 'href="/tasks/team/"')

    def test_other_pages_work(self):
        self.login(self.ti)
        for url in ("/hr/me/", "/hr/requests/", "/tasks/"):
            self.assertEqual(self.client.get(url).status_code, 200, url)

    def test_team_tasks_redirects_to_my_tasks(self):
        self.login(self.ti)
        r = self.client.get("/tasks/team/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/tasks/")

    def test_others_still_see_team_tasks(self):
        self.login(self.founder)
        self.assertEqual(self.client.get("/tasks/team/").status_code, 200)

    def test_founder_can_allocate_and_intern_sees_task(self):
        self.login(self.founder)
        r = self.client.post("/tasks/new/", {"title": "Intern job", "description": "", "assigned_to": str(self.ti.pk), "priority": "MEDIUM"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(Task.objects.filter(title="Intern job", assigned_to=self.ti).exists())
        for targets in R.LEAD_TASK_TARGETS.values():
            self.assertIn(R.TECH_INTERN, targets)
        self.login(self.ti)
        self.assertContains(self.client.get("/tasks/"), "Intern job")


class BrandTests(ERPTestCase):
    def test_helpers_colour_the_three_parts_and_escape(self):
        out = str(brand_html("<b>Errors2Experts</b>"))
        self.assertIn("&lt;b&gt;", out)
        for c in ("#D02828", "#F0C030", "#289830"):
            self.assertIn(c, out)
        self.assertIn('<font color="#F0C030">2</font>', brand_rl("Errors2Experts & Co"))
        self.assertIn("&amp;", brand_rl("A & B"))

    def test_pages_show_the_coloured_wordmark(self):
        self.assertContains(self.client.get("/accounts/login/"), "#289830")
        self.login(self.founder)
        r = self.client.get("/")
        self.assertContains(r, 'color:#D02828">Errors</span>')
        self.assertContains(r, "e2e.sidebar.scroll")
        self.assertContains(r, 'class="brand-two"')


class SidebarStyleTests(ERPTestCase):
    def test_css_has_scrollbar_styling(self):
        import re

        css = re.sub(r"\s+", "", open("static/css/app.css", encoding="utf-8").read())  # ignore formatting (a code formatter may reflow the file)
        self.assertIn(".sidebarnav::-webkit-scrollbar-thumb", css)
        self.assertIn("scrollbar-width:thin", css)
        self.assertIn("@keyframese2e-two-spin", css)
        self.assertIn(".sidebarnav{padding:10px10px24px;flex:11auto;min-height:0;overflow-y:auto;}", css)


class HRUserCreateTests(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr = User.objects.create_user("hr_u", "hr_u@example.com", PASSWORD, role=R.HR)

    def _post(self, username, role):
        return self.client.post("/accounts/users/new/", {
            "username": username, "first_name": "A", "last_name": "B", "email": f"{username}@example.com", "role": role, "phone": "9876500002",
            "date_of_birth": "1998-03-02", "designation": "X", "joining_date": "2025-01-10", "reports_to": str(self.founder.pk), "track_attendance": "on",
            "password1": "Str0ng#Passw0rd!", "password2": "Str0ng#Passw0rd!"})

    def test_hr_can_open_users_and_create_form(self):
        self.login(self.hr)
        self.assertEqual(self.client.get("/accounts/users/").status_code, 200)
        self.assertEqual(self.client.get("/accounts/users/new/").status_code, 200)
        self.assertContains(self.client.get("/"), "/accounts/users/")

    def test_hr_created_account_is_active_at_once_and_can_log_in(self):
        self.login(self.hr)
        self.assertEqual(self._post("newdev", R.DEVELOPER).status_code, 302)
        u = User.objects.get(username="newdev")
        self.assertEqual(u.approval_status, User.APPROVED)
        self.assertTrue(u.is_active)
        self.assertEqual(u.created_by_id, self.hr.pk)
        self.assertEqual(u.role, R.DEVELOPER)
        self.assertContains(self.client.get("/accounts/users/"), "newdev")

    def test_manager_created_account_still_waits_for_founder(self):
        self.login(self.manager)
        self._post("mgrdev", R.DEVELOPER)
        u = User.objects.get(username="mgrdev")
        self.assertEqual(u.approval_status, User.PENDING)
        self.assertFalse(u.is_active)

    def test_hr_cannot_create_founder_or_manager_or_approve(self):
        self.login(self.hr)
        for role in (R.FOUNDER, R.MANAGER):
            self._post("bad" + role.lower(), role)
            self.assertFalse(User.objects.filter(username="bad" + role.lower()).exists())
        self.assertEqual(self.client.get("/accounts/users/pending/").status_code, 403)


class HRUserPagesTests(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        cls.hr = User.objects.create_user("hr_p", "hr_p@example.com", PASSWORD, role=R.HR)
        cls.dev = User.objects.create_user("dev_p", "dev_p@example.com", PASSWORD, role=R.DEVELOPER)

    def test_hr_sees_all_users_and_opens_an_ordinary_one(self):
        self.login(self.hr)
        r = self.client.get("/accounts/users/")
        self.assertContains(r, "dev_p")
        self.assertContains(r, "bde1")
        self.assertContains(r, f"/accounts/users/{self.dev.pk}/")
        self.assertNotContains(r, f'href="/accounts/users/{self.founder.pk}/"')
        self.assertEqual(self.client.get(f"/accounts/users/{self.dev.pk}/").status_code, 200)

    def test_hr_can_edit_but_not_delete_and_not_protected_accounts(self):
        self.login(self.hr)
        page = self.client.get(f"/accounts/users/{self.dev.pk}/")
        self.assertNotContains(page, "/delete/")
        for other in (self.founder, self.manager, self.hr):
            self.assertEqual(self.client.get(f"/accounts/users/{other.pk}/").status_code, 403, other.role)
        self.assertEqual(self.client.post(f"/accounts/users/{self.dev.pk}/delete/").status_code, 403)

    def test_hr_cannot_make_someone_founder_or_manager(self):
        self.login(self.hr)
        r = self.client.post(f"/accounts/users/{self.dev.pk}/", {"first_name": "D", "last_name": "P", "email": "dev_p@example.com", "role": R.MANAGER, "is_active": "on",
                                                                   "track_attendance": "on"})
        self.dev.refresh_from_db()
        self.assertEqual(self.dev.role, R.DEVELOPER)

    def test_hr_cannot_open_a_pending_account(self):
        self.dev.approval_status = User.PENDING
        self.dev.save()
        self.login(self.hr)
        self.assertEqual(self.client.get(f"/accounts/users/{self.dev.pk}/").status_code, 403)


class MobileShellTests(ERPTestCase):
    def test_pages_have_mobile_shell_and_pwa_markers(self):
        self.login(self.founder)
        r = self.client.get("/")
        for marker in ("viewport-fit=cover", 'rel="manifest"', 'id="bottomMenu"', 'class="bottom-nav', 'id="drawerBackdrop"', 'class="m-title'):
            self.assertContains(r, marker)
        tabs = r.context["mobile_tabs"]
        self.assertEqual([t["label"] for t in tabs], ["Home", "Tasks", "Attendance", "Requests"])

    def test_bottom_tabs_follow_the_role(self):
        self.login(self.founder)
        self.assertEqual(len(self.client.get("/").context["mobile_tabs"]), 4)

    def test_manifest_and_icons_exist(self):
        import json
        from pathlib import Path
        base = Path("static/pwa")
        m = json.loads((base / "manifest.json").read_text())
        self.assertEqual(m["display"], "standalone")
        for icon in m["icons"]:
            self.assertTrue((base / icon["src"].rsplit("/", 1)[1]).exists())

    def test_css_and_js_have_mobile_rules(self):
        css = open("static/css/app.css", encoding="utf-8").read()
        js = open("static/js/app.js", encoding="utf-8").read()
        for s in (".bottom-nav", "table.table-stack", "drawer-open"):
            self.assertIn(s, css)
        self.assertIn("e2eStackTables", js)

    def test_mobile_native_buttons_rules_exist(self):
        import re
        css = re.sub(r"\s+", "", open("static/css/app.css", encoding="utf-8").read())
        js = open("static/js/app.js", encoding="utf-8").read()
        for s in (".m-actionbar{", ".content .btn,", ".nav-tabs.nav-link{", "min-height:48px"):
            self.assertIn(re.sub(r"\s+", "", s), css)
        self.assertIn("m-actionbar", js)


class PurgeLeadsCommandTests(ERPTestCase):
    def test_dry_run_then_delete(self):
        from io import StringIO

        from django.core.management import call_command
        from leads.models import Lead, LeadActivity

        lead = Lead.objects.create(name="Purge Me", phone="9000000001")
        LeadActivity.objects.create(lead=lead, kind="NOTE", note="x") if hasattr(LeadActivity, "note") else None
        call_command("purge_leads", stdout=StringIO())
        self.assertEqual(Lead.objects.count(), 1)  # dry run changes nothing
        call_command("purge_leads", "--yes", stdout=StringIO())
        self.assertEqual(Lead.objects.count(), 0)


class LeadSheetPhoneTests(ERPTestCase):
    def test_float_and_scientific_numbers_keep_all_digits(self):
        from leads.services import _clean_phone

        for raw in (9876543210.0, "9876543210.0", "9.87654321E+9", 9876543210, "+91 98765 43210", "919876543210", "09876543210"):
            self.assertEqual(_clean_phone(raw), "9876543210", raw)


class SidebarNoDuplicateTests(ERPTestCase):
    def test_no_role_sees_the_same_link_twice(self):
        from collections import Counter

        from django.test import RequestFactory

        from accounts.models import User
        from core import roles as R
        from core.context import erp_context

        for role, _label in R.CHOICES:
            u = User.objects.filter(role=role, is_active=True).first() or User.objects.create_user(username=f"nav_{role}", password="x", role=role, email=f"nav_{role}@example.com")
            req = RequestFactory().get("/")
            req.user, req.session = u, {}
            items = [i for its in erp_context(req)["nav_sections"].values() for i in its]
            urls = Counter(i["url"] for i in items)
            labels = Counter(i["label"] for i in items)
            self.assertEqual([k for k, v in urls.items() if v > 1], [], f"{role}: repeated url in sidebar")
            self.assertEqual([k for k, v in labels.items() if v > 1], [], f"{role}: repeated label in sidebar")


class TechnicalLeadDepartmentTests(ERPTestCase):
    """Technical Lead = head of the whole technical department; Technical Team Lead = only their own team."""

    def setUp(self):
        from accounts.models import User
        from core import roles as R
        from core.utils import today
        from taskboard.models import Task
        from tests.base import PASSWORD

        mk = lambda u, role, **kw: User.objects.create_user(u, f"{u}@example.com", PASSWORD, role=role, first_name=u.title(), **kw)  # noqa: E731
        self.tech_lead = mk("techlead", R.TECH_LEAD)
        self.ttl1 = mk("ttlone", R.TECH_TEAM_LEAD, reports_to=self.tech_lead)
        self.ttl2 = mk("ttltwo", R.TECH_TEAM_LEAD, reports_to=self.tech_lead)
        self.dev1 = mk("devone", R.DEVELOPER, reports_to=self.ttl1)
        self.dev2 = mk("devtwo", R.DEVELOPER, reports_to=self.ttl2)
        self.tester = mk("testerone", R.TESTER)
        self.test_lead = mk("testlead", R.TEST_LEAD)
        self.trainer_lead = mk("trainlead", R.TRAINER_LEAD)
        self.trainer = mk("trainerone", R.TRAINER)
        self.dme = mk("dmeperson", R.DME)
        mkt = lambda who: Task.objects.create(title=f"task of {who.username}", assigned_to=who, assigned_by=self.manager, due_date=today(), priority="MEDIUM")  # noqa: E731
        self.t_dev1, self.t_dev2, self.t_tester, self.t_dme = mkt(self.dev1), mkt(self.dev2), mkt(self.tester), mkt(self.dme)
        self.t_tl, self.t_trl, self.t_tr = mkt(self.test_lead), mkt(self.trainer_lead), mkt(self.trainer)

    def test_technical_lead_sees_every_technical_person_and_task(self):
        from taskboard import services

        self.client.force_login(self.tech_lead)
        html = self.client.get("/tasks/team/").content.decode()
        for t in (self.t_dev1, self.t_dev2):
            self.assertIn(t.title, html)
        for t in (self.t_dme, self.t_tester, self.t_tl, self.t_trl, self.t_tr):  # marketing, testing and trainer teams are not part of it
            self.assertNotIn(t.title, html)
            self.assertEqual(self.client.get(f"/tasks/{t.pk}/").status_code, 403)
        self.assertEqual(self.client.get(f"/tasks/{self.t_dev2.pk}/").status_code, 200)
        names = set(services.assignable_users(self.tech_lead).values_list("username", flat=True))
        self.assertTrue({"ttlone", "ttltwo", "devone", "devtwo"} <= names)
        self.assertFalse({"testerone", "testlead", "trainlead", "trainerone"} & names)

    def test_technical_lead_availability_and_reports_cover_whole_department(self):
        from hr import scope

        ids = {u.pk for u in scope.visible_staff(self.tech_lead)}
        self.assertTrue({self.dev1.pk, self.dev2.pk, self.ttl1.pk, self.ttl2.pk} <= ids)
        self.assertFalse({self.dme.pk, self.tester.pk, self.test_lead.pk, self.trainer_lead.pk, self.trainer.pk} & ids)
        self.assertTrue({self.dev1.pk, self.dev2.pk} <= {u.pk for u in scope.report_members(self.tech_lead)})

    def test_technical_team_lead_still_sees_only_own_team(self):
        self.client.force_login(self.ttl1)
        html = self.client.get("/tasks/team/").content.decode()
        self.assertIn(self.t_dev1.title, html)
        self.assertNotIn(self.t_dev2.title, html)
        self.assertEqual(self.client.get(f"/tasks/{self.t_dev2.pk}/").status_code, 403)


class AvailabilityTests(ERPTestCase):
    def test_same_status_is_not_updated_again(self):
        from hr import services

        services.set_presence(self.bde1, "BUSY", "in a call")
        with self.assertRaises(services.AttendanceError):
            services.set_presence(self.bde1, "BUSY", "in a call")
        services.set_presence(self.bde1, "BUSY", "different note")  # a changed note is an update
        services.set_presence(self.bde1, "ACTIVE", "")  # a changed status is an update
        with self.assertRaises(services.AttendanceError):
            services.set_presence(self.bde1, "ACTIVE", "")

    def test_wfh_people_are_marked_wfh_and_office_people_are_not(self):
        from hr import services

        office, home = self.bde1, self.bde2
        home.work_mode = "WFH"
        home.save()
        for u in (office, home):
            services.check_in(u)
        a = services.availability_map([office, home])
        self.assertEqual((a[office.pk]["code"], a[office.pk]["wfh"]), ("AVAILABLE", False))
        self.assertEqual((a[home.pk]["code"], a[home.pk]["wfh"], a[home.pk]["label"]), ("WFH", True, "Available · WFH"))
        services.set_presence(home, "BUSY", "")
        self.assertTrue(services.availability_map([home])[home.pk]["wfh"])  # still marked WFH while Busy

    def test_every_status_has_its_own_colour(self):
        import re

        css = open("static/css/app.css", encoding="utf-8").read()
        colours = {}
        for code in ("AVAILABLE", "WFH", "ON_DUTY", "IN_MEETING", "AWAY", "BUSY", "DND", "ON_LEAVE", "OFFLINE"):
            m = re.search(r"\.pres-%s\s*\{[^}]*?background:\s*(#[0-9a-fA-F]+)" % code, css)
            self.assertTrue(m, code)
            colours[code] = m.group(1).lower()
        self.assertEqual(len(set(colours.values())), len(colours), colours)


class StatusButtonTests(ERPTestCase):
    def test_update_button_starts_disabled_on_both_status_forms(self):
        self.client.force_login(self.bde1)
        for url in ("/hr/team-status/", "/hr/me/"):
            html = self.client.get(url).content.decode()
            self.assertIn("data-presence-form", html, url)
            self.assertRegex(html, r'type="submit" disabled title="Change your status or note to update"', url)
        self.assertIn("data-presence-form", open("static/js/app.js", encoding="utf-8").read())


class InvoicePdfBrandingTests(ERPTestCase):
    def test_fee_invoice_pdf_has_logo_signature_and_clickable_links(self):
        import re

        from invoices.models import Invoice
        from invoices.pdf import LOGO_PATH, SIGNATURE_PATH, render_pdf

        self.assertTrue(LOGO_PATH.exists() and SIGNATURE_PATH.exists())
        self.new_admission(submit=True)
        data = render_pdf(Invoice.objects.first())
        uris = re.findall(rb"/URI \(([^)]*)\)", data)
        self.assertIn(b"https://www.errors2experts.com/", uris)
        self.assertTrue(any(u.startswith(b"mailto:") for u in uris))


class AmountInWordsTests(ERPTestCase):
    def test_words(self):
        from invoices.pdf import amount_in_words

        self.assertEqual(amount_in_words(45000), "Rupees Forty Five Thousand Only")
        self.assertEqual(amount_in_words(125050), "Rupees One Lakh Twenty Five Thousand Fifty Only")
        self.assertEqual(amount_in_words(0), "Rupees Zero Only")


from tests.test_hr import HRBase as _HRBase  # noqa: E402


class ApprovalHistoryAndCorrectionDateTests(_HRBase):
    @property
    def b(self):
        return self

    def test_today_and_future_correction_dates_refused_and_picker_capped(self):
        from datetime import timedelta

        from core.utils import today
        from hr.models import Request

        b = self.b
        b.login(b.emp)
        for d in (today(), today() + timedelta(days=1)):
            r = b.client.post("/hr/requests/new/REGULARIZE/", {"from_date": str(d), "start_time": "09:00", "end_time": "18:00", "reason": "x"})
            self.assertEqual(r.status_code, 200)
        self.assertFalse(Request.objects.filter(kind=Request.REGULARIZE).exists())
        page = b.client.get("/hr/requests/new/REGULARIZE/").content.decode()
        self.assertIn(f'max="{(today() - timedelta(days=1)).isoformat()}"', page)

    def test_approvals_history_tab_lists_my_decisions_with_trail(self):
        from datetime import timedelta

        from core.utils import today
        from hr import workflow
        from hr.models import Request

        b = self.b
        b.login(b.emp)
        b.client.post("/hr/requests/new/REGULARIZE/", {"from_date": str(today() - timedelta(days=2)), "start_time": "09:30", "end_time": "18:30", "reason": "Forgot"})
        req = Request.objects.get(kind=Request.REGULARIZE)
        workflow.decide(req.steps.get().pk, b.hr, "APPROVE", "ok verified")
        b.login(b.hr)
        self.assertNotIn("Forgot", b.client.get("/hr/approvals/").content.decode())  # nothing waiting any more
        html = b.client.get("/hr/approvals/?tab=history").content.decode()
        self.assertIn("ok verified", html)
        self.assertIn("HR: Approved", html)


class LunchConfirmTests(_HRBase):
    def test_lunch_buttons_ask_for_confirmation(self):
        self.login(self.emp)
        self.client.post("/hr/check-in/")
        page = self.client.get("/hr/me/").content.decode()
        self.assertIn("Start lunch break?", page)
        self.client.post("/hr/lunch/start/")
        self.assertIn("End lunch break?", self.client.get("/hr/me/").content.decode())


class NotificationPollTests(ERPTestCase):
    def test_poll_returns_only_new_unread_items_for_me(self):
        from core.models import Notification

        me, other = self.founder, self.hr if hasattr(self, "hr") else None
        old = Notification.objects.create(user=me, title="Old one")
        self.login(me)
        first = self.client.get("/notifications/poll/").json()  # no ?after= -> baseline only, never "new" items
        self.assertEqual(first["latest"], old.id)
        self.assertEqual(first["items"], [])
        new = Notification.objects.create(user=me, title="Fresh task", message="Do it")
        if other:
            Notification.objects.create(user=other, title="Not mine")
        data = self.client.get(f"/notifications/poll/?after={old.id}").json()
        self.assertEqual([i["title"] for i in data["items"]], ["Fresh task"])
        self.assertEqual(data["unread"], 2)
        self.assertTrue(data["items"][0]["url"].endswith(f"/{new.id}/open/"))
        self.assertIn("data-notif-poll", self.client.get("/").content.decode())

    def test_poll_after_zero_still_reports_items_when_inbox_was_empty(self):
        from core.models import Notification

        self.login(self.founder)
        self.assertEqual(self.client.get("/notifications/poll/").json()["latest"], 0)
        Notification.objects.create(user=self.founder, title="First ever")
        self.assertEqual(len(self.client.get("/notifications/poll/?after=0").json()["items"]), 1)

    def test_poll_requires_login(self):
        self.client.logout()
        self.assertEqual(self.client.get("/notifications/poll/").status_code, 302)


class WebPushTests(ERPTestCase):
    SUB = {"endpoint": "https://fcm.googleapis.com/fcm/send/abc123", "keys": {"p256dh": "BPk", "auth": "xyz"}}

    def post(self, path, data):
        import json

        return self.client.post(path, json.dumps(data), content_type="application/json")

    def test_service_worker_served_from_root_without_login(self):
        self.client.logout()
        r = self.client.get("/sw.js")
        self.assertEqual(r.status_code, 200)
        self.assertIn("javascript", r["Content-Type"])
        self.assertEqual(r["Service-Worker-Allowed"], "/")
        self.assertIn(b"showNotification", r.content)

    def test_subscribe_replace_and_unsubscribe(self):
        from core.models import PushSubscription

        self.login(self.founder)
        self.assertEqual(self.post("/push/subscribe/", self.SUB).status_code, 200)
        self.post("/push/subscribe/", self.SUB)  # same phone again -> still one row
        self.assertEqual(PushSubscription.objects.filter(user=self.founder).count(), 1)
        self.assertEqual(self.post("/push/subscribe/", {"endpoint": "http://insecure", "keys": {"p256dh": "a", "auth": "b"}}).status_code, 400)
        self.assertEqual(self.post("/push/subscribe/", {"nope": 1}).status_code, 400)
        self.post("/push/unsubscribe/", {"endpoint": self.SUB["endpoint"]})
        self.assertFalse(PushSubscription.objects.exists())

    def test_notify_pushes_only_to_the_recipients_devices_when_configured(self):
        from unittest import mock

        import os

        from core.models import PushSubscription
        from core.notifications import notify

        PushSubscription.objects.create(user=self.founder, endpoint=self.SUB["endpoint"], p256dh="k", auth="a")
        other = User.objects.create_user("pushother", "po@example.com", PASSWORD, role=R.EMPLOYEE)
        PushSubscription.objects.create(user=other, endpoint="https://x.example/other", p256dh="k", auth="a")
        with mock.patch.dict(os.environ, {"VAPID_PUBLIC_KEY": "pub", "VAPID_PRIVATE_KEY": "priv"}), mock.patch("core.push._send_one") as sent:
            with self.captureOnCommitCallbacks(execute=True):
                notify(self.founder, "New task", "Please check", url="/tasks/")
        self.assertEqual(sent.call_count, 1)
        self.assertEqual(sent.call_args[0][0].user_id, self.founder.pk)
        self.assertIn("New task", sent.call_args[0][1])

    def test_without_vapid_keys_nothing_is_sent_and_key_endpoint_says_disabled(self):
        from unittest import mock

        from core.models import PushSubscription
        from core.notifications import notify

        PushSubscription.objects.create(user=self.founder, endpoint=self.SUB["endpoint"], p256dh="k", auth="a")
        with mock.patch("core.push._send_one") as sent:
            with self.captureOnCommitCallbacks(execute=True):
                notify(self.founder, "x")
        sent.assert_not_called()
        self.login(self.founder)
        self.assertFalse(self.client.get("/push/key/").json()["enabled"])


class InvoiceTermsTests(ERPTestCase):
    def test_standard_terms_replace_blank_and_old_placeholder_but_keep_custom_text(self):
        from core.branding import INVOICE_TERMS, effective_terms

        self.assertEqual(effective_terms(""), INVOICE_TERMS)
        old = "1. Fees are payable as per the agreed schedule.\n2. Refunds, if any, are subject to management approval.\n3. This is a computer-generated document."
        self.assertEqual(effective_terms(old), INVOICE_TERMS)
        self.assertEqual(effective_terms("Pay within 3 days."), "Pay within 3 days.")
        self.assertEqual(len(INVOICE_TERMS.splitlines()), 5)
        self.assertTrue(INVOICE_TERMS.startswith("1. No Refund Policy"))

    def test_pdf_and_page_show_exactly_the_five_terms(self):
        from invoices.models import Invoice
        from invoices.pdf import render_pdf

        self.new_admission(submit=True)
        inv = Invoice.objects.first()
        inv.terms = "1. Fees are payable as per the agreed schedule.\n3. This is a computer-generated document."  # an old saved invoice
        inv.save()
        self.assertIn("No Refund Policy", inv.terms_text)
        self.assertNotIn("agreed schedule", inv.terms_text)
        self.assertTrue(render_pdf(inv).startswith(b"%PDF"))


class RequestSummaryRobustnessTests(_HRBase):
    def test_summary_never_crashes_when_times_or_hours_are_missing(self):
        from datetime import time

        from core.utils import today

        from hr.models import Request

        d = today()
        for kind in (Request.REGULARIZE, Request.PERMISSION, Request.COMP_PERMISSION, Request.WFH):
            r = Request(user=self.emp, kind=kind, from_date=d, to_date=d, reason="x")
            self.assertIsInstance(r.summary(), str)  # no times, no hours
            r.start_time = time(9, 0)
            self.assertIsInstance(r.summary(), str)  # only a start time
        r = Request(user=self.emp, kind=Request.PERMISSION, from_date=d, to_date=d, start_time=time(14, 0), end_time=time(15, 30), hours=1.5)
        self.assertEqual(r.summary(), f"{d:%d %b %Y} · 02:00 PM-03:30 PM · 1.5 h")