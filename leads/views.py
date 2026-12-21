import csv
from datetime import timedelta

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.permissions import role_required
from core.utils import paginate, today
from core.viewkit import FilterForm, action, cell, form_page, render_table
from . import services
from .forms import BulkAssignForm, ConversationForm, ImportForm, LeadForm, SalesDailyReportForm, StatusForm
from .models import Lead, LeadActivity, LeadBatch, SalesDailyReport

lead_roles = role_required(*R.LEAD_ROLES)
managers = role_required(*R.LEAD_MANAGERS)
uploaders = role_required(*R.LEAD_MANAGERS, *R.MARKETING_ROLES)  # sheet upload: Founder / Manager and the marketing team
BADGE = {Lead.NEW: "SUBMITTED", Lead.CONTACTED: "SUBMITTED", Lead.QUALIFIED: "ACTIVE", Lead.DEMO: "ACTIVE", Lead.PROPOSAL: "ACTIVE", Lead.NEGOTIATION: "ACTIVE", Lead.WON: "APPROVED", Lead.LOST: "REJECTED"}


# ================================================================== dashboard
@lead_roles
def dashboard(request):
    user = request.user
    qs = services.visible_leads(user)
    t = today()
    open_qs = qs.filter(status__in=Lead.OPEN)
    cards = [
        {"label": "Open leads", "value": open_qs.count(), "icon": "funnel", "tone": "primary", "hint": f"{qs.filter(status=Lead.NEW).count()} not contacted yet"},
        {"label": "Follow-ups today", "value": open_qs.filter(next_follow_up=t).count(), "icon": "telephone-outbound", "tone": "info"},
        {"label": "Overdue follow-ups", "value": open_qs.filter(next_follow_up__lt=t).count(), "icon": "exclamation-triangle", "tone": "danger", "hint": "contact these first"},
        {"label": "Won this month", "value": qs.filter(status=Lead.WON, won_at__year=t.year, won_at__month=t.month).count(), "icon": "trophy", "tone": "success"},
    ]
    pool = qs.filter(owner__isnull=True, status__in=Lead.OPEN)
    if user.role == R.BDE_HEAD:
        cards.append({"label": "In my pool (unassigned)", "value": pool.count(), "icon": "inbox", "tone": "warning", "hint": "give these to your team"})
    elif user.role in R.LEAD_MANAGERS:
        cards.append({"label": "Unassigned pool", "value": pool.count(), "icon": "inbox", "tone": "warning", "hint": "give these to a BDE Lead"})
    funnels = [{"line": code, "title": label, "stages": services.funnel(qs, code), "total": qs.filter(line=code).count()} for code, label in Lead.LINES]
    for f in funnels:
        mx = max([s["count"] for s in f["stages"]] + [1])
        for s in f["stages"]:
            s["pct"] = round(s["count"] * 100 / mx)
        won, lost = qs.filter(line=f["line"], status=Lead.WON).count(), qs.filter(line=f["line"], status=Lead.LOST).count()
        f["conversion"] = round(won * 100 / (won + lost), 1) if (won + lost) else None
        f["won_value"] = qs.filter(line=f["line"], status=Lead.WON).aggregate(v=Sum("deal_value"))["v"] or 0
    due = list(open_qs.filter(next_follow_up__lte=t).order_by("next_follow_up")[:10])
    team = services.team_table(user) if user.role in (R.FOUNDER, R.MANAGER, R.BDE_HEAD) else []
    return render(request, "leads/dashboard.html", {"title": "Lead dashboard", "cards": cards, "funnels": funnels, "due": due, "team": team, "today": t,
                                                   "can_import": user.role in R.LEAD_MANAGERS, "batches": LeadBatch.objects.all()[:5] if user.role in R.LEAD_MANAGERS else []})


