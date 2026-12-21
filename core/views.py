from django.utils.http import url_has_allowed_host_and_scheme
import mimetypes

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from . import dashboards, roles as R
from .audit import log_audit
from .emailing import queue_email, site_url
from .forms import EmailConfigForm, OrganizationForm, PaymentTaxForm, SystemSettingsForm
from .models import AuditLog, ChangeRequest, EmailLog, Notification, OrganizationSettings, UploadedDocument
from .notifications import mark_all_read
from .permissions import can_view_document, role_required
from .viewkit import FilterForm, action, cell, form_page, render_table


@login_required
def home(request):
    from . import business as B

    if B.current(request) == B.SERVICES:
        from admissions.client_dashboard import services_context

        ctx = services_context(request)
        template = ctx.pop("template")
        ctx["title"] = "Dashboard"
        return render(request, template, ctx)
    ctx = dashboards.DISPATCH[request.user.role](request)
    template = ctx.pop("template")
    ctx["title"] = "Dashboard"
    return render(request, template, ctx)


@login_required
@require_POST
def switch_business(request):
    from . import business as B

    choice = request.POST.get("business")
    if choice in (B.TRAINING, B.SERVICES) and request.user.role in B.SWITCH_ROLES:
        request.session["business"] = choice
        nxt = request.POST.get("next", "")
        if nxt.startswith("/") and not nxt.startswith("//"):
            return redirect(B.equivalent(nxt, choice))
    return redirect("core:home")


# ------------------------------------------------------------------ documents
@login_required
def document_download(request, pk):
    doc = get_object_or_404(UploadedDocument, pk=pk)
    if not can_view_document(request.user, doc):
        raise PermissionDenied
    log_audit("DOCUMENT_ACCESSED", request=request, obj=doc, comment=doc.kind)
    resp = FileResponse(doc.file.open("rb"), content_type=doc.content_type)
    disp = "attachment" if request.GET.get("download") else "inline"
    resp["Content-Disposition"] = f'{disp}; filename="document-{doc.pk}{mimetypes.guess_extension(doc.content_type) or ""}"'
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


# -------------------------------------------------------------------- archives
@role_required(R.FOUNDER, R.FINANCE)
def archives(request):
    from reports.models import MonthlyArchive

    class GenForm(forms.Form):
        month = forms.CharField(widget=forms.TextInput(attrs={"type": "month", "class": "form-control"}), label="Month")

    qs = MonthlyArchive.objects.all()

    def row(a):
        return [cell(f"{a.year}-{a.month:02d}"), cell(f"v{a.version}"), cell(f"{timezone.localtime(a.generated_at):%d %b %Y %I:%M %p}"),
                cell(a.emailed_to or "not emailed"), cell("Excel", f"/archives/{a.pk}/xlsx/"), cell("PDF", f"/archives/{a.pk}/pdf/")]

    return render_table(request, title="Monthly Archives", subtitle="Every month's records are generated automatically on the 1st, stored here and emailed to the admin email.",
                        columns=["Month", "Version", "Generated", "Emailed to", "Workbook", "Report"], qs=qs, row=row,
                        extra={"gen_form": GenForm(), "can_generate": request.user.role == R.FOUNDER}, template="core/archives.html",
                        empty="No archive yet. The first one is created automatically on the 1st of next month, or generate one now.")


@role_required(R.FOUNDER, R.FINANCE)
def archive_download(request, pk, fmt):
    from reports.models import MonthlyArchive

    arc = get_object_or_404(MonthlyArchive, pk=pk)
    f = arc.xlsx_file if fmt == "xlsx" else arc.pdf_file if fmt == "pdf" else None
    if f is None:
        raise Http404
    log_audit("ARCHIVE_DOWNLOADED", request=request, obj=arc, comment=fmt)
    return FileResponse(f.open("rb"), as_attachment=True, filename=f"E2E_Monthly_Records_{arc.year}-{arc.month:02d}_v{arc.version}.{fmt}")


@role_required(R.FOUNDER)
@require_POST
def archive_generate(request):
    from reports import archive

    try:
        y, m = [int(x) for x in request.POST.get("month", "").split("-")]
        assert 1 <= m <= 12
    except Exception:
        messages.error(request, "Choose a valid month.")
        return redirect("core:archives")
    arc = archive.generate_archive(y, m, user=request.user)
    messages.success(request, f"Archive {arc} generated and emailed to {arc.emailed_to}.")
    return redirect("core:archives")


