"""Attendance engine: check-in / check-out, status rules, month grids, and the leave/permission expansion used by HR sheets and payroll."""
import calendar
import math
import math
from collections import defaultdict
from datetime import date, datetime, time as dtime, timedelta
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils import timezone

from core.utils import fmt_hm, today
from .models import Attendance, AttendanceSession, HRSettings, Holiday, LunchAlert, OnDutyRequest, Presence, Request


class AttendanceError(Exception):
    pass


def haversine_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def geofence_active(cfg):
    return bool(cfg.enforce_geofence and cfg.office_verified)


def measure(cfg, geo):
    """-> (distance_m or None, in_office or None) for a geo dict {lat,lng,acc}."""
    if not geo or geo.get("lat") is None or geo.get("lng") is None:
        return None, None
    d = haversine_m(float(geo["lat"]), float(geo["lng"]), float(cfg.office_lat), float(cfg.office_lng))
    return round(d, 1), d <= cfg.geofence_meters


def require_in_office(cfg, geo, what):
    """Raise unless the person is within the radius of the office (only when the rule is switched on)."""
    if not geofence_active(cfg):
        return None, None
    if not geo or geo.get("lat") is None:
        raise AttendanceError(f"Your location is needed to {what}. Allow location access in the browser (the site must be opened over HTTPS) and try again, "
                              "or use 'On duty' if you are working outside the office.")
    acc = geo.get("acc")
    if acc is not None and float(acc) > max(cfg.geofence_meters * 2, 200):
        raise AttendanceError(f"Your phone/computer reports a very rough location (about {float(acc):.0f} m). Turn on precise location / GPS or Wi-Fi and try again.")
    dist, inside = measure(cfg, geo)
    if not inside:
        raise AttendanceError(f"You are about {dist:.0f} m from the office. You can {what} only within {cfg.geofence_meters} m of {cfg.office_name}. "
                              "Working outside on official work? Use 'On duty'.")
    return dist, inside


def haversine_m(lat1, lng1, lat2, lng2):
    """Great-circle distance in metres."""
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(math.sqrt(a))


def fence_active(cfg):
    return bool(cfg.enforce_geofence and cfg.office_lat is not None and cfg.office_lng is not None)


def office_distance(cfg, geo):
    if not geo or cfg.office_lat is None or cfg.office_lng is None:
        return None
    return haversine_m(float(geo["lat"]), float(geo["lng"]), float(cfg.office_lat), float(cfg.office_lng))


def _require_inside(cfg, geo, what):
    """Raise AttendanceError unless `geo` is a usable reading inside the allowed radius. Returns the distance in metres."""
    if not geo:
        raise AttendanceError(f"We could not read your location, so you cannot {what}. Allow location access for this site (it needs HTTPS), or use 'On duty' if you are working away from the office.")
    acc = geo.get("accuracy")
    if acc is not None and acc > cfg.max_gps_accuracy_m:
        raise AttendanceError(f"Your location is too imprecise ({int(acc)} m). Move near a window / switch on precise location and try again.")
    dist = office_distance(cfg, geo)
    if dist > cfg.geofence_meters:
        raise AttendanceError(f"You are about {int(dist)} m from the office. You can {what} only within {cfg.geofence_meters} m of {cfg.office_name}. If you are working elsewhere, use 'On duty'.")
    return dist


def _aware(d, t):
    return timezone.make_aware(datetime.combine(d, t))


# ---------------------------------------------------------------------------- rules
def shift_for(user, cfg=None):
    """(login time, logout time) expected for this person: their own times if set, otherwise the company hours."""
    cfg = cfg or HRSettings.load()
    return (user.shift_start or cfg.workday_start), (user.shift_end or cfg.workday_end)


def status_for(worked_seconds, cfg):
    hours = Decimal(worked_seconds) / Decimal(3600)
    if hours >= cfg.full_day_hours:
        return Attendance.PRESENT
    if hours >= cfg.half_day_hours:
        return Attendance.HALF_DAY
    return Attendance.SHORT


