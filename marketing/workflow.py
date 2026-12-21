"""The mandatory approval chain for marketing content and campaigns.

   creator -> Team Lead -> Marketing Team Lead -> Manager -> Founder -> eligible to schedule / publish

* Manager and Founder approvals are mandatory and can never be switched off or skipped.
* Team Lead / Marketing Team Lead stages follow MarketingSettings. A stage is dropped only when the CREATOR holds that very role (nobody reviews their own work).
* Nobody approves their own submission; stages run strictly in order; every decision is stored (who / what / when / comment).
* Any edit of frozen (in review, approved, scheduled) work cancels all approvals and returns it to DRAFT.
"""
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit, record_approval
from core.notifications import notify
from .models import ApprovalStep, Campaign, ContentItem, MarketingActivity, MarketingFile, MarketingSettings, PublishingRecord, REQUIRED_STAGES, STAGE_ORDER, STAGES

STAGE_ROLE = {"TEAM_LEAD": R.TEAM_LEAD, "MARKETING_LEAD": R.MARKETING_LEAD, "MANAGER": R.MANAGER, "FOUNDER": R.FOUNDER}
STAGE_LABEL = dict(STAGES)
FK = {ContentItem: "content", Campaign: "campaign"}


class WorkflowError(Exception):
    pass


def _fk(subject):
    return FK[type(subject)]


def _steps(subject, **flt):
    return ApprovalStep.objects.filter(**{_fk(subject): subject}, **flt)


def _kind(subject):
    return "content" if isinstance(subject, ContentItem) else "campaign"


def _url(subject):
    return f"/marketing/{'content' if isinstance(subject, ContentItem) else 'campaigns'}/{subject.pk}/"


def _activity(actor, verb, text, subject):
    MarketingActivity.objects.create(actor=actor, verb=verb, text=text[:250], url=_url(subject), **{_fk(subject): subject})


# ---------------------------------------------------------------------------------------------- chain definition
def required_stages(subject):
    cfg = MarketingSettings.load()
    # every role the creator's ACCOUNT holds counts (a person with Team Lead + Marketing Team Lead cannot review their own work in either stage)
    held = subject.created_by.role_set if subject.created_by else set()
    stages = []
    if cfg.require_team_lead and not held & {R.TEAM_LEAD, R.MARKETING_LEAD}:
        stages.append("TEAM_LEAD")
    if cfg.require_marketing_lead and R.MARKETING_LEAD not in held:
        stages.append("MARKETING_LEAD")
    return stages + list(REQUIRED_STAGES)


def _designated(subject, stage):
    """Prefer the creator's own reporting person for the Team Lead / Marketing Lead stages."""
    boss = subject.created_by.reports_to if subject.created_by else None
    if boss and boss.is_active and boss.role == STAGE_ROLE[stage] and stage in ("TEAM_LEAD", "MARKETING_LEAD"):
        return boss
    return None


def eligible_users(step):
    subject = step.subject
    qs = User.objects.filter(is_active=True, role=STAGE_ROLE[step.stage]).exclude(pk=subject.created_by_id)
    if step.designated_id:
        qs = qs.filter(pk=step.designated_id)
    return qs


def current_step(subject):
    """The one step that may be decided right now (lowest pending order of the current round)."""
    return _steps(subject, round=subject.approval_round, status=ApprovalStep.PENDING).order_by("order").first()


def can_decide(user, subject):
    """The pending step this user may decide right now, or None."""
    if subject.status != subject.IN_REVIEW:
        return None
    step = current_step(subject)
    if step and eligible_users(step).filter(pk=user.pk).exists():
        return step
    return None


def is_fully_approved(subject):
    """True only when the CURRENT round has every required stage approved by a different person holding the right role, and nothing changed since."""
    if not subject.pk or subject.approval_round < 1 or not subject.approved_hash:
        return False
    if subject.approved_hash != subject.fingerprint():
        return False
    steps = list(_steps(subject, round=subject.approval_round))
    if not steps or any(s.status != ApprovalStep.APPROVED for s in steps):
        return False
    if not set(REQUIRED_STAGES) <= {s.stage for s in steps}:
        return False
    for s in steps:
        if not s.acted_by_id or s.acted_by_id == subject.created_by_id or s.acted_role != STAGE_ROLE[s.stage]:
            return False
    return True


# ---------------------------------------------------------------------------------------------- submit
def _validate_for_submit(subject):
    if isinstance(subject, ContentItem):
        if not subject.caption.strip() and not subject.is_video:
            raise WorkflowError("Write the caption before submitting.")
        if not MarketingFile.objects.filter(content=subject, is_creative=True).exists():
            raise WorkflowError("Upload the creative (image or video) before submitting.")
        if not subject.planned_date:
            raise WorkflowError("Choose the planned publishing date before submitting.")
    else:
        if not subject.objective.strip():
            raise WorkflowError("Write the campaign objective before submitting.")


