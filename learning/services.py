from collections import defaultdict
from decimal import Decimal

from django.db.models import Count, Q

from admissions.models import Admission
from core.utils import pct
from .models import Batch, BatchStudent, StudentAttendance, SyllabusTopic, TopicProgress


def attendance_stats(student, batch=None, start=None, end=None):
    qs = StudentAttendance.objects.filter(student=student)
    if batch is not None:
        qs = qs.filter(batch=batch)
    if start:
        qs = qs.filter(date__gte=start)
    if end:
        qs = qs.filter(date__lte=end)
    c = qs.aggregate(total=Count("id"), present=Count("id", filter=Q(status=StudentAttendance.PRESENT)), late=Count("id", filter=Q(status=StudentAttendance.LATE)),
                     absent=Count("id", filter=Q(status=StudentAttendance.ABSENT)), excused=Count("id", filter=Q(status=StudentAttendance.EXCUSED)))
    counted = c["total"] - c["excused"]  # excused days do not count against the student
    attended = c["present"] + c["late"]
    c["percent"] = round(float(pct(attended, counted)), 1) if counted else None
    return c


def syllabus_status(batch):
    """[(topic, progress_status, covered_on, note)] in syllabus order, plus counts."""
    topics = list(SyllabusTopic.objects.filter(course_id=batch.course_id))
    prog = {p.topic_id: p for p in TopicProgress.objects.filter(batch=batch)}
    rows = []
    done = running = 0
    for t in topics:
        p = prog.get(t.pk)
        st = p.status if p else TopicProgress.NOT_STARTED
        done += st == TopicProgress.COMPLETED
        running += st == TopicProgress.IN_PROGRESS
        rows.append({"topic": t, "status": st, "covered_on": p.covered_on if p else None, "note": p.note if p else ""})
    total = len(topics)
    return {"rows": rows, "total": total, "done": done, "running": running, "pending": total - done,
            "percent": round(float(pct(done, total)), 1) if total else 0}


def fee_summary(student):
    """Read-only money picture for the student's own admissions (only approved admissions count)."""
    out = []
    for adm in Admission.objects.filter(student=student, status=Admission.APPROVED).select_related("course"):
        plan = getattr(adm, "emi_plan", None)
        nxt = None
        if plan is not None:
            nxt = plan.installments.exclude(status="PAID").order_by("due_date").first()
        out.append({"admission": adm, "final_fee": adm.final_fee, "received": adm.verified_received(), "balance": adm.balance(), "next_installment": nxt})
    return out


def student_enrollments(student):
    """Active batches of a student with attendance and syllabus summaries."""
    rows = []
    for m in BatchStudent.objects.filter(student=student, is_active=True).select_related("batch", "batch__course", "batch__trainer"):
        rows.append({"batch": m.batch, "attendance": attendance_stats(student, m.batch), "syllabus": syllabus_status(m.batch)})
    return rows