# ================================================================== list + bulk assign
@lead_roles
def lead_list(request):
    user = request.user
    qs = services.visible_leads(user)
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, label="Search"),
        "line": forms.ChoiceField(required=False, choices=[("", "Both businesses")] + Lead.LINES),
        "status": forms.ChoiceField(required=False, choices=[("", "All stages"), ("open", "Open only")] + Lead.STATUSES),
        "mine": forms.ChoiceField(required=False, label="Assignment", choices=[("", "All"), ("unassigned", "Unassigned"), ("me", "Mine")]),
        "followup": forms.ChoiceField(required=False, label="Follow-up", choices=[("", "Any"), ("today", "Due today"), ("overdue", "Overdue"), ("none", "No date set")]),
    })
    batch = request.GET.get("batch")
    if batch and batch.isdigit():
        qs = qs.filter(batch_id=int(batch))
    owner = request.GET.get("owner")
    if owner and owner.isdigit():
        qs = qs.filter(owner_id=int(owner))
    if f.is_valid():
        d = f.cleaned_data
        if d["q"]:
            qs = qs.filter(Q(name__icontains=d["q"]) | Q(phone_key__icontains=d["q"][-10:]) | Q(email__icontains=d["q"]) | Q(company__icontains=d["q"]) | Q(college__icontains=d["q"]))
        if d["line"]:
            qs = qs.filter(line=d["line"])
        if d["status"] == "open":
            qs = qs.filter(status__in=Lead.OPEN)
        elif d["status"]:
            qs = qs.filter(status=d["status"])
        if d["mine"] == "unassigned":
            qs = qs.filter(owner__isnull=True)
        elif d["mine"] == "me":
            qs = qs.filter(owner=user)
        if d["followup"] == "today":
            qs = qs.filter(status__in=Lead.OPEN, next_follow_up=today())
        elif d["followup"] == "overdue":
            qs = qs.filter(status__in=Lead.OPEN, next_follow_up__lt=today())
        elif d["followup"] == "none":
            qs = qs.filter(status__in=Lead.OPEN, next_follow_up__isnull=True)
    page = paginate(request, qs.order_by("next_follow_up", "-created_at"), 25)
    can_assign = services.assignable_targets(user).exists()
    return render(request, "leads/list.html", {"title": "Leads", "page_obj": page, "leads": list(page.object_list), "filter_form": f, "can_assign": can_assign,
                                              "bulk": BulkAssignForm(actor=user) if can_assign else None, "today": today(), "badge": BADGE,
                                              "can_distribute": user.role in (R.FOUNDER, R.MANAGER, R.BDE_HEAD), "can_import": user.role in R.LEAD_MANAGERS})


@lead_roles
@require_POST
def lead_assign(request):
    ids = [int(x) for x in request.POST.getlist("ids") if x.isdigit()]
    if not ids:
        messages.error(request, "Tick at least one lead first.")
        return redirect(request.POST.get("next") or "leads:list")
    try:
        if request.POST.get("mode") == "distribute":
            res = services.distribute_evenly(request.user, ids)
            messages.success(request, "Distributed: " + ", ".join(f"{n} → {c}" for n, c in res.items()))
        else:
            form = BulkAssignForm(request.POST, actor=request.user)
            if not form.is_valid() or not form.cleaned_data["target"]:
                raise services.LeadError("Choose who to assign the leads to.")
            n = services.assign(request.user, ids, form.cleaned_data["target"])
            messages.success(request, f"{n} lead(s) assigned to {form.cleaned_data['target']}.")
    except services.LeadError as e:
        messages.error(request, str(e))
    nxt = request.POST.get("next") or ""
    return redirect(nxt if nxt.startswith("/leads/") else "leads:list")


def _lead_or_403(request, pk):
    """404 for a lead that does not exist, 403 for one the person is not allowed to work on."""
    lead = get_object_or_404(Lead.objects.select_related("owner", "team_lead", "course", "batch"), pk=pk)
    if not services.can_work(request.user, lead):
        raise PermissionDenied
    return lead


