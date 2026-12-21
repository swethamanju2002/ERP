"""Target tracking and automatic notifications.

* ACHIEVED  -> email to the team/BDE + Founder + Manager(s) the moment the target is reached.
* WARNING   -> email N days before the period ends if the target is still not reached (N configurable).
* MISSED    -> email after the period ends if the target was never reached.
Each notification is claimed with an atomic UPDATE, so it is sent exactly once even if several workers run.
"""
import logging
from datetime import timedelta
from decimal import Decimal

from django.db import models
from django.db.models import Q
from django.utils import timezone

from core import roles as R
from core.audit import log_audit
from core.emailing import notify_many, site_url, user_emails
from core.models import OrganizationSettings
from core.utils import D, fy_bounds, month_bounds, pct, q2, today
from finance import metrics
from finance.models import LedgerEntry

from .models import Target

log = logging.getLogger(__name__)
ZERO = Decimal("0.00")


def period_bounds(period_type, any_date):
    if period_type == Target.WEEK:  # Monday .. Sunday
        start = any_date - timedelta(days=any_date.weekday())
        return start, start + timedelta(days=6)
    return fy_bounds(any_date) if period_type == Target.YEAR else month_bounds(any_date)


def actual_for(target):
    """Verified, correctly classified figure for the target's scope/period (pending submissions never count)."""
    s, e = target.period_start, target.period_end
    kw = {"course": target.course_id and target.course, "bde": target.bde if target.scope == Target.BDE else None,
          "team": target.team if target.scope == Target.TEAM else None}
    if target.metric == Target.REVENUE:
        return metrics.collections(s, e, **kw)
    if target.metric == Target.EMI_COLLECTION:
        return metrics.collections(s, e, emi_only=True, **kw)
    if target.metric == Target.EXPENSE_BUDGET:
        return metrics.paid_expenses(s, e)
    if target.metric == Target.CLIENT_REVENUE:
        from admissions.client_metrics import client_collections

        return client_collections(s, e, bde=kw["bde"], team=kw["team"])
    from admissions.models import Admission

    qs = Admission.objects.filter(status=Admission.APPROVED, approved_at__date__gte=s, approved_at__date__lte=e)
    if kw["course"]:
        qs = qs.filter(course=kw["course"])
    if kw["bde"]:
        qs = qs.filter(bde=kw["bde"])
    if kw["team"]:
        qs = qs.filter(bde__team=kw["team"])
    return Decimal(qs.count())


def progress(target, on=None):
    on = on or today()
    actual = D(actual_for(target))
    tv = D(target.target_value)
    p = pct(actual, tv)
    remaining = max(tv - actual, ZERO)
    days_left = max((target.period_end - on).days + 1, 0) if on <= target.period_end else 0
    total_days = (target.period_end - target.period_start).days + 1
    elapsed = min(max((on - target.period_start).days + 1, 0), total_days)
    expected = (Decimal(elapsed) / Decimal(total_days) * 100) if total_days else Decimal(0)
    budget = target.metric == Target.EXPENSE_BUDGET
    if budget:
        status = "MISSED" if actual > tv else ("AT_RISK" if p > expected + 10 else "ON_TRACK")
    elif p >= 100:
        status = "ACHIEVED"
    elif on > target.period_end:
        status = "MISSED"
    else:
        status = "ON_TRACK" if p >= expected else "AT_RISK"
    daily = (remaining / days_left).quantize(Decimal("0.01")) if days_left else remaining
    return {"target": target, "actual": actual, "pct": p, "remaining": remaining, "days_left": days_left,
            "daily_required": daily, "status": status, "pct_bar": min(p, Decimal(100))}


def fmt(target, value):
    return f"{int(D(value))}" if not target.is_money else f"Rs. {q2(value)}"


def _team_users(target):
    from accounts.models import User

    if target.scope == Target.BDE and target.bde:
        users = [target.bde]
        if target.bde.team and target.bde.team.head:
            users.append(target.bde.team.head)
    elif target.scope == Target.TEAM and target.team:
        users = list(User.objects.filter(team=target.team, is_active=True))
        if target.team.head:
            users.append(target.team.head)
    else:
        users = list(User.objects.filter(role=R.BDE_HEAD, is_active=True))
    return [u.email for u in users if u and u.email]


