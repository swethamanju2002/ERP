"""Leave / permission / compensatory requests and their approval chain.

Chain:  1) reporting person  ->  2) HR *and* Manager (both, in parallel)  ->  3) Founder (final).
Rules: nobody approves their own request; nobody approves the same request twice (a stage is dropped when its approver already
approved an earlier stage, or is the requester); a missing/inactive reporting person skips stage 1.
"""
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit, record_approval
from core.emailing import queue_email, site_url
from core.notifications import notify
from .models import Request, RequestStep


class WorkflowError(Exception):
    pass


STAGE_ROLE = {RequestStep.HR: R.HR, RequestStep.MANAGER: R.MANAGER, RequestStep.FOUNDER: R.FOUNDER}


def build_steps(req):
    """Create the RequestStep rows for a new request (dropping stages that cannot or need not act)."""
    requester = req.user
    if req.kind == Request.REGULARIZE:
        # Missed check-in/out: HR alone decides (Manager, then Founder, only when there is no other HR person to ask).
        for stage in (RequestStep.HR, RequestStep.MANAGER, RequestStep.FOUNDER):
            role = STAGE_ROLE[stage]
            if role not in requester.role_set and User.objects.filter(role=role, is_active=True).exclude(pk=requester.pk).exists():
                step = RequestStep(request=req, order=1, stage=stage)
                RequestStep.objects.bulk_create([step])
                return [step]
        return []
    boss = requester.reports_to if requester.reports_to and requester.reports_to.is_active else None
    plan = []  # (order, stage, approver)
    if boss and boss.pk != requester.pk:
        plan.append((1, RequestStep.REPORTING, boss))
    plan += [(2, RequestStep.HR, None), (2, RequestStep.MANAGER, None), (3, RequestStep.FOUNDER, None)]
    steps, seen_roles = [], set()
    if boss:
        seen_roles.update(boss.role_set)  # the reporting person already approved as, say, Manager -> do not ask the Manager role again
    for order, stage, approver in plan:
        if stage in STAGE_ROLE:
            role = STAGE_ROLE[stage]
            if role in requester.role_set:
                continue  # an HR person's own request skips the HR stage, etc.
            if role in seen_roles:
                continue
            if not User.objects.filter(role=role, is_active=True).exclude(pk=requester.pk).exists():
                continue  # nobody to ask (e.g. no active HR user yet)
        steps.append(RequestStep(request=req, order=order, stage=stage, approver=approver))
    # Re-number so the orders are consecutive after dropping stages
    orders = sorted({s.order for s in steps})
    for s in steps:
        s.order = orders.index(s.order) + 1
    RequestStep.objects.bulk_create(steps)
    return steps


def _can_act_on(user, step):
    if step.request.user_id == user.pk or not user.is_active:
        return False
    if user.role == R.FOUNDER:  # the Founder may decide any stage
        return True
    if step.stage == RequestStep.REPORTING:
        return step.approver_id == user.pk
    return STAGE_ROLE.get(step.stage) in user.role_set


def _is_unlocked(step):
    return step.status == RequestStep.WAITING and not step.request.steps.filter(order__lt=step.order, status=RequestStep.WAITING).exists()


def actionable_steps(user, strict=False):
    """Steps this user may decide right now (earlier stages complete, request still pending).

    The Founder may decide any waiting step (override) - that is what the request page uses. The "Waiting for me" lists and counters pass strict=True, so the Founder
    sees only the requests that have really reached the Founder stage (reporting person, HR and Manager already done)."""
    from django.db.models import Q

    if user.role == R.FOUNDER and not strict:
        qs = (RequestStep.objects.filter(status=RequestStep.WAITING, request__status=Request.PENDING).exclude(request__user=user)
              .select_related("request", "request__user", "request__user__reports_to").prefetch_related("request__steps").order_by("request__created_at"))
        return list(qs)
    cond = Q(stage=RequestStep.REPORTING, approver=user)
    mine = [k for k, v in STAGE_ROLE.items() if v in user.role_set]
    if mine:
        cond |= Q(stage__in=mine)
    qs = (RequestStep.objects.filter(cond, status=RequestStep.WAITING, request__status=Request.PENDING).exclude(request__user=user)
          .select_related("request", "request__user", "request__user__reports_to").prefetch_related("request__steps").order_by("request__created_at"))
    return [s for s in qs if not any(o.order < s.order and o.status == RequestStep.WAITING for o in s.request.steps.all())]


def _notify(emails_for, req, subject, heading, lines, label="Open request", users=None):
    if users:
        notify(users, subject, " ".join(lines)[:380], url=f"/hr/requests/{req.pk}/", kind="HR")
    for addr in emails_for:
        queue_email(to=addr, subject=subject, heading=heading, lines=lines, rows=[("Employee", str(req.user)), ("Request", req.type_label), ("Details", req.summary())],
                    action_url=site_url(f"/hr/requests/{req.pk}/"), action_label=label, email_type="HR_REQUEST", related_type="HRRequest", related_id=req.pk,
                    related_label=str(req)[:100])


def _approver_users(step):
    if step.stage == RequestStep.REPORTING:
        return [step.approver] if step.approver else []
    return list(User.objects.filter(role=STAGE_ROLE[step.stage], is_active=True).exclude(pk=step.request.user_id))


def _approver_emails(step):
    if step.stage == RequestStep.REPORTING:
        return [step.approver.email] if step.approver and step.approver.email else []
    return list(User.objects.filter(role=STAGE_ROLE[step.stage], is_active=True).exclude(pk=step.request.user_id).exclude(email="").values_list("email", flat=True))


