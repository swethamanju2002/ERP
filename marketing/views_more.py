"""Marketing: campaigns, tasks, lead tracking, reports, analytics, daily reports, intern evaluation, asset library, settings."""
from datetime import date, timedelta
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.notifications import notify
from core.permissions import role_required
from core.utils import paginate, today
from core.viewkit import FilterForm, action, cell, form_page, render_table
from leads import services as lead_services
from leads.models import Lead
from taskboard import services as task_services
from taskboard.views import _list as task_list
from . import access, exports, stats, uploads, workflow
from .forms import CampaignForm, CampaignResultsForm, DailyReportForm, DecisionForm, EvaluationForm, LibraryUploadForm, MarketingTaskForm, MetricForm, SettingsForm
from .models import ApprovalRequired, ApprovalStep, Campaign, ContentItem, DailyReport, InternEvaluation, MarketingActivity, MarketingFile, MarketingMetric, MarketingSettings, STAGES

viewer = role_required(*R.MARKETING_VIEWERS)
CAMPAIGN_CREATORS = (R.MARKETING_LEAD, R.TEAM_LEAD)
CAMPAIGN_BADGE = {"DRAFT": "secondary", "IN_REVIEW": "warning", "REVISION": "info", "REJECTED": "danger", "APPROVED": "success", "ACTIVE": "success", "PAUSED": "warning", "COMPLETED": "primary", "CANCELLED": "secondary"}


def _fmt(n):
    return f"Rs. {n:,.0f}"


# ================================================================== campaigns
@viewer
def campaign_list(request):
    qs = access.visible_campaigns(request.user)
    f = FilterForm.build(request.GET, {"status": forms.ChoiceField(required=False, choices=[("", "All statuses")] + Campaign.STATUSES),
                                      "category": forms.ChoiceField(required=False, choices=[("", "All categories")] + Campaign.CATEGORIES)})
    if f.is_valid():
        if f.cleaned_data["status"]:
            qs = qs.filter(status=f.cleaned_data["status"])
        if f.cleaned_data["category"]:
            qs = qs.filter(category=f.cleaned_data["category"])
    row = lambda c: [cell(c.name, f"/marketing/campaigns/{c.pk}/"), cell(c.get_category_display()), cell(c.get_platform_display()), cell(f"{c.start_date:%d %b} - {c.end_date:%d %b %Y}"),  # noqa: E731
                     cell(_fmt(c.budget)), cell(c.get_status_display() + (f" · {c.awaiting_label}" if c.status == "IN_REVIEW" else ""), badge=c.status)]
    acts = [action("New campaign", "/marketing/campaigns/new/", "btn-primary", "plus-circle")] if request.user.role in CAMPAIGN_CREATORS else []
    return render_table(request, title="Campaigns", subtitle="A campaign can only go live after the full approval chain (Manager and Founder included).", qs=qs.order_by("-start_date"), row=row, filter_form=f,
                        columns=["Campaign", "Category", "Platform", "Dates", "Budget", "Status"], actions=acts, empty="No campaigns yet.")


@role_required(*CAMPAIGN_CREATORS)
def campaign_new(request):
    form = CampaignForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        c = form.save(commit=False)
        c.created_by = request.user
        c.save()
        form.save_m2m()
        MarketingActivity.objects.create(actor=request.user, verb="CREATED", text=f"{request.user} created campaign '{c}'", url=f"/marketing/campaigns/{c.pk}/", campaign=c)
        log_audit("MARKETING_CAMPAIGN_CREATED", request=request, obj=c)
        messages.success(request, "Campaign saved as a draft. Submit it for approval when ready.")
        return redirect("marketing:campaign_detail", pk=c.pk)
    return form_page(request, form, title="New campaign", breadcrumbs=[("Campaigns", "/marketing/campaigns/")], cancel_url="/marketing/campaigns/")


