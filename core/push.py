"""Web Push delivery. Silent no-op until VAPID keys are configured; never raises into the request that created the notification."""
import json
import logging
import os

from django.db import transaction
from django.utils import timezone

from .models import PushSubscription

log = logging.getLogger(__name__)


def public_key():
    return os.getenv("VAPID_PUBLIC_KEY", "").strip()


def private_key():
    return os.getenv("VAPID_PRIVATE_KEY", "").strip().replace("\\n", "\n")


def configured():
    return bool(public_key() and private_key())


def _send_one(sub, payload):
    from pywebpush import WebPushException, webpush

    try:
        webpush(subscription_info={"endpoint": sub.endpoint, "keys": {"p256dh": sub.p256dh, "auth": sub.auth}}, data=payload, vapid_private_key=private_key(),
                vapid_claims={"sub": os.getenv("VAPID_SUBJECT", "mailto:errors2experts.official@gmail.com")}, timeout=5, ttl=24 * 3600)
        PushSubscription.objects.filter(pk=sub.pk).update(last_sent_at=timezone.now())
    except WebPushException as exc:
        code = getattr(getattr(exc, "response", None), "status_code", None)
        if code in (404, 410):  # the phone / browser unsubscribed - forget it
            sub.delete()
        else:
            log.warning("push failed for %s: %s", sub.pk, exc)
    except Exception as exc:  # noqa: BLE001 - delivery problems must never break the action that raised the notification
        log.warning("push error for %s: %s", sub.pk, exc)


def send_to_users(users, title, message="", url="/notifications/"):
    """Push one notification to every registered device of these users (after the surrounding transaction commits)."""
    if not configured():
        return
    ids = [u.pk for u in users]
    if not ids:
        return
    payload = json.dumps({"title": title[:120], "body": message[:200], "url": url if (url or "").startswith("/") else "/notifications/"})

    def go():
        for sub in list(PushSubscription.objects.filter(user_id__in=ids)):
            _send_one(sub, payload)

    transaction.on_commit(go)