# ================================================================== create / edit / detail
@lead_roles
def lead_new(request, line):
    if line not in dict(Lead.LINES):
        raise PermissionDenied
    form = LeadForm(request.POST or None, line=line, actor=request.user)
    if request.method == "POST" and form.is_valid():
        lead = form.save()
        LeadActivity.objects.create(lead=lead, user=request.user, kind=LeadActivity.SYSTEM, summary="Lead created manually" + (f" from campaign '{lead.campaign}'" if lead.campaign_id else ""))
        if not lead.owner_id and not lead.team_lead_id:  # nobody owns it yet: tell Founder/Manager so it gets assigned
            from core.notifications import notify

            notify(User.objects.filter(role__in=R.LEAD_MANAGERS, is_active=True), f"New unassigned lead: {lead.name}", f"{request.user} logged a {lead.get_line_display()} lead. Please assign it.", url=f"/leads/{lead.pk}/", kind="LEAD")
        log_audit("LEAD_CREATED", request=request, obj=lead, new={"line": line})
        messages.success(request, "Lead created.")
        return redirect("leads:detail", pk=lead.pk)
    return form_page(request, form, title=f"New {dict(Lead.LINES)[line]} lead", breadcrumbs=[("Leads", "/leads/list/")], cancel_url="/leads/list/")