def recompute(att, cfg=None):
    """Re-derive worked time, lunch, first/last times and status from the day's sessions.

    Worked time = closed WORK sessions. Lunch = closed LUNCH sessions. If nobody recorded lunch and the day is long enough,
    the configured lunch minutes are deducted automatically (flagged), so hours stay fair without extra button presses.
    """
    cfg = cfg or HRSettings.load()
    sessions = list(att.sessions.all())
    work = [x for x in sessions if x.kind == AttendanceSession.WORK]
    lunch = [x for x in sessions if x.kind == AttendanceSession.LUNCH]
    secs = lambda lst: sum(int((x.check_out - x.check_in).total_seconds()) for x in lst if x.check_out and x.check_out > x.check_in)  # noqa: E731
    worked = secs(work)
    att.lunch_seconds = secs(lunch)
    att.lunch_auto = False
    if not lunch and cfg.auto_deduct_lunch and Decimal(worked) / Decimal(3600) >= cfg.lunch_auto_after_hours:
        worked = max(worked - cfg.lunch_minutes * 60, 0)
        att.lunch_seconds, att.lunch_auto = cfg.lunch_minutes * 60, True
    att.worked_seconds = worked
    att.first_in = min((x.check_in for x in work), default=None)
    att.last_out = max((x.check_out for x in work if x.check_out), default=None)
    if not att.is_manual:
        att.status = Attendance.WORKING if any(x.check_out is None for x in sessions) else status_for(att.worked_seconds, cfg)
    att.save()
    return att


FOUNDER_AUTO_CHECKOUT = dtime(21, 0)  # the Founder is checked out automatically at 9 PM


def close_founder_sessions(now=None):
    """Check the Founder out at 9 PM if they are still checked in (work or lunch). Returns how many sessions were closed."""
    now = now or timezone.now()
    cfg = HRSettings.load()
    n = 0
    for s in AttendanceSession.objects.filter(check_out__isnull=True, attendance__user__role="FOUNDER").select_related("attendance"):
        cutoff = _aware(s.attendance.date, FOUNDER_AUTO_CHECKOUT)
        if now >= cutoff:
            s.check_out, s.auto_closed = max(cutoff, s.check_in), True
            s.save(update_fields=["check_out", "auto_closed"])
            recompute(s.attendance, cfg)
            n += 1
    return n


def close_stale_sessions(now=None):
    """Close sessions left open on an earlier day (employee forgot to check out). Returns how many were closed."""
    now = now or timezone.now()
    cfg = HRSettings.load()
    n = close_founder_sessions(now)
    for s in AttendanceSession.objects.filter(check_out__isnull=True, attendance__date__lt=timezone.localdate(now)).select_related("attendance"):
        end = max(_aware(s.attendance.date, shift_for(s.attendance.user, cfg)[1]), s.check_in)
        s.check_out, s.auto_closed = end, True
        s.save(update_fields=["check_out", "auto_closed"])
        recompute(s.attendance, cfg)
        n += 1
    return n


def open_session(user):
    return AttendanceSession.objects.filter(attendance__user=user, check_out__isnull=True).select_related("attendance").first()


def approved_leave_fraction(user, d):
    """Fraction (0..1) of day `d` covered by approved leave of any kind for this user."""
    total = Decimal("0")
    for r in Request.objects.filter(user=user, status=Request.APPROVED, kind__in=Request.LEAVE_KINDS, from_date__lte=d, to_date__gte=d):
        total += Decimal("1") if r.day_part == Request.FULL else Decimal("0.5")
    return min(total, Decimal("1"))



# ---------------------------------------------------------------------------- work mode / on duty (Round 5)
def effective_work_mode(user, d=None):
    """'WFH' when the account is a permanent WFH account OR an APPROVED work-from-home request (all four approvers) covers the date; else 'WFO'."""
    d = d or today()
    if getattr(user, "work_mode", "WFO") == "WFH":
        return "WFH"
    if Request.objects.filter(user=user, kind=Request.WFH, status=Request.APPROVED, from_date__lte=d, to_date__gte=d).exists():
        return "WFH"
    return "WFO"


def approved_onduty(user, d=None):
    d = d or today()
    return OnDutyRequest.objects.filter(user=user, status=OnDutyRequest.APPROVED, from_date__lte=d, to_date__gte=d).first()


