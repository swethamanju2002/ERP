from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView, PasswordChangeView
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.conf import settings

from core import roles as R
from core.audit import log_audit, record_approval
from core.emailing import queue_email, site_url, user_emails
from core.permissions import role_required
from core.utils import get_client_ip
from core.viewkit import action, cell, form_page, render_table

from .forms import LoggedPasswordResetForm, LoginForm, ProfileForm, TeamForm, UserCreateForm, UserEditForm
from .models import Team, User


class RateLimitedLoginView(LoginView):
    """Blocks brute force: after N failures per (IP, username) the account/IP pair is locked for a while."""

    form_class = LoginForm
    template_name = "registration/login.html"
    redirect_authenticated_user = True

    def _key(self, request):
        return f"login-fail:{get_client_ip(request)}:{(request.POST.get('username') or '').strip().lower()[:80]}"

    def post(self, request, *args, **kwargs):
        key = self._key(request)
        if cache.get(key, 0) >= settings.LOGIN_MAX_ATTEMPTS:
            log_audit("LOGIN_BLOCKED", request=request, comment=f"username={request.POST.get('username', '')[:80]}")
            form = self.get_form()
            form.add_error(None, "Too many failed attempts. Please wait 15 minutes and try again.")
            return self.render_to_response(self.get_context_data(form=form), status=429)
        return super().post(request, *args, **kwargs)

    def form_invalid(self, form):
        key = self._key(self.request)
        cache.set(key, cache.get(key, 0) + 1, settings.LOGIN_LOCKOUT_SECONDS)
        return super().form_invalid(form)

    def form_valid(self, form):
        cache.delete(self._key(self.request))
        return super().form_valid(form)


# ------------------------------------------------------------------ users
def hr_may_edit(editor, target):
    """Founder may edit anyone; HR may edit ordinary, approved staff / student accounts only."""
    if editor.role == R.FOUNDER:
        return True
    return editor.role == R.HR and target.pk != editor.pk and target.role not in R.USER_PROTECTED_FROM_HR and target.approval_status == User.APPROVED


def _editable_target(request, pk):
    user = get_object_or_404(User, pk=pk)
    if not hr_may_edit(request.user, user):
        raise PermissionDenied
    return user


@role_required(*R.USER_CREATORS)
def user_list(request):
    qs = User.objects.select_related("team", "reports_to").order_by("role", "first_name", "username")
    if request.user.role == R.MANAGER:  # a Manager sees only the accounts they created; Founder and HR see everyone
        qs = qs.filter(created_by=request.user)
    founder = request.user.role == R.FOUNDER

    def row(u):
        name = cell(str(u), f"/accounts/users/{u.pk}/") if hr_may_edit(request.user, u) else cell(str(u))
        status = {User.PENDING: ("Awaiting Founder", "FOUNDER_PENDING"), User.REJECTED: ("Rejected", "REJECTED")}.get(
            u.approval_status, ("Active", "ACTIVE") if u.is_active else ("Disabled", "CANCELLED"))
        return [name, cell(u.username), cell(" + ".join(u.role_names())), cell(str(u.reports_to) if u.reports_to else "-"), cell(u.email),
                cell(status[0], badge=status[1]), cell(f"{timezone.localtime(u.last_login):%d %b %Y %I:%M %p}" if u.last_login else "never")]

    acts = [action("New user", "/accounts/users/new/", "btn-primary", "person-plus")]
    if founder:
        acts.append(action("Pending approvals", "/accounts/users/pending/", "btn-outline-secondary", "hourglass-split"))
    return render_table(request, title="Users & Roles", columns=["Name", "Username", "Role", "Reports to", "Email", "Status", "Last login"], qs=qs, row=row, actions=acts,
                        subtitle="" if founder or request.user.role == R.HR else "Accounts you create stay inactive until the Founder approves them.")


@role_required(*R.USER_CREATORS)
def next_code(request):
    """Preview of the Employee ID for the Employee / Intern select on the new-user form."""
    from django.http import JsonResponse

    from .models import peek_employee_code

    return JsonResponse({"code": peek_employee_code(intern=request.GET.get("type") == "INTERN")})