@viewer
def campaign_detail(request, pk):
    c = access.get_campaign_or_403(request.user, pk)
    content = c.content.all()
    leads = c.leads.all()
    won = leads.filter(status=Lead.WON)
    revenue = won.aggregate(v=Sum("deal_value"))["v"] or Decimal("0")
    spend = c.spent or Decimal("0")
    steps = {}
    for s in c.approval_steps.select_related("acted_by"):
        steps.setdefault(s.round, []).append(s)
    perf = {"content": content.count(), "published": content.filter(status=ContentItem.PUBLISHED).count(), "tasks": c.tasks.count(), "tasks_done": c.tasks.filter(status="DONE").count(),
            "leads": leads.count(), "won": won.count(), "revenue": revenue, "spend": spend, "cpl": (spend / leads.count()).quantize(Decimal("0.01")) if leads.count() and spend else None,
            "roi": round((revenue - spend) * 100 / spend, 1) if spend else None, "budget_used": round(spend * 100 / c.budget, 1) if c.budget else None}
    sources = leads.values("source").annotate(n=Count("id"), w=Count("id", filter=Q(status=Lead.WON))).order_by("-n")
    can_edit = (request.user.pk == c.created_by_id or request.user.role == R.MARKETING_LEAD)
    return render(request, "marketing/campaign_detail.html", {
        "c": c, "title": c.name, "breadcrumbs": [("Campaigns", "/marketing/campaigns/")], "perf": perf, "sources": [(dict(Lead.SOURCES).get(s["source"], s["source"]), s["n"], s["w"]) for s in sources],
        "content": content.select_related("created_by")[:15], "current_steps": steps.get(c.approval_round, []), "my_step": workflow.can_decide(request.user, c), "decision_form": DecisionForm(),
        "can_edit": can_edit, "can_submit": request.user.pk == c.created_by_id and c.status in (Campaign.DRAFT, Campaign.REVISION, Campaign.REJECTED),
        "can_run": request.user.role in R.MARKETING_PLANNERS, "results_form": CampaignResultsForm(instance=c), "fully_approved": c.is_fully_approved(),
        "team": c.team.all(), "frozen": c.status in Campaign.FROZEN})


@role_required(*CAMPAIGN_CREATORS)
def campaign_edit(request, pk):
    c = access.get_campaign_or_403(request.user, pk)
    access.require(request.user.pk == c.created_by_id or request.user.role == R.MARKETING_LEAD)
    was = c.status
    form = CampaignForm(request.POST or None, instance=c)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.save()
        form.save_m2m()
        log_audit("MARKETING_CAMPAIGN_EDITED", request=request, obj=obj, previous={"status": was})
        if was in Campaign.FROZEN and obj.status == Campaign.DRAFT:
            messages.warning(request, "The campaign was already in approval/approved: its approvals were cancelled. Submit it again.")
        else:
            messages.success(request, "Campaign saved.")
        return redirect("marketing:campaign_detail", pk=pk)
    warn = "Changing the key details of an approved or running campaign cancels its approvals." if c.status in Campaign.FROZEN else ""
    return form_page(request, form, title=f"Edit - {c.name}", breadcrumbs=[("Campaigns", "/marketing/campaigns/"), (c.name, f"/marketing/campaigns/{pk}/")], cancel_url=f"/marketing/campaigns/{pk}/", help_text=warn)


@viewer
@require_POST
def campaign_submit(request, pk):
    c = access.get_campaign_or_403(request.user, pk)
    try:
        workflow.submit(c, request.user)
        messages.success(request, "Campaign submitted for approval.")
    except workflow.WorkflowError as e:
        messages.error(request, str(e))
    return redirect("marketing:campaign_detail", pk=pk)


