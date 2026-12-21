import time

from django.utils import timezone


class PresenceMiddleware:
    """Remembers when a signed-in person last used the ERP (at most once a minute), so colleagues can see who has gone idle."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not request.path.startswith(("/static/", "/media/")):
            now = time.time()
            if now - request.session.get("seen_ts", 0) > 60:
                from .models import Presence

                Presence.objects.update_or_create(user_id=user.pk, defaults={"last_seen": timezone.now()})
                request.session["seen_ts"] = now
        return self.get_response(request)
