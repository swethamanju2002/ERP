import uuid
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.notifications import notify
from hr import services as hr_services
from hr.models import HRSettings, Holiday
from .models import Meeting, MeetingParticipant


class MeetingError(Exception):
    pass


def can_create(user):
    return user.is_active and user.role in R.MEETING_CREATORS


def can_manage(user, meeting):
    return user.is_active and (meeting.organizer_id == user.pk or user.role in (R.FOUNDER, R.MANAGER))


def visible_meetings(user):
    """Founder / Manager / HR see everything; everyone else sees meetings they organise or are invited to (company-wide meetings invite everyone)."""
    qs = Meeting.objects.select_related("organizer", "team")
    if user.role in R.MEETING_VIEWERS_ALL:
        return qs
    if user.role in R.STAFF:
        return qs.filter(Q(organizer=user) | Q(invites__user=user) | Q(company_wide=True)).distinct()
    return qs.none()


def can_view(user, meeting):
    return visible_meetings(user).filter(pk=meeting.pk).exists()


def resolve_participants(*, users=(), team=None, company_wide=False, organizer=None):
    ids = {u.pk: u for u in users}
    if company_wide:
        for u in User.objects.filter(is_active=True, role__in=R.STAFF):
            ids[u.pk] = u
    elif team is not None:
        for u in User.objects.filter(is_active=True, role__in=R.STAFF, team=team):
            ids[u.pk] = u
    if organizer is not None:
        ids[organizer.pk] = organizer
    return list(ids.values())


def _occurrences(first, repeat, until):
    if repeat == "NONE" or not until:
        return [first]
    out, d, step = [], first, (7 if repeat == "WEEKLY" else 1)
    cfg, hol = HRSettings.load(), set(Holiday.objects.filter(date__gte=first, date__lte=until).values_list("date", flat=True))
    while d <= until and len(out) < 60:
        if repeat == "WEEKLY" or hr_services.is_working_day(d, cfg, hol):
            out.append(d)
        d += timedelta(days=step)
    return out


@transaction.atomic
def create_meeting(organizer, *, participants, repeat="NONE", repeat_until=None, **fields):
    if not can_create(organizer):
        raise MeetingError("You are not allowed to create meetings.")
    series = uuid.uuid4().hex if repeat != "NONE" and repeat_until else ""
    made = []
    for d in _occurrences(fields["date"], repeat, repeat_until):
        m = Meeting(organizer=organizer, series=series, **{**fields, "date": d})
        m.full_clean()
        m.save()
        MeetingParticipant.objects.bulk_create([MeetingParticipant(meeting=m, user=u, response=MeetingParticipant.ACCEPTED if u.pk == organizer.pk else MeetingParticipant.INVITED) for u in participants])
        made.append(m)
    first = made[0]
    log_audit("MEETING_CREATED", actor=organizer, obj=first, new={"title": first.title, "date": str(first.date), "occurrences": len(made)})
    when = f"{first.date:%d %b %Y}, {first.start_time:%I:%M %p}-{first.end_time:%I:%M %p}" + (f" (repeats, {len(made)} sessions)" if len(made) > 1 else "")
    transaction.on_commit(lambda: notify([u for u in participants if u.pk != organizer.pk], f"New meeting: {first.title}", when, url=f"/meetings/{first.pk}/", kind="MEETING", email=True, email_type="MEETING"))
    return made


@transaction.atomic
def update_meeting(meeting, user, *, participants=None, **fields):
    meeting = Meeting.objects.select_for_update().get(pk=meeting.pk)
    if not can_manage(user, meeting):
        raise MeetingError("Only the organiser, the Manager or the Founder can edit this meeting.")
    if meeting.status == Meeting.CANCELLED:
        raise MeetingError("A cancelled meeting cannot be edited.")
    changed = {k for k, v in fields.items() if getattr(meeting, k) != v}
    for k, v in fields.items():
        setattr(meeting, k, v)
    if changed & {"date", "start_time", "end_time"}:
        meeting.reminder_sent_at = None
    meeting.full_clean()
    meeting.save()
    newly = []
    if participants is not None:
        keep = {u.pk for u in participants} | {meeting.organizer_id}
        meeting.invites.exclude(user_id__in=keep).delete()
        have = set(meeting.invites.values_list("user_id", flat=True))
        add = [u for u in participants if u.pk not in have]
        MeetingParticipant.objects.bulk_create([MeetingParticipant(meeting=meeting, user=u) for u in add])
        newly = add
    log_audit("MEETING_UPDATED", actor=user, obj=meeting, new={"changed": sorted(changed)})
    audience = [i.user for i in meeting.invites.select_related("user") if i.user_id != user.pk]
    if changed or newly:
        transaction.on_commit(lambda: notify(audience, f"Meeting updated: {meeting.title}", f"{meeting.date:%d %b %Y}, {meeting.start_time:%I:%M %p}-{meeting.end_time:%I:%M %p}", url=f"/meetings/{meeting.pk}/", kind="MEETING", email=True, email_type="MEETING"))
    return meeting