@viewer
@require_POST
def campaign_decide(request, pk, step_pk):
    c = access.get_campaign_or_403(request.user, pk)
    step = get_object_or_404(ApprovalStep, pk=step_pk, campaign=c)
    decision = {"approve": "APPROVE", "revision": "REVISION", "reject": "REJECT"}.get(request.POST.get("decision"))
    if not decision:
        raise PermissionDenied
    try:
        workflow.decide(step.pk, request.user, decision, request.POST.get("comment", ""))
        messages.success(request, "Decision recorded.")
    except workflow.WorkflowError as e:
        messages.error(request, str(e))
    return redirect("marketing:campaign_detail", pk=pk)


@viewer
@require_POST
def campaign_results(request, pk):
    c = access.get_campaign_or_403(request.user, pk)
    access.require(request.user.pk == c.created_by_id or request.user.role in R.MARKETING_PLANNERS or request.user in c.team.all())
    form = CampaignResultsForm(request.POST, instance=c)
    if form.is_valid():
        form.save()
        log_audit("MARKETING_CAMPAIGN_RESULTS", request=request, obj=c)
        messages.success(request, "Results updated.")
    return redirect("marketing:campaign_detail", pk=pk)


@viewer
@require_POST
def campaign_status(request, pk):
    """Start / pause / resume / complete / cancel. Going live (ACTIVE) is refused by the model unless the campaign is fully approved."""
    c = access.get_campaign_or_403(request.user, pk)
    access.require(request.user.role in R.MARKETING_PLANNERS)
    to = request.POST.get("to")
    allowed = {"ACTIVE": (Campaign.APPROVED, Campaign.PAUSED), "PAUSED": (Campaign.ACTIVE,), "COMPLETED": (Campaign.ACTIVE, Campaign.PAUSED),
               "CANCELLED": (Campaign.DRAFT, Campaign.REVISION, Campaign.REJECTED, Campaign.APPROVED, Campaign.ACTIVE, Campaign.PAUSED, Campaign.IN_REVIEW)}
    if to not in allowed or c.status not in allowed[to]:
        messages.error(request, "That change is not possible from the current status.")
        return redirect("marketing:campaign_detail", pk=pk)
    try:
        c.status = to
        if to == "CANCELLED":
            workflow.ApprovalStep.objects.filter(campaign=c, round=c.approval_round, status=ApprovalStep.PENDING).update(status=ApprovalStep.VOID)
        c.save()
        log_audit("MARKETING_CAMPAIGN_STATUS", request=request, obj=c, new={"status": to})
        MarketingActivity.objects.create(actor=request.user, verb="CAMPAIGN", text=f"{request.user} set campaign '{c}' to {c.get_status_display()}", url=f"/marketing/campaigns/{c.pk}/", campaign=c)
        messages.success(request, f"Campaign is now {c.get_status_display()}.")
    except ApprovalRequired as e:
        messages.error(request, str(e))
        c.refresh_from_db()
    return redirect("marketing:campaign_detail", pk=pk)


# ================================================================== marketing tasks (same task engine as the rest of the ERP)
@viewer
def tasks_list(request):
    qs = stats.marketing_tasks(request.user).select_related("assigned_by", "assigned_to")
    resp = task_list(request, qs, title="Marketing tasks", subtitle="Allocated by Team Leads and the Marketing Team Lead. Overdue tasks escalate to the Team Lead, Manager and Founder.", show_person="to" if request.user.role not in (R.DME, R.MKT_INTERN) else "by", tab="marketing")
    return resp


@viewer
def task_new(request):
    if not task_services.assignable_users(request.user).exists():
        raise PermissionDenied
    form = MarketingTaskForm(request.POST or None, request.FILES or None, assigner=request.user)
    if request.method == "POST" and form.is_valid():
        try:
            task = task_services.create(request.user, form)
        except task_services.TaskError as e:
            form.add_error(None, str(e))
        else:
            messages.success(request, f"Task allocated to {task.assigned_to}.")
            return redirect("taskboard:detail", pk=task.pk)
    return render(request, "taskboard/task_form.html", {"form": form, "title": "New marketing task", "breadcrumbs": [("Marketing tasks", "/marketing/tasks/")], "help_text": "Allocate daily work to DMEs and interns. They update progress; you review and complete it.",
                                                       "extra_fields": ["start_date", "reference_links", "campaign"]})


