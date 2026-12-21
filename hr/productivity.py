"""Daily productivity sheet: who receives it (To / CC) and the e-mail, laid out like the sheet staff used to type by hand."""
from html import escape

from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.emailing import queue_email
from core.notifications import notify

# Roles whose "department lead" should be copied (a Developer's lead is the Technical Lead, and so on).
DEPARTMENT_LEAD_OF = {
    R.TECH_TEAM_LEAD: (R.TECH_LEAD,), R.DEVELOPER: (R.TECH_LEAD,), R.INTERN: (R.TECH_LEAD,), R.TECH_INTERN: (R.TECH_LEAD,),
    R.TESTER: (R.TEST_LEAD,), R.TRAINER: (R.TRAINER_LEAD,),
}


def _lines(text):
    return [ln.strip(" -•\t") for ln in (text or "").splitlines() if ln.strip(" -•\t")]


def _active(**kw):
    return User.objects.filter(is_active=True, **kw).exclude(email="")


def recipients(user):
    """(to, cc) as lists of Users.
    Lead roles: To = reporting person; CC = Founder, Manager, HR.
    Everyone else: To = reporting person; CC = Founder, Manager, HR and the department lead (team head / e.g. Technical Lead).
    Nobody is listed twice and the sender is never a recipient."""
    top = list(_active(role__in=(R.FOUNDER, R.MANAGER, R.HR)).order_by("role", "first_name"))
    cc_extra = []
    if user.role not in R.TEAM_LEAD_ROLES:
        heads = list(_active(role__in=DEPARTMENT_LEAD_OF.get(user.role, ())))
        if user.team_id and user.team.head_id:
            heads.append(user.team.head)
        cc_extra = [h for h in heads if h.is_active and h.email]
    boss = user.reports_to if user.reports_to_id and user.reports_to.is_active and user.reports_to.email else None
    if boss:
        to, rest = [boss], top + cc_extra
    else:  # nobody to report to: the Founder (or else the Manager / HR) receives it directly
        founder = [u for u in top if u.role == R.FOUNDER] or top[:1]
        to, rest = founder, [u for u in top if u not in founder] + cc_extra
    seen = {user.pk} | {u.pk for u in to}
    cc = []
    for u in rest:
        if u.pk not in seen:
            seen.add(u.pk)
            cc.append(u)
    return [u for u in to if u.pk != user.pk], cc


def _hours(h):
    h = float(h)
    txt = f"{h:g}"
    return f"{txt} {'Hour' if h == 1 else 'Hours'}"


def _greeting(now):
    hour = timezone.localtime(now).hour
    return "Good Morning" if hour < 12 else ("Good Afternoon" if hour < 17 else "Good Evening")


def build_mail(report, now=None):
    """(subject, plain text, html) exactly in the sheet layout."""
    now = now or timezone.now()
    u = report.user
    name = u.get_full_name() or u.username
    sign = u.designation or u.get_role_display()
    date_txt = f"{report.date:%b} {report.date.day}, {report.date.year}"
    sections = [("Tasks Planned", report.tasks_planned), ("Tasks Completed", report.tasks_completed), ("Blockers", report.blockers or "None")]
    hours = _hours(report.hours_worked)
    plain = [f"{_greeting(now)} Sir,", "", f"Name: {name}", f"Date: {date_txt}", ""]
    html = [f"<p>{_greeting(now)} Sir,</p>", f"<p><b>Name:</b> {escape(name)}<br><b>Date:</b> {date_txt}</p>"]
    for title, text in sections:
        items = _lines(text) or ["None"]
        plain += [f"{title}:"] + [f"  - {i}" for i in items] + [""]
        html.append(f"<p><b>{title}:</b></p><ul>" + "".join(f"<li>{escape(i)}</li>" for i in items) + "</ul>")
    plain += [f"Hours Worked: {hours}", "", "Tomorrow's Plan:"]
    html.append(f"<p><b>Hours Worked:</b> {hours}</p>")
    items = _lines(report.tomorrow_plan) or ["None"]
    plain += [f"  - {i}" for i in items] + ["", "Regards,", name, sign]
    html.append("<p><b>Tomorrow's Plan:</b></p><ul>" + "".join(f"<li>{escape(i)}</li>" for i in items) + "</ul>")
    html.append(f"<p>Regards,<br>{escape(name)}<br>{escape(sign)}</p>")
    body_html = '<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#111">' + "".join(html) + "</div>"
    return f"DAILY PRODUCTIVITY SHEET - {name}", "\n".join(plain), body_html


