"""Marketing module: approval chain, backend guards, publishing permissions, uploads, reports, plus notifications / shifts / follow-up reminders."""
from datetime import datetime, time, timedelta
from decimal import Decimal
from unittest import mock

from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.models import Notification
from core.notifications import notify
from core.utils import today
from hr import services as hr_services
from hr.models import Attendance, HRSettings
from leads import services as lead_services
from leads.models import Lead
from marketing import access, publishing, stats, uploads, workflow
from marketing.models import ApprovalRequired, ApprovalStep, Campaign, ContentItem, MarketingFile, PublishingRecord
from taskboard import services as task_services
from taskboard.models import Task

from .base import PASSWORD, ERPTestCase, png_bytes


class MarketingBase(ERPTestCase):
    @classmethod
    def setUpTestData(cls):
        super().setUpTestData()
        mk = lambda u, role, **kw: User.objects.create_user(u, f"{u}@example.com", PASSWORD, role=role, first_name=u.title(), **kw)  # noqa: E731
        cls.ml = mk("mlead", R.MARKETING_LEAD)
        cls.tl = mk("tlead", R.TEAM_LEAD)
        cls.dme = mk("dme1", R.DME, reports_to=cls.tl)
        cls.dme2 = mk("dme2", R.DME, reports_to=cls.tl)
        cls.intern = mk("mint", R.MKT_INTERN, reports_to=cls.tl)
        cls.plain = mk("plain", R.EMPLOYEE)

    def content(self, creator=None, **kw):
        creator = creator or self.dme
        item = ContentItem.objects.create(title=kw.pop("title", "Python workshop reel"), platform="INSTAGRAM", content_type="IMAGE", caption="Join our workshop!", hashtags="#python",
                                          planned_date=today() + timedelta(days=3), created_by=creator, assigned_to=creator, **kw)
        uploads.store(SimpleUploadedFile("creative.png", png_bytes(), content_type="image/png"), creator, content=item, is_creative=True)
        return ContentItem.objects.get(pk=item.pk)

    def approve_through(self, item, who=None):
        who = who or [self.tl, self.ml, self.manager, self.founder]
        item.refresh_from_db()
        if item.status in (item.DRAFT, item.REVISION, item.REJECTED):  # the caller may already have submitted it
            workflow.submit(item, item.created_by)
        for u in who:
            item.refresh_from_db()
            step = workflow.can_decide(u, item)
            workflow.decide(step.pk, u, "APPROVE", "ok")
        item.refresh_from_db()
        return item


