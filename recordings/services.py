import hashlib
from datetime import datetime
import io
import json
import os
import uuid
import zipfile
from datetime import timedelta

from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from accounts.models import User
from core import roles as R
from core.audit import log_audit
from core.notifications import notify
from taskboard.uploads import sniff
from .models import CallRecording, RecordingArchive, RecordingDeletionLog, RecordingSettings

import logging

log = logging.getLogger("recordings")
MB = 1024 * 1024


class RecordingError(Exception):
    pass


# ------------------------------------------------------------------------------------------------ access
def visible_recordings(user):
    """Founder / Manager: all. BDE Lead: own + team's. Other uploaders: only their own. Everyone else: nothing."""
    qs = CallRecording.objects.select_related("lead", "uploaded_by", "archive")
    if user.role in R.RECORDING_ADMINS:
        return qs
    if user.role == R.BDE_HEAD:
        return qs.filter(Q(uploaded_by=user) | Q(uploaded_by__reports_to=user) | Q(lead__team_lead=user))
    if user.role in R.RECORDING_UPLOADERS:
        return qs.filter(uploaded_by=user)
    return qs.none()


def can_upload(user, lead):
    from leads.services import can_work

    return user.is_active and user.role in R.RECORDING_UPLOADERS and can_work(user, lead)


# ------------------------------------------------------------------------------------------------ upload
def validate_audio(f, max_mb):
    kind, mime, ext = sniff(f)
    if kind != "VOICE":
        raise ValidationError("Upload an audio file (mp3, m4a, wav, ogg or webm).")
    if f.size > max_mb * MB:
        raise ValidationError(f"The recording is too large (max {max_mb} MB).")
    return mime, ext


def _sha256(fileobj):
    h = hashlib.sha256()
    for chunk in iter(lambda: fileobj.read(1024 * 1024), b""):
        h.update(chunk)
    return h.hexdigest()


@transaction.atomic
def upload_recording(user, lead, upload, *, call_date, notes="", duration_seconds=None, consent=False):
    cfg = RecordingSettings.load()
    if not consent:
        raise RecordingError("Confirm the customer consent before uploading.")
    if not can_upload(user, lead):
        raise RecordingError("You cannot upload recordings for this lead.")
    mime, ext = validate_audio(upload, cfg.max_upload_mb)
    upload.seek(0)
    digest = _sha256(upload)
    upload.seek(0)
    original = (upload.name or "recording")[:200]
    upload.name = f"{uuid.uuid4().hex}{ext}"
    rec = CallRecording.objects.create(lead=lead, uploaded_by=user, call_date=call_date, notes=notes[:300], duration_seconds=duration_seconds, file=upload, original_name=original,
                                       content_type=mime, size=upload.size, sha256=digest, consent_confirmed=True)
    log_audit("RECORDING_UPLOADED", actor=user, obj=rec, new={"lead": lead.pk, "size": rec.size})
    return rec


# ------------------------------------------------------------------------------------------------ monthly archive
def _month_start(d):
    return d.replace(day=1)


def _next_month(d):
    return (d.replace(day=1) + timedelta(days=32)).replace(day=1)


def _admins():
    return list(User.objects.filter(role__in=R.RECORDING_ADMINS, is_active=True))


def verify_archive(archive, expected):
    """Re-open the stored archive and prove it is intact. `expected` = list of CallRecording. Returns (ok, note)."""
    try:
        with archive.file.storage.open(archive.file.name, "rb") as fh:
            actual_size = fh.seek(0, os.SEEK_END)
            fh.seek(0)
            if actual_size != archive.size:
                return False, f"size mismatch ({actual_size} != {archive.size})"
            if _sha256(fh) != archive.sha256:
                return False, "archive checksum mismatch"
            fh.seek(0)
            with zipfile.ZipFile(fh) as z:
                bad = z.testzip()
                if bad:
                    return False, f"corrupt entry {bad}"
                manifest = json.loads(z.read("manifest.json"))
                by_id = {m["id"]: m for m in manifest["recordings"]}
                if len(by_id) != len(expected):
                    return False, f"manifest lists {len(by_id)} recordings, expected {len(expected)}"
                for rec in expected:
                    m = by_id.get(rec.pk)
                    if not m or m["sha256"] != rec.sha256 or m["size"] != rec.size:
                        return False, f"manifest mismatch for recording {rec.pk}"
                    data = z.read(m["path"])
                    if len(data) != rec.size or hashlib.sha256(data).hexdigest() != rec.sha256:
                        return False, f"content mismatch for recording {rec.pk}"
    except Exception as e:  # unreadable / missing / not a zip
        return False, f"{type(e).__name__}: {e}"[:290]
    return True, f"{len(expected)} files, size and SHA-256 verified"


