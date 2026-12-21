from core.changes import ChangeError

from .models import Batch, BatchStudent


def apply_student_add(cr, approver):
    from admissions.models import Student

    try:
        batch = Batch.objects.get(pk=cr.data["batch"])
        student = Student.objects.get(pk=cr.data["student"])
    except (Batch.DoesNotExist, Student.DoesNotExist, KeyError):
        raise ChangeError("The batch or student no longer exists.")
    m, _ = BatchStudent.objects.get_or_create(batch=batch, student=student)
    if not m.is_active:
        m.is_active = True
        m.save(update_fields=["is_active"])


def apply_student_remove(cr, approver):
    updated = BatchStudent.objects.filter(batch_id=cr.data.get("batch"), student_id=cr.data.get("student")).update(is_active=False)
    if not updated:
        raise ChangeError("That student is not in the batch.")