@lead_roles
def lead_edit(request, pk):
    lead = _lead_or_403(request, pk)
    form = LeadForm(request.POST or None, instance=lead, line=lead.line, actor=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        LeadActivity.objects.create(lead=lead, user=request.user, kind=LeadActivity.SYSTEM, summary="Lead details edited")
        messages.success(request, "Lead updated.")
        return redirect("leads:detail", pk=pk)
    return form_page(request, form, title=f"Edit {lead.name}", breadcrumbs=[("Leads", "/leads/list/"), (lead.name, f"/leads/{lead.pk}/")], cancel_url=f"/leads/{pk}/")


@lead_roles
def lead_detail(request, pk):
    lead = _lead_or_403(request, pk)
    acts = list(lead.activities.select_related("user"))
    convs = [a for a in acts if a.is_conversation]
    return render(request, "leads/detail.html", {"lead": lead, "activities": acts, "conv_count": len(convs), "last_conv": convs[0] if convs else None, "title": lead.name,
                                                "conv_form": ConversationForm(lead=lead), "status_form": StatusForm(lead=lead), "breadcrumbs": [("Leads", "/leads/list/")],
                                                "stages": [(c, lbl) for c, lbl in Lead.stage_choices(lead.line) if c != Lead.LOST], "today": today(),
                                                "can_assign": services.assignable_targets(request.user).exists(), "bulk": BulkAssignForm(actor=request.user),
                                                "can_admit": lead.line == Lead.TRAINING and lead.status == Lead.WON and request.user.role == R.BDE,
                                                "can_client": lead.line == Lead.SERVICES and lead.status == Lead.WON and request.user.role in (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE)
                                                and not hasattr(lead, "client"), "client": getattr(lead, "client", None)})


@lead_roles
@require_POST
def lead_log(request, pk):
    lead = _lead_or_403(request, pk)
    form = ConversationForm(request.POST, lead=lead)
    if form.is_valid():
        d = form.cleaned_data
        services.log_conversation(lead, request.user, kind=d["kind"], direction=d["direction"] or "OUT", outcome=d["outcome"], summary=d["summary"], duration_min=d["duration_min"],
                                  next_follow_up=d["next_follow_up"], new_status=d["new_status"])
        messages.success(request, "Conversation saved to the timeline.")
    else:
        messages.error(request, "; ".join(f"{form.fields[k].label or k}: {v[0]}" for k, v in form.errors.items()))
    return redirect("leads:detail", pk=pk)


@lead_roles
@require_POST
def lead_status(request, pk):
    lead = _lead_or_403(request, pk)
    form = StatusForm(request.POST, lead=lead)
    if form.is_valid():
        d = form.cleaned_data
        try:
            services.change_status(lead, request.user, d["status"], deal_value=d["deal_value"], lost_reason=d["lost_reason"] or "")
            messages.success(request, f"Stage changed to {lead.status_label}.")
        except services.LeadError as e:
            messages.error(request, str(e))
    return redirect("leads:detail", pk=pk)


# ================================================================== follow-ups
@lead_roles
def followups(request):
    t = today()
    days = request.GET.get("days", "0") if request.GET.get("days", "0").isdigit() else "0"
    qs = services.visible_leads(request.user).filter(status__in=Lead.OPEN, next_follow_up__lte=t + timedelta(days=min(int(days), 30))).order_by("next_follow_up")

    def row(l):
        late = l.next_follow_up < t
        return [cell(l.name, f"/leads/{l.pk}/"), cell(l.get_line_display()), cell(l.title_line or "-"), cell(l.phone), cell(l.status_label, badge=BADGE[l.status]),
                cell(f"{l.next_follow_up:%d %b}" + (f" ({(t - l.next_follow_up).days}d late)" if late else " - today" if l.next_follow_up == t else ""), badge="OVERDUE" if late else None),
                cell(str(l.owner) if l.owner else "-")]

    return render_table(request, title="Follow-ups", subtitle="Open leads whose next follow-up date is today or earlier. Log a conversation to clear an item.", qs=qs, row=row,
                        columns=["Lead", "Business", "Interest", "Phone", "Stage", "Follow-up", "Owner"], empty="No follow-ups due. Nice work!",
                        actions=[action("Include next 3 days", "?days=3", "btn-outline-secondary", "calendar-plus")] if days == "0" else [action("Due now only", "?days=0", "btn-outline-secondary", "calendar-check")])


# ================================================================== sheet import
def _mk(request, mk):
    """Marketing staff always use the Marketing > Lead Generation flavour of the upload; Founder / Manager use whichever page they came from."""
    return mk or request.user.role in R.MARKETING_ROLES


@uploaders
def import_start(request, mk=False):
    mk = _mk(request, mk)
    form = ImportForm(request.POST or None, request.FILES or None, actor=request.user)
    if request.method == "POST" and form.is_valid():
        f = form.cleaned_data["file"]
        try:
            parsed = services.parse_sheet(f, form.cleaned_data["line"])
        except services.LeadError as e:
            form.add_error("file", str(e))
        else:
            f.seek(0)
            path = services.stash_upload(f)
            target = form.cleaned_data.get("assign_to")
            camp = form.cleaned_data.get("campaign")
            request.session["lead_import"] = {"path": path, "line": form.cleaned_data["line"], "name": form.cleaned_data["batch_name"], "file_name": f.name, "target": target.pk if target else None,
                                              "mk": mk, "source": form.cleaned_data.get("source") or "", "campaign": camp.pk if camp else None}
            return render(request, "leads/import_preview.html", {"title": "Check the sheet", "parsed": parsed, "preview": parsed, "line": form.cleaned_data["line"], "line_label": dict(Lead.LINES)[form.cleaned_data["line"]],
                                                                "batch_name": form.cleaned_data["batch_name"], "target": target, "samples": parsed["rows"][:25], "labels": services.FIELD_LABELS,
                                                                "mapped": [(services.FIELD_LABELS[k], parsed["headers"][i]) for k, i in parsed["mapping"].items()],
                                                                "mk": mk, "source_label": dict(Lead.SOURCES).get(form.cleaned_data.get("source") or "", ""), "campaign": camp,
                                                                "breadcrumbs": [("Marketing", "/marketing/"), ("Lead Generation", "/marketing/leads/")] if mk else [("Leads", "/leads/"), ("Upload sheet", "/leads/import/")]})
    return render(request, "leads/import.html", {"form": form, "mk": mk, "title": "Upload a lead sheet", "breadcrumbs": [("Marketing", "/marketing/"), ("Lead Generation", "/marketing/leads/")] if mk else [("Leads", "/leads/")]})


@uploaders
@require_POST
def import_confirm(request, mk=False):
    st = request.session.pop("lead_import", None)
    mk = _mk(request, mk) or bool(st and st.get("mk"))
    back = "marketing:leads_import" if mk else "leads:import"
    if not st:
        messages.error(request, "The upload expired. Please upload the sheet again.")
        return redirect(back)
    try:
        f = services.open_stash(st["path"])
    except Exception:
        messages.error(request, "The uploaded sheet is no longer available. Please upload it again.")
        return redirect(back)
    try:
        parsed = services.parse_sheet(f, st["line"])
        target = User.objects.filter(pk=st["target"], is_active=True).first() if st["target"] else None
        if target and not services.assignable_targets(request.user).filter(pk=target.pk).exists():
            raise services.LeadError("You cannot assign leads to that person.")
        src, campaign = "EXCEL", None
        if request.user.role in R.MARKETING_ROLES or (mk and st.get("source")):
            src = st.get("source") if st.get("source") in Lead.MARKETING_SOURCES else "CAMPAIGN"
            from marketing.models import Campaign
            campaign = Campaign.objects.filter(pk=st.get("campaign")).first() if st.get("campaign") else None
        batch = services.import_sheet(request.user, parsed, line=st["line"], name=st["name"], file_name=st["file_name"], source="Marketing sheet" if mk else "Excel upload",
                                      team_lead=target if target and target.role == R.BDE_HEAD else None, owner=target if target and target.role != R.BDE_HEAD else None,
                                      source_code=src, campaign=campaign)
    except services.LeadError as e:
        messages.error(request, str(e))
        return redirect(back)
    finally:
        f.close()
        services.drop_stash(st["path"])
    messages.success(request, f"Imported {batch.imported} lead(s); {batch.duplicates} duplicate(s) and {batch.invalid} invalid row(s) skipped.")
    if request.user.role in R.MARKETING_ROLES and batch.imported:  # tell the sales heads there are fresh leads waiting in the pool
        from core.notifications import notify
        for u in User.objects.filter(is_active=True, role__in=R.LEAD_MANAGERS):
            notify(u, f"{batch.imported} new marketing lead(s)", f"{request.user} uploaded sheet '{batch.name}' ({dict(Lead.LINES).get(batch.line, batch.line)}). They are in the unassigned pool.", url=f"/leads/list/?batch={batch.pk}", kind="LEAD")
    return redirect("marketing:leads" if mk else f"/leads/list/?batch={batch.pk}")


@managers
def batches(request):
    qs = LeadBatch.objects.select_related("uploaded_by", "team_lead").annotate(won=Count("leads", filter=Q(leads__status=Lead.WON)), open=Count("leads", filter=Q(leads__status__in=Lead.OPEN)))
    return render_table(request, title="Uploaded sheets", subtitle="Every sheet uploaded, with how many leads it produced and how they are performing.", qs=qs,
                        columns=["Batch", "Business", "Uploaded", "By", "Rows", "Imported", "Duplicates", "Invalid", "Open", "Won"],
                        row=lambda b: [cell(b.name, f"/leads/list/?batch={b.pk}"), cell(dict(Lead.LINES).get(b.line, b.line)), cell(f"{timezone.localtime(b.uploaded_at):%d %b %Y}"),
                                       cell(str(b.uploaded_by) if b.uploaded_by else "-"), cell(b.total_rows), cell(b.imported), cell(b.duplicates), cell(b.invalid), cell(b.open), cell(b.won)],
                        actions=[action("Upload sheet", "/leads/import/", "btn-primary", "upload")])


@lead_roles
def template_download(request, line):
    if line not in dict(Lead.LINES):
        raise PermissionDenied
    wb = services.template_workbook(line)
    resp = HttpResponse(content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="lead_template_{line.lower()}.xlsx"'
    wb.save(resp)
    return resp


@role_required(*R.LEAD_MANAGERS, R.BDE_HEAD)
def export_csv(request):
    qs = services.visible_leads(request.user).order_by("created_at")
    resp = HttpResponse(content_type="text/csv")
    resp["Content-Disposition"] = 'attachment; filename="leads.csv"'
    w = csv.writer(resp)
    w.writerow(["Business", "Name", "Phone", "Email", "City", "Interest", "Stage", "Owner", "BDE Lead", "Next follow-up", "Value", "Created"])
    for l in qs:
        w.writerow([l.get_line_display(), l.name, l.phone, l.email, l.city, l.title_line, l.status_label, l.owner or "", l.team_lead or "", l.next_follow_up or "", l.deal_value or "", f"{l.created_at:%Y-%m-%d}"])
    log_audit("LEADS_EXPORTED", request=request, comment=f"{qs.count()} rows")
    return resp


# ------------------------------------------------------------------- daily reports (BDE team)
sales_viewers = role_required(*R.SALES_REPORT_VIEWERS)


def _sales_report_scope(user):
    """(reports this person may read, the people the Person filter may offer)."""
    from hr import scope

    people = User.objects.filter(Q(role__in=R.SALES_REPORTERS) | Q(sales_reports__isnull=False), is_active=True).distinct().order_by("first_name", "username")
    if user.role in (R.FOUNDER, R.MANAGER, R.HR):
        pass
    elif user.role == R.BDE_HEAD:
        people = people.filter(pk__in=scope.subordinate_ids(user, include_self=True))
    else:
        people = people.filter(pk=user.pk)
    return SalesDailyReport.objects.select_related("user").filter(user__in=people), people


@sales_viewers
def daily_reports(request):
    from core import dailyreport as D

    qs, people = _sales_report_scope(request.user)
    form = D.filter_form(request, people)
    qs = D.apply_filters(qs, form)
    headers = ["Date", "By", "Role", "Summary", "Calls", "Conversations", "Meetings / demos", "Leads won", "Admissions", "Blockers"]
    fmt = request.GET.get("export")
    if fmt in ("xlsx", "csv"):
        rows = [[f"{r.date:%d %b %Y}", str(r.user), r.user.get_role_display(), r.summary, r.calls_made, r.conversations, r.meetings_demos, r.leads_won, r.admissions_submitted, r.blockers] for r in qs]
        return D.export(request, fmt, title="Sales daily reports", headers=headers, rows=rows, filename=f"sales_daily_reports_{today():%Y%m%d}")
    row = lambda r: [cell(f"{r.date:%d %b %Y}"), cell(str(r.user)), cell(r.summary[:90]), cell(r.calls_made), cell(r.conversations), cell(r.meetings_demos), cell(r.leads_won), cell(r.admissions_submitted), cell(r.blockers[:50] or "-")]  # noqa: E731
    acts = D.download_actions(request)
    if request.user.role in R.SALES_REPORTERS:
        acts.insert(0, action("Submit today's report", "/leads/daily/new/", "btn-primary", "journal-check"))
    sub = "Every BDE team report." if request.user.role in (R.FOUNDER, R.MANAGER, R.HR) else ("Your team's reports." if request.user.role == R.BDE_HEAD else "Your daily reports.")
    return render_table(request, title="Sales daily reports", subtitle=sub, qs=qs, row=row, filter_form=form, actions=acts,
                        columns=["Date", "By", "Summary", "Calls", "Conversations", "Meetings / demos", "Leads won", "Admissions", "Blockers"], empty="No reports match.")


@role_required(*R.SALES_REPORTERS)
def daily_new(request):
    from admissions.models import Admission

    t = today()
    acts = LeadActivity.objects.filter(user=request.user, created_at__date=t)
    initial = {"date": t, "calls_made": acts.filter(kind=LeadActivity.CALL).count(), "conversations": acts.filter(kind__in=LeadActivity.CONVERSATIONS).count(),
               "meetings_demos": acts.filter(kind__in=(LeadActivity.MEETING, LeadActivity.DEMO, LeadActivity.VISIT)).count(),
               "leads_won": Lead.objects.filter(owner=request.user, won_at__date=t).count(),
               "admissions_submitted": Admission.objects.filter(bde=request.user, submitted_at__date=t).count()}
    form = SalesDailyReportForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        r = form.save(commit=False)
        r.user = request.user
        r.save()
        from core import dailyreport as D

        D.notify_submission(request.user, r, url="/leads/daily/", kind="LEAD",
                            rows=[("Date", f"{r.date:%d %b %Y}"), ("Calls", r.calls_made), ("Conversations", r.conversations), ("Meetings / demos", r.meetings_demos), ("Leads won", r.leads_won),
                                  ("Admissions", r.admissions_submitted), ("Blockers", r.blockers or "-")])
        messages.success(request, "Daily report submitted.")
        return redirect("leads:daily_reports")
    return form_page(request, form, title="Daily report", submit="Submit report", breadcrumbs=[("Daily reports", "/leads/daily/")], cancel_url="/leads/daily/",
                     help_text="The numbers are pre-filled from what you logged today; correct them if needed.")