# ------------------------------------------------------------------ audit/email
@role_required(R.FOUNDER, R.TECH_ADMIN)
def audit_logs(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Action, object or user"})),
        "start": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
        "end": forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")),
    })
    qs = AuditLog.objects.all()
    if f.is_valid():
        cd = f.cleaned_data
        if cd["q"]:
            from django.db.models import Q

            qs = qs.filter(Q(action__icontains=cd["q"]) | Q(object_type__icontains=cd["q"]) | Q(actor_label__icontains=cd["q"]) | Q(object_id=cd["q"]))
        qs = qs.filter(timestamp__date__gte=cd["start"]) if cd["start"] else qs
        qs = qs.filter(timestamp__date__lte=cd["end"]) if cd["end"] else qs
    log_audit("AUDIT_LOG_VIEWED", request=request)
    return render_table(request, title="Audit Logs", subtitle="Append-only. Entries cannot be edited or deleted.", filter_form=f, qs=qs, per_page=40,
                        columns=["When", "User", "Action", "Object", "IP", "Details"],
                        row=lambda a: [cell(f"{timezone.localtime(a.timestamp):%d %b %Y %I:%M:%S %p}"), cell(a.actor_label or "system"), cell(a.action),
                                       cell(f"{a.object_type} #{a.object_id}" if a.object_type else ""), cell(a.ip_address or ""),
                                       cell((a.comment or str(a.new_values or ""))[:120])])


@role_required(R.FOUNDER, R.TECH_ADMIN, R.FINANCE)
def email_logs(request):
    f = FilterForm.build(request.GET, {
        "q": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Recipient, subject or student"})),
        "status": forms.ChoiceField(required=False, choices=[("", "All statuses")] + EmailLog.STATUSES),
        "type": forms.CharField(required=False, widget=forms.TextInput(attrs={"placeholder": "Email type"})),
    })
    qs = EmailLog.objects.all()
    if f.is_valid():
        from django.db.models import Q

        cd = f.cleaned_data
        if cd["q"]:
            qs = qs.filter(Q(recipient__icontains=cd["q"]) | Q(subject__icontains=cd["q"]) | Q(related_label__icontains=cd["q"]))
        qs = qs.filter(status=cd["status"]) if cd["status"] else qs
        qs = qs.filter(email_type__icontains=cd["type"]) if cd["type"] else qs
    can_retry = request.user.role in (R.FOUNDER, R.TECH_ADMIN)

    def row(e):
        r = [cell(f"{timezone.localtime(e.created_at):%d %b %I:%M %p}"), cell(e.recipient), cell(e.email_type), cell(e.subject[:60]), cell(e.related_label),
             cell(e.get_status_display(), badge=e.status), cell(e.attempt_count), cell(e.error_details[:80])]
        r.append(cell("Retry", f"/email-logs/{e.pk}/retry/", cls="post") if can_retry and e.status in (EmailLog.FAILED, EmailLog.QUEUED) else cell(""))
        return r

    return render_table(request, title="Email Logs", subtitle="SENT = accepted by the mail server. DELIVERED is only shown when a provider confirms it.",
                        filter_form=f, qs=qs, per_page=40, columns=["Created", "Recipient", "Type", "Subject", "Student/Ref", "Status", "Attempts", "Error", ""], row=row)


@role_required(R.FOUNDER, R.TECH_ADMIN)
@require_POST
def email_retry(request, pk):
    from .emailing import deliver_email

    e = get_object_or_404(EmailLog, pk=pk)
    ok = deliver_email(e.pk)
    log_audit("EMAIL_RETRY", request=request, obj=e)
    (messages.success if ok else messages.error)(request, "Email sent." if ok else "Email could not be sent - see the error column.")
    return redirect("core:email_logs")


