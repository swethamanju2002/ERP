import calendar
from datetime import date, datetime, timedelta

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import roles as R
from core.permissions import role_required
from core.utils import today
from core.viewkit import form_page
from . import services as svc
from .forms import MeetingForm
from .models import Meeting, MeetingParticipant

staff_only = role_required(*R.STAFF)
creators = role_required(*R.MEETING_CREATORS)


@staff_only
def calendar_view(request):
    view = request.GET.get("view") or "calendar"
    qs = svc.visible_meetings(request.user)
    t, now = today(), timezone.localtime()
    mtype, q, mine = request.GET.get("type") or "", (request.GET.get("q") or "").strip(), request.GET.get("mine") == "1"
    if mtype in dict(Meeting.TYPES):
        qs = qs.filter(meeting_type=mtype)
    if q:
        qs = qs.filter(Q(title__icontains=q) | Q(description__icontains=q))
    if mine:
        qs = qs.filter(Q(organizer=request.user) | Q(invites__user=request.user)).distinct()
    ctx = {"title": "Meeting calendar", "tabs_all": [("calendar", "Calendar"), ("today", "Today"), ("upcoming", "Upcoming"), ("past", "Past")], "view": view, "types": Meeting.TYPES, "mtype": mtype, "q": q, "mine": mine, "can_create": svc.can_create(request.user), "today": t}
    if view == "calendar":
        try:
            y, m = [int(x) for x in (request.GET.get("month") or f"{t.year}-{t.month}").split("-")]
            first = date(y, m, 1)
        except (ValueError, TypeError):
            first = t.replace(day=1)
        last = first.replace(day=calendar.monthrange(first.year, first.month)[1])
        by_day = {}
        for mt in qs.filter(date__gte=first, date__lte=last).exclude(status=Meeting.CANCELLED).order_by("start_time"):
            by_day.setdefault(mt.date, []).append(mt)
        weeks = [[{"date": d, "in_month": d.month == first.month, "meetings": by_day.get(d, []), "is_today": d == t} for d in week] for week in calendar.Calendar(0).monthdatescalendar(first.year, first.month)]
        prev_m, next_m = (first - timedelta(days=1)).replace(day=1), (last + timedelta(days=1))
        ctx.update({"weeks": weeks, "label": f"{calendar.month_name[first.month]} {first.year}", "prev": f"{prev_m.year}-{prev_m.month}", "next": f"{next_m.year}-{next_m.month}"})
        return render(request, "meetings/calendar.html", ctx)
    if view == "today":
        qs = qs.filter(date=t).order_by("start_time")
    elif view == "past":
        qs = qs.filter(Q(date__lt=t) | Q(date=t, end_time__lt=now.time())).order_by("-date", "-start_time")
    else:
        view = "upcoming"
        qs = qs.exclude(status=Meeting.CANCELLED).filter(Q(date__gt=t) | Q(date=t, end_time__gte=now.time())).order_by("date", "start_time")
    ctx["view"] = view
    ctx["page_obj"] = Paginator(qs, 20).get_page(request.GET.get("page"))
    return render(request, "meetings/list.html", ctx)


def _meeting_or_404(request, pk):
    m = get_object_or_404(Meeting.objects.select_related("organizer", "team"), pk=pk)
    if not svc.can_view(request.user, m):
        raise PermissionDenied
    return m


@staff_only
def detail(request, pk):
    m = _meeting_or_404(request, pk)
    invites = list(m.invites.select_related("user").order_by("user__first_name", "user__username"))
    mine = next((i for i in invites if i.user_id == request.user.pk), None)
    return render(request, "meetings/detail.html", {"m": m, "invites": invites, "mine": mine, "can_manage": svc.can_manage(request.user, m), "started": timezone.now() >= m.starts_at, "title": m.title,
                                                   "breadcrumbs": [("Meetings", "/meetings/")]})


def _fields(d):
    return {k: d[k] for k in ("title", "meeting_type", "description", "date", "start_time", "end_time", "team", "company_wide", "link", "reminder_minutes")}


@creators
def create(request):
    form = MeetingForm(request.POST or None, initial={"date": today(), "reminder_minutes": 15})
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        people = svc.resolve_participants(users=d["participants_pick"], team=d["team"], company_wide=d["company_wide"], organizer=request.user)
        try:
            made = svc.create_meeting(request.user, participants=people, repeat=d.get("repeat") or "NONE", repeat_until=d.get("repeat_until"), **_fields(d))
        except (svc.MeetingError, forms.ValidationError) as e:
            form.add_error(None, e.messages if hasattr(e, "messages") else str(e))
        else:
            messages.success(request, f"Meeting created ({len(made)} session{'s' if len(made) > 1 else ''}). Participants have been notified.")
            return redirect("meetings:detail", pk=made[0].pk)
    return form_page(request, form, title="New meeting", submit="Create meeting", breadcrumbs=[("Meetings", "/meetings/")], cancel_url="/meetings/",
                     help_text="One shared calendar for the whole organisation. Only invited people (and Founder / Manager / HR) see the meeting; company-wide meetings are visible to all staff.")


@staff_only
def edit(request, pk):
    m = _meeting_or_404(request, pk)
    if not svc.can_manage(request.user, m):
        raise PermissionDenied
    form = MeetingForm(request.POST or None, instance=m, editing=True)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        people = svc.resolve_participants(users=d["participants_pick"], team=d["team"], company_wide=d["company_wide"], organizer=m.organizer)
        try:
            svc.update_meeting(m, request.user, participants=people, **_fields(d))
        except (svc.MeetingError, forms.ValidationError) as e:
            form.add_error(None, e.messages if hasattr(e, "messages") else str(e))
        else:
            messages.success(request, "Meeting updated. Participants have been notified.")
            return redirect("meetings:detail", pk=m.pk)
    return form_page(request, form, title="Edit meeting", submit="Save changes", breadcrumbs=[("Meetings", "/meetings/"), (m.title, f"/meetings/{m.pk}/")], cancel_url=f"/meetings/{m.pk}/")


@staff_only
@require_POST
def cancel(request, pk):
    m = _meeting_or_404(request, pk)
    try:
        svc.cancel_meeting(m, request.user, request.POST.get("reason", ""))
        messages.success(request, "Meeting cancelled. Participants have been notified.")
    except svc.MeetingError as e:
        messages.error(request, str(e))
    return redirect("meetings:detail", pk=pk)


@staff_only
@require_POST
def respond(request, pk):
    m = _meeting_or_404(request, pk)
    try:
        accepted = request.POST.get("response") == "accept"
        svc.respond(m, request.user, MeetingParticipant.ACCEPTED if accepted else MeetingParticipant.DECLINED)
        messages.success(request, "You accepted this meeting." if accepted else "You declined this meeting.")
    except svc.MeetingError as e:
        messages.error(request, str(e))
    return redirect("meetings:detail", pk=pk)


@staff_only
@require_POST
def attendance(request, pk):
    m = _meeting_or_404(request, pk)
    marks = {}
    for k, v in request.POST.items():
        if k.startswith("att_") and k[4:].isdigit():
            marks[int(k[4:])] = v
    try:
        n = svc.mark_attendance(m, request.user, marks)
        messages.success(request, f"Attendance saved ({n} change{'s' if n != 1 else ''}).")
    except svc.MeetingError as e:
        messages.error(request, str(e))
    return redirect("meetings:detail", pk=pk)