"""One call to tell people something: an in-app notification and (optionally) an email.

    notify(users, "Task overdue", "Fix login page is 2 days late", url="/tasks/5/", kind="TASK", email=True)
"""
from django.db.models import Q
from django.utils import timezone

from .emailing import queue_email, site_url
from .models import Notification


def _unique_active(users):
    seen, out = set(), []
    for u in users or []:
        if u is not None and getattr(u, "pk", None) and u.is_active and u.pk not in seen:
            seen.add(u.pk)
            out.append(u)
    return out


def notify(users, title, message="", *, url="", kind="INFO", email=False, email_type="NOTIFICATION", once_per_day=False, rows=None):
    """Create in-app notifications for each distinct active user. Returns the number created.

    once_per_day: skip a user who already received the same (kind, title) today - used by daily reminder jobs so re-running them is harmless.
    """
    users = _unique_active([users] if hasattr(users, "pk") else list(users or []))
    if once_per_day and users:
        start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        done = set(Notification.objects.filter(user__in=users, kind=kind, title=title, created_at__gte=start).values_list("user_id", flat=True))
        users = [u for u in users if u.pk not in done]
    Notification.objects.bulk_create([Notification(user=u, title=title[:160], message=message[:400], url=url[:300], kind=kind) for u in users])
    if users:
        from . import push

        push.send_to_users(users, title, message, url or "/notifications/")
    if email:
        for u in users:
            if u.email:
                queue_email(to=u.email, subject=title, heading=title, lines=[message] if message else [], rows=rows or [], action_url=site_url(url) if url else "",
                            action_label="Open in ERP" if url else "", email_type=email_type)
    return len(users)


def unread_count(user):
    return Notification.objects.filter(user=user, read_at__isnull=True).count()


def mark_all_read(user):
    return Notification.objects.filter(user=user, read_at__isnull=True).update(read_at=timezone.now())