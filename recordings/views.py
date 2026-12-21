import re

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from core import roles as R
from core.audit import log_audit
from core.permissions import role_required
from core.viewkit import FilterForm, action, cell, form_page, render_table
from . import services
from .forms import RecordingSettingsForm, RecordingUploadForm
from .models import CallRecording, RecordingArchive, RecordingDeletionLog, RecordingSettings

viewers = role_required(*R.RECORDING_UPLOADERS, *R.RECORDING_MONITORS)
monitors = role_required(*R.RECORDING_MONITORS)
admins = role_required(*R.RECORDING_ADMINS)
uploaders = role_required(*R.RECORDING_UPLOADERS)
STATUS_BADGE = {"ACTIVE": "ACTIVE", "ARCHIVED": "ARCHIVED", "DELETED": "CANCELLED", "BUILDING": "PENDING", "VERIFIED": "ARCHIVED", "FAILED": "FAILED"}


@viewers
def recording_list(request):
    qs = services.visible_recordings(request.user)
    fields = {"q": forms.CharField(required=False, label="Lead name / phone"), "status": forms.ChoiceField(required=False, choices=[("", "All")] + CallRecording.STATUSES),
              "month": forms.CharField(required=False, label="Month (YYYY-MM)")}
    f = FilterForm.build(request.GET, fields)
    if f.is_valid():
        d = f.cleaned_data
        if d["q"]:
            qs = qs.filter(Q(lead__name__icontains=d["q"]) | Q(lead__phone__icontains=d["q"]))
        if d["status"]:
            qs = qs.filter(status=d["status"])
        m = re.fullmatch(r"(\d{4})-(\d{2})", d["month"] or "")
        if m:
            qs = qs.filter(uploaded_at__year=int(m[1]), uploaded_at__month=int(m[2]))

    def row(r):
        mins = f"{r.duration_seconds // 60} min" if r.duration_seconds else "-"
        play = cell("Listen", f"/recordings/{r.pk}/") if r.status != CallRecording.DELETED else cell("Original deleted")
        return [cell(str(r.lead), f"/leads/{r.lead_id}/"), cell(str(r.uploaded_by)), cell(f"{r.call_date:%d %b %Y}"), cell(mins), cell(f"{timezone.localtime(r.uploaded_at):%d %b %Y %I:%M %p}"),
                cell(r.get_status_display(), badge=STATUS_BADGE[r.status]), play]
    return render_table(request, title="Call recordings", columns=["Lead", "Uploaded by", "Call date", "Duration", "Uploaded", "Status", ""], qs=qs, row=row, filter_form=f,
                        actions=([action("Upload recording", "/recordings/upload/", "btn-primary", "upload")] if request.user.role in R.RECORDING_UPLOADERS else []) +
                                ([action("Archives", "/recordings/archives/", "btn-outline-secondary", "archive")] if request.user.role in R.RECORDING_MONITORS else []),
                        subtitle="Private storage. Every play and download is written to the audit log.", empty="No recordings yet.")