def _domain():
    from django.conf import settings

    return (settings.DEFAULT_FROM_EMAIL.rsplit("@", 1)[-1].strip("> ") or "e2e-erp.local")


def send_report(report):
    """E-mail the sheet (To reporting person, CC the others) and drop an in-app notification for each of them.
    The To people must reply; the CC people may."""
    from email.utils import make_msgid

    to, cc = recipients(report.user)
    if not to:
        return None
    subject, text, html = build_mail(report)
    report.to_ids, report.cc_ids = [u.pk for u in to], [u.pk for u in cc]
    report.message_id = make_msgid(idstring=f"daily-{report.pk}", domain=_domain())
    report.save(update_fields=["to_ids", "cc_ids", "message_id"])
    headers = {"Message-ID": report.message_id}
    if report.user.email:
        headers["Reply-To"] = report.user.email  # a reply typed in a mail client goes to the sender
    entry = queue_email(to=to[0].email, cc=[u.email for u in to[1:] + cc], subject=subject, heading=subject, body_text=text, body_html=html, headers=headers,
                        email_type="DAILY_REPORT", related_type="ProductivityReport", related_id=report.pk, related_label=str(report.user)[:100])
    url = f"/hr/daily/{report.pk}/"
    title = f"Daily report from {report.user} - {report.date:%d %b}"
    notify(to, title, "Please reply to this report.", url=url, kind="INFO")
    notify(cc, title, "You are in CC - reply if you want to.", url=url, kind="INFO")
    return entry


def can_reply(report, user):
    return user.pk == report.user_id or user.pk in report.to_ids or user.pk in report.cc_ids


def send_reply(reply):
    """Real e-mail for a reply written on the website: threaded under the original sheet, quoting it like a mail client does."""
    from email.utils import make_msgid

    report, who = reply.report.ensure_recipients(), reply.user
    ids = {report.user_id, *report.to_ids, *report.cc_ids} - {who.pk}
    people = list(User.objects.filter(pk__in=ids, is_active=True).exclude(email=""))
    if not people:
        return None
    # the reporter (and the To people) are the main recipients, everyone else on the thread is copied
    main_ids = {report.user_id, *report.to_ids}
    to = [u for u in people if u.pk in main_ids] or people
    cc = [u for u in people if u not in to]
    _, orig_text, orig_html = build_mail(report)
    name = who.get_full_name() or who.username
    stamp = timezone.localtime(report.created_at)
    head = f"On {stamp:%b} {stamp.day}, {stamp.year}, {report.user.get_full_name() or report.user.username} wrote:"
    text = reply.message + "\n\n" + head + "\n" + "\n".join("> " + ln for ln in orig_text.splitlines()) + f"\n\nRegards,\n{name}"
    body = "".join(f"<p>{escape(p)}</p>" for p in reply.message.split("\n\n")).replace("\n", "<br>")
    html = ('<div style="font-family:Arial,Helvetica,sans-serif;font-size:14px;color:#111">' + body + f"<p>Regards,<br>{escape(name)}</p>"
            f'<p style="color:#555">{escape(head)}</p><blockquote style="margin:0 0 0 8px;padding-left:12px;border-left:3px solid #ccc;color:#444">{orig_html}</blockquote></div>')
    headers = {"Message-ID": make_msgid(idstring=f"daily-{report.pk}-r{reply.pk}", domain=_domain())}
    if report.message_id:
        headers["In-Reply-To"] = headers["References"] = report.message_id
    if who.email:
        headers["Reply-To"] = who.email
    entry = queue_email(to=to[0].email, cc=[u.email for u in to[1:] + cc], subject=f"Re: DAILY PRODUCTIVITY SHEET - {report.user.get_full_name() or report.user.username}",
                        heading="Reply", body_text=text, body_html=html, headers=headers, email_type="DAILY_REPORT_REPLY", related_type="ProductivityReport",
                        related_id=report.pk, related_label=str(report.user)[:100])
    notify(people, f"{name} replied to the daily report of {report.user} ({report.date:%d %b})", reply.message[:200], url=f"/hr/daily/{report.pk}/", kind="INFO")
    return entry