class ApprovalChainTests(MarketingBase):
    def test_chain_runs_in_order_and_ends_fully_approved(self):
        item = self.content()
        workflow.submit(item, self.dme)
        item.refresh_from_db()
        self.assertEqual([s.stage for s in item.approval_steps.all()], ["TEAM_LEAD", "MARKETING_LEAD", "MANAGER", "FOUNDER"])
        self.assertEqual((item.status, item.current_stage), ("IN_REVIEW", "TEAM_LEAD"))
        item = self.approve_through(item)
        self.assertEqual(item.status, "APPROVED")
        self.assertTrue(item.is_fully_approved())

    def test_dual_role_person_approves_all_their_stages_in_one_go(self):
        """A Manager who is also Marketing Lead approves once; BOTH the Marketing Lead and the Manager stages show as approved."""
        self.manager.set_extra_roles([R.MARKETING_LEAD])
        self.manager.save()
        ml_only = self.ml
        ml_only.is_active = False  # the dual-role Manager is the only Marketing Lead
        ml_only.save()
        item = self.content()
        workflow.submit(item, self.dme)
        item.refresh_from_db()
        workflow.decide(workflow.can_decide(self.tl, item).pk, self.tl, "APPROVE", "ok")
        item.refresh_from_db()
        step = workflow.can_decide(self.manager, item)
        self.assertEqual(step.stage, "MARKETING_LEAD")
        workflow.decide(step.pk, self.manager, "APPROVE", "looks good")
        item.refresh_from_db()
        done = {s.stage: s for s in item.approval_steps.filter(round=item.approval_round, status="APPROVED")}
        self.assertEqual(set(done), {"TEAM_LEAD", "MARKETING_LEAD", "MANAGER"})
        self.assertEqual(done["MARKETING_LEAD"].acted_by, self.manager)
        self.assertEqual(done["MANAGER"].acted_by, self.manager)
        self.assertEqual(done["MANAGER"].acted_role, R.MANAGER)
        self.assertEqual(item.current_stage, "FOUNDER")  # the Founder stage is still pending
        workflow.decide(workflow.can_decide(self.founder, item).pk, self.founder, "APPROVE", "final")
        item.refresh_from_db()
        self.assertEqual(item.status, "APPROVED")
        self.assertTrue(item.is_fully_approved())

    def test_creator_holding_team_lead_and_marketing_lead_can_submit_without_other_marketing_lead(self):
        """Primary role Team Lead + extra Marketing Lead: both review stages are theirs, so nobody else is needed for them (only Manager, Founder)."""
        self.dme.set_extra_roles([R.MARKETING_LEAD])
        self.dme.save()
        self.ml.is_active = False
        self.ml.save()
        item = self.content(creator=self.dme)
        workflow.submit(item, self.dme)
        item.refresh_from_db()
        self.assertEqual([s.stage for s in item.approval_steps.all()], ["MANAGER", "FOUNDER"])

    def test_stages_cannot_be_skipped(self):
        item = self.content()
        workflow.submit(item, self.dme)
        first = item.approval_steps.get(stage="TEAM_LEAD")
        manager_step = item.approval_steps.get(stage="MANAGER")
        with self.assertRaises(PermissionDenied):  # Manager tries to approve before the Team Lead and Marketing Lead
            workflow.decide(manager_step.pk, self.manager, "APPROVE")
        with self.assertRaises(PermissionDenied):  # the Founder cannot jump the queue either
            workflow.decide(item.approval_steps.get(stage="FOUNDER").pk, self.founder, "APPROVE")
        with self.assertRaises(PermissionDenied):  # wrong person for the stage
            workflow.decide(first.pk, self.ml, "APPROVE")
        self.assertIsNone(workflow.can_decide(self.manager, item))

    def test_nobody_approves_their_own_submission(self):
        item = self.content(creator=self.ml)  # a Marketing Team Lead authors: the Team Lead / Marketing Lead review stages do not apply to their own work
        workflow.submit(item, self.ml)
        self.assertEqual([s.stage for s in item.approval_steps.all()], ["MANAGER", "FOUNDER"])
        self.assertIsNone(workflow.can_decide(self.ml, item))
        tl_item = self.content(creator=self.tl, title="TL post")
        workflow.submit(tl_item, self.tl)
        self.assertEqual([s.stage for s in tl_item.approval_steps.all()], ["MARKETING_LEAD", "MANAGER", "FOUNDER"])

    def test_manager_and_founder_stages_are_always_present(self):
        from marketing.models import MarketingSettings

        cfg = MarketingSettings.load()
        cfg.require_team_lead = cfg.require_marketing_lead = False
        cfg.save()
        item = self.content()
        workflow.submit(item, self.dme)
        self.assertEqual([s.stage for s in item.approval_steps.all()], ["MANAGER", "FOUNDER"])

    def test_submission_is_blocked_when_a_stage_has_nobody(self):
        User.objects.filter(role=R.MARKETING_LEAD).update(is_active=False)
        item = self.content()
        with self.assertRaises(workflow.WorkflowError):
            workflow.submit(item, self.dme)
        item.refresh_from_db()
        self.assertEqual(item.status, "DRAFT")

    def test_only_creator_can_submit_and_creative_is_required(self):
        item = self.content()
        with self.assertRaises(PermissionDenied):
            workflow.submit(item, self.dme2)
        bare = ContentItem.objects.create(title="No creative", platform="INSTAGRAM", content_type="IMAGE", caption="x", planned_date=today(), created_by=self.dme)
        with self.assertRaises(workflow.WorkflowError):
            workflow.submit(bare, self.dme)

    def test_revision_and_rejection_return_to_creator_with_feedback(self):
        item = self.content()
        workflow.submit(item, self.dme)
        step = item.approval_steps.get(stage="TEAM_LEAD")
        with self.assertRaises(workflow.WorkflowError):
            workflow.decide(step.pk, self.tl, "REVISION", "")  # feedback is mandatory
        with self.captureOnCommitCallbacks(execute=True):
            workflow.decide(step.pk, self.tl, "REVISION", "Logo too small")
        item.refresh_from_db()
        self.assertEqual(item.status, "REVISION")
        self.assertIn("Logo too small", item.revision_comments)
        self.assertEqual(item.approval_steps.filter(status="VOID").count(), 3)
        self.assertTrue(Notification.objects.filter(user=self.dme, title__startswith="Revision required").exists())
        workflow.submit(item, self.dme)  # resubmit -> new round
        item.refresh_from_db()
        self.assertEqual(item.approval_round, 2)
        workflow.decide(workflow.can_decide(self.tl, item).pk, self.tl, "REJECT", "Off brand")
        item.refresh_from_db()
        self.assertEqual(item.status, "REJECTED")

    def test_each_decision_is_recorded_separately(self):
        item = self.approve_through(self.content())
        steps = list(item.approval_steps.all())
        self.assertEqual(len(steps), 4)
        self.assertTrue(all(s.acted_by_id and s.acted_at and s.acted_role for s in steps))
        self.assertEqual([s.acted_by_id for s in steps], [self.tl.pk, self.ml.pk, self.manager.pk, self.founder.pk])