# --------------------------------------------------------------------- settings
SECTIONS = {
    "organization": ("Organization Settings", OrganizationForm, (R.FOUNDER,), "Name, address, contact and signatory printed on documents."),
    "payment-tax": ("Payment and Tax Settings", PaymentTaxForm, (R.FOUNDER,), "Invoice prefix/terms, discount limit and tax (OFF until you configure it)."),
    "system": ("System Settings", SystemSettingsForm, (R.FOUNDER, R.TECH_ADMIN), "EMI reminder timings, target warnings, monthly archive, expense approval policy."),
    "email": ("Email Configuration", EmailConfigForm, (R.FOUNDER, R.TECH_ADMIN), "Routing addresses. SMTP credentials live in environment variables."),
}


@role_required(R.FOUNDER, R.TECH_ADMIN)
def settings_home(request):
    items = [(slug, t, d) for slug, (t, _, roles, d) in SECTIONS.items() if request.user.role in roles]
    return render(request, "core/settings_home.html", {"title": "Settings", "items": items})


@role_required(R.FOUNDER, R.TECH_ADMIN)
def settings_section(request, section):
    if section not in SECTIONS or request.user.role not in SECTIONS[section][2]:
        raise PermissionDenied
    title, Form, _, desc = SECTIONS[section]
    obj = OrganizationSettings.load()
    before = {k: str(v) for k, v in Form(instance=obj).initial.items()}
    form = Form(request.POST or None, instance=obj)
    if request.method == "POST" and form.is_valid():
        form.save()
        log_audit("SETTINGS_CHANGED", request=request, obj=obj, comment=section, previous=before, new={k: str(v) for k, v in form.cleaned_data.items()})
        messages.success(request, f"{title} saved.")
        return redirect("core:settings_section", section=section)
    from django.conf import settings as dj

    extra = {}
    if section == "email":
        extra = {"smtp": {"Backend": dj.EMAIL_BACKEND, "Host": dj.EMAIL_HOST, "Port": dj.EMAIL_PORT, "TLS": dj.EMAIL_USE_TLS, "SSL": dj.EMAIL_USE_SSL, "Timeout (s)": dj.EMAIL_TIMEOUT, "User set": bool(dj.EMAIL_HOST_USER),
                          "From": dj.DEFAULT_FROM_EMAIL}, "test": True}
    return form_page(request, form, title=title, help_text=desc, breadcrumbs=[("Settings", "/settings/")], cancel_url="/settings/",
                     template="core/settings_form.html", extra=extra)


@role_required(R.FOUNDER, R.TECH_ADMIN)
@require_POST
def email_test(request):
    to = request.POST.get("to") or request.user.email
    if not to:
        messages.error(request, "Enter an address.")
        return redirect("core:settings_section", section="email")
    e = queue_email(to=to, subject="ERP test email", heading="Test email", lines=["If you can read this, SMTP is configured correctly."],
                    action_url=site_url("/"), action_label="Open ERP", email_type="TEST")
    messages.info(request, f"Test email queued to {to}. Check Email Logs for the delivery status.")
    return redirect("core:email_logs")


# ------------------------------------------------------------------ notification centre (every role)
@login_required
def notifications(request):
    from .utils import paginate

    qs = Notification.objects.filter(user=request.user)
    show = request.GET.get("show", "all")
    if show == "unread":
        qs = qs.filter(read_at__isnull=True)
    kind = request.GET.get("kind", "")
    if kind:
        qs = qs.filter(kind=kind)
    kinds = list(Notification.objects.filter(user=request.user).order_by().values_list("kind", flat=True).distinct())
    page = paginate(request, qs, 25)
    return render(request, "core/notifications.html", {"title": "Notifications", "page_obj": page, "items": list(page.object_list), "show": show, "kind": kind, "kinds": kinds,
                                                      "unread": Notification.objects.filter(user=request.user, read_at__isnull=True).count()})


@login_required
def notification_open(request, pk):
    """Marks one notification read and sends the person to the page it is about."""
    n = get_object_or_404(Notification, pk=pk, user=request.user)
    if n.read_at is None:
        n.read_at = timezone.now()
        n.save(update_fields=["read_at"])
    target = n.url if n.url.startswith("/") and not n.url.startswith("//") else "/notifications/"
    return redirect(target)