# ================================================================== lead generation tracking (reuses the CRM leads)
@viewer
def leads_tracking(request):
    qs = lead_services.visible_leads(request.user).filter(stats.MARKETING_LEAD_Q)
    f = FilterForm.build(request.GET, {"source": forms.ChoiceField(required=False, choices=[("", "All sources")] + Lead.SOURCES),
                                      "campaign": forms.ModelChoiceField(required=False, queryset=Campaign.objects.all(), empty_label="All campaigns")})
    if f.is_valid():
        if f.cleaned_data["source"]:
            qs = qs.filter(source=f.cleaned_data["source"])
        if f.cleaned_data["campaign"]:
            qs = qs.filter(campaign=f.cleaned_data["campaign"])
    t = today()
    by_source = list(qs.order_by().values("source").annotate(n=Count("id"), won=Count("id", filter=Q(status=Lead.WON)), overdue=Count("id", filter=Q(status__in=Lead.OPEN, next_follow_up__lt=t)),
                                                             rev=Sum("deal_value", filter=Q(status=Lead.WON))).order_by("-n"))
    by_campaign = list(qs.filter(campaign__isnull=False).order_by().values("campaign__name", "campaign_id").annotate(n=Count("id"), won=Count("id", filter=Q(status=Lead.WON)),
                                                                                                                      rev=Sum("deal_value", filter=Q(status=Lead.WON))).order_by("-n"))
    page = paginate(request, qs.order_by("-created_at"), 20)
    cards = [{"label": "Marketing leads", "value": qs.count(), "icon": "funnel", "tone": "primary"}, {"label": "Converted (won)", "value": qs.filter(status=Lead.WON).count(), "icon": "trophy", "tone": "success"},
             {"label": "Follow-ups overdue", "value": qs.filter(status__in=Lead.OPEN, next_follow_up__lt=t).count(), "icon": "exclamation-triangle", "tone": "danger"},
             {"label": "Revenue generated", "value": _fmt(qs.filter(status=Lead.WON).aggregate(v=Sum("deal_value"))["v"] or 0), "icon": "cash-coin", "tone": "success"}]
    return render(request, "marketing/leads_tracking.html", {"title": "Lead generation", "cards": cards, "by_source": [(dict(Lead.SOURCES).get(r["source"], r["source"]), r) for r in by_source], "by_campaign": by_campaign,
                                                            "page_obj": page, "leads": list(page.object_list), "filter_form": f, "today": t})


# ================================================================== reports
@role_required(*R.MARKETING_PLANNERS, R.TEAM_LEAD)
def reports(request):
    kind = request.GET.get("type", "daily")
    if kind not in ("daily", "weekly", "monthly"):
        kind = "daily"
    try:
        ref = date.fromisoformat(request.GET.get("date") or "")
    except ValueError:
        ref = today()
    if kind == "daily":
        sections, title, fname = stats.daily_report(ref), f"Daily marketing report - {ref:%d %b %Y}", f"marketing_daily_{ref}"
    elif kind == "weekly":
        start = ref - timedelta(days=ref.weekday())
        end = start + timedelta(days=6)
        sections, title, fname = stats.weekly_report(start, end), f"Weekly marketing report - {start:%d %b} to {end:%d %b %Y}", f"marketing_weekly_{start}"
    else:
        sections, title, fname = stats.monthly_report(ref.year, ref.month), f"Monthly marketing report - {ref:%B %Y}", f"marketing_monthly_{ref:%Y-%m}"
    fmt = request.GET.get("export")
    if fmt in ("xlsx", "pdf"):
        log_audit("MARKETING_REPORT_EXPORTED", request=request, comment=f"{kind} {ref} {fmt}")
        return (exports.to_xlsx if fmt == "xlsx" else exports.to_pdf)(title, sections, fname)
    return render(request, "marketing/reports.html", {"title": "Marketing reports", "kind": kind, "ref": ref, "sections": sections, "report_title": title})


