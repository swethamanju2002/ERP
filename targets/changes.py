from core.changes import ChangeError

from .models import Target


def before_save(obj, cr):
    """A target proposed by a Manager is recorded under the Manager's name (the Founder only approves it)."""
    if not obj.pk and not obj.created_by_id:
        obj.created_by = cr.requested_by


def apply_target_delete(cr, approver):
    try:
        Target.objects.get(pk=cr.target_id).delete()
    except Target.DoesNotExist:
        raise ChangeError("That target no longer exists.")