class BackendGuardTests(MarketingBase):
    def test_unapproved_content_cannot_be_scheduled_or_published_at_model_level(self):
        item = self.content()
        for status in ("SCHEDULED", "PUBLISHED"):
            item.status = status
            with self.assertRaises(ApprovalRequired):
                item.save()
        item.refresh_from_db()
        self.assertEqual(item.status, "DRAFT")
        with self.assertRaises(ApprovalRequired):
            PublishingRecord.objects.create(content=item, platform="INSTAGRAM", scheduled_for=timezone.now() + timedelta(days=1))

    def test_partial_approval_is_not_enough(self):
        item = self.content()
        self.approve_through(item, who=[self.tl, self.ml])  # Manager and Founder still missing
        item.refresh_from_db()
        self.assertFalse(item.is_fully_approved())
        item.status = "SCHEDULED"
        with self.assertRaises(ApprovalRequired):
            item.save()
        with self.assertRaises(ApprovalRequired):
            publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=1))

    def test_forged_approval_rows_do_not_count(self):
        item = self.content()
        workflow.submit(item, self.dme)
        item.refresh_from_db()
        # someone updates the rows directly in the database without going through decide(): the checks still refuse
        ApprovalStep.objects.filter(content=item).update(status="APPROVED", acted_by=self.dme, acted_role="MANAGER")
        item.approved_hash = item.fingerprint()
        item.save()
        item.status = "SCHEDULED"
        with self.assertRaises(ApprovalRequired):
            item.save()

    def test_editing_approved_content_invalidates_all_approvals(self):
        item = self.approve_through(self.content())
        rec = publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=2))
        item.refresh_from_db()
        self.assertEqual(item.status, "SCHEDULED")
        item.caption = "A completely different caption"
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.status, "DRAFT")
        self.assertFalse(item.is_fully_approved())
        self.assertEqual(item.approval_steps.filter(status="INVALIDATED").count(), 4)
        rec.refresh_from_db()
        self.assertEqual(rec.status, "CANCELLED")
        with self.assertRaises(ApprovalRequired):
            publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=2))
        workflow.submit(item, self.dme)  # restarts the whole workflow
        item.refresh_from_db()
        self.assertEqual((item.approval_round, item.current_stage), (2, "TEAM_LEAD"))

    def test_changing_the_creative_also_invalidates(self):
        item = self.approve_through(self.content())
        uploads.store(SimpleUploadedFile("second.png", png_bytes(), content_type="image/png"), self.dme, content=item, is_creative=True)
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.status, "DRAFT")

    def test_approved_content_cannot_be_deleted(self):
        item = self.approve_through(self.content())
        with self.assertRaises(PermissionDenied):
            item.delete()
        with self.assertRaises(PermissionDenied):
            item.approval_steps.first().delete()

    def test_campaign_cannot_go_live_without_approval(self):
        c = Campaign.objects.create(name="Admissions push", category="ADMISSION", objective="Fill the batch", end_date=today() + timedelta(days=30), created_by=self.ml)
        c.status = "ACTIVE"
        with self.assertRaises(ApprovalRequired):
            c.save()
        workflow.submit(c, self.ml)
        c.refresh_from_db()
        self.assertEqual([s.stage for s in c.approval_steps.all()], ["MANAGER", "FOUNDER"])
        for u in (self.manager, self.founder):
            c.refresh_from_db()
            workflow.decide(workflow.can_decide(u, c).pk, u, "APPROVE")
        c.refresh_from_db()
        self.assertTrue(c.is_fully_approved())
        c.status = "ACTIVE"
        c.save()
        c.budget = Decimal("99999")
        c.save()  # a key detail changed on a running campaign: approvals are cancelled
        c.refresh_from_db()
        self.assertEqual(c.status, "DRAFT")


