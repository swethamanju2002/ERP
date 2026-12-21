"""Content-based validation of task attachments (voice notes, images, documents). The extension never decides the type."""
import os
import zipfile

from django import forms
from django.core.exceptions import ValidationError

MB = 1024 * 1024
LIMITS = {"IMAGE": 5 * MB, "VOICE": 10 * MB, "DOCUMENT": 10 * MB}
OOXML = {".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
         ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
         ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation"}
OLE = {".doc": "application/msword", ".xls": "application/vnd.ms-excel", ".ppt": "application/vnd.ms-powerpoint"}
TEXT = {".txt": "text/plain", ".csv": "text/csv"}


def sniff(f):
    """Return (kind, mime, ext) for an uploaded file or raise ValidationError."""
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
    elif head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        kind, mime, ext = "VOICE", "audio/wav", ".wav"
    elif head.startswith(b"OggS"):
        kind, mime, ext = "VOICE", "audio/ogg", ".ogg"
    elif head.startswith(b"\x1aE\xdf\xa3"):
        kind, mime, ext = "VOICE", "audio/webm", ".webm"  # MediaRecorder output in Chrome/Edge/Firefox
    elif head.startswith(b"ID3") or head[:2] in (b"\xff\xfb", b"\xff\xf3", b"\xff\xf2"):
        kind, mime, ext = "VOICE", "audio/mpeg", ".mp3"
    elif head[4:8] == b"ftyp":
        kind, mime, ext = "VOICE", "audio/mp4", ".m4a"  # MediaRecorder output on Safari / phone recordings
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
        raise ValidationError(f"'{f.name}': allowed files are voice notes (webm, ogg, mp3, m4a, wav), images (PNG, JPEG, WebP) and documents (PDF, Word, Excel, PowerPoint, TXT, CSV).")
    if f.size > LIMITS[kind]:
        raise ValidationError(f"'{f.name}' is too large (max {LIMITS[kind] // MB} MB for this type).")
    return kind, mime, ext


class MultipleFileInput(forms.ClearableFileInput):
    allow_multiple_selected = True


class MultipleFileField(forms.FileField):
    def __init__(self, *args, **kwargs):
        kwargs.setdefault("widget", MultipleFileInput(attrs={"multiple": True}))
        super().__init__(*args, **kwargs)

    def clean(self, data, initial=None):
        clean_one = super().clean
        if isinstance(data, (list, tuple)):
            files = [clean_one(d, initial) for d in data if d]
        else:
            files = [clean_one(data, initial)] if data else []
        for f in files:
            sniff(f)
        return files


class VoiceNoteField(forms.FileField):
    def clean(self, data, initial=None):
        f = super().clean(data, initial)
        if f:
            kind, _, _ = sniff(f)
            if kind != "VOICE":
                raise ValidationError("The voice note must be an audio recording.")
        return f