@transaction.atomic
def check_in(user, ip=None, geo=None, on_duty=False, duty_note=""):
    if not user.track_attendance:
        raise AttendanceError("Attendance is not tracked for your account.")
    close_stale_sessions()
    now = timezone.now()
    d = timezone.localdate(now)
    live = open_session(user)
    if live:
        raise AttendanceError("You are on your lunch break - press 'End lunch' to resume work." if live.kind == AttendanceSession.LUNCH else "You are already checked in.")
    if approved_leave_fraction(user, d) >= 1:
        raise AttendanceError("You have approved leave for today, so you cannot check in. Ask HR if this is wrong.")
    cfg = HRSettings.load()
    duty_note = (duty_note or "").strip()
    mode = effective_work_mode(user, d)
    od = approved_onduty(user, d)
    if od and not on_duty and mode != "WFH":  # an approved On-duty request for today: no geofence, the visit details become the note
        on_duty, duty_note = True, (od.location or od.reason)[:200]
    if on_duty and cfg.require_onduty_approval and not od:
        raise AttendanceError("'On duty' needs an approved On-duty request for today. Raise one under My Requests > On duty.")
    if mode == "WFH" and not on_duty:
        geo = None  # work from home: no GPS capture, no geofence
    dist = office_distance(cfg, geo)
    if on_duty:
        if len(duty_note) < 3:
            raise AttendanceError("'On duty' needs a reason / place (for example: client visit at ABC Traders).")
    elif mode == "WFO" and fence_active(cfg):
        dist = _require_inside(cfg, geo, "check in")
    att, created = Attendance.objects.select_for_update().get_or_create(user=user, date=d)
    if att.work_mode != mode:
        att.work_mode = mode
        att.save(update_fields=["work_mode"])
    if on_duty and not att.on_duty:
        att.on_duty, att.duty_note = True, duty_note[:200]
        att.save()
        from core.notifications import notify

        notify([user.reports_to] + list(user.__class__.objects.filter(role="HR", is_active=True)), f"{user} is on duty today", f"Reason: {duty_note}", url=f"/hr/employees/{user.pk}/attendance/", kind="HR")
    if created or att.first_in is None:
        mins_after_start = (now - _aware(d, shift_for(user, cfg)[0])).total_seconds() / 60
        att.is_late = mins_after_start > cfg.grace_minutes
        att.late_minutes = int(mins_after_start) if att.is_late else 0
        att.save()
    try:
        with transaction.atomic():
            AttendanceSession.objects.create(attendance=att, check_in=now, ip_address=ip, lat=geo["lat"] if geo else None, lng=geo["lng"] if geo else None,
                                             accuracy_m=geo.get("accuracy") if geo else None, distance_m=dist, in_office=(dist <= cfg.geofence_meters) if dist is not None else None)
    except IntegrityError:
        raise AttendanceError("You are already checked in.")
    return recompute(att, cfg)


def _switch(user, close_kind, open_kind=None):
    """Close the open session (must be `close_kind`) and optionally open `open_kind` at the same instant."""
    sess = open_session(user)
    if not sess or sess.kind != close_kind:
        return None
    now = timezone.now()
    sess.check_out = now
    sess.save(update_fields=["check_out"])
    if open_kind:
        AttendanceSession.objects.create(attendance=sess.attendance, check_in=now, kind=open_kind)
    return recompute(sess.attendance)


@transaction.atomic
def check_out(user, geo=None):
    """Ends the day (also works while on lunch: the lunch break is closed first). Outside the office only 'On duty' days may check out."""
    sess = open_session(user)
    if not sess:
        raise AttendanceError("You are not checked in.")
    cfg = HRSettings.load()
    dist = office_distance(cfg, geo)
    if sess.attendance.work_mode == "WFH" and not sess.attendance.on_duty:
        geo, dist = None, None  # work from home: no location is read or stored
    elif fence_active(cfg) and not sess.attendance.on_duty:
        dist = _require_inside(cfg, geo, "check out")
    if geo:
        sess.out_lat, sess.out_lng, sess.out_distance_m = geo["lat"], geo["lng"], dist
        sess.out_in_office = (dist <= cfg.geofence_meters) if dist is not None else None
        sess.save(update_fields=["out_lat", "out_lng", "out_distance_m", "out_in_office"])
    return _switch(user, sess.kind)


@transaction.atomic
def geo_ping(user, geo, strikes=1, mobile=True):
    """Position report from an open page. Checks the person out automatically only when they are CLEARLY outside the office radius.

    Returns "OUT" when that happened, otherwise "IN" / "OUTSIDE" / "IGNORED". Ignored: no rule, lunch, on duty, work from home, no session, a desktop / laptop
    (its location is a Wi-Fi / IP guess, often hundreds of metres off), or a reading that is not precise enough to be trusted (worse than the allowed radius).
    Three readings in a row (about three minutes) must all be outside by more than their own error margin, so a GPS jump never ends someone's day.
    """
    sess = open_session(user)
    cfg = HRSettings.load()
    if not mobile or not sess or sess.kind != AttendanceSession.WORK or not fence_active(cfg) or sess.attendance.on_duty or effective_work_mode(user, sess.attendance.date) == "WFH":
        return "IGNORED"
    if not geo or geo.get("lat") is None:
        return "IGNORED"
    acc = geo.get("accuracy")
    if acc is None or acc > min(cfg.max_gps_accuracy_m, cfg.geofence_meters):
        return "IGNORED"
    dist = office_distance(cfg, geo)
    if dist - acc <= cfg.geofence_meters:  # inside, or too close to the edge to be sure
        return "IN"
    if strikes < 3:
        return "OUTSIDE"
    sess.out_lat, sess.out_lng, sess.out_distance_m, sess.out_in_office, sess.auto_closed = geo["lat"], geo["lng"], dist, False, True
    sess.save(update_fields=["out_lat", "out_lng", "out_distance_m", "out_in_office", "auto_closed"])
    _switch(user, AttendanceSession.WORK)
    from core.notifications import notify

    notify(user, "Checked out automatically", f"You moved about {int(dist)} m away from {cfg.office_name} (limit {cfg.geofence_meters} m), so your attendance was closed. "
           "Working elsewhere? Check in again with 'On duty'.", url="/hr/me/", kind="HR")
    return "OUT"