# ================================================================== analytics entries (manual or API sourced)
ANALYTICS_ROLES = R.MARKETING_PLANNERS + (R.TEAM_LEAD, R.DME)


@role_required(*ANALYTICS_ROLES)
def analytics_list(request):
    qs = MarketingMetric.objects.select_related("campaign", "entered_by")
    row = lambda m: [cell(f"{m.month:%b %Y}"), cell(m.get_platform_display()), cell(str(m.campaign or "-")), cell(f"{m.reach:,}"), cell(f"{m.impressions:,}"), cell(f"{m.engagement:,}"),  # noqa: E731
                     cell(f"{m.followers_gained:,}"), cell(f"{m.website_traffic:,}"), cell(_fmt(m.spend)), cell("API" if m.source == "API" else "Manual entry", badge="API" if m.source == "API" else "MANUAL"),
                     cell(str(m.entered_by or "-"))]
    return render_table(request, title="Marketing analytics", subtitle="Numbers typed in by the team are labelled 'Manual entry'. 'API' appears only when a platform integration supplied the data (none is connected yet).",
                        qs=qs, row=row, columns=["Month", "Platform", "Campaign", "Reach", "Impressions", "Engagement", "Followers", "Traffic", "Spend", "Source", "Entered by"],
                        actions=[action("Add analytics", "/marketing/analytics/new/", "btn-primary", "plus-circle")], empty="No analytics entered yet.")


@role_required(*ANALYTICS_ROLES)
def analytics_new(request):
    form = MetricForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        m = form.save(commit=False)
        m.entered_by, m.source = request.user, MarketingMetric.MANUAL  # everything typed in here is manual by definition
        m.save()
        log_audit("MARKETING_ANALYTICS_ADDED", request=request, obj=m)
        messages.success(request, "Analytics saved (manual entry).")
        return redirect("marketing:analytics")
    return form_page(request, form, title="Add analytics", breadcrumbs=[("Analytics", "/marketing/analytics/")], cancel_url="/marketing/analytics/", help_text="Manual entry - copy the numbers from the platform insights.")


# ================================================================== daily reports
@viewer
def daily_reports(request):
    from core import dailyreport as D

    user = request.user
    qs = DailyReport.objects.select_related("user")
    people = User.objects.filter(is_active=True, role__in=R.MARKETING_ROLES + (R.TEAM_LEAD,)).order_by("first_name", "username")
    if user.role not in R.MARKETING_PLANNERS:
        if user.role == R.TEAM_LEAD:
            qs = qs.filter(Q(user=user) | Q(user__reports_to=user))
            people = people.filter(Q(pk=user.pk) | Q(reports_to=user))
        else:
            qs = qs.filter(user=user)
            people = people.filter(pk=user.pk)
    form = D.filter_form(request, people)
    qs = D.apply_filters(qs, form)
    fmt = request.GET.get("export")
    if fmt in ("xlsx", "csv"):
        rows = [[f"{r.date:%d %b %Y}", str(r.user), r.user.get_role_display(), r.summary, r.posts_created, r.reels_created, r.tasks_completed, r.leads_generated, r.blockers] for r in qs]
        return D.export(request, fmt, title="Marketing daily reports", headers=["Date", "By", "Role", "Summary", "Posts", "Reels", "Tasks done", "Leads", "Blockers"], rows=rows,
                        filename=f"marketing_daily_reports_{today():%Y%m%d}")
    row = lambda r: [cell(f"{r.date:%d %b %Y}"), cell(str(r.user)), cell(r.summary[:90]), cell(r.posts_created), cell(r.reels_created), cell(r.tasks_completed), cell(r.leads_generated), cell(r.blockers[:50] or "-")]  # noqa: E731
    sub = "Submitted by you and your team." if user.role in (R.TEAM_LEAD,) else ("Every marketing report." if user.role in R.MARKETING_PLANNERS else "Your daily activity reports.")
    acts = [action("Submit today's report", "/marketing/daily/new/", "btn-primary", "journal-check")] + D.download_actions(request)
    return render_table(request, title="Daily reports", subtitle=sub, qs=qs, row=row, filter_form=form, columns=["Date", "By", "Summary", "Posts", "Reels", "Tasks done", "Leads", "Blockers"],
                        actions=acts, empty="No reports match.")