def build_monthly_archive(month, actor=None):
    """Archive every not-yet-archived recording uploaded in `month`. Originals are NEVER touched here (only flagged after verification).

    Returns the RecordingArchive (VERIFIED or FAILED) or None when there was nothing to archive.
    """
    month = _month_start(month)
    nxt = _next_month(month)
    tz = timezone.get_current_timezone()
    lo, hi = timezone.make_aware(datetime(month.year, month.month, 1), tz), timezone.make_aware(datetime(nxt.year, nxt.month, 1), tz)
    recs = list(CallRecording.objects.filter(status=CallRecording.ACTIVE, archive__isnull=True, uploaded_at__gte=lo, uploaded_at__lt=hi).select_related("lead", "uploaded_by").order_by("id"))
    if not recs:
        return None
    last = RecordingArchive.objects.filter(month=month).order_by("-part").first()
    archive = RecordingArchive.objects.create(month=month, part=(last.part + 1) if last else 1, status=RecordingArchive.BUILDING, created_by=actor)
    log.info("Archive %s: building from %d recordings", archive, len(recs))
    try:
        buf, manifest = io.BytesIO(), []
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for r in recs:
                with r.file.storage.open(r.file.name, "rb") as fh:
                    data = fh.read()
                if len(data) != r.size or hashlib.sha256(data).hexdigest() != r.sha256:
                    raise RecordingError(f"Original of recording {r.pk} is missing or changed since upload.")
                path = f"{r.pk}_{os.path.basename(r.file.name)}"
                z.writestr(path, data)
                manifest.append({"id": r.pk, "path": path, "sha256": r.sha256, "size": r.size, "lead_id": r.lead_id, "uploaded_by": r.uploaded_by_id, "uploaded_at": r.uploaded_at.isoformat(), "original_name": r.original_name})
            z.writestr("manifest.json", json.dumps({"month": f"{month:%Y-%m}", "part": archive.part, "recordings": manifest}, indent=1))
        blob = buf.getvalue()
        archive.size, archive.sha256, archive.file_count = len(blob), hashlib.sha256(blob).hexdigest(), len(recs)
        archive.file.save(f"{month:%Y-%m}_part{archive.part}_{uuid.uuid4().hex[:8]}.zip", ContentFile(blob), save=False)
        archive.save()
        ok, note = verify_archive(archive, recs)
        if not ok:
            raise RecordingError("Verification failed: " + note)
    except Exception as e:
        log.exception("Archive %s failed", archive)
        archive.status, archive.error = RecordingArchive.FAILED, str(e)[:1000]
        archive.save(update_fields=["status", "error"])
        log_audit("RECORDING_ARCHIVE_FAILED", actor=actor, obj=archive, comment=str(e)[:300])
        notify(_admins(), f"Recording archive FAILED for {month:%b %Y}", "Originals were kept untouched. Open Recording Archives for the error.", url="/recordings/archives/", kind="RECORDING", email=True, email_type="RECORDING_ARCHIVE")
        return archive
    with transaction.atomic():
        now = timezone.now()
        archive.status, archive.verified_at, archive.verification_note = RecordingArchive.VERIFIED, now, note
        archive.save(update_fields=["status", "verified_at", "verification_note"])
        CallRecording.objects.filter(pk__in=[r.pk for r in recs]).update(archive=archive, status=CallRecording.ARCHIVED, archived_at=now)
    log_audit("RECORDING_ARCHIVE_VERIFIED", actor=actor, obj=archive, new={"files": len(recs), "sha256": archive.sha256})
    notify(_admins(), f"Recording archive ready: {month:%b %Y}", f"{len(recs)} recordings archived and verified.", url="/recordings/archives/", kind="RECORDING", email=True, email_type="RECORDING_ARCHIVE")
    return archive


def archive_previous_month(today=None):
    from core.utils import today as _today

    t = today or _today()
    return build_monthly_archive(_month_start(t) - timedelta(days=1))


# ------------------------------------------------------------------------------------------------ retention (deletion of originals)
def apply_retention(now=None, actor=None):
    """Delete originals ONLY when (a) the policy is switched on, (b) the recording is older than the retention period,
    (c) its archive is VERIFIED and (d) the archive file is re-checked (size + checksum + contains this recording) immediately before deleting.
    Returns (deleted, skipped)."""
    cfg = RecordingSettings.load()
    if not cfg.auto_delete_enabled:
        return 0, 0
    now = now or timezone.now()
    cutoff = now - timedelta(days=cfg.retention_days)
    deleted = skipped = 0
    checked = {}
    for rec in CallRecording.objects.filter(status=CallRecording.ARCHIVED, uploaded_at__lt=cutoff, archive__status=RecordingArchive.VERIFIED).select_related("archive", "lead", "uploaded_by"):
        arc = rec.archive
        if arc.pk not in checked:
            members = list(arc.recordings.all())
            checked[arc.pk] = verify_archive(arc, members)[0]
        if not checked[arc.pk]:
            skipped += 1
            log.error("Retention skipped recording %s: archive %s failed re-verification", rec.pk, arc.pk)
            continue
        try:
            with transaction.atomic():
                CallRecording.objects.filter(pk=rec.pk, status=CallRecording.ARCHIVED).update(status=CallRecording.DELETED, deleted_at=now)
                entry = RecordingDeletionLog.objects.create(recording_id=rec.pk, original_name=rec.original_name, lead_label=str(rec.lead)[:200], uploaded_by_label=str(rec.uploaded_by)[:150], uploaded_at=rec.uploaded_at,
                                                           size=rec.size, sha256=rec.sha256, archive=arc, deleted_by=actor, reason=f"Retention policy ({cfg.retention_days} days)")
            name, storage = rec.file.name, rec.file.storage
            try:
                if name and storage.exists(name):
                    storage.delete(name)
            except OSError as e:
                entry.file_removed, entry.note = False, f"File could not be removed: {e}"[:300]
                entry.save(update_fields=["file_removed", "note"])
                log.error("Could not remove %s: %s", name, e)
            log_audit("RECORDING_ORIGINAL_DELETED", actor=actor, obj=rec, new={"archive": arc.pk})
            deleted += 1
        except Exception:
            log.exception("Retention failed for recording %s", rec.pk)
            skipped += 1
    return deleted, skipped