class PublishingTests(MarketingBase):
    def approved(self):
        return self.approve_through(self.content())

    def test_schedule_and_manual_publish_need_url_or_proof(self):
        item = self.approved()
        rec = publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=1))
        with self.assertRaises(publishing.PublishError):
            publishing.mark_published(rec.pk, self.dme, "", None)
        publishing.mark_published(rec.pk, self.dme, "https://instagram.com/p/abc", None)
        rec.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual((rec.status, rec.method, item.status), ("PUBLISHED", "MANUAL", "PUBLISHED"))
        self.assertEqual(item.published_url, "https://instagram.com/p/abc")

    def test_proof_upload_is_enough(self):
        item = self.approved()
        rec = publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=1))
        proof = uploads.store(SimpleUploadedFile("shot.png", png_bytes(), content_type="image/png"), self.dme, content=item, is_creative=False)
        publishing.mark_published(rec.pk, self.dme, "", proof)
        rec.refresh_from_db()
        self.assertEqual(rec.status, "PUBLISHED")

    def test_interns_and_plain_employees_cannot_schedule_or_publish(self):
        item = self.approved()
        with self.assertRaises(PermissionDenied):
            publishing.schedule(item.pk, self.intern, timezone.now() + timedelta(days=1))
        rec = publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=1))
        with self.assertRaises(PermissionDenied):
            publishing.mark_published(rec.pk, self.intern, "https://x.example/p", None)

    def test_failed_publishing_can_be_rescheduled(self):
        item = self.approved()
        rec = publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=1))
        publishing.mark_failed(rec.pk, self.dme, "Platform was down")
        item.refresh_from_db()
        self.assertEqual(item.status, "FAILED")
        publishing.reschedule(rec.pk, self.dme, timezone.now() + timedelta(days=2))
        item.refresh_from_db()
        self.assertEqual(item.status, "SCHEDULED")

    def test_publish_urls_refuse_unauthorised_people(self):
        item = self.approved()
        rec = publishing.schedule(item.pk, self.dme, timezone.now() + timedelta(days=1))
        self.login(self.intern)
        r = self.client.post(f"/marketing/publishing/{rec.pk}/published/", {"published_url": "https://x.example/p"})
        self.assertEqual(r.status_code, 403)  # an intern cannot even open someone else's content
        self.login(self.plain)
        self.assertEqual(self.client.get("/marketing/").status_code, 403)
        self.assertEqual(self.client.post(f"/marketing/content/{item.pk}/schedule/", {"when": "2030-01-01T10:00"}).status_code, 403)

    def test_scheduling_endpoint_refuses_unapproved_content(self):
        item = self.content()
        self.login(self.dme)
        r = self.client.post(f"/marketing/content/{item.pk}/schedule/", {"when": (timezone.now() + timedelta(days=2)).strftime("%Y-%m-%dT%H:%M")})
        self.assertEqual(r.status_code, 302)
        self.assertFalse(PublishingRecord.objects.exists())
        item.refresh_from_db()
        self.assertEqual(item.status, "DRAFT")

    def test_no_api_means_never_automatic(self):
        from marketing import publishers

        for p in ("INSTAGRAM", "FACEBOOK", "LINKEDIN", "YOUTUBE"):
            self.assertFalse(publishers.integration_status(p)["configured"])
        with self.assertRaises(publishers.NotConfigured):
            publishers.publisher_for("INSTAGRAM").publish(None, None)