@transaction.atomic
def start_lunch(user):
    sess = open_session(user)
    if not sess or sess.kind != AttendanceSession.WORK:
        raise AttendanceError("Check in first, then start your lunch break.")
    if sess.attendance.sessions.filter(kind=AttendanceSession.LUNCH).exists():
        raise AttendanceError("You have already taken your lunch break today.")
    return _switch(user, AttendanceSession.WORK, AttendanceSession.LUNCH)


@transaction.atomic
def end_lunch(user):
    att = _switch(user, AttendanceSession.LUNCH, AttendanceSession.WORK)
    if att is None:
        raise AttendanceError("You are not on a lunch break.")
    check_lunch_alerts(user)  # records "allowance exceeded" for a break that ran over, even if nobody was watching the clock
    return att


def today_state(user):
    """Everything the check-in widget needs.

    state: NONE (not in yet) | WORKING | LUNCH | OUT.  The work clock runs only while WORKING (`base_seconds` = closed work today,
    the page adds the live session); the lunch countdown runs while LUNCH.
    """
    if user.role == "FOUNDER":
        close_founder_sessions()  # 9 PM auto check-out is applied the moment the Founder next opens a page, even without the scheduler
    cfg = HRSettings.load()
    d = today()
    att = Attendance.objects.filter(user=user, date=d).prefetch_related("sessions").first()
    live = open_session(user)
    sessions = list(att.sessions.all()) if att else []
    on_lunch = bool(live and live.kind == AttendanceSession.LUNCH)
    working = bool(live and live.kind == AttendanceSession.WORK)
    base = att.worked_seconds if att else 0
    if att and att.lunch_auto:  # the automatic deduction must not make the live clock jump backwards
        base = att.worked_seconds
    lunch_done = sum(x.seconds for x in sessions if x.kind == AttendanceSession.LUNCH and x.check_out)
    return {
        "date": d, "attendance": att, "sessions": sessions, "cfg": cfg,
        "state": "LUNCH" if on_lunch else "WORKING" if working else ("OUT" if att and att.first_in else "NONE"),
        "checked_in": live is not None, "working": working, "on_lunch": on_lunch,
        "can_lunch": bool(working and not any(x.kind == AttendanceSession.LUNCH for x in sessions)),
        "live_since": live.check_in if live and working else None,
        "live_since_iso": live.check_in.isoformat() if live and working else "",
        "lunch_since_iso": live.check_in.isoformat() if on_lunch else "",
        "lunch_limit_seconds": cfg.lunch_minutes * 60, "lunch_used_seconds": lunch_done,
        "base_seconds": base,
        "stale": bool(live and live.attendance.date < d),
        "on_duty": bool(att and att.on_duty), "duty_note": att.duty_note if att else "", "fence_active": fence_active(cfg),
        "work_mode": effective_work_mode(user, d), "lunch_warn_seconds": cfg.lunch_warn_minutes * 60,
        # the browser keeps sending its position while this is true, so the person is checked out if they walk away from the office
        "geo_watch": bool(working and fence_active(cfg) and not (att and att.on_duty) and effective_work_mode(user, d) != "WFH"),
    }
    # (state["fence_active"] is the office rule; templates also check work_mode before asking the browser for a location)


@transaction.atomic
def apply_regularization(req, actor):
    """An approved 'attendance correction' request: record the employee's stated check-in/out for that day."""
    cfg = HRSettings.load()
    att, _ = Attendance.objects.select_for_update().get_or_create(user=req.user, date=req.from_date)
    att.sessions.all().delete()
    AttendanceSession.objects.create(attendance=att, kind=AttendanceSession.WORK, check_in=_aware(req.from_date, req.start_time), check_out=_aware(req.from_date, req.end_time))
    mins = (_aware(req.from_date, req.start_time) - _aware(req.from_date, shift_for(req.user, cfg)[0])).total_seconds() / 60
    att.is_late, att.late_minutes = mins > cfg.grace_minutes, int(mins) if mins > cfg.grace_minutes else 0
    att.is_manual, att.edited_by, att.edit_reason = False, actor, f"Regularised via request #{req.pk}: {req.reason}"[:255]
    att.save()
    return recompute(att, cfg)


