"""Dashboard contexts: the student portal home and the trainer hub."""
from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Q

from core import roles as R
from core.utils import today
from . import r5_services, services
from .models import Batch, BatchStudent, ClassLog, StudentAttendance

AT_RISK_BELOW = 75  # percent
MIN_RECORDS = 3  # need a few classes before calling someone at risk


def student_context(request):
    st = getattr(request.user, "student_profile", None)
    if st is None:
        return {"template": "learning/student_home.html", "student": None, "enrollments": [], "fees": []}
    enrollments = services.student_enrollments(st)
    pending_topics = []
    for e in enrollments:
        pending_topics += [{"batch": e["batch"], **r} for r in e["syllabus"]["rows"] if r["status"] != "COMPLETED"][:5]
    logs = list(ClassLog.objects.filter(batch__in=[e["batch"] for e in enrollments]).select_related("batch")[:6])
    from .models import StudentLeave, StudentProject, ValidationScore

    r5 = {"absence_alerts": list(r5_services.active_alerts(student=st)),
          "r5_cards": [{"label": "Tests awaiting results", "value": ValidationScore.objects.filter(student=st, test__results_published=False).count(), "icon": "clipboard-check", "tone": "info", "url": "/learn/validations/"},
                       {"label": "Projects in review", "value": StudentProject.objects.filter(student=st, status__in=("SUBMITTED", "CHANGES_REQUESTED")).count(), "icon": "folder-check", "tone": "warning", "url": "/learn/projects/"},
                       {"label": "Leave requests pending", "value": StudentLeave.objects.filter(student=st, status="PENDING").count(), "icon": "calendar2-x", "tone": "primary", "url": "/learn/leave/"}]}
    return {**r5, "template": "learning/student_home.html", "student": st, "enrollments": enrollments, "fees": services.fee_summary(st), "pending_topics": pending_topics[:8], "class_logs": logs}


def _pace(syl_percent, batch, t):
    if not batch.end_date or batch.end_date <= batch.start_date:
        return None, None
    total = (batch.end_date - batch.start_date).days
    expected = max(0, min(100, round((t - batch.start_date).days * 100 / total)))
    diff = syl_percent - expected
    return expected, ("ahead" if diff > 10 else "behind" if diff < -10 else "on track")