def _notify_unlocked(req):
    """Email whoever can act now (the lowest order that still has waiting steps)."""
    waiting = list(req.steps.filter(status=RequestStep.WAITING))
    if not waiting:
        return
    low = min(s.order for s in waiting)
    for s in waiting:
        if s.order == low:
            _notify(_approver_emails(s), req, f"Approval needed: {req.type_label} from {req.user}",
                    f"{req.user} sent a {req.type_label.lower()} request", [f"Your approval is needed as {s.get_stage_display()}."], "Review request", users=_approver_users(s))


@transaction.atomic
def submit(req, actor):
    """Called right after a Request is created: builds the chain and notifies the first approvers."""
    founder_own = req.user.role == R.FOUNDER  # the Founder (super admin) is the top authority: their own requests need nobody's approval
    if not founder_own:
        build_steps(req)
    record_approval("hr_request", req, actor, "EMPLOYEE", "SUBMIT", "", Request.PENDING, label=str(req)[:100])
    log_audit("HR_REQUEST_SUBMITTED", actor=actor, obj=req, new={"kind": req.kind, "from": str(req.from_date), "to": str(req.to_date)})
    if not req.steps.exists():  # e.g. the Founder's own request: nobody above to approve
        req.status, req.decided_at = Request.APPROVED, timezone.now()
        req.save(update_fields=["status", "decided_at"])
        record_approval("hr_request", req, actor, "SYSTEM", "APPROVE", Request.PENDING, Request.APPROVED,
                        "Self-approved by the Founder" if founder_own else "No approver above the requester", label=str(req)[:100])
        if req.kind == Request.REGULARIZE:
            from . import services

            services.apply_regularization(req, actor)
        return req
    transaction.on_commit(lambda: _notify_unlocked(req))
    return req


@transaction.atomic
def decide(step_id, user, decision, comment=""):
    step = RequestStep.objects.select_for_update().select_related("request", "request__user").get(pk=step_id)
    req = Request.objects.select_for_update().get(pk=step.request_id)
    step.request = req
    if req.status != Request.PENDING:
        raise WorkflowError("This request is no longer pending.")
    if not _can_act_on(user, step):
        raise WorkflowError("You are not an approver for this step.")
    if not _is_unlocked(step) and user.role != R.FOUNDER:
        raise WorkflowError("An earlier approval stage is still pending.")
    comment = (comment or "").strip()
    if decision == "REJECT" and not comment:
        raise WorkflowError("Please give a reason when rejecting.")
    step.status = RequestStep.APPROVED if decision == "APPROVE" else RequestStep.REJECTED
    step.acted_by, step.acted_at, step.comment = user, timezone.now(), comment
    step.save()
    if decision == "APPROVE" and user.role == R.FOUNDER:  # a Founder approval is final: it settles every other stage still waiting
        req.steps.filter(status=RequestStep.WAITING).update(status=RequestStep.APPROVED, acted_by=user, acted_at=timezone.now(), comment="Approved by the Founder")
    record_approval("hr_request", req, user, step.stage, decision, Request.PENDING, step.status, comment, label=str(req)[:100])
    log_audit("HR_REQUEST_" + decision, actor=user, obj=req, new={"stage": step.stage}, comment=comment)
    if decision == "REJECT":
        req.status, req.decided_at = Request.REJECTED, timezone.now()
        req.save(update_fields=["status", "decided_at"])
        req.steps.filter(status=RequestStep.WAITING).update(status=RequestStep.SKIPPED)
        transaction.on_commit(lambda: _notify([req.user.email] if req.user.email else [], req, f"Your {req.type_label.lower()} request was rejected",
                                              "Request rejected", [f"Rejected by {user} ({step.get_stage_display()}).", f"Reason: {comment}"], users=[req.user]))
        return req
    if not req.steps.filter(status=RequestStep.WAITING).exists():
        req.status, req.decided_at = Request.APPROVED, timezone.now()
        req.save(update_fields=["status", "decided_at"])
        record_approval("hr_request", req, user, "FINAL", "APPROVE", Request.PENDING, Request.APPROVED, label=str(req)[:100])
        if req.kind == Request.REGULARIZE:
            from . import services

            services.apply_regularization(req, user)
        transaction.on_commit(lambda: _notify([req.user.email] if req.user.email else [], req, f"Your {req.type_label.lower()} request is approved",
                                              "Request approved", ["All approvals are complete."], users=[req.user]))
    else:
        transaction.on_commit(lambda: _notify_unlocked(req))
    return req


@transaction.atomic
def cancel(req_id, user):
    req = Request.objects.select_for_update().get(pk=req_id)
    if req.user_id != user.pk:
        raise WorkflowError("Only the requester can cancel a request.")
    if req.status != Request.PENDING:
        raise WorkflowError("Only pending requests can be cancelled.")
    req.status, req.decided_at = Request.CANCELLED, timezone.now()
    req.save(update_fields=["status", "decided_at"])
    req.steps.filter(status=RequestStep.WAITING).update(status=RequestStep.SKIPPED)
    record_approval("hr_request", req, user, "EMPLOYEE", "CANCEL", Request.PENDING, Request.CANCELLED, label=str(req)[:100])
    log_audit("HR_REQUEST_CANCELLED", actor=user, obj=req)
    return req


def can_view(user, req):
    """Requester, anyone in the chain, HR, Manager, Founder."""
    if req.user_id == user.pk or user.role in (R.FOUNDER, R.MANAGER, R.HR):
        return True
    return req.steps.filter(approver=user).exists() or req.user.reports_to_id == user.pk