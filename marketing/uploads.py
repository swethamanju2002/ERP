"""Marketing file validation: images, videos and documents are recognised by CONTENT (magic bytes), never by extension alone."""
import os
import uuid
import zipfile

from django import forms
from django.core.exceptions import ValidationError

from taskboard.uploads import MultipleFileInput, OLE, OOXML, TEXT

MB = 1024 * 1024
LIMITS = {"IMAGE": 15 * MB, "VIDEO": 150 * MB, "DOCUMENT": 25 * MB}
VIDEO_EXT = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".webm": "video/webm"}


def classify(f):
    """-> (kind, mime, ext) or ValidationError."""
    head = f.read(4096)
    f.seek(0)
    name_ext = os.path.splitext(f.name or "")[1].lower()
    if f.size == 0:
        raise ValidationError(f"'{f.name}' is empty.")
    kind = mime = ext = None
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        kind, mime, ext = "IMAGE", "image/png", ".png"
    elif head.startswith(b"\xff\xd8\xff"):
        kind, mime, ext = "IMAGE", "image/jpeg", ".jpg"
    elif head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        kind, mime, ext = "IMAGE", "image/webp", ".webp"
    elif head[:6] in (b"GIF87a", b"GIF89a"):
        kind, mime, ext = "IMAGE", "image/gif", ".gif"
    elif head[4:8] == b"ftyp" and name_ext in VIDEO_EXT:
        kind, mime, ext = "VIDEO", VIDEO_EXT[name_ext], name_ext
    elif head.startswith(b"\x1aE\xdf\xa3") and name_ext == ".webm":
        kind, mime, ext = "VIDEO", "video/webm", ".webm"
    elif head.startswith(b"%PDF-"):
        kind, mime, ext = "DOCUMENT", "application/pdf", ".pdf"
    elif head.startswith(b"PK\x03\x04") and name_ext in OOXML:
        try:
            with zipfile.ZipFile(f) as z:
                if "[Content_Types].xml" not in z.namelist():
                    raise zipfile.BadZipFile
        except zipfile.BadZipFile:
            raise ValidationError(f"'{f.name}' is not a valid Office document.")
        finally:
            f.seek(0)
        kind, mime, ext = "DOCUMENT", OOXML[name_ext], name_ext
    elif head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1") and name_ext in OLE:
        kind, mime, ext = "DOCUMENT", OLE[name_ext], name_ext
    elif name_ext in TEXT and b"\x00" not in head:
        kind, mime, ext = "DOCUMENT", TEXT[name_ext], name_ext
    if not kind:
        raise ValidationError(f"'{f.name}': allowed files are images (PNG, JPEG, WebP, GIF), videos (MP4, MOV, WebM) and documents (PDF, Word, Excel, PowerPoint, TXT, CSV).")
    if f.size > LIMITS[kind]:
        raise ValidationError(f"'{f.name}' is too large (max {LIMITS[kind] // MB} MB for {kind.lower()}s).")
    return kind, mime, ext


class MarketingFilesField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"multiple": True}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        one = super().clean
        files = [one(d, initial) for d in data if d] if isinstance(data, (list, tuple)) else ([one(data, initial)] if data else [])
        for f in files:
            classify(f)
        return files


def store(upload, user, **fields):
    """Validate again and save one upload as a MarketingFile."""
    from .models import MarketingFile

    kind, mime, ext = classify(upload)
    mf = MarketingFile(kind=kind, content_type=mime, size=upload.size, original_name=(upload.name or "file")[:200], uploaded_by=user, **fields)
    mf.file.save(f"{uuid.uuid4().hex}{ext}", upload, save=False)
    mf.save()
    return mf