@role_required(*R.USER_CREATORS)
def user_create(request):
    initial = {}
    sid = request.GET.get("student")
    if request.method == "GET" and sid and sid.isdigit():  # "Create login" shortcut from a batch page
        from admissions.models import Student

        st = Student.objects.filter(pk=sid, user__isnull=True).first()
        if st:
            parts = st.full_name.split(" ", 1)
            initial = {"role": R.STUDENT, "student": st.pk, "username": st.student_id.lower(), "first_name": parts[0],
                       "last_name": parts[1] if len(parts) > 1 else "", "email": st.email, "phone": st.mobile}
    form = UserCreateForm(request.POST or None, creator=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        log_audit("USER_CREATED", request=request, obj=user, new={"username": user.username, "role": user.role, "approval": user.approval_status})
        if user.approval_status == User.PENDING:
            record_approval("user", user, request.user, request.user.role, "SUBMIT", "", User.PENDING, label=f"{user.username} ({user.get_role_display()})")
            for addr in user_emails(R.FOUNDER):
                queue_email(to=addr, subject=f"Approval needed: new account '{user.username}'", heading="A new user account needs your approval",
                            lines=[f"{request.user} ({request.user.get_role_display()}) created the account '{user.username}' with the role {user.get_role_display()}.",
                                   "The account cannot log in until you approve it."],
                            action_url=site_url("/accounts/users/pending/"), action_label="Review pending accounts", email_type="USER_APPROVAL")
            messages.success(request, f"{user.username} was created and sent to the Founder for approval. It cannot log in until approved.")
        else:
            messages.success(request, f"User {user.username} created with role {user.get_role_display()}.")
        return redirect("accounts:user_list")
    note = (f"As {request.user.get_role_display()}, every account you create needs the Founder's approval before it can log in."
            if request.user.role in R.USER_CREATORS_NEEDING_APPROVAL else "Users must change the password you set here at their first login.")
    return form_page(request, form, title="New user", submit="Create user", breadcrumbs=[("Users", "/accounts/users/")], cancel_url="/accounts/users/", help_text=note)


@role_required(R.FOUNDER)
def user_pending(request):
    qs = User.objects.filter(approval_status=User.PENDING).select_related("created_by", "reports_to").order_by("date_joined")

    def row(u):
        return [cell(str(u)), cell(u.username), cell(u.get_role_display()), cell(str(u.created_by) if u.created_by else "-"),
                cell(f"{timezone.localtime(u.date_joined):%d %b %Y %I:%M %p}"),
                cell("Approve", f"/accounts/users/{u.pk}/approve/", cls="post"), cell("Reject", f"/accounts/users/{u.pk}/reject/", cls="post")]

    return render_table(request, title="Pending account approvals", subtitle="Accounts created by a Manager. Approving activates the login immediately.",
                        columns=["Name", "Username", "Role", "Created by", "Created", "", ""], qs=qs, row=row, empty="No accounts are waiting for approval.",
                        breadcrumbs=[("Users", "/accounts/users/")])


@role_required(R.FOUNDER)
@require_POST
def user_approve(request, pk):
    user = get_object_or_404(User, pk=pk, approval_status=User.PENDING)
    user.approval_status, user.is_active = User.APPROVED, True
    user.approved_by, user.approved_at = request.user, timezone.now()
    user.save()
    log_audit("USER_APPROVED", request=request, obj=user, new={"username": user.username})
    record_approval("user", user, request.user, "FOUNDER", "APPROVE", User.PENDING, User.APPROVED, label=f"{user.username} ({user.get_role_display()})")
    queue_email(to=user.created_by.email if user.created_by else "", subject=f"Account '{user.username}' approved", heading="Your account request was approved",
                lines=[f"The Founder approved the account '{user.username}'. The user can now log in."], email_type="USER_APPROVAL")
    messages.success(request, f"{user.username} approved - the login is now active.")
    return redirect("accounts:user_pending")


@role_required(R.FOUNDER)
@require_POST
def user_reject(request, pk):
    user = get_object_or_404(User, pk=pk, approval_status=User.PENDING)
    user.approval_status, user.is_active = User.REJECTED, False
    user.approved_by, user.approved_at = request.user, timezone.now()
    user.save()
    if hasattr(user, "student_profile"):  # free the student record so another login can be created
        user.student_profile.user = None
        user.student_profile.save(update_fields=["user"])
    log_audit("USER_REJECTED", request=request, obj=user, new={"username": user.username})
    record_approval("user", user, request.user, "FOUNDER", "REJECT", User.PENDING, User.REJECTED, label=f"{user.username} ({user.get_role_display()})")
    queue_email(to=user.created_by.email if user.created_by else "", subject=f"Account '{user.username}' rejected", heading="Your account request was rejected",
                lines=[f"The Founder rejected the account '{user.username}'. It stays disabled."], email_type="USER_APPROVAL")
    messages.warning(request, f"{user.username} rejected.")
    return redirect("accounts:user_pending")


@role_required(*R.USER_EDITORS)
def user_edit(request, pk):
    user = _editable_target(request, pk)
    before = {"role": user.role, "is_active": user.is_active, "team": user.team_id, "email": user.email}
    form = UserEditForm(request.POST or None, instance=user, editor=request.user)
    if request.method == "POST" and form.is_valid():
        new_role, active = form.cleaned_data["role"], form.cleaned_data["is_active"]
        if user.pk == request.user.pk and (new_role != R.FOUNDER or not active):
            form.add_error(None, "You cannot remove your own Founder role or deactivate yourself.")
        elif user.role == R.FOUNDER and (new_role != R.FOUNDER or not active) and User.objects.filter(role=R.FOUNDER, is_active=True).exclude(pk=user.pk).count() == 0:
            form.add_error(None, "At least one active Founder account must remain.")
        else:
            form.save()
            if user.is_active and user.approval_status != User.APPROVED:  # the Founder activated it directly
                user.approval_status, user.approved_by, user.approved_at = User.APPROVED, request.user, timezone.now()
                user.save(update_fields=["approval_status", "approved_by", "approved_at"])
            after = {"role": user.role, "is_active": user.is_active, "team": user.team_id, "email": user.email}
            if before["role"] != after["role"]:
                log_audit("ROLE_CHANGED", request=request, obj=user, previous={"role": before["role"]}, new={"role": after["role"]})
            if before["is_active"] != after["is_active"]:
                log_audit("USER_ACTIVATED" if after["is_active"] else "USER_DEACTIVATED", request=request, obj=user)
            log_audit("USER_UPDATED", request=request, obj=user, previous=before, new=after)
            messages.success(request, "User updated.")
            return redirect("accounts:user_list")
    return form_page(request, form, title=f"Edit {user}", breadcrumbs=[("Users", "/accounts/users/")], cancel_url="/accounts/users/",
                     template="accounts/user_edit.html", extra={"target_user": user, "can_delete": request.user.role == R.FOUNDER})


@role_required(*R.USER_EDITORS)
@require_POST
def user_reset_password(request, pk):
    user = _editable_target(request, pk)
    form = LoggedPasswordResetForm({"email": user.email})
    if user.email and form.is_valid():
        form.save(request=request)
        log_audit("PASSWORD_RESET_SENT", request=request, obj=user)
        messages.success(request, f"A password reset link was emailed to {user.email}.")
    else:
        messages.error(request, "This user has no valid email address.")
    return redirect("accounts:user_edit", pk=pk)


# ------------------------------------------------------------------ teams
@role_required(R.FOUNDER)
def team_list(request):
    qs = Team.objects.select_related("head")
    return render_table(request, title="BDE Teams", columns=["Team", "Head", "Members", "Active"], qs=qs,
                        row=lambda t: [cell(t.name, f"/accounts/teams/{t.pk}/"), cell(str(t.head) if t.head else "-"), cell(t.members.count()),
                                       cell("Active" if t.is_active else "Inactive", badge="ACTIVE" if t.is_active else "CANCELLED")],
                        actions=[action("New team", "/accounts/teams/new/", "btn-primary", "plus-circle")],
                        subtitle="Assign BDEs to a team from Users & Roles.")


@role_required(R.FOUNDER)
def team_form(request, pk=None):
    team = get_object_or_404(Team, pk=pk) if pk else None
    form = TeamForm(request.POST or None, instance=team)
    if request.method == "POST" and form.is_valid():
        t = form.save()
        log_audit("TEAM_SAVED", request=request, obj=t, new={"name": t.name, "head": t.head_id})
        if t.head and t.head.team_id != t.pk:
            t.head.team = t
            t.head.save(update_fields=["team"])
        messages.success(request, "Team saved.")
        return redirect("accounts:team_list")
    return form_page(request, form, title="Edit team" if team else "New team", breadcrumbs=[("Teams", "/accounts/teams/")], cancel_url="/accounts/teams/")


# ---------------------------------------------------------------- profile
@login_required
def profile(request):
    """My profile: every detail the ERP holds about me, plus the (unchanged) editable fields."""
    user = request.user
    form = ProfileForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_audit("PROFILE_UPDATED", request=request, obj=user)
        messages.success(request, "Profile updated.")
        return redirect("accounts:profile")
    from core.utils import month_bounds, today

    stats = {"active_tasks": 0, "done_tasks": 0, "team_size": 0}
    try:
        from hr import scope
        from taskboard.models import Task

        mine = Task.objects.filter(assigned_to=user)
        stats["active_tasks"] = mine.filter(status__in=Task.WORKING).count()
        stats["done_tasks"] = mine.filter(status=Task.DONE).count()
        stats["team_size"] = len(scope.subordinate_ids(user))
    except Exception:  # the profile must open even if one of the figures cannot be worked out
        pass
    joined = user.joining_date
    tenure = ""
    if joined and joined <= today():
        months = (today().year - joined.year) * 12 + today().month - joined.month - (1 if today().day < joined.day else 0)
        tenure = f"{months // 12} yr {months % 12} mo" if months >= 12 else f"{max(months, 0)} mo"
    extra = [dict(R.CHOICES).get(r, r) for r in user.extra_role_list]
    perm = None
    try:
        from django.db.models import Sum

        from hr.models import HRSettings, Request

        ms, me = month_bounds(today())
        used = Request.objects.filter(user=user, kind=Request.PERMISSION, status__in=(Request.PENDING, Request.APPROVED), from_date__gte=ms, from_date__lte=me).aggregate(t=Sum("hours"))["t"] or 0
        limit = HRSettings.load().monthly_permission_hours
        perm = f"{used:g} h of {limit:g} h" if limit else f"{used:g} h (no limit set)"
    except Exception:
        pass
    return render(request, "accounts/profile.html", {"permission_used": perm, "form": form, "title": "My profile", "stats": stats, "tenure": tenure, "extra_roles": extra, "editing": bool(form.errors),
                                                     "initials": ((user.first_name[:1] + user.last_name[:1]) or user.username[:2]).upper(),
                                                     "direct_reports": user.direct_reports.filter(is_active=True).count()})


@login_required
@require_POST
def profile_photo(request):
    """Camera button on the profile: upload / replace my picture (PNG or JPEG)."""
    from django.core.exceptions import ValidationError

    from core.documents import save_document, validate_upload
    from core.models import UploadedDocument

    f = request.FILES.get("photo")
    if not f:
        messages.error(request, "Choose a picture first.")
        return redirect("accounts:profile")
    try:
        mime, _ = validate_upload(f)
        if not mime.startswith("image/"):
            raise ValidationError("Please choose a PNG or JPEG picture.")
        doc = save_document(f, UploadedDocument.PROFILE_PHOTO, request.user)
    except ValidationError as exc:
        messages.error(request, " ".join(exc.messages))
        return redirect("accounts:profile")
    request.user.photo = doc
    request.user.save(update_fields=["photo"])
    log_audit("PROFILE_PHOTO_CHANGED", request=request, obj=request.user)
    messages.success(request, "Profile picture updated.")
    return redirect("accounts:profile")


class ChangePasswordView(PasswordChangeView):
    template_name = "partials/form_page.html"
    success_url = reverse_lazy("core:home")

    def get_context_data(self, **kw):
        ctx = super().get_context_data(**kw)
        ctx.update({"title": "Change password", "submit": "Change password", "cancel_url": "/"})
        return ctx

    def form_valid(self, form):
        form.user.must_change_password = False
        log_audit("PASSWORD_CHANGED", request=self.request, obj=self.request.user)
        messages.success(self.request, "Password changed.")
        return super().form_valid(form)


# ------------------------------------------------------------------ dual roles + deleting users
@login_required
@require_POST
def switch_role(request):
    """Choose which of your roles you are working in right now (only roles your account holds)."""
    want = request.POST.get("role")
    if want in request.user.role_set:
        request.session["active_role"] = want
        messages.success(request, f"You are now working as {dict(R.CHOICES)[want]}.")
    else:
        messages.error(request, "You do not hold that role.")
    return redirect("core:home")


@role_required(R.FOUNDER)
@require_POST
def user_delete(request, pk):
    """Permanently delete a user. Refused for yourself, the last Founder, and anyone with records (disable them instead)."""
    u = get_object_or_404(User, pk=pk)
    if u.pk == request.user.pk:
        messages.error(request, "You cannot delete your own account.")
    elif u.role == R.FOUNDER and User.objects.filter(role=R.FOUNDER, is_active=True).exclude(pk=u.pk).count() == 0:
        messages.error(request, "At least one active Founder must remain.")
    else:
        name = f"{u} ({u.username})"
        try:
            with transaction.atomic():
                log_audit("USER_DELETED", request=request, obj=u, previous={"username": u.username, "role": u.role})
                u.delete()
            messages.success(request, f"{name} was deleted.")
        except (ProtectedError, Exception) as exc:  # noqa: BLE001 - any database refusal means the user owns records
            messages.error(request, f"{name} has records (tasks, admissions, payslips, approvals...) and cannot be deleted. Disable the account instead (untick Active).")
            return redirect("accounts:user_edit", pk=pk)
    return redirect("accounts:user_list")