class ViewAndAccessTests(MarketingBase):
    def test_create_content_through_the_form_and_scoping(self):
        self.login(self.dme)
        r = self.client.post("/marketing/content/new/", {"title": "Festival wishes", "platforms": ["FACEBOOK"], "content_type": "FESTIVAL", "caption": "Happy festival", "hashtags": "#festival",
                                                         "planned_date": str(today() + timedelta(days=5)), "creatives": SimpleUploadedFile("f.png", png_bytes(), content_type="image/png")})
        self.assertEqual(r.status_code, 302)
        item = ContentItem.objects.get(title="Festival wishes")
        self.assertEqual((item.created_by, item.status), (self.dme, "DRAFT"))
        self.assertEqual(item.files.count(), 1)
        self.login(self.dme2)  # another DME cannot open it
        self.assertEqual(self.client.get(f"/marketing/content/{item.pk}/").status_code, 403)
        self.login(self.tl)  # the creator's Team Lead can
        self.assertEqual(self.client.get(f"/marketing/content/{item.pk}/").status_code, 200)
        self.login(self.founder)
        self.assertEqual(self.client.get(f"/marketing/content/{item.pk}/").status_code, 200)

    def test_http_decision_by_non_approver_is_refused(self):
        item = self.content()
        workflow.submit(item, self.dme)
        step = item.approval_steps.get(stage="TEAM_LEAD")
        self.login(self.manager)  # out of turn
        self.assertEqual(self.client.post(f"/marketing/content/{item.pk}/decide/{step.pk}/", {"decision": "approve"}).status_code, 403)
        self.login(self.dme)  # the creator approving own work
        self.assertEqual(self.client.post(f"/marketing/content/{item.pk}/decide/{step.pk}/", {"decision": "approve"}).status_code, 403)
        item.refresh_from_db()
        self.assertEqual(item.current_stage, "TEAM_LEAD")
        self.login(self.tl)
        self.assertEqual(self.client.post(f"/marketing/content/{item.pk}/decide/{step.pk}/", {"decision": "approve"}).status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.current_stage, "MARKETING_LEAD")

    def test_all_marketing_pages_load_for_every_marketing_role(self):
        item = self.approve_through(self.content())
        camp = Campaign.objects.create(name="Brand push", category="BRAND", objective="Awareness", end_date=today() + timedelta(days=9), created_by=self.ml)
        pages = ["/marketing/", "/marketing/content/", "/marketing/calendar/", "/marketing/publishing/", "/marketing/campaigns/", "/marketing/tasks/", "/marketing/leads/", "/marketing/daily/",
                 "/marketing/library/", f"/marketing/content/{item.pk}/", f"/marketing/campaigns/{camp.pk}/"]
        for user in (self.founder, self.manager, self.ml, self.tl, self.dme, self.intern):
            self.login(user)
            for url in pages:
                r = self.client.get(url)
                if r.status_code == 403:
                    self.assertIn(user, (self.dme2, self.intern, self.dme, self.tl), f"{user.role} {url}")  # only out-of-scope detail pages may be refused
                    continue
                self.assertEqual(r.status_code, 200, f"{user.role} {url}")
        for user in (self.founder, self.manager, self.ml, self.tl):
            self.login(user)
            self.assertEqual(self.client.get("/marketing/approvals/").status_code, 200)
        self.login(self.dme)
        self.assertEqual(self.client.get("/marketing/approvals/").status_code, 403)
        self.assertEqual(self.client.get("/marketing/settings/").status_code, 403)
        self.login(self.founder)
        self.assertEqual(self.client.get("/marketing/settings/").status_code, 200)

    def test_file_access_is_permission_checked_and_hardened(self):
        item = self.content()
        mf = item.files.get()
        self.login(self.dme)
        r = self.client.get(f"/marketing/files/{mf.pk}/")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r["X-Content-Type-Options"], "nosniff")
        self.assertTrue(r["Content-Disposition"].startswith("inline"))
        self.login(self.dme2)
        self.assertEqual(self.client.get(f"/marketing/files/{mf.pk}/").status_code, 403)
        self.login(self.plain)
        self.assertEqual(self.client.get(f"/marketing/files/{mf.pk}/").status_code, 403)

    def test_dashboard_numbers_follow_the_role(self):
        a = self.content(title="A")
        self.content(creator=self.dme2, title="B")
        workflow.submit(a, self.dme)
        d_dme = stats.dashboard(self.dme)
        d_founder = stats.dashboard(self.founder)
        card = lambda d, label: next(c["value"] for c in d["cards"] if c["label"] == label)  # noqa: E731
        self.assertEqual(card(d_dme, "Content created"), 1)
        self.assertEqual(card(d_founder, "Content created"), 2)
        self.assertEqual(card(d_founder, "Pending approvals"), 1)
        self.assertEqual([s.pk for s, _ in d_dme["pending_for_me"]], [])
        self.assertEqual([s.pk for s, _ in stats.dashboard(self.tl)["pending_for_me"]], [a.pk])