@login_required
def notifications_poll(request):
    """Tiny JSON feed used by the header bell: unread count plus anything newer than ?after=<id> (drives the notification sound / pop-up)."""
    from django.http import JsonResponse

    mine = Notification.objects.filter(user=request.user)
    unread = mine.filter(read_at__isnull=True)
    latest = mine.order_by("-id").values_list("id", flat=True).first() or 0
    try:
        after = int(request.GET["after"]) if "after" in request.GET else None
    except ValueError:
        after = None
    items = []
    if after is not None:  # no ?after= means "just tell me where things stand" (first call after a page load: no sound)
        for n in reversed(list(unread.filter(id__gt=after).order_by("-id")[:5])):
            items.append({"id": n.id, "title": n.title, "message": n.message[:140], "url": f"/notifications/{n.id}/open/"})
    return JsonResponse({"unread": unread.count(), "latest": latest, "items": items})


@login_required
@require_POST
def notifications_read_all(request):
    n = mark_all_read(request.user)
    messages.success(request, f"{n} notification(s) marked as read.")
    nxt = request.POST.get("next", "")
    if nxt and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return redirect(nxt)
    return redirect("core:notifications")


# ------------------------------------------------------------------ Founder approval of Manager changes
@role_required(R.FOUNDER, R.MANAGER)
def changes(request):
    qs = ChangeRequest.objects.select_related("requested_by", "decided_by")
    if request.user.role == R.MANAGER:
        qs = qs.filter(requested_by=request.user)
    return render(request, "core/changes.html", {"title": "Change approvals", "pending": list(qs.filter(status=ChangeRequest.PENDING)), "history": list(qs.exclude(status=ChangeRequest.PENDING)[:40]),
                                                "is_founder": request.user.role == R.FOUNDER})


@role_required(R.FOUNDER)
@require_POST
def change_decide(request, pk):
    from . import changes as ch

    cr = get_object_or_404(ChangeRequest, pk=pk)
    try:
        if request.POST.get("decision") == "approve":
            ch.apply(cr, request.user)
            messages.success(request, "Approved and applied.")
        else:
            ch.reject(cr, request.user, request.POST.get("comment", ""))
            messages.warning(request, "Rejected.")
    except ch.ChangeError as e:
        if "Could not apply" in str(e) or "no longer validates" in str(e):
            ChangeRequest.objects.filter(pk=cr.pk, status=ChangeRequest.PENDING).update(status=ChangeRequest.FAILED, result=str(e)[:300], decided_by=request.user, decided_at=timezone.now())
        messages.error(request, str(e))
    return redirect("core:changes")


# ------------------------------------------------------------------ Web Push (notifications with the site closed)
def service_worker(request):
    """Served from the site root so it can control the whole app (a worker under /static/ could not)."""
    from pathlib import Path

    from django.http import HttpResponse

    body = (Path(__file__).resolve().parent.parent / "static" / "js" / "sw.js").read_text(encoding="utf-8")
    resp = HttpResponse(body, content_type="application/javascript")
    resp["Cache-Control"] = "no-cache"
    resp["Service-Worker-Allowed"] = "/"
    return resp


@login_required
@require_POST
def push_subscribe(request):
    import json

    from django.http import JsonResponse

    from .models import PushSubscription

    try:
        data = json.loads(request.body or b"{}")
        endpoint, keys = data["endpoint"], data["keys"]
        p256dh, auth = keys["p256dh"], keys["auth"]
    except (ValueError, KeyError, TypeError):
        return JsonResponse({"ok": False, "error": "Bad subscription"}, status=400)
    if not str(endpoint).startswith("https://") or len(endpoint) > 600:
        return JsonResponse({"ok": False, "error": "Bad endpoint"}, status=400)
    PushSubscription.objects.update_or_create(endpoint=endpoint, defaults={"user": request.user, "p256dh": p256dh[:200], "auth": auth[:100],
                                                                          "user_agent": request.META.get("HTTP_USER_AGENT", "")[:200]})
    return JsonResponse({"ok": True})


@login_required
@require_POST
def push_unsubscribe(request):
    import json

    from django.http import JsonResponse

    from .models import PushSubscription

    try:
        endpoint = json.loads(request.body or b"{}").get("endpoint", "")
    except ValueError:
        endpoint = ""
    PushSubscription.objects.filter(user=request.user, endpoint=endpoint).delete()
    return JsonResponse({"ok": True})


@login_required
def push_key(request):
    from django.http import JsonResponse

    from . import push

    return JsonResponse({"enabled": push.configured(), "key": push.public_key() if push.configured() else ""})