@uploaders
def recording_upload(request):
    form = RecordingUploadForm(request.POST or None, request.FILES or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        try:
            rec = services.upload_recording(request.user, d["lead"], d["recording"], call_date=d["call_date"], notes=d["notes"], duration_seconds=(d["duration_minutes"] or 0) * 60 or None, consent=d["consent"])
        except (services.RecordingError, forms.ValidationError) as e:
            form.add_error(None, e.messages if hasattr(e, "messages") else str(e))
        else:
            messages.success(request, "Recording uploaded.")
            return redirect("recordings:detail", pk=rec.pk)
    return form_page(request, form, title="Upload a call recording", submit="Upload", multipart=True, breadcrumbs=[("Call recordings", "/recordings/")], cancel_url="/recordings/",
                     help_text="Only upload calls where the customer has been told the call is recorded. Recordings are retained and archived as per company policy.")


def _rec_or_404(request, pk):
    return get_object_or_404(services.visible_recordings(request.user), pk=pk)


@viewers
def recording_detail(request, pk):
    from django.shortcuts import render

    rec = _rec_or_404(request, pk)
    others = services.visible_recordings(request.user).filter(lead=rec.lead).exclude(pk=rec.pk)[:10]
    return render(request, "recordings/detail.html", {"rec": rec, "others": others, "title": f"Recording #{rec.pk}", "breadcrumbs": [("Call recordings", "/recordings/")]})


def _serve(request, rec, *, download):
    if rec.status == CallRecording.DELETED or not rec.file or not rec.file.storage.exists(rec.file.name):
        raise Http404("The original file is no longer available (it may be in the monthly archive).")
    log_audit("RECORDING_DOWNLOADED" if download else "RECORDING_PLAYED", request=request, obj=rec)
    size = rec.size
    rng = request.headers.get("Range", "")
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", rng)
    fh = rec.file.open("rb")
    if m and not download and (m[1] or m[2]):
        start = int(m[1]) if m[1] else max(size - int(m[2]), 0)
        end = min(int(m[2]), size - 1) if (m[1] and m[2]) else size - 1
        if start > end or start >= size:
            return HttpResponse(status=416, headers={"Content-Range": f"bytes */{size}"})
        fh.seek(start)
        remaining = end - start + 1

        def gen():
            nonlocal remaining
            while remaining > 0:
                chunk = fh.read(min(64 * 1024, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk
            fh.close()
        resp = StreamingHttpResponse(gen(), status=206, content_type=rec.content_type or "audio/mpeg")
        resp["Content-Range"] = f"bytes {start}-{end}/{size}"
        resp["Content-Length"] = str(end - start + 1)
    else:
        resp = FileResponse(fh, content_type=rec.content_type or "audio/mpeg", as_attachment=download, filename=f"call-{rec.pk}-{rec.call_date}{rec.file.name[rec.file.name.rfind('.'):]}")
    resp["Accept-Ranges"] = "bytes"
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


@viewers
def recording_stream(request, pk):
    return _serve(request, _rec_or_404(request, pk), download=False)


@viewers
def recording_download(request, pk):
    return _serve(request, _rec_or_404(request, pk), download=True)


# ------------------------------------------------------------------------------------------------ archives
@monitors
def archive_list(request):
    qs = RecordingArchive.objects.all()
    is_admin = request.user.role in R.RECORDING_ADMINS

    def row(a):
        return [cell(f"{a.month:%B %Y}" + (f" (part {a.part})" if a.part > 1 else "")), cell(a.file_count), cell(f"{a.size / 1048576:.1f} MB"), cell(a.get_status_display(), badge=STATUS_BADGE[a.status]),
                cell(a.verification_note or a.error[:80] or "-"), cell(f"{timezone.localtime(a.created_at):%d %b %Y}"), cell("Download", f"/recordings/archives/{a.pk}/download/") if (is_admin and a.status == "VERIFIED") else cell("")]
    acts = [action("Deletion log", "/recordings/deletions/", "btn-outline-secondary", "trash")] if is_admin else []
    if is_admin:
        acts += [action("Settings", "/recordings/settings/", "btn-outline-secondary", "sliders")]
    return render_table(request, title="Recording archives", columns=["Month", "Files", "Size", "Status", "Verification", "Created", ""], qs=qs, row=row, actions=acts,
                        subtitle="Created automatically on the 1st of each month. Originals are never deleted unless the archive is verified (size + checksum).", empty="No archive yet.",
                        extra={"archive_admin": is_admin})


@admins
@require_POST
def archive_run(request):
    from datetime import date

    try:
        y, m = [int(x) for x in (request.POST.get("month") or "").split("-")]
        month = date(y, m, 1)
    except (ValueError, TypeError):
        messages.error(request, "Choose a month like 2026-10.")
        return redirect("recordings:archives")
    arc = services.build_monthly_archive(month, actor=request.user)
    if arc is None:
        messages.info(request, "No un-archived recordings in that month.")
    elif arc.status == RecordingArchive.VERIFIED:
        messages.success(request, f"Archive created and verified ({arc.file_count} files).")
    else:
        messages.error(request, f"Archive failed: {arc.error}")
    return redirect("recordings:archives")


@admins
def archive_download(request, pk):
    a = get_object_or_404(RecordingArchive, pk=pk, status=RecordingArchive.VERIFIED)
    if not a.file:
        raise Http404
    log_audit("RECORDING_ARCHIVE_DOWNLOADED", request=request, obj=a)
    resp = FileResponse(a.file.open("rb"), content_type="application/zip", as_attachment=True, filename=f"call-recordings-{a.month:%Y-%m}-part{a.part}.zip")
    resp["X-Content-Type-Options"] = "nosniff"
    resp["Cache-Control"] = "private, no-store"
    return resp


@admins
def deletion_log(request):
    qs = RecordingDeletionLog.objects.select_related("archive", "deleted_by")
    return render_table(request, title="Original-recording deletion log", columns=["Deleted", "Recording", "Lead", "Uploaded by", "Archive", "Reason", "File removed"], qs=qs,
                        row=lambda d: [cell(f"{timezone.localtime(d.deleted_at):%d %b %Y %I:%M %p}"), cell(f"#{d.recording_id} {d.original_name[:30]}"), cell(d.lead_label), cell(d.uploaded_by_label),
                                       cell(str(d.archive) if d.archive else "-"), cell(d.reason), cell("Yes" if d.file_removed else "NO - " + d.note)], empty="No original has been deleted.")


@admins
def settings_view(request):
    form = RecordingSettingsForm(request.POST or None, instance=RecordingSettings.load())
    if request.method == "POST" and form.is_valid():
        form.save()
        log_audit("RECORDING_SETTINGS_CHANGED", request=request, new=form.cleaned_data)
        messages.success(request, "Recording settings saved.")
        return redirect("recordings:archives")
    return form_page(request, form, title="Recording retention settings", submit="Save", breadcrumbs=[("Archives", "/recordings/archives/")], cancel_url="/recordings/archives/",
                     help_text="Deletion of originals is off by default and is always preceded by a verified archive.")