class UploadTests(MarketingBase):
    def test_content_is_checked_not_the_extension(self):
        with self.assertRaises(Exception):
            uploads.classify(SimpleUploadedFile("evil.png", b"<script>alert(1)</script>", content_type="image/png"))
        with self.assertRaises(Exception):
            uploads.classify(SimpleUploadedFile("tool.exe", b"MZ\x90\x00\x03", content_type="application/octet-stream"))
        self.assertEqual(uploads.classify(SimpleUploadedFile("c.png", png_bytes()))[0], "IMAGE")
        self.assertEqual(uploads.classify(SimpleUploadedFile("reel.mp4", b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 40))[0], "VIDEO")
        self.assertEqual(uploads.classify(SimpleUploadedFile("brief.pdf", b"%PDF-1.4\n%..."))[0], "DOCUMENT")

    def test_one_form_can_create_a_draft_per_selected_platform_each_with_the_creative(self):
        self.login(self.dme)
        r = self.client.post("/marketing/content/new/", {"title": "Launch day", "platforms": ["INSTAGRAM", "LINKEDIN", "FACEBOOK"], "content_type": "IMAGE", "caption": "We are live",
                                                         "hashtags": "#live", "planned_date": str(today() + timedelta(days=2)),
                                                         "creatives": SimpleUploadedFile("l.png", png_bytes(), content_type="image/png")})
        self.assertEqual(r.status_code, 302)
        items = ContentItem.objects.filter(title="Launch day").order_by("platform")
        self.assertEqual([i.platform for i in items], ["FACEBOOK", "INSTAGRAM", "LINKEDIN"])
        for i in items:
            self.assertEqual((i.created_by, i.status, i.files.filter(is_creative=True).count(), i.caption), (self.dme, "DRAFT", 1, "We are live"))
        workflow.submit(items[0], self.dme)  # a sibling draft is independently submittable

    def test_platform_field_offers_select_all(self):
        self.login(self.dme)
        page = self.client.get("/marketing/content/new/").content.decode()
        self.assertIn("data-select-all", page)
        self.assertEqual(page.count('name="platforms"'), 4)

    def test_at_least_one_platform_and_per_platform_limits_apply(self):
        self.login(self.dme)
        base = {"title": "T", "content_type": "IMAGE", "caption": "c", "planned_date": str(today()), "creatives": SimpleUploadedFile("a.png", png_bytes(), content_type="image/png")}
        self.assertEqual(self.client.post("/marketing/content/new/", base).status_code, 200)
        self.assertFalse(ContentItem.objects.filter(title="T").exists())
        long_caption = dict(base, platforms=["FACEBOOK", "INSTAGRAM"], caption="x" * 2300, creatives=SimpleUploadedFile("a.png", png_bytes(), content_type="image/png"))
        r = self.client.post("/marketing/content/new/", long_caption)
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Instagram captions can have at most 2200")
        self.assertFalse(ContentItem.objects.filter(title="T").exists())

    def test_reel_requires_a_video_file(self):
        self.login(self.dme)
        r = self.client.post("/marketing/content/new/", {"title": "Reel", "platforms": ["INSTAGRAM"], "content_type": "REEL", "caption": "c", "planned_date": str(today()),
                                                         "creatives": SimpleUploadedFile("c.png", png_bytes(), content_type="image/png")})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(ContentItem.objects.filter(title="Reel").exists())

    def test_library_upload_and_delete_rules(self):
        self.login(self.dme)
        r = self.client.post("/marketing/library/upload/", {"category": "LOGO", "title": "Logo", "files": SimpleUploadedFile("logo.png", png_bytes(), content_type="image/png")})
        self.assertEqual(r.status_code, 302)
        mf = MarketingFile.objects.get(library_category="LOGO")
        self.login(self.dme2)
        self.assertEqual(self.client.post(f"/marketing/library/{mf.pk}/delete/").status_code, 403)
        self.login(self.dme)
        self.assertEqual(self.client.post(f"/marketing/library/{mf.pk}/delete/").status_code, 302)


