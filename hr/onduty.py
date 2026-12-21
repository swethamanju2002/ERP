"""On-duty requests: an office-based employee asks to work outside the office. Any ONE of the reporting person, a Manager or the Founder decides; HR is told for monitoring."""
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit, record_approval
from core.notifications import notify
from .models import OnDutyRequest


class OnDutyError(Exception):
    pass


def approver_users(req):
    """Reporting person (when active) + every active Manager + every active Founder, never the requester."""
    boss = [req.user.reports_to] if req.user.reports_to_id and req.user.reports_to.is_active else []
    mgmt = list(User.objects.filter(role__in=(R.MANAGER, R.FOUNDER), is_active=True))
    seen, out = {req.user_id}, []
    for u in boss + mgmt:
        if u.pk not in seen:
            seen.add(u.pk)
            out.append(u)
    return out


def can_decide(user, req):
    return user.is_active and user.pk != req.user_id and any(u.pk == user.pk for u in approver_users(req))


def can_view(user, req):
    return req.user_id == user.pk or can_decide(user, req) or user.role in R.HR_VIEWERS or req.user.reports_to_id == user.pk


@transaction.atomic
def submit(req, actor):
    record_approval("onduty_request", req, actor, "EMPLOYEE", "SUBMIT", "", OnDutyRequest.PENDING, label=str(req)[:100])
    log_audit("ONDUTY_SUBMITTED", actor=actor, obj=req, new={"from": str(req.from_date), "to": str(req.to_date), "location": req.location})
    url = f"/hr/onduty/{req.pk}/"
    approvers = approver_users(req)
    hr = [u for u in User.objects.filter(role=R.HR, is_active=True) if u.pk not in {a.pk for a in approvers} and u.pk != req.user_id]
    transaction.on_commit(lambda: (notify(approvers, f"On-duty request from {req.user}", f"{req.summary()} · {req.location}", url=url, kind="HR", email=True, email_type="HR_REQUEST"),
                                   notify(hr, f"On-duty request from {req.user} (for information)", f"{req.summary()} · {req.location}", url=url, kind="HR")))
    return req


@transaction.atomic
def decide(req_id, user, decision, remarks=""):
    req = OnDutyRequest.objects.select_for_update().select_related("user", "user__reports_to").get(pk=req_id)
    if req.status != OnDutyRequest.PENDING:
        raise OnDutyError("This request is no longer pending.")
    if not can_decide(user, req):
        raise OnDutyError("You are not an approver for this request.")
    remarks = (remarks or "").strip()
    if decision == "REJECT" and not remarks:
        raise OnDutyError("Please give a reason when rejecting.")
    req.status = OnDutyRequest.APPROVED if decision == "APPROVE" else OnDutyRequest.REJECTED
    req.decided_by, req.decided_at, req.remarks = user, timezone.now(), remarks
    req.save(update_fields=["status", "decided_by", "decided_at", "remarks"])
    record_approval("onduty_request", req, user, "APPROVER", decision, OnDutyRequest.PENDING, req.status, remarks, label=str(req)[:100])
    log_audit("ONDUTY_" + decision, actor=user, obj=req, comment=remarks)
    word = "approved" if decision == "APPROVE" else "rejected"
    transaction.on_commit(lambda: notify([req.user], f"Your on-duty request was {word}", f"{req.summary()} · by {user}" + (f" · {remarks}" if remarks else ""), url=f"/hr/onduty/{req.pk}/", kind="HR", email=True, email_type="HR_REQUEST"))
    return req


@transaction.atomic
def cancel(req_id, user):
    req = OnDutyRequest.objects.select_for_update().get(pk=req_id)
    if req.user_id != user.pk:
        raise OnDutyError("Only the requester can cancel a request.")
    if req.status != OnDutyRequest.PENDING:
        raise OnDutyError("Only pending requests can be cancelled.")
    req.status, req.decided_at = OnDutyRequest.CANCELLED, timezone.now()
    req.save(update_fields=["status", "decided_at"])
    log_audit("ONDUTY_CANCELLED", actor=user, obj=req)
    return req
