from django.contrib import messages
from django.shortcuts import redirect

from core import roles as R

ALLOWED_PREFIXES = ("/accounts/password-change/", "/accounts/logout/", "/static/")


class ForcePasswordChangeMiddleware:
    """A user whose password was set by someone else must choose their own password before using the ERP."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and getattr(user, "must_change_password", False) \
                and not request.path.startswith(ALLOWED_PREFIXES):
            messages.info(request, "Please set your own password to continue.")
            return redirect("accounts:password_change")
        return self.get_response(request)


class ActiveRoleMiddleware:
    """People with several roles work in ONE role at a time (chosen in the top bar). For the request, user.role is that active role, so every
    existing role check keeps working; User.save() restores the stored primary role, so it can never be persisted by accident."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and getattr(user, "extra_roles", ""):
            allowed = {user.role, *user.extra_role_list}
            user._primary_role = user.role
            active = request.session.get("active_role")
            if active in allowed:
                user.role = active
        return self.get_response(request)


TEAM_TASKS_PREFIX = "/tasks/team/"


class TaskOnlyMiddleware:
    """Roles in R.NO_TEAM_TASKS (Technical Intern) see only their own tasks: the Team Tasks page redirects to My Tasks."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and user.role in R.NO_TEAM_TASKS and request.path.startswith(TEAM_TASKS_PREFIX):
            return redirect("taskboard:mine")
        return self.get_response(request)