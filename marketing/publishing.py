"""Scheduling and recording publication. Only FULLY APPROVED content may enter the queue (also enforced by PublishingRecord.save / ContentItem.save)."""
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone
from datetime import timedelta

from accounts.models import User
from core.audit import log_audit
from core.notifications import notify
from . import access, workflow
from .models import ApprovalRequired, ContentItem, MarketingActivity, PublishingRecord


class PublishError(Exception):
    pass


def _check_actor(user):
    if not access.can_publish(user):
        raise PermissionDenied("Your role cannot schedule or publish content.")


def _check_content(content):
    if not content.is_fully_approved():
        raise ApprovalRequired("Only fully approved content can be scheduled or published. It needs Manager and Founder approval.")


def _activity(user, verb, text, content):
    MarketingActivity.objects.create(actor=user, verb=verb, text=text[:250], url=f"/marketing/content/{content.pk}/", content=content)


@transaction.atomic
def schedule(content_id, user, when):
    _check_actor(user)
    content = ContentItem.objects.select_for_update().get(pk=content_id)
    _check_content(content)
    if content.status not in (ContentItem.APPROVED, ContentItem.FAILED):
        raise PublishError("Only approved content can be scheduled (it may already be scheduled or published).")
    if when < timezone.now() - timedelta(minutes=5):
        raise PublishError("Choose a time in the future.")
    rec = PublishingRecord.objects.create(content=content, platform=content.platform, scheduled_for=when, created_by=user)
    content.status = ContentItem.SCHEDULED
    content.save()
    log_audit("MARKETING_SCHEDULED", actor=user, obj=content, new={"for": when.isoformat()})
    _activity(user, "SCHEDULED", f"{user} scheduled '{content}' for {timezone.localtime(when):%d %b %I:%M %p}", content)
    notify([content.created_by, content.assigned_to], f"Publishing scheduled: {content}", f"{content.get_platform_display()} on {timezone.localtime(when):%d %b %Y %I:%M %p}.", url=f"/marketing/content/{content.pk}/", kind="MARKETING")
    return rec


@transaction.atomic
def reschedule(record_id, user, when):
    _check_actor(user)
    rec = PublishingRecord.objects.select_for_update().select_related("content").get(pk=record_id)
    _check_content(rec.content)
    if rec.status not in (PublishingRecord.SCHEDULED, PublishingRecord.FAILED):
        raise PublishError("Only scheduled or failed items can be rescheduled.")
    if when < timezone.now() - timedelta(minutes=5):
        raise PublishError("Choose a time in the future.")
    rec.scheduled_for, rec.status, rec.failure_reason = when, PublishingRecord.SCHEDULED, ""
    rec.save()
    rec.content.status = ContentItem.SCHEDULED
    rec.content.save()
    log_audit("MARKETING_RESCHEDULED", actor=user, obj=rec.content, new={"for": when.isoformat()})
    _activity(user, "SCHEDULED", f"{user} rescheduled '{rec.content}' to {timezone.localtime(when):%d %b %I:%M %p}", rec.content)
    return rec


@transaction.atomic
def mark_published(record_id, user, url="", proof=None):
    """Manual publication: a published URL or a proof upload is mandatory."""
    _check_actor(user)
    rec = PublishingRecord.objects.select_for_update().select_related("content").get(pk=record_id)
    _check_content(rec.content)
    if rec.status not in (PublishingRecord.SCHEDULED, PublishingRecord.FAILED):
        raise PublishError("This item is not waiting to be published.")
    url = (url or "").strip()
    if not url and proof is None:
        raise PublishError("Enter the published URL or upload proof (e.g. a screenshot) - publication cannot be recorded without it.")
    now = timezone.now()
    rec.status, rec.published_url, rec.proof, rec.published_at, rec.published_by, rec.method, rec.failure_reason = PublishingRecord.PUBLISHED, url, proof, now, user, PublishingRecord.MANUAL, ""
    rec.save()
    c = rec.content
    c.status, c.published_url, c.published_at = ContentItem.PUBLISHED, url, now
    c.save()
    log_audit("MARKETING_PUBLISHED", actor=user, obj=c, new={"url": url, "method": "MANUAL"})
    _activity(user, "PUBLISHED", f"{user} recorded '{c}' as published on {c.get_platform_display()}", c)
    notify([c.created_by, c.assigned_to] + list(User.objects.filter(role__in=("MANAGER", "FOUNDER"), is_active=True)), f"Published: {c}", f"{c.get_platform_display()} - recorded by {user} (manual).",
           url=f"/marketing/content/{c.pk}/", kind="MARKETING")
    return rec


@transaction.atomic
def mark_failed(record_id, user, reason):
    _check_actor(user)
    reason = (reason or "").strip()
    if not reason:
        raise PublishError("Say why publishing failed.")
    rec = PublishingRecord.objects.select_for_update().select_related("content").get(pk=record_id)
    _check_content(rec.content)
    if rec.status != PublishingRecord.SCHEDULED:
        raise PublishError("Only scheduled items can be marked as failed.")
    rec.status, rec.failure_reason = PublishingRecord.FAILED, reason[:300]
    rec.save()
    rec.content.status = ContentItem.FAILED
    rec.content.save()
    log_audit("MARKETING_PUBLISH_FAILED", actor=user, obj=rec.content, comment=reason)
    _activity(user, "FAILED", f"Publishing of '{rec.content}' failed: {reason}", rec.content)
    notify([rec.content.created_by, rec.content.assigned_to], f"Publishing failed: {rec.content}", reason, url=f"/marketing/content/{rec.content.pk}/", kind="MARKETING")
    return rec


@transaction.atomic
def cancel(record_id, user):
    _check_actor(user)
    rec = PublishingRecord.objects.select_for_update().select_related("content").get(pk=record_id)
    if rec.status not in (PublishingRecord.SCHEDULED, PublishingRecord.FAILED):
        raise PublishError("Only scheduled or failed items can be cancelled.")
    rec.status = PublishingRecord.CANCELLED
    rec.save()
    if rec.content.status in (ContentItem.SCHEDULED, ContentItem.FAILED) and not rec.content.publishing.filter(status=PublishingRecord.SCHEDULED).exists():
        rec.content.status = ContentItem.APPROVED
        rec.content.save()
    log_audit("MARKETING_SCHEDULE_CANCELLED", actor=user, obj=rec.content)
    return rec