class ReportsAndTasksTests(MarketingBase):
    def test_reports_and_exports(self):
        self.approve_through(self.content())
        for kind in ("daily", "weekly", "monthly"):
            self.login(self.ml)
            r = self.client.get(f"/marketing/reports/?type={kind}&date={today()}")
            self.assertEqual(r.status_code, 200, kind)
            x = self.client.get(f"/marketing/reports/?type={kind}&date={today()}&export=xlsx")
            self.assertEqual(x.status_code, 200)
            self.assertIn("spreadsheetml", x["Content-Type"])
        p = self.client.get(f"/marketing/reports/?type=monthly&date={today()}&export=pdf")
        self.assertEqual(p["Content-Type"], "application/pdf")
        self.assertTrue(p.content.startswith(b"%PDF"))
        self.login(self.dme)
        self.assertEqual(self.client.get("/marketing/reports/").status_code, 403)

    def test_manual_analytics_are_labelled_manual(self):
        self.login(self.ml)
        r = self.client.post("/marketing/analytics/new/", {"month": str(today()), "platform": "INSTAGRAM", "reach": "1000", "impressions": "2500", "engagement": "120", "followers_gained": "15",
                                                           "website_traffic": "300", "spend": "500"})
        self.assertEqual(r.status_code, 302)
        sections = stats.monthly_report(today().year, today().month)
        summary = {row[0]: row for row in sections[0]["rows"]}
        self.assertEqual(summary["Total reach"][1], 1000)
        self.assertEqual(summary["Total reach"][2], "Manual")
        self.assertIn("No platform API is connected", sections[0]["note"])

    def test_marketing_task_flow_and_escalation_targets(self):
        self.login(self.tl)
        r = self.client.post("/marketing/tasks/new/", {"title": "Design Diwali post", "assigned_to": self.dme.pk, "priority": "HIGH", "due_date": str(today() + timedelta(days=2)),
                                                       "start_date": str(today()), "reference_links": "https://example.com/ref"})
        self.assertEqual(r.status_code, 302)
        t = Task.objects.get(title="Design Diwali post")
        self.assertTrue(t.is_marketing)
        task_services.progress_update(t.pk, self.dme, "SUBMITTED", 100, "done")
        task_services.review(t.pk, self.tl, "REOPEN", "Change the colours")
        t.refresh_from_db()
        self.assertEqual(t.status, Task.REVISION)
        Task.objects.filter(pk=t.pk).update(due_date=today() - timedelta(days=5))
        from core.models import EmailLog

        task_services.send_overdue_notices()
        got = set(EmailLog.objects.filter(email_type="TASK_OVERDUE").values_list("recipient", flat=True))
        self.assertTrue({self.dme.email, self.tl.email, self.manager.email, self.founder.email} <= got)
        self.assertNotIn("hr@example.com", got)

    def test_intern_evaluation_by_team_lead_only(self):
        self.login(self.tl)
        month = today().replace(day=1)
        r = self.client.post(f"/marketing/interns/{self.intern.pk}/?month={month:%Y-%m}", {"quality_rating": 4, "feedback": "Good progress"})
        self.assertEqual(r.status_code, 302)
        ev = self.intern.marketing_evaluations.get()
        self.assertTrue(0 <= ev.score <= 100)
        self.login(self.intern)
        self.assertEqual(self.client.get(f"/marketing/interns/{self.intern.pk}/").status_code, 200)
        self.assertEqual(self.client.post(f"/marketing/interns/{self.intern.pk}/", {"quality_rating": 5, "feedback": "self"}).status_code, 200)
        self.assertEqual(self.intern.marketing_evaluations.get().quality_rating, 4)
        self.login(self.dme)
        self.assertEqual(self.client.get(f"/marketing/interns/{self.intern.pk}/").status_code, 403)


class MarketingLeadTests(MarketingBase):
    def test_marketing_user_logs_a_campaign_lead_into_the_existing_crm(self):
        camp = Campaign.objects.create(name="Python batch ads", category="LEADGEN", objective="Leads", end_date=today() + timedelta(days=20), created_by=self.ml)
        self.login(self.dme)
        r = self.client.post("/leads/new/TRAINING/", {"name": "Meera", "phone": "9876500123", "source": "INSTAGRAM", "campaign": camp.pk, "priority": "WARM"})
        self.assertEqual(r.status_code, 302)
        lead = Lead.objects.get(name="Meera")
        self.assertEqual((lead.campaign, lead.source, lead.created_by), (camp, "INSTAGRAM", self.dme))
        self.assertTrue(Notification.objects.filter(user=self.manager, title__startswith="New unassigned lead").exists())
        self.assertEqual(Lead.objects.filter(phone_key="9876500123").count(), 1)  # no duplicate record
        self.assertEqual(self.client.get(f"/leads/{lead.pk}/").status_code, 200)  # they can see what they logged
        self.login(self.dme2)
        self.assertEqual(self.client.get(f"/leads/{lead.pk}/").status_code, 403)  # but not another person's lead
        self.login(self.ml)
        self.assertEqual(self.client.get(f"/leads/{lead.pk}/").status_code, 200)  # the marketing head follows every campaign lead
        r = self.client.get("/marketing/leads/")
        self.assertContains(r, "Instagram")


