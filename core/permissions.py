from functools import wraps

from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from . import roles


def role_required(*allowed, founder_bypass=True):
    """Server-side role gate. Anonymous -> login redirect; wrong role -> 403. The Founder (super admin) passes every gate except student-only pages."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            user = request.user
            if not user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            if not user.is_active or (user.role not in allowed and not (founder_bypass and user.role == roles.FOUNDER)):  # the Founder (super admin) may open every page
                raise PermissionDenied
            return view(request, *args, **kwargs)

        return wrapper

    return decorator


def scope_admissions(user, qs):
    """Organisational scope for admission records. Applied to EVERY admission query."""
    if user.role in (roles.FOUNDER, roles.MANAGER, roles.FINANCE):
        return qs
    if user.role == roles.BDE_HEAD:
        return qs.filter(Q(bde__team__head=user) | Q(bde=user)).distinct()
    if user.role == roles.BDE:
        return qs.filter(bde=user)
    return qs.none()


def scope_users_bde(user, qs):
    """Which BDE user accounts this user may see in performance views."""
    if user.role in (roles.FOUNDER, roles.MANAGER):
        return qs
    if user.role == roles.BDE_HEAD:
        return qs.filter(Q(team__head=user) | Q(pk=user.pk))
    if user.role == roles.BDE:
        return qs.filter(pk=user.pk)
    return qs.none()


def can_view_document(user, doc):
    if not user.is_authenticated or not user.is_active:
        return False
    if doc.kind == "PROFILE_PHOTO":  # a profile picture is shown to every signed-in colleague
        return True
    if user.role in (roles.FOUNDER, roles.MANAGER, roles.FINANCE):
        return True
    if doc.uploaded_by_id == user.id:
        return True
    if user.role == roles.BDE_HEAD and doc.uploaded_by is not None:
        team = doc.uploaded_by.team
        return bool(team and team.head_id == user.id)
    return False