@transaction.atomic
def submit(subject, user):
    subject = type(subject).objects.select_for_update().get(pk=subject.pk)
    if user.pk != subject.created_by_id:
        raise PermissionDenied("Only the creator can submit this for approval.")
    if subject.status not in (subject.DRAFT, subject.REVISION, subject.REJECTED):
        raise WorkflowError("This is already in approval or approved.")
    _validate_for_submit(subject)
    stages = required_stages(subject)
    now = timezone.now()
    steps = []
    for order, stage in enumerate(stages, start=1):
        step = ApprovalStep(**{_fk(subject): subject}, round=subject.approval_round + 1, order=order, stage=stage, designated=_designated(subject, stage), created_at=now)
        step.activated_at = now if order == 1 else None
        steps.append(step)
    # every stage must have somebody who can actually approve - never silently skip one
    for st in steps:
        if not User.objects.filter(is_active=True, role=STAGE_ROLE[st.stage]).exclude(pk=subject.created_by_id).exists():
            raise WorkflowError(f"Nobody can act as {STAGE_LABEL[st.stage]} right now. Ask the Founder to create or activate that user before submitting.")
    ApprovalStep.objects.bulk_create(steps)
    subject.approval_round += 1
    subject.status, subject.current_stage = subject.IN_REVIEW, stages[0]
    subject.submitted_hash, subject.approved_hash, subject.approved_at, subject.submitted_at = subject.fingerprint(), "", None, now
    subject.revision_comments = ""
    subject.save()
    record_approval(f"marketing_{_kind(subject)}", subject, user, "CREATOR", "SUBMIT", "", subject.IN_REVIEW, label=str(subject)[:100])
    log_audit("MARKETING_SUBMITTED", actor=user, obj=subject, new={"round": subject.approval_round, "stages": stages})
    _activity(user, "SUBMITTED", f"{user} submitted '{subject}' for approval", subject)
    first = current_step(subject)
    transaction.on_commit(lambda: notify(eligible_users(first), f"Approval pending: {subject}", f"{user} submitted this {_kind(subject)}. Your decision is needed as {STAGE_LABEL[first.stage]}.",
                                         url=_url(subject), kind="APPROVAL", email=True, email_type="MARKETING_APPROVAL"))
    return subject