def _notify(target, kind, p):
    recipients = _team_users(target) + user_emails(R.FOUNDER, R.MANAGER)
    org = OrganizationSettings.load()
    rows = [("Target", str(target)), ("Scope", target.scope_label),
            ("Period", f"{target.period_start:%d %b %Y} - {target.period_end:%d %b %Y}"),
            ("Target value", fmt(target, target.target_value)), ("Achieved (verified)", fmt(target, p["actual"])),
            ("Achievement", f"{p['pct']}%"), ("Remaining", fmt(target, p["remaining"])), ("Days remaining", str(p["days_left"]))]
    if kind == "ACHIEVED":
        subject = f"Target achieved - {target.scope_label} ({target.get_metric_display()})"
        heading = "Congratulations - target achieved!"
        lines = [f"{target.scope_label} has reached {p['pct']}% of the {target.get_metric_display().lower()} target for "
                 f"{target.period_start:%B %Y}. Great work from the whole team."]
        etype, rows = "TARGET_ACHIEVED", rows + [("Stage", "Target achieved"), ("Next action", "Keep the momentum going")]
    elif kind == "WARNING":
        subject = f"WARNING: target at risk - {target.scope_label} ({target.get_metric_display()})"
        heading = "Warning - target not yet achieved"
        lines = [f"Only {p['pct']}% of the target is achieved and {p['days_left']} day(s) remain.",
                 f"To reach the target, about {fmt(target, p['daily_required'])} per day is needed from now on."]
        etype, rows = "TARGET_WARNING", rows + [("Stage", "Period ending soon"), ("Daily pace required", fmt(target, p["daily_required"])),
                                              ("Next action", "Team to accelerate follow-ups and collections")]
    else:
        subject = f"WARNING: target NOT achieved - {target.scope_label} ({target.get_metric_display()})"
        heading = "Warning - target was not achieved"
        lines = [f"The period ended with {p['pct']}% of the target achieved ({fmt(target, p['actual'])} of {fmt(target, target.target_value)})."]
        etype, rows = "TARGET_MISSED", rows + [("Stage", "Period closed"), ("Next action", "Management to review the shortfall with the team")]
    notify_many(recipients, subject=subject, heading=heading, lines=lines, rows=rows, action_url=site_url("/targets/"),
                action_label="Open targets", email_type=etype, related_type="target", related_id=target.pk, related_label=str(target)[:100])
    log_audit(f"TARGET_{kind}_EMAIL", object_type="Target", object_id=target.pk, new={"pct": p["pct"], "recipients": len(set(recipients))})


def _claim(target, field):
    return Target.objects.filter(pk=target.pk, **{f"{field}__isnull": True}).update(**{field: timezone.now()}) == 1


def evaluate_target(target, on=None):
    """Returns the notification kind sent ('ACHIEVED', 'WARNING', 'MISSED') or None."""
    on = on or today()
    if target.metric == Target.EXPENSE_BUDGET or on < target.period_start:
        return None
    org = OrganizationSettings.load()
    p = progress(target, on)
    if p["pct"] >= 100:
        if _claim(target, "achieved_notified_at"):
            _notify(target, "ACHIEVED", p)
            return "ACHIEVED"
        return None
    if on > target.period_end:
        if target.achieved_notified_at is None and _claim(target, "missed_notified_at"):
            _notify(target, "MISSED", p)
            return "MISSED"
        return None
    if p["days_left"] <= org.target_warning_days and _claim(target, "warning_notified_at"):
        _notify(target, "WARNING", p)
        return "WARNING"
    return None


def evaluate_targets(on=None):
    """Run for every live target (and recently ended ones that were never resolved)."""
    on = on or today()
    qs = Target.objects.filter(period_start__lte=on).filter(
        Q(period_end__gte=on) | Q(period_end__gte=on - timedelta(days=45), missed_notified_at__isnull=True, achieved_notified_at__isnull=True)
    ).exclude(metric=Target.EXPENSE_BUDGET)
    sent = {"ACHIEVED": 0, "WARNING": 0, "MISSED": 0}
    for t in qs.select_related("team", "bde", "course"):
        try:
            kind = evaluate_target(t, on)
        except Exception:  # one broken target must not stop the others
            log.exception("Target evaluation failed for %s", t.pk)
            continue
        if kind:
            sent[kind] += 1
    return sent


# ---------------------------------------------------------------------------- incentives
def incentive_recipient(target):
    """The person whose salary receives the incentive: the BDE of an individual target, the BDE Lead of a team target."""
    if target.scope == Target.BDE:
        return target.bde
    if target.scope == Target.TEAM and target.team:
        return target.team.head
    return None


def incentive_amount(target, on=None):
    """incentive % x verified revenue achieved, but only once the minimum achievement % is reached. Revenue targets only."""
    if target.metric != Target.REVENUE or not target.incentive_percent or target.incentive_percent <= 0:
        return ZERO
    p = progress(target, on)
    if p["pct"] < target.incentive_min_achievement:
        return ZERO
    return q2(p["actual"] * target.incentive_percent / Decimal(100))


def incentives_for_user(user, start, end):
    """[(target, amount)] for targets whose period ENDED inside [start, end] (so the figure is final) and that pay `user`."""
    out = []
    today_ = today()
    qs = (Target.objects.filter(incentive_percent__gt=0, metric=Target.REVENUE, period_end__gte=start, period_end__lte=min(end, today_ - timedelta(days=1)))
          .filter(Q(scope=Target.BDE, bde=user) | Q(scope=Target.TEAM, team__head=user)).select_related("team", "bde"))
    for t in qs:
        amt = incentive_amount(t, t.period_end)
        if amt > 0:
            out.append((t, amt))
    return out


def visible_targets(user):
    qs = Target.objects.select_related("team", "bde", "course")
    if user.role in (R.FOUNDER, R.MANAGER):
        return qs
    if user.role == R.BDE_HEAD:
        return qs.filter(Q(team__head=user) | Q(bde__team__head=user) | Q(bde=user))
    if user.role == R.BDE:
        return qs.filter(Q(bde=user) | Q(team=user.team, team__isnull=False))
    return qs.none()