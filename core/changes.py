"""Founder approval for everything a Manager changes.

A Manager's configuration change (batches, holidays, HR settings, targets, batch students ...) is stored as a ChangeRequest and applied only after the Founder
approves it - exactly as submitted, re-validated through the same form. Nobody can approve their own request. Founder (and HR where they already could) save directly.
"""
from importlib import import_module

from django.db import transaction
from django.http import QueryDict
from django.utils import timezone

from accounts.models import User
from . import roles as R
from .audit import log_audit
from .models import ChangeRequest
from .notifications import notify


class ChangeError(Exception):
    pass


# key -> how to apply. "form" entries re-run a ModelForm; "apply" entries call a function(cr, approver) that raises ChangeError on failure.
REGISTRY = {
    "batch": {"form": "learning.forms:BatchForm", "model": "learning.Batch"},
    "holiday": {"form": "hr.forms:HolidayForm", "model": "hr.Holiday"},
    "hr_settings": {"form": "hr.forms:HRSettingsForm", "model": "hr.HRSettings"},
    "target": {"form": "targets.forms:TargetForm", "model": "targets.Target", "before_save": "targets.changes:before_save"},
    "holiday_delete": {"apply": "hr.changes:apply_holiday_delete"},
    "target_delete": {"apply": "targets.changes:apply_target_delete"},
    "batch_student_add": {"apply": "learning.changes:apply_student_add"},
    "batch_student_remove": {"apply": "learning.changes:apply_student_remove"},
}


def _load(path):
    mod, _, attr = path.partition(":")
    return getattr(import_module(mod), attr)


def needs_approval(user):
    """True when this person is acting as a Manager (an active Manager role). A Founder acting as Founder never needs it."""
    return user.is_authenticated and user.role == R.MANAGER


def _founders(exclude=None):
    qs = User.objects.filter(role=R.FOUNDER, is_active=True)
    return qs.exclude(pk=exclude.pk) if exclude is not None else qs


def _describe(form):
    parts = []
    for name in form.changed_data:
        f = form.fields.get(name)
        val = form.cleaned_data.get(name)
        if hasattr(val, "all"):
            val = ", ".join(str(x) for x in val.all())
        parts.append(f"{(f.label if f else name)}: {val if val not in (None, '') else '-'}")
    return "; ".join(parts) or "No field changed"


def _new(request, key, title, *, action, summary, data=None, target_model="", target_id=None):
    cr = ChangeRequest.objects.create(key=key, title=title[:200], summary=summary[:4000], action=action, target_model=target_model, target_id=target_id, data=data or {}, requested_by=request.user)
    log_audit("CHANGE_REQUESTED", request=request, obj=cr, new={"key": key, "title": title})
    notify(_founders(request.user), f"Approval needed: {title}", f"{request.user} (Manager) asked to: {summary[:200]}", url="/changes/", kind="APPROVAL", email=True, email_type="CHANGE_REQUEST")
    return cr


def propose_form(request, key, form, *, instance=None, title):
    """Store a validated ModelForm submission as a pending change instead of saving it."""
    data = {k: v for k, v in request.POST.lists() if k != "csrfmiddlewaretoken"}
    model = REGISTRY[key]["model"]
    return _new(request, key, title, action=ChangeRequest.UPDATE if instance is not None and instance.pk else ChangeRequest.CREATE, summary=_describe(form), data=data, target_model=model,
                target_id=getattr(instance, "pk", None))


def propose_delete(request, key, obj, *, title):
    return _new(request, key, title, action=ChangeRequest.DELETE, summary=f"Delete: {obj}", data={}, target_model=obj._meta.label, target_id=obj.pk)


def propose_custom(request, key, *, title, summary, data):
    return _new(request, key, title, action=ChangeRequest.OTHER, summary=summary, data=data)


@transaction.atomic
def apply(cr, approver):
    cr = ChangeRequest.objects.select_for_update().get(pk=cr.pk)
    if cr.status != ChangeRequest.PENDING:
        raise ChangeError("This request was already decided.")
    if cr.requested_by_id == approver.pk:
        raise ChangeError("You cannot approve your own change request.")
    spec = REGISTRY.get(cr.key)
    if not spec:
        raise ChangeError("Unknown change type.")
    try:
        if "apply" in spec:
            _load(spec["apply"])(cr, approver)
            result = "Applied"
        else:
            from django.apps import apps

            model = apps.get_model(spec["model"])
            if cr.action == ChangeRequest.DELETE:
                model.objects.get(pk=cr.target_id).delete()
                result = "Deleted"
            else:
                instance = model.objects.get(pk=cr.target_id) if cr.target_id else None
                q = QueryDict(mutable=True)
                for k, vals in cr.data.items():
                    q.setlist(k, vals)
                form = _load(spec["form"])(q, instance=instance)
                if not form.is_valid():
                    raise ChangeError("It no longer validates: " + "; ".join(f"{k}: {v[0]}" for k, v in form.errors.items()))
                obj = form.save(commit=False)
                if spec.get("before_save"):
                    _load(spec["before_save"])(obj, cr)
                obj.save()
                form.save_m2m()
                result = f"Saved #{obj.pk}"
    except ChangeError:
        raise
    except Exception as exc:  # the target may have been deleted meanwhile, etc.
        raise ChangeError(f"Could not apply: {exc}")
    cr.status, cr.decided_by, cr.decided_at, cr.result = ChangeRequest.APPROVED, approver, timezone.now(), result
    cr.save()
    log_audit("CHANGE_APPROVED", actor=approver, obj=cr, new={"key": cr.key})
    notify(cr.requested_by, f"Approved by Founder: {cr.title}", "Your change is now live.", url="/changes/", kind="APPROVAL", email=True, email_type="CHANGE_REQUEST")
    return cr


@transaction.atomic
def reject(cr, approver, comment):
    cr = ChangeRequest.objects.select_for_update().get(pk=cr.pk)
    if cr.status != ChangeRequest.PENDING:
        raise ChangeError("This request was already decided.")
    if cr.requested_by_id == approver.pk:
        raise ChangeError("You cannot decide your own change request.")
    cr.status, cr.decided_by, cr.decided_at, cr.comment = ChangeRequest.REJECTED, approver, timezone.now(), (comment or "").strip()
    cr.save()
    log_audit("CHANGE_REJECTED", actor=approver, obj=cr, comment=cr.comment)
    notify(cr.requested_by, f"Rejected by Founder: {cr.title}", cr.comment or "No reason given.", url="/changes/", kind="APPROVAL", email=True, email_type="CHANGE_REQUEST")
    return cr