@viewer
def daily_new(request):
    initial = {"date": today()}
    t = today()
    initial["tasks_completed"] = stats.Task.objects.filter(is_marketing=True, assigned_to=request.user, status="DONE", completed_at__date=t).count()
    initial["posts_created"] = ContentItem.objects.filter(created_by=request.user, created_at__date=t).exclude(content_type__in=("REEL", "SHORT_VIDEO")).count()
    initial["reels_created"] = ContentItem.objects.filter(created_by=request.user, created_at__date=t, content_type__in=("REEL", "SHORT_VIDEO")).count()
    form = DailyReportForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        r = form.save(commit=False)
        r.user = request.user
        r.save()
        from core import dailyreport as D

        D.notify_submission(request.user, r, url="/marketing/daily/", kind="MARKETING",
                            rows=[("Date", f"{r.date:%d %b %Y}"), ("Posts", r.posts_created), ("Reels", r.reels_created), ("Tasks done", r.tasks_completed), ("Leads generated", r.leads_generated),
                                  ("Blockers", r.blockers or "-")])
        messages.success(request, "Daily report submitted.")
        return redirect("marketing:daily_reports")
    return form_page(request, form, title="Daily report", submit="Submit report", breadcrumbs=[("Daily reports", "/marketing/daily/")], cancel_url="/marketing/daily/",
                     help_text="The numbers are pre-filled from your work today; correct them if needed.")


# ================================================================== intern evaluation
def _intern_pool(user):
    qs = User.objects.filter(is_active=True, role=R.MKT_INTERN).order_by("first_name", "username")
    if user.role == R.TEAM_LEAD:
        qs = qs.filter(reports_to=user)
    return qs


@viewer
def interns(request):
    user = request.user
    if user.role == R.MKT_INTERN:
        return redirect("marketing:intern_detail", pk=user.pk)
    access.require(user.role in R.MARKETING_EVALUATORS)
    try:
        month = date.fromisoformat((request.GET.get("month") or "") + "-01")
    except ValueError:
        month = today().replace(day=1)
    rows = []
    for i in _intern_pool(user):
        m = stats.intern_metrics(i, month)
        ev = InternEvaluation.objects.filter(intern=i, month=month).first()
        rows.append({"user": i, "m": m, "ev": ev})
    return render(request, "marketing/interns.html", {"title": "Intern performance", "rows": rows, "month": month, "month_value": f"{month:%Y-%m}"})