# ---------------------------------------------------------------------------------------------- decide
@transaction.atomic
def decide(step_id, user, decision, comment=""):
    step = ApprovalStep.objects.select_for_update().get(pk=step_id)
    subject = type(step.subject).objects.select_for_update().get(pk=step.subject.pk)
    comment = (comment or "").strip()
    if decision not in ("APPROVE", "REVISION", "REJECT"):
        raise WorkflowError("Unknown decision.")
    if subject.status != subject.IN_REVIEW or step.round != subject.approval_round or step.status != ApprovalStep.PENDING:
        raise WorkflowError("This approval is no longer open (the item was changed, decided or withdrawn).")
    if user.pk == subject.created_by_id:
        raise PermissionDenied("You cannot approve your own submission.")
    if _steps(subject, round=step.round, order__lt=step.order).exclude(status=ApprovalStep.APPROVED).exists():
        raise PermissionDenied("An earlier approval stage is not complete - stages cannot be skipped.")
    if not eligible_users(step).filter(pk=user.pk).exists():
        raise PermissionDenied("You are not an approver for this stage.")
    if subject.fingerprint() != subject.submitted_hash:
        invalidate(subject, "The content changed while it was in review. Submit it again.")
        raise WorkflowError("The content was edited after submission; approvals were cancelled.")
    if decision != "APPROVE" and not comment:
        raise WorkflowError("Please write feedback for the creator.")
    now = timezone.now()
    step.status = {"APPROVE": ApprovalStep.APPROVED, "REVISION": ApprovalStep.REVISION, "REJECT": ApprovalStep.REJECTED}[decision]
    step.acted_by, step.acted_role, step.acted_at, step.comment = user, STAGE_ROLE[step.stage], now, comment  # eligibility (incl. dual roles) was verified above
    step.save()
    label = STAGE_LABEL[step.stage]
    record_approval(f"marketing_{_kind(subject)}", subject, user, step.stage, decision, subject.IN_REVIEW, step.status, comment, label=str(subject)[:100])
    log_audit(f"MARKETING_{decision}", actor=user, obj=subject, new={"stage": step.stage, "round": step.round}, comment=comment)
    creator = subject.created_by
    if decision == "APPROVE":
        # A person who holds several roles (e.g. Manager + Marketing Lead) approves once and that single approval covers every
        # consecutive stage they are eligible for - each stage is still stored as APPROVED, with its own role, who and when.
        covered = [label]
        while True:
            nxt = _steps(subject, round=step.round, status=ApprovalStep.PENDING).order_by("order").first()
            if not nxt or not eligible_users(nxt).filter(pk=user.pk).exists():
                break
            nxt.status, nxt.acted_by, nxt.acted_role, nxt.acted_at, nxt.comment = ApprovalStep.APPROVED, user, STAGE_ROLE[nxt.stage], now, comment
            nxt.save()
            record_approval(f"marketing_{_kind(subject)}", subject, user, nxt.stage, "APPROVE", subject.IN_REVIEW, nxt.status, comment, label=str(subject)[:100])
            log_audit("MARKETING_APPROVE", actor=user, obj=subject, new={"stage": nxt.stage, "round": nxt.round, "dual_role": True}, comment=comment)
            covered.append(STAGE_LABEL[nxt.stage])
        label = " + ".join(covered)
        nxt = _steps(subject, round=step.round, status=ApprovalStep.PENDING).order_by("order").first()
        if nxt:
            nxt.activated_at = now
            nxt.save(update_fields=["activated_at"])
            subject.current_stage = nxt.stage
            subject.save()
            _activity(user, "APPROVED", f"{user} ({label}) approved '{subject}' - now with {STAGE_LABEL[nxt.stage]}", subject)
            transaction.on_commit(lambda: (notify(eligible_users(nxt), f"Approval pending: {subject}", f"{label} approved. Your decision is needed as {STAGE_LABEL[nxt.stage]}.", url=_url(subject),
                                                  kind="APPROVAL", email=True, email_type="MARKETING_APPROVAL"),
                                           notify(creator, f"Moved to {STAGE_LABEL[nxt.stage]}: {subject}", f"{user} ({label}) approved it.", url=_url(subject), kind="MARKETING")))
        else:
            subject.status, subject.current_stage, subject.approved_at, subject.approved_hash = subject.APPROVED, "", now, subject.submitted_hash
            subject.save()
            record_approval(f"marketing_{_kind(subject)}", subject, user, "FINAL", "APPROVE", subject.IN_REVIEW, subject.APPROVED, label=str(subject)[:100])
            _activity(user, "APPROVED", f"'{subject}' is fully approved (Founder: {user})", subject)
            who = [creator] + ([subject.assigned_to] if isinstance(subject, ContentItem) else [])
            transaction.on_commit(lambda: notify(who, f"Fully approved: {subject}", "All approvals are complete. It can now be scheduled/published.", url=_url(subject), kind="MARKETING", email=True,
                                                 email_type="MARKETING_APPROVED"))
        return subject
    # revision / reject: back to the creator with feedback; the later stages are void
    _steps(subject, round=step.round, status=ApprovalStep.PENDING).update(status=ApprovalStep.VOID)
    subject.status = subject.REVISION if decision == "REVISION" else subject.REJECTED
    subject.current_stage, subject.revision_comments = "", f"{label}: {comment}"
    subject.save()
    verb = "REVISION" if decision == "REVISION" else "REJECTED"
    _activity(user, verb, f"{user} ({label}) {'requested changes on' if decision == 'REVISION' else 'rejected'} '{subject}'", subject)
    transaction.on_commit(lambda: notify(creator, f"{'Revision required' if decision == 'REVISION' else 'Rejected'}: {subject}", f"{label}: {comment}", url=_url(subject), kind="MARKETING", email=True,
                                         email_type="MARKETING_FEEDBACK"))
    return subject


# ---------------------------------------------------------------------------------------------- invalidate on edit
def invalidate(subject, reason):
    """Called when frozen work is modified: every approval of the current round is cancelled and the item returns to DRAFT."""
    had = list(_steps(subject, round=subject.approval_round, status=ApprovalStep.APPROVED).values_list("acted_by", flat=True))
    _steps(subject, round=subject.approval_round, status__in=(ApprovalStep.PENDING, ApprovalStep.APPROVED)).update(status=ApprovalStep.INVALIDATED)
    if isinstance(subject, ContentItem):
        PublishingRecord.objects.filter(content=subject, status=PublishingRecord.SCHEDULED).update(status=PublishingRecord.CANCELLED, failure_reason="Content edited - approvals cancelled")
    fields = dict(status=subject.DRAFT, current_stage="", submitted_hash="", approved_hash="", approved_at=None, revision_comments=reason)
    type(subject).objects.filter(pk=subject.pk).update(**fields)
    for k, v in fields.items():
        setattr(subject, k, v)
    log_audit("MARKETING_INVALIDATED", actor=None, obj=subject, new={"round": subject.approval_round}, comment=reason)
    _activity(None, "INVALIDATED", f"'{subject}' was edited - all approvals cancelled", subject)
    who = [subject.created_by] + list(User.objects.filter(pk__in=[p for p in had if p]))
    notify(who, f"Approvals cancelled: {subject}", reason, url=_url(subject), kind="MARKETING")


# ---------------------------------------------------------------------------------------------- listings
def pending_for(user):
    """Items whose current step this user can decide now: [(subject, step)]."""
    out = []
    for model in (ContentItem, Campaign):
        qs = model.objects.filter(status=model.IN_REVIEW, current_stage__in=[k for k, v in STAGE_ROLE.items() if v in user.role_set]).select_related("created_by")
        for s in qs:
            step = can_decide(user, s)
            if step:
                out.append((s, step))
    return sorted(out, key=lambda t: t[0].submitted_at or t[0].created_at)