class NotificationTests(MarketingBase):
    def test_notify_and_the_centre(self):
        self.assertEqual(notify([self.dme, self.dme, None], "Hello", "msg", url="/marketing/", kind="MARKETING"), 1)  # de-duplicated
        self.login(self.dme)
        r = self.client.get("/notifications/")
        self.assertContains(r, "Hello")
        n = Notification.objects.get(user=self.dme, title="Hello")
        self.assertIsNone(n.read_at)
        r = self.client.get(f"/notifications/{n.pk}/open/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/marketing/")
        n.refresh_from_db()
        self.assertIsNotNone(n.read_at)
        self.login(self.dme2)
        self.assertEqual(self.client.get(f"/notifications/{n.pk}/open/").status_code, 404)  # nobody reads another person's notification

    def test_notification_open_never_redirects_off_site(self):
        n = Notification.objects.create(user=self.dme, title="x", url="https://evil.example/")
        self.login(self.dme)
        self.assertEqual(self.client.get(f"/notifications/{n.pk}/open/")["Location"], "/notifications/")

    def test_once_per_day_and_mark_all_read(self):
        self.assertEqual(notify(self.dme, "Daily", kind="X", once_per_day=True), 1)
        self.assertEqual(notify(self.dme, "Daily", kind="X", once_per_day=True), 0)
        self.login(self.dme)
        self.client.post("/notifications/read-all/")
        self.assertFalse(Notification.objects.filter(user=self.dme, read_at__isnull=True).exists())

    def test_every_role_has_a_notification_page(self):
        for u in (self.founder, self.manager, self.head, self.bde1, self.finance, self.tl, self.ml, self.dme, self.intern, self.plain):
            self.login(u)
            self.assertEqual(self.client.get("/notifications/").status_code, 200, u.role)

    def test_forgotten_follow_up_dates_trigger_email_and_in_app_reminders(self):
        from core.models import EmailLog

        self.bde1.reports_to = self.head
        self.bde1.save()
        lead = Lead.objects.create(line="TRAINING", name="Forgot Date", phone="9876511111", status="CONTACTED", owner=self.bde1, team_lead=self.head, created_by=self.head)
        late = Lead.objects.create(line="TRAINING", name="Late One", phone="9876522222", status="CONTACTED", owner=self.bde1, team_lead=self.head, next_follow_up=today() - timedelta(days=2), created_by=self.head)
        sent = lead_services.send_followup_digests()
        self.assertGreaterEqual(sent, 1)
        n = Notification.objects.filter(user=self.bde1, kind="LEAD")
        self.assertEqual(n.count(), 1)
        self.assertIn("no follow-up date", n.first().title)
        mail = EmailLog.objects.filter(email_type="LEAD_DIGEST", recipient=self.bde1.email).first()
        self.assertIsNotNone(mail)
        self.assertTrue(Notification.objects.filter(user=self.head, kind="LEAD").exists())  # the BDE Lead hears about the team too
        self.assertEqual(lead_services.send_followup_digests(), 0)  # once a day
        self.assertEqual(Notification.objects.filter(user=self.bde1, kind="LEAD").count(), 1)
        lead.refresh_from_db(), late.refresh_from_db()


class ShiftTests(MarketingBase):
    def test_login_logout_time_is_editable_and_used_for_lateness(self):
        HRSettings.load()
        self.login(self.founder)
        r = self.client.post("/accounts/users/new/", {"username": "shifty", "first_name": "Shift", "last_name": "Y", "email": "s@example.com", "role": R.DME, "phone": "9876500000", "date_of_birth": "1998-05-17", "designation": "Executive", "joining_date": "2025-01-10", "reports_to": str(self.founder.pk), "employment_status": "ACTIVE", "work_mode": "WFO", "password1": "Str0ng#Passw0rd",
                                                      "password2": "Str0ng#Passw0rd", "shift_start": "10:00", "shift_end": "19:00", "track_attendance": "on"})
        self.assertEqual(r.status_code, 302)
        u = User.objects.get(username="shifty")
        self.assertEqual((u.shift_start, u.shift_end), (time(10, 0), time(19, 0)))
        self.assertEqual(hr_services.shift_for(u), (time(10, 0), time(19, 0)))
        self.assertEqual(hr_services.shift_for(self.dme), (HRSettings.load().workday_start, HRSettings.load().workday_end))

    def test_only_one_of_the_two_times_is_rejected(self):
        self.login(self.founder)
        r = self.client.post("/accounts/users/new/", {"username": "half", "first_name": "H", "last_name": "F", "email": "h@example.com", "role": R.DME, "phone": "9876500000", "date_of_birth": "1998-05-17", "designation": "Executive", "joining_date": "2025-01-10", "reports_to": str(self.founder.pk), "employment_status": "ACTIVE", "work_mode": "WFO", "password1": "Str0ng#Passw0rd",
                                                      "password2": "Str0ng#Passw0rd", "shift_start": "10:00"})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(username="half").exists())

    def test_late_mark_uses_the_persons_own_login_time(self):
        d = today()
        while d.weekday() >= 5:
            d -= timedelta(days=1)
        moment = timezone.make_aware(datetime.combine(d, time(10, 5)))
        self.dme.shift_start, self.dme.shift_end = time(10, 0), time(19, 0)
        self.dme.save()
        with mock.patch("django.utils.timezone.now", return_value=moment):
            att = hr_services.check_in(self.dme)
        self.assertFalse(att.is_late)  # 10:05 against a 10:00 login time with 10 minutes grace
        with mock.patch("django.utils.timezone.now", return_value=moment):
            late = hr_services.check_in(self.dme2)  # default company hours 09:30
        self.assertTrue(late.is_late)