@viewer
def intern_detail(request, pk):
    user = request.user
    intern = get_object_or_404(User, pk=pk, role=R.MKT_INTERN)
    is_self = user.pk == intern.pk
    if not is_self and not (user.role in R.MARKETING_EVALUATORS and _intern_pool(user).filter(pk=intern.pk).exists()):
        raise PermissionDenied
    try:
        month = date.fromisoformat((request.GET.get("month") or "") + "-01")
    except ValueError:
        month = today().replace(day=1)
    metrics = stats.intern_metrics(intern, month)
    ev = InternEvaluation.objects.filter(intern=intern, month=month).first()
    can_eval = (not is_self) and user.role in (R.TEAM_LEAD, R.MARKETING_LEAD)
    form = EvaluationForm(request.POST or None, instance=ev) if can_eval else None
    if can_eval and request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.intern, obj.month, obj.evaluator, obj.metrics = intern, month, user, metrics
        obj.score = stats.intern_score(metrics, obj.quality_rating)
        obj.save()
        log_audit("MARKETING_INTERN_EVALUATED", request=request, obj=intern, new={"month": f"{month:%Y-%m}", "score": str(obj.score)})
        notify(intern, f"Your performance review for {month:%B %Y}", f"Score {obj.score}/100. {obj.feedback[:200]}", url=f"/marketing/interns/{intern.pk}/?month={month:%Y-%m}", kind="MARKETING", email=True)
        messages.success(request, "Evaluation saved.")
        return redirect(f"/marketing/interns/{pk}/?month={month:%Y-%m}")
    history = InternEvaluation.objects.filter(intern=intern).select_related("evaluator")[:12]
    return render(request, "marketing/intern_detail.html", {"title": f"{intern} - performance", "intern": intern, "metrics": metrics, "ev": ev, "form": form, "history": history, "month": month,
                                                           "month_value": f"{month:%Y-%m}", "is_self": is_self, "breadcrumbs": [] if is_self else [("Intern performance", "/marketing/interns/")],
                                                           "preview_score": stats.intern_score(metrics, ev.quality_rating) if ev else None})


# ================================================================== asset library
@viewer
def library(request):
    qs = MarketingFile.objects.exclude(library_category="").select_related("uploaded_by", "campaign")
    cat = request.GET.get("category", "")
    if cat in dict(MarketingFile.LIBRARY):
        qs = qs.filter(library_category=cat)
    q = (request.GET.get("q") or "").strip()
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(original_name__icontains=q) | Q(campaign__name__icontains=q))
    page = paginate(request, qs, 24)
    return render(request, "marketing/library.html", {"title": "Asset library", "page_obj": page, "files": list(page.object_list), "categories": MarketingFile.LIBRARY, "category": cat, "q": q,
                                                     "upload_form": LibraryUploadForm(), "counts": dict(MarketingFile.objects.exclude(library_category="").order_by().values_list("library_category").annotate(n=Count("id")))})


@viewer
@require_POST
def library_upload(request):
    form = LibraryUploadForm(request.POST, request.FILES)
    if not form.is_valid():
        messages.error(request, "; ".join(str(e) for errs in form.errors.values() for e in errs))
        return redirect("marketing:library")
    d = form.cleaned_data
    with transaction.atomic():
        for f in d["files"]:
            mf = uploads.store(f, request.user, library_category=d["category"], title=d["title"] or "", campaign=d["campaign"], is_creative=False)
            log_audit("MARKETING_ASSET_UPLOADED", request=request, obj=mf, new={"category": d["category"], "name": mf.original_name})
    messages.success(request, f"{len(d['files'])} file(s) added to the library.")
    return redirect("marketing:library")


@viewer
@require_POST
def library_delete(request, pk):
    mf = get_object_or_404(MarketingFile, pk=pk, content__isnull=True)
    access.require(mf.library_category and (request.user.pk == mf.uploaded_by_id or request.user.role in R.MARKETING_PLANNERS))
    log_audit("MARKETING_ASSET_DELETED", request=request, obj=mf, previous={"name": mf.original_name})
    mf.file.delete(save=False)
    mf.delete()
    messages.success(request, "Asset deleted.")
    return redirect("marketing:library")


# ================================================================== settings (Founder)
@role_required(R.FOUNDER)
def settings_page(request):
    form = SettingsForm(request.POST or None, instance=MarketingSettings.load())
    if request.method == "POST" and form.is_valid():
        form.save()
        log_audit("MARKETING_SETTINGS_UPDATED", request=request, new={k: str(v) for k, v in form.cleaned_data.items()})
        messages.success(request, "Marketing settings saved.")
        return redirect("marketing:settings")
    return form_page(request, form, title="Marketing settings", cancel_url="/marketing/",
                     help_text="Manager and Founder approvals are always mandatory and cannot be switched off. You can only choose whether the Team Lead and Marketing Team Lead review stages are used.")