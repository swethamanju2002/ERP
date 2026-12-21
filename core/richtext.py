"""Sanitising for rich-text (CKEditor) fields. Only a small, safe set of tags is kept; scripts, styles, images and event handlers are removed."""
import re

import nh3
from django.utils.html import linebreaks
from django.utils.safestring import mark_safe

ALLOWED_TAGS = {"p", "br", "strong", "b", "em", "i", "u", "s", "a", "ul", "ol", "li", "blockquote", "h2", "h3", "h4",
                "figure", "table", "thead", "tbody", "tr", "th", "td"}
ALLOWED_ATTRIBUTES = {"a": {"href"}, "figure": {"class"}}
ALLOWED_SCHEMES = {"http", "https", "mailto"}
_HAS_TAG = re.compile(r"<[a-zA-Z/][^>]*>")


def clean_rich_text(value):
    """Sanitise HTML before it is stored. An editor with no real content ('<p>&nbsp;</p>') is stored as an empty string."""
    html = nh3.clean((value or "").strip(), tags=ALLOWED_TAGS, attributes=ALLOWED_ATTRIBUTES, url_schemes=ALLOWED_SCHEMES, link_rel="noopener noreferrer")
    text = re.sub(r"<[^>]+>", "", html).replace("&nbsp;", " ").strip()
    return html if text or "<table" in html else ""


def render_rich_text(value):
    """Safe HTML for templates. Older plain-text values (no tags) keep their line breaks."""
    value = value or ""
    if not _HAS_TAG.search(value):
        return mark_safe(linebreaks(value, autoescape=True))  # escapes the text first
    return mark_safe(clean_rich_text(value))  # noqa: S308 - sanitised above
