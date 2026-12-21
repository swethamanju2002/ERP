from django import forms
from django.contrib import messages
from django.db.models import Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from accounts.models import User
from admissions.models import Admission
from core import roles as R
from core import changes
from core.audit import log_audit
from core.permissions import role_required, scope_users_bde
from core.utils import add_months, month_bounds, today
from core.viewkit import form_page
from finance import metrics

from . import services
from .forms import TargetForm
from .models import Target

ROLES = (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE)


@role_required(*ROLES)
def target_list(request):
    t = today()
    scope = request.GET.get("show", "current")
    qs = services.visible_targets(request.user)
    if scope == "current":
        qs = qs.filter(period_start__lte=t, period_end__gte=t)
    elif scope == "history":
        qs = qs.filter(period_end__lt=t)
    rows = [services.progress(x) for x in qs.order_by("-period_start", "scope")]
    for r in rows:
        r["fmt_target"] = services.fmt(r["target"], r["target"].target_value)
        r["fmt_actual"] = services.fmt(r["target"], r["actual"])
        r["fmt_remaining"] = services.fmt(r["target"], r["remaining"])
        r["fmt_daily"] = services.fmt(r["target"], r["daily_required"])
        r["incentive_estimate"] = services.incentive_amount(r["target"]) if r["target"].incentive_percent else None
        r["recipient"] = services.incentive_recipient(r["target"]) if r["target"].incentive_percent else None
    return render(request, "targets/list.html", {"title": "Targets", "rows": rows, "show": scope, "can_manage": request.user.role in (R.FOUNDER, R.MANAGER),
                                                "warning_days": __import__("core.models", fromlist=["x"]).OrganizationSettings.load().target_warning_days})


@role_required(R.FOUNDER, R.MANAGER)
def target_form(request, pk=None):
    obj = get_object_or_404(Target, pk=pk) if pk else None
    form = TargetForm(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        if changes.needs_approval(request.user):  # Manager proposes, Founder approves
            changes.propose_form(request, "target", form, instance=obj, title=f"{'Edit' if obj else 'Set'} target: {form.cleaned_data['target_value']} ({form.cleaned_data['metric']})")
            messages.info(request, "Sent to the Founder for approval.")
            return redirect("targets:list")
        tg = form.save(commit=False)
        tg.created_by = tg.created_by or request.user
        tg.save()
        log_audit("TARGET_SAVED", request=request, obj=tg, new={"value": tg.target_value, "scope": tg.scope, "period": str(tg.period_start)})
        messages.success(request, "Target saved. Team, Founder and Manager are emailed automatically when it is achieved, at risk or missed.")
        return redirect("targets:list")
    return form_page(request, form, title="Edit target" if obj else "New target", breadcrumbs=[("Targets", "/targets/")], cancel_url="/targets/",
                     help_text="Only verified, correctly classified collections count toward revenue targets. Pending submissions never count.")


@role_required(R.FOUNDER, R.MANAGER)
@require_POST
def target_delete(request, pk):
    tg = get_object_or_404(Target, pk=pk)
    if changes.needs_approval(request.user):
        changes.propose_delete(request, "target_delete", tg, title=f"Remove target: {tg}")
        messages.info(request, "Sent to the Founder for approval.")
        return redirect("targets:list")
    log_audit("TARGET_DELETED", request=request, obj=tg, comment=str(tg))
    tg.delete()
    messages.success(request, "Target removed.")
    return redirect("targets:list")


@role_required(R.FOUNDER)
@require_POST
def evaluate_now(request):
    sent = services.evaluate_targets()
    messages.success(request, f"Targets evaluated. Emails sent: {sent['ACHIEVED']} achieved, {sent['WARNING']} warning, {sent['MISSED']} missed.")
    return redirect("targets:list")


@role_required(*ROLES)
def performance(request):
    t = today()
    s, e = month_bounds(t)
    ps, pe = month_bounds(add_months(t, -1))
    users = scope_users_bde(request.user, User.objects.filter(role__in=[R.BDE, R.BDE_HEAD], is_active=True)).select_related("team")
    vis = services.visible_targets(request.user)
    rows = []
    for u in users:
        adm = Admission.objects.filter(bde=u)
        tg = vis.filter(bde=u, metric=Target.REVENUE, period_type=Target.MONTH, period_start=s).first()
        p = services.progress(tg) if tg else None
        rows.append({
            "user": u, "team": u.team.name if u.team else "-",
            "submitted": adm.exclude(status__in=[Admission.DRAFT, Admission.CORRECTION]).count(),
            "approved": adm.filter(status=Admission.APPROVED, approved_at__date__gte=s, approved_at__date__lte=e).count(),
            "claimed": adm.exclude(status__in=[Admission.REJECTED, Admission.CANCELLED, Admission.DRAFT]).aggregate(t=Sum("initial_amount"))["t"] or 0,
            "collected": metrics.collections(s, e, bde=u), "prev_collected": metrics.collections(ps, pe, bde=u), "target": p,
        })
    chart = {"labels": [str(r["user"]) for r in rows], "collected": [float(r["collected"]) for r in rows], "prev": [float(r["prev_collected"]) for r in rows]}
    team_rows = []
    if request.user.role in (R.FOUNDER, R.MANAGER, R.BDE_HEAD):
        from accounts.models import Team

        teams = Team.objects.filter(is_active=True)
        if request.user.role == R.BDE_HEAD:
            teams = teams.filter(head=request.user)
        for tm in teams:
            tg = vis.filter(team=tm, metric=Target.REVENUE, period_type=Target.MONTH, period_start=s).first()
            team_rows.append({"team": tm, "collected": metrics.collections(s, e, team=tm), "prev": metrics.collections(ps, pe, team=tm),
                              "approved": Admission.objects.filter(bde__team=tm, status=Admission.APPROVED, approved_at__date__gte=s, approved_at__date__lte=e).count(),
                              "target": services.progress(tg) if tg else None})
    return render(request, "targets/performance.html", {"title": "Sales Performance", "rows": rows, "team_rows": team_rows, "chart": chart, "period": (s, e)})