# ---------------------------------------------------------------------------- calendars
def is_working_day(d, cfg, holidays):
    return d.weekday() not in cfg.weekoff_set() and d not in holidays


def working_days_between(start, end, cfg=None, holidays=None):
    cfg = cfg or HRSettings.load()
    if holidays is None:
        holidays = set(Holiday.objects.filter(date__gte=start, date__lte=end).values_list("date", flat=True))
    d, n = start, 0
    while d <= end:
        n += is_working_day(d, cfg, holidays)
        d += timedelta(days=1)
    return n


def month_range(year, month):
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def leave_days_in_range(user_ids, start, end, kinds=(Request.LEAVE,), cfg=None, holidays=None, leave_type=None):
    """{user_id: {date: Decimal}} of approved leave per working day (a day never exceeds 1.0).
    leave_type SICK / CASUAL limits it to ordinary leave of that type (older requests without a type count as casual)."""
    cfg = cfg or HRSettings.load()
    if holidays is None:
        holidays = set(Holiday.objects.filter(date__gte=start, date__lte=end).values_list("date", flat=True))
    out = defaultdict(lambda: defaultdict(Decimal))
    qs = Request.objects.filter(user_id__in=user_ids, status=Request.APPROVED, kind__in=kinds, from_date__lte=end, to_date__gte=start)
    if leave_type == Request.SICK:
        qs = qs.filter(kind=Request.LEAVE, leave_type=Request.SICK)
    elif leave_type == Request.CASUAL:
        qs = qs.filter(kind=Request.LEAVE).exclude(leave_type=Request.SICK)
    for r in qs:
        frac = Decimal("1") if r.day_part == Request.FULL else Decimal("0.5")
        d = max(r.from_date, start)
        while d <= min(r.to_date, end):
            if is_working_day(d, cfg, holidays):
                out[r.user_id][d] = min(out[r.user_id][d] + frac, Decimal("1"))
            d += timedelta(days=1)
    return out


# ---------------------------------------------------------------------------- month grid
CODE_LABELS = {"P": "Present", "HD": "Half day", "SH": "Short hours", "A": "Absent", "L": "Casual leave", "SL": "Sick leave", "CL": "Comp. leave", "HL": "Half-day leave",
               "WK": "Working", "OD": "On duty (approved)", "HOL": "Holiday", "WO": "Week off", "": "-"}