def trainer_ctx(request):
    user, t = request.user, today()
    see_all = user.role != R.TRAINER
    qs = Batch.objects.filter(is_active=True).select_related("course", "trainer").order_by("name")
    if not see_all:
        qs = qs.filter(trainer=user)
    wanted = request.GET.get("trainer")
    if see_all and wanted and wanted.isdigit():
        qs = qs.filter(trainer_id=int(wanted))
    batches = list(qs)
    bids = [b.pk for b in batches]
    att = defaultdict(lambda: {"total": 0, "attended": 0, "excused": 0})
    for r in (StudentAttendance.objects.filter(batch_id__in=bids).values("batch", "student")
              .annotate(total=Count("id"), attended=Count("id", filter=Q(status__in=("PRESENT", "LATE"))), excused=Count("id", filter=Q(status="EXCUSED")))):
        att[(r["batch"], r["student"])] = r
    members = defaultdict(list)
    for m in BatchStudent.objects.filter(batch_id__in=bids, is_active=True).select_related("student"):
        members[m.batch_id].append(m.student)
    marked_today = set(StudentAttendance.objects.filter(batch_id__in=bids, date=t).values_list("batch_id", flat=True))
    rows, at_risk = [], []
    for b in batches:
        syl = services.syllabus_status(b)
        total = attended = 0
        for s in members[b.pk]:
            a = att.get((b.pk, s.pk))
            if not a:
                continue
            counted = a["total"] - a["excused"]
            total += counted
            attended += a["attended"]
            if counted >= MIN_RECORDS and a["attended"] * 100 / counted < AT_RISK_BELOW:
                at_risk.append({"student": s, "batch": b, "percent": round(a["attended"] * 100 / counted)})
        avg = round(attended * 100 / total) if total else None
        expected, pace = _pace(syl["percent"], b, t)
        nxt = next((r["topic"] for r in syl["rows"] if r["status"] != "COMPLETED"), None)
        rows.append({"batch": b, "students": len(members[b.pk]), "attendance": avg, "syllabus": syl, "expected": expected, "pace": pace, "marked_today": b.pk in marked_today, "next_topic": nxt})
    at_risk.sort(key=lambda x: x["percent"])
    # 14-day attendance trend across the visible batches
    start = t - timedelta(days=13)
    by_day = {r["date"]: r for r in StudentAttendance.objects.filter(batch_id__in=bids, date__gte=start).values("date")
              .annotate(total=Count("id"), attended=Count("id", filter=Q(status__in=("PRESENT", "LATE"))))}
    trend = []
    for i in range(14):
        d = start + timedelta(days=i)
        r = by_day.get(d)
        trend.append({"date": d, "pct": round(r["attended"] * 100 / r["total"]) if r and r["total"] else None})
    syl_avg = round(sum(r["syllabus"]["percent"] for r in rows) / len(rows)) if rows else 0
    att_vals = [r["attendance"] for r in rows if r["attendance"] is not None]
    from .models import StudentLeave, StudentProject, ValidationTest

    pr = StudentProject.objects.filter(status="SUBMITTED")
    lv = StudentLeave.objects.filter(status="PENDING")
    vt = ValidationTest.objects.filter(results_published=False)
    if not see_all:
        sids = r5_services.BatchStudent.objects.filter(batch__in=batches, is_active=True).values_list("student_id", flat=True)
        pr, lv, vt = pr.filter(student_id__in=sids), lv.filter(student_id__in=sids), vt.filter(trainer=user)
    elif user.role == R.TRAINER_LEAD:
        pass
    r5_cards = [{"label": "Projects to review", "value": pr.count(), "icon": "folder-check", "tone": "warning", "url": "/learn/projects/?status=SUBMITTED"},
                {"label": "Student leave to decide", "value": lv.count(), "icon": "calendar2-x", "tone": "primary", "url": "/learn/leave/?status=PENDING"},
                {"label": "Tests not published", "value": vt.count(), "icon": "clipboard-check", "tone": "info", "url": "/learn/tests/?published=0"}]
    absence_alerts = list(r5_services.active_alerts(trainer_user=user if not see_all else None))
    cards = [
        {"label": "Active batches", "value": len(rows), "icon": "collection", "tone": "primary"},
        {"label": "Students", "value": sum(r["students"] for r in rows), "icon": "people", "tone": "info"},
        {"label": "Attendance pending today", "value": sum(1 for r in rows if not r["marked_today"] and r["students"]), "icon": "clipboard-check", "tone": "warning", "hint": "batches not marked yet"},
        {"label": "Average attendance", "value": f"{round(sum(att_vals) / len(att_vals))}%" if att_vals else "-", "icon": "graph-up", "tone": "success"},
        {"label": "Students at risk", "value": len(at_risk), "icon": "exclamation-triangle", "tone": "danger", "hint": f"below {AT_RISK_BELOW}% attendance"},
    ]
    leaderboard = []
    if see_all:
        per = defaultdict(list)
        for r in rows:
            per[r["batch"].trainer_id].append(r)
        from accounts.models import User

        names = {u.pk: u for u in User.objects.filter(pk__in=[k for k in per if k])}
        for tid, lst in per.items():
            vals = [x["attendance"] for x in lst if x["attendance"] is not None]
            leaderboard.append({"trainer": names.get(tid), "batches": len(lst), "students": sum(x["students"] for x in lst),
                                "attendance": round(sum(vals) / len(vals)) if vals else None, "syllabus": round(sum(x["syllabus"]["percent"] for x in lst) / len(lst)),
                                "behind": sum(1 for x in lst if x["pace"] == "behind")})
        leaderboard.sort(key=lambda x: -(x["syllabus"]))
    logs = list(ClassLog.objects.filter(batch_id__in=bids).select_related("batch")[:5])
    trainers = None
    if see_all:
        from accounts.models import User

        trainers = User.objects.filter(role__in=R.TRAINER_ROLES, is_active=True).order_by("first_name", "username")
    return {"template": "learning/trainer_hub.html", "r5_cards": r5_cards, "absence_alerts": absence_alerts, "cards": cards, "rows": rows, "at_risk": at_risk[:8], "trend": trend, "syl_avg": syl_avg, "leaderboard": leaderboard,
            "logs": logs, "today": t, "see_all": see_all, "trainers": trainers, "wanted": wanted or ""}


def trainer_context(request):
    return trainer_ctx(request)
