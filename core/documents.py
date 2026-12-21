"""Secure upload validation and storage. File type is decided from file CONTENT, never the extension."""
import hashlib
import os
import uuid

from django import forms
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from PIL import Image

from .audit import log_audit
from .models import UploadedDocument

SIGNATURES = [
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"%PDF-", "application/pdf", ".pdf"),
]


def validate_upload(f):
    max_bytes = settings.MAX_UPLOAD_MB * 1024 * 1024
    if f.size > max_bytes:
        raise ValidationError(f"File is too large (max {settings.MAX_UPLOAD_MB} MB).")
    if f.size == 0:
        raise ValidationError("The uploaded file is empty.")
    head = f.read(16)
    f.seek(0)
    for sig, mime, ext in SIGNATURES:
        if head.startswith(sig):
            if mime.startswith("image/"):
                try:
                    Image.open(f).verify()
                except Exception:
                    raise ValidationError("The image file is corrupted or not a valid image.")
                finally:
                    f.seek(0)
            return mime, ext
    raise ValidationError("Only PNG, JPEG or PDF files are allowed.")


class SecureFileField(forms.FileField):
    def clean(self, data, initial=None):
        f = super().clean(data, initial)
        if isinstance(f, UploadedFile):
            validate_upload(f)
        return f


def save_document(f, kind, user):
    mime, ext = validate_upload(f)
    digest = hashlib.sha256()
    for chunk in f.chunks():
        digest.update(chunk)
    f.seek(0)
    doc = UploadedDocument(
        kind=kind,
        original_name=os.path.basename(f.name)[:200],
        content_type=mime,
        size=f.size,
        sha256=digest.hexdigest(),
        uploaded_by=user,
    )
    doc.file.save(f"{uuid.uuid4().hex}{ext}", f, save=False)  # server-generated, unguessable name
    doc.save()
    log_audit("DOCUMENT_UPLOAD", actor=user, obj=doc, comment=f"{kind} {doc.original_name}")
    return doc