def bulk_month(users, year, month):
    """Attendance sheet for many users with 4 queries. Returns {user_id: {"days": [..], "summary": {..}}}."""
    cfg = HRSettings.load()
    start, end = month_range(year, month)
    t = today()
    holidays = {h.date: h.name for h in Holiday.objects.filter(date__gte=start, date__lte=end)}
    ids = [u.pk for u in users]
    att = defaultdict(dict)
    for a in Attendance.objects.filter(user_id__in=ids, date__gte=start, date__lte=end).prefetch_related("sessions"):
        att[a.user_id][a.date] = a
    lv = leave_days_in_range(ids, start, end, Request.LEAVE_KINDS, cfg, set(holidays))
    lv_comp = leave_days_in_range(ids, start, end, (Request.COMP_LEAVE,), cfg, set(holidays))
    lv_sick = leave_days_in_range(ids, start, end, (Request.LEAVE,), cfg, set(holidays), leave_type=Request.SICK)
    perm = defaultdict(lambda: defaultdict(Decimal))
    for r in Request.objects.filter(user_id__in=ids, status=Request.APPROVED, kind__in=Request.PERMISSION_KINDS, from_date__gte=start, from_date__lte=end):
        perm[r.user_id][r.from_date] += r.hours
    od_days = defaultdict(set)  # approved on-duty request days (working days only)
    for r in OnDutyRequest.objects.filter(user_id__in=ids, status=OnDutyRequest.APPROVED, from_date__lte=end, to_date__gte=start):
        dd = max(r.from_date, start)
        while dd <= min(r.to_date, end):
            if is_working_day(dd, cfg, set(holidays)):
                od_days[r.user_id].add(dd)
            dd += timedelta(days=1)
    result = {}
    for u in users:
        days, summ = [], defaultdict(Decimal)
        for n in range(1, end.day + 1):
            d = date(year, month, n)
            a = att[u.pk].get(d)
            leave_f = lv[u.pk].get(d, Decimal("0"))
            comp_f = lv_comp[u.pk].get(d, Decimal("0"))
            sick_f = lv_sick[u.pk].get(d, Decimal("0"))
            worked = a.worked_seconds if a else 0
            if a and a.status == Attendance.WORKING:
                worked += sum(x.seconds for x in a.sessions.all() if x.check_out is None and x.kind == AttendanceSession.WORK)
            present_f = {Attendance.PRESENT: Decimal("1"), Attendance.HALF_DAY: Decimal("0.5")}.get(a.status if a else "", Decimal("0"))
            if a and a.status == Attendance.WORKING:
                present_f = Decimal("0")
            working = is_working_day(d, cfg, holidays)
            if d in holidays:
                code = "HOL"
            elif d.weekday() in cfg.weekoff_set():
                code = "WO"
            elif leave_f >= 1:
                code = "CL" if comp_f >= 1 else "SL" if sick_f >= 1 else "L"
            elif a and a.status == Attendance.WORKING:
                code = "WK"
            elif d > t:
                code = ""
            elif a and a.status in (Attendance.PRESENT, Attendance.HALF_DAY, Attendance.SHORT):
                code = {Attendance.PRESENT: "P", Attendance.HALF_DAY: "HD", Attendance.SHORT: "SH"}[a.status]
                if leave_f == Decimal("0.5"):
                    code = "HL" if present_f < 1 else "P"
            elif a and a.status == Attendance.ABSENT:
                code = "A"
            elif leave_f == Decimal("0.5"):
                code = "HL"
            elif d in od_days[u.pk] and not a:
                code = "OD"  # approved on-duty with no check-in: working outside, not absent
            elif d == t:
                code = ""  # today, not yet checked in: undecided
            else:
                code = "A"
            absent_f = Decimal("0")
            if working and d <= t and not (d == t and not a) and not (a and a.status == Attendance.WORKING):
                credit = min(Decimal("1"), present_f + leave_f + (Decimal("1") if (d in od_days[u.pk] and not a) else Decimal("0")))
                absent_f = Decimal("1") - credit
            if working and d <= t:
                summ["working_days"] += 1
            summ["present"] += present_f if working else 0
            summ["offday_worked"] += 1 if (not working and worked) else 0
            summ["leave"] += leave_f
            summ["comp_leave"] += comp_f
            summ["sick_leave"] += sick_f
            summ["absent"] += absent_f
            summ["late"] += 1 if (a and a.is_late) else 0
            summ["onduty"] += 1 if (working and d <= t and (code == "OD" or (a and a.on_duty))) else 0
            summ["wfh"] += 1 if (a and a.work_mode == "WFH" and not a.on_duty) else 0
            summ["seconds"] += worked
            summ["permission_hours"] += perm[u.pk].get(d, Decimal("0"))
            days.append({"date": d, "code": code, "label": CODE_LABELS.get(code, ""), "holiday": holidays.get(d, ""), "attendance": a, "worked_seconds": worked,
                         "late": bool(a and a.is_late), "late_minutes": a.late_minutes if a else 0, "permission": perm[u.pk].get(d, Decimal("0")),
                         "weekday": d.weekday(), "is_today": d == t, "worked_on_off_day": bool(a and not working and worked),
                         "auto_closed": bool(a and any(x.auto_closed for x in a.sessions.all())),
                         "lunch_minutes": (a.lunch_seconds // 60) if a else 0, "lunch_auto": bool(a and a.lunch_auto),
                         "lunch_over": max(((a.lunch_seconds // 60) - cfg.lunch_minutes), 0) if (a and not a.lunch_auto) else 0})
        summ["working_days_total"] = working_days_between(start, end, cfg, set(holidays))
        result[u.pk] = {"days": days, "summary": dict(summ)}
    return result


def month_grid(user, year, month):
    return bulk_month([user], year, month)[user.pk]


def fmt_seconds(sec):
    sec = int(sec or 0)
    return f"{sec // 3600}h {sec % 3600 // 60:02d}m"


def parse_month(value):
    """'2026-11' -> (2026, 11); invalid/missing -> current month."""
    t = today()
    try:
        y, m = value.split("-")
        y, m = int(y), int(m)
        if 2000 <= y <= 2100 and 1 <= m <= 12:
            return y, m
    except (AttributeError, ValueError):
        pass
    return t.year, t.month


def shift_month(year, month, delta):
    m = month - 1 + delta
    return year + m // 12, m % 12 + 1


# ---------------------------------------------------------------------------- presence (Active / Away / Busy / Do not disturb)
IDLE_MINUTES = 15
PRESENCE_LABELS = dict(Presence.STATUSES)


def get_presence(user):
    p, _ = Presence.objects.get_or_create(user=user)
    return p


def set_presence(user, status, note=""):
    if status not in PRESENCE_LABELS:
        raise AttendanceError("Unknown status.")
    p = get_presence(user)
    note = (note or "").strip()[:100]
    if p.status != status and note == (p.note or ""):
        note = ""  # status changed but the old note was re-posted unchanged: the note belongs to the old status
    if p.status == status and (p.note or "") == note:  # nothing changed: do not "update" the same status again
        raise AttendanceError(f"Your status is already {PRESENCE_LABELS[status]}. Choose a different status (or change the note) to update it.")
    p.status, p.note, p.updated_at = status, note, timezone.now()
    p.save()
    return p


def effective_presence(presence, state, on_duty=False, now=None):
    """(code, label) shown to colleagues: attendance decides offline / lunch; otherwise the person's own status, with 'Away (idle)' when they went quiet."""
    now = now or timezone.now()
    if state in ("NONE", "OUT"):
        return "OFFLINE", "Not checked in" if state == "NONE" else "Checked out"
    if state == "LUNCH":
        return "AWAY", "On lunch"
    status = presence.status if presence else Presence.ACTIVE
    if status == Presence.ACTIVE and presence and presence.last_seen and (now - presence.last_seen) > timedelta(minutes=IDLE_MINUTES):
        return "AWAY", "Away (idle)"
    label = PRESENCE_LABELS.get(status, status)
    return status, label + (" · On duty" if on_duty else "")


# ---------------------------------------------------------------------------- lunch monitoring (Round 5)
def lunch_status(user, now=None):
    """Live lunch picture for today: used / remaining seconds, level OK | WARN | EXCEEDED and the message to show. Uses the existing LUNCH sessions."""
    now = now or timezone.now()
    cfg = HRSettings.load()
    d = timezone.localdate(now)
    limit, warn = cfg.lunch_minutes * 60, min(cfg.lunch_warn_minutes, cfg.lunch_minutes) * 60
    used, on_lunch, started = 0, False, None
    for x in AttendanceSession.objects.filter(attendance__user=user, attendance__date=d, kind=AttendanceSession.LUNCH):
        end = x.check_out or now
        used += max(int((end - x.check_in).total_seconds()), 0)
        if x.check_out is None:
            on_lunch, started = True, x.check_in
    remaining = max(limit - used, 0)
    level = "EXCEEDED" if used > limit else "WARN" if used >= warn else "OK"
    wm, rm = warn // 60, (limit - warn) // 60
    if level == "EXCEEDED":
        message = f"You have exceeded your {cfg.lunch_minutes}-minute lunch allowance by {(used - limit + 59) // 60} minute(s). Please resume work."
    elif level == "WARN":
        message = f"You have used {used // 60} minutes of your lunch break. Only {remaining // 60} minutes remaining." if used >= warn else ""
    else:
        message = ""
    return {"used_seconds": used, "limit_seconds": limit, "remaining_seconds": remaining, "level": level, "message": message, "on_lunch": on_lunch,
            "started_at": started.isoformat() if started else "", "warn_seconds": warn, "warn_message": f"You have used {wm} minutes of your lunch break. Only {rm} minutes remaining."}


def check_lunch_alerts(user, now=None):
    """Create (once per day) the 45-minute warning / exceeded alert for this user and notify them. Returns the list of alert kinds created."""
    from core.notifications import notify

    st = lunch_status(user, now)
    made = []
    if not st["used_seconds"]:
        return made
    d = timezone.localdate(now or timezone.now())
    wanted = []
    if st["used_seconds"] >= st["warn_seconds"] and st["limit_seconds"] > st["warn_seconds"]:
        wanted.append((LunchAlert.WARN, "Lunch break: " + str((st["limit_seconds"] - st["warn_seconds"]) // 60) + " minutes left", st["warn_message"]))
    if st["level"] == "EXCEEDED":
        wanted.append((LunchAlert.EXCEEDED, "Lunch allowance exceeded", st["message"]))
    for kind, title, msg in wanted:
        try:
            with transaction.atomic():
                LunchAlert.objects.create(user=user, date=d, kind=kind, used_seconds=st["used_seconds"])
        except IntegrityError:
            continue  # already raised today
        recipients = [user] + ([user.reports_to] if kind == LunchAlert.EXCEEDED and user.reports_to_id else [])
        notify([user], title, msg, url="/hr/lunch/", kind="HR")
        if len(recipients) > 1:
            notify(recipients[1:], f"{user} exceeded the lunch allowance", f"{user} has used {st['used_seconds'] // 60} of {st['limit_seconds'] // 60} lunch minutes.", url="/hr/lunch/", kind="HR")
        made.append(kind)
    return made


def run_lunch_alerts(now=None):
    """Scheduler entry: everyone currently on a lunch break."""
    from accounts.models import User

    n = 0
    for u in User.objects.filter(attendance_days__sessions__kind=AttendanceSession.LUNCH, attendance_days__sessions__check_out__isnull=True, is_active=True).distinct():
        n += len(check_lunch_alerts(u, now))
    return n


# ---------------------------------------------------------------------------- availability (Round 5)
AVAILABILITY_LABELS = {"AVAILABLE": "Available", "BUSY": "Busy", "IN_MEETING": "In meeting", "ON_LEAVE": "On leave", "ON_DUTY": "On duty", "WFH": "Available · WFH",
                       "OFFLINE": "Offline", "AWAY": "Away", "DND": "Do not disturb"}


def availability_map(users, now=None):
    """{user_id: {"code","label","note"}} for many people with a handful of queries.

    Priority: approved leave today > in a scheduled meeting right now > person's own Busy / Do-not-disturb / Away > (checked in) On duty > Work from home > Available;
    not checked in (and not on leave) -> Offline.
    """
    now = now or timezone.now()
    d = timezone.localdate(now)
    ids = [u.pk for u in users]
    cfg = HRSettings.load()
    att = {a.user_id: a for a in Attendance.objects.filter(date=d, user_id__in=ids).prefetch_related("sessions")}
    leave = leave_days_in_range(ids, d, d, Request.LEAVE_KINDS, cfg)
    pres = {p.user_id: p for p in Presence.objects.filter(user_id__in=ids)}
    wfh_ids = set(Request.objects.filter(user_id__in=ids, kind=Request.WFH, status=Request.APPROVED, from_date__lte=d, to_date__gte=d).values_list("user_id", flat=True))
    od_ids = set(OnDutyRequest.objects.filter(user_id__in=ids, status=OnDutyRequest.APPROVED, from_date__lte=d, to_date__gte=d).values_list("user_id", flat=True))
    try:
        from meetings.services import users_in_meeting_now

        meeting_ids = users_in_meeting_now(ids, now)
    except Exception:  # meetings app not installed / not migrated yet
        meeting_ids = set()
    out = {}
    for u in users:
        a, p = att.get(u.pk), pres.get(u.pk)
        live = next((x for x in a.sessions.all() if x.check_out is None), None) if a else None
        checked_in = live is not None
        note = p.note if p else ""
        if leave[u.pk].get(d, 0) >= 1:
            code = "ON_LEAVE"
        elif u.pk in meeting_ids:
            code = "IN_MEETING"
        elif checked_in and live.kind == AttendanceSession.LUNCH:
            code, note = "AWAY", ""
        elif p and p.status in (Presence.BUSY, Presence.DND, Presence.IN_MEETING, Presence.AWAY) and checked_in:
            code = {"BUSY": "BUSY", "DND": "DND", "IN_MEETING": "IN_MEETING", "AWAY": "AWAY"}[p.status]
        elif checked_in and (a.on_duty or u.pk in od_ids):
            code = "ON_DUTY"
        elif checked_in and (a.work_mode == "WFH" or u.work_mode == "WFH" or u.pk in wfh_ids):
            code = "WFH"
        elif checked_in:
            idle = bool(p and p.status == Presence.ACTIVE and p.last_seen and (now - p.last_seen) > timedelta(minutes=IDLE_MINUTES))
            code, note = ("AWAY", "") if idle else ("AVAILABLE", note)
        else:
            code = "OFFLINE"
        if code in ("ON_LEAVE", "OFFLINE"):
            note = ""  # a note belongs to a status the person set while working; never show it for leave / offline
        wfh = checked_in and (a.work_mode == "WFH" or u.work_mode == "WFH" or u.pk in wfh_ids)  # working from home today (shown next to ANY status)
        out[u.pk] = {"code": code, "label": AVAILABILITY_LABELS[code], "note": note, "since": a.first_in if a else None, "attendance": a, "wfh": bool(wfh)}
    return out


def notify_overdue_tasks_on_checkin(user):
    """At check-in: tell the person (and whoever they report to) about open tasks that are already past their deadline. Once per day each."""
    from django.urls import reverse

    from core.notifications import notify
    from taskboard.models import Task

    tasks = list(Task.objects.filter(assigned_to=user).filter(Task.overdue_q()).order_by("due_date", "due_time")[:50])
    if not tasks:
        return 0
    n = len(tasks)
    names = ", ".join(t.title for t in tasks[:3]) + (f" and {n - 3} more" if n > 3 else "")
    sent = notify(user, f"You have {n} overdue task{'s' if n != 1 else ''}", f"Please update or finish: {names}.", url=reverse("taskboard:mine"), kind="TASK", once_per_day=True)
    boss = user.reports_to
    if boss and boss.is_active and boss.pk != user.pk:
        sent += notify(boss, f"{user} checked in with {n} overdue task{'s' if n != 1 else ''}", f"Overdue: {names}.", url=reverse("taskboard:team_person", args=[user.pk]), kind="TASK", once_per_day=True)
    return sent