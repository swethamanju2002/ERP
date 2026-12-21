from django.contrib.auth.signals import user_logged_in, user_logged_out, user_login_failed
from django.dispatch import receiver

from .audit import log_audit


@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    log_audit("LOGIN_SUCCESS", actor=user, object_type="User", object_id=user.pk, request=request)


@receiver(user_logged_out)
def on_logout(sender, request, user, **kwargs):
    if user is not None:
        log_audit("LOGOUT", actor=user, object_type="User", object_id=user.pk, request=request)


@receiver(user_login_failed)
def on_login_failed(sender, credentials, request=None, **kwargs):
    # Never log the password; only the attempted username.
    log_audit("LOGIN_FAILED", object_type="User", comment=f"username={str(credentials.get('username', ''))[:100]}", request=request)
