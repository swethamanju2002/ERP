from core.changes import ChangeError

from .models import Holiday


def apply_holiday_delete(cr, approver):
    try:
        Holiday.objects.get(pk=cr.target_id).delete()
    except Holiday.DoesNotExist:
        raise ChangeError("That holiday no longer exists.")