@transaction.atomic
def cancel_meeting(meeting, user, reason=""):
    meeting = Meeting.objects.select_for_update().get(pk=meeting.pk)
    if not can_manage(user, meeting):
        raise MeetingError("Only the organiser, the Manager or the Founder can cancel this meeting.")
    if meeting.status == Meeting.CANCELLED:
        raise MeetingError("Already cancelled.")
    meeting.status, meeting.cancel_reason = Meeting.CANCELLED, (reason or "")[:250]
    meeting.save(update_fields=["status", "cancel_reason", "updated_at"])
    log_audit("MEETING_CANCELLED", actor=user, obj=meeting, comment=reason)
    audience = [i.user for i in meeting.invites.select_related("user") if i.user_id != user.pk]
    transaction.on_commit(lambda: notify(audience, f"Meeting cancelled: {meeting.title}", f"{meeting.date:%d %b %Y, %I:%M %p}" + (f" · {reason}" if reason else ""), url=f"/meetings/{meeting.pk}/", kind="MEETING", email=True, email_type="MEETING"))
    return meeting


def respond(meeting, user, response):
    inv = MeetingParticipant.objects.filter(meeting=meeting, user=user).first()
    if inv is None or response not in (MeetingParticipant.ACCEPTED, MeetingParticipant.DECLINED):
        raise MeetingError("You are not invited to this meeting.")
    if inv.response == response:  # already answered the same way: nothing to change (the page shows the button disabled)
        return inv
    inv.response = response
    inv.save(update_fields=["response"])
    return inv


@transaction.atomic
def mark_attendance(meeting, user, marks):
    """marks = {user_id: 'PRESENT' | 'ABSENT' | ''}. Organiser / Manager / Founder only, and only once the meeting has started."""
    if not can_manage(user, meeting):
        raise MeetingError("Only the organiser can record attendance.")
    if meeting.status == Meeting.CANCELLED:
        raise MeetingError("This meeting was cancelled.")
    if timezone.now() < meeting.starts_at:
        raise MeetingError("Attendance can be recorded once the meeting has started.")
    n = 0
    for inv in meeting.invites.all():
        val = marks.get(inv.user_id)
        if val is None or val not in ("PRESENT", "ABSENT", ""):
            continue
        if inv.attendance != val:
            inv.attendance, inv.marked_by, inv.marked_at = val, user, timezone.now()
            inv.save(update_fields=["attendance", "marked_by", "marked_at"])
            n += 1
    if n:
        log_audit("MEETING_ATTENDANCE", actor=user, obj=meeting, new={"rows": n})
    return n


def users_in_meeting_now(user_ids, now=None):
    """Ids (from user_ids) who are in a SCHEDULED meeting that is running right now and have not declined it."""
    now = now or timezone.now()
    local = timezone.localtime(now)
    qs = MeetingParticipant.objects.filter(user_id__in=list(user_ids), meeting__status=Meeting.SCHEDULED, meeting__date=local.date(), meeting__start_time__lte=local.time(), meeting__end_time__gte=local.time()).exclude(response=MeetingParticipant.DECLINED)
    return set(qs.values_list("user_id", flat=True))


def send_reminders(now=None):
    """Scheduler entry (every few minutes). Each meeting is reminded once; completed meetings are closed after they end."""
    now = now or timezone.now()
    local = timezone.localtime(now)
    sent = 0
    due = Meeting.objects.filter(status=Meeting.SCHEDULED, reminder_sent_at__isnull=True, date=local.date())
    for m in due:
        if m.starts_at - timedelta(minutes=m.reminder_minutes) <= now < m.ends_at:
            with transaction.atomic():
                if not Meeting.objects.filter(pk=m.pk, reminder_sent_at__isnull=True).update(reminder_sent_at=now):
                    continue
                people = [i.user for i in m.invites.select_related("user").exclude(response=MeetingParticipant.DECLINED)]
                mins = max(int((m.starts_at - now).total_seconds() // 60), 0)
                notify(people, f"Meeting {'starts in ' + str(mins) + ' min' if mins else 'is starting now'}: {m.title}", f"{m.start_time:%I:%M %p}-{m.end_time:%I:%M %p}" + (f" · {m.link}" if m.link else ""),
                       url=f"/meetings/{m.pk}/", kind="MEETING", email=False)
                sent += 1
    for m in Meeting.objects.filter(status=Meeting.SCHEDULED, date__lte=local.date()):
        if m.ends_at < now - timedelta(hours=1):
            Meeting.objects.filter(pk=m.pk, status=Meeting.SCHEDULED).update(status=Meeting.COMPLETED)
    return sent