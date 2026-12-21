from django import template
from django.utils.safestring import mark_safe

from core.utils import inr_format

register = template.Library()


@register.filter
def brand(value):
    """Colour every 'Errors2Experts' in the text with the logo colours."""
    from core.branding import brand_html

    return brand_html(value)

BADGE = {
    "CHANGES_REQUESTED": "warning", "EXCEEDED": "danger", "WARN": "warning", "ASSIGNED": "secondary", "GRADED": "success", "ABSENT": "danger", "COMPLETED": "success", "IN_MEETING": "warning", "CANCELED": "dark",
    "ARCHIVED": "success", "VERIFIED_OK": "success", "VERIFY_FAILED": "danger", "ONGOING": "primary", "CONFIRMED": "success",
    # admission / generic workflow
    "DRAFT": "secondary", "SUBMITTED": "info", "MANAGER_REVIEW": "warning", "FOUNDER_PENDING": "warning",
    "APPROVED": "success", "REJECTED": "danger", "CORRECTION": "orange", "CANCELLED": "dark",
    "MANAGER_APPROVED": "info",
    # payment
    "UNPAID": "secondary", "PARTIAL": "info", "PAID": "success", "VERIFICATION_PENDING": "warning", "REFUNDED": "dark",
    "REPORTED": "warning", "VERIFIED": "success", "REVERSED": "dark",
    # emi
    "UPCOMING": "secondary", "DUE_TODAY": "warning", "OVERDUE": "danger", "ACTIVE": "success", "COMPLETED": "success",
    # invoice / email
    "ISSUED": "success", "QUEUED": "secondary", "SENDING": "info", "SENT": "success", "DELIVERED": "success", "FAILED": "danger",
    "SUPPRESSED": "secondary", "REQUESTED": "warning",
    # marketing
    "IN_REVIEW": "warning", "REVISION": "info", "SCHEDULED": "primary", "PUBLISHED": "success", "PAUSED": "warning", "API": "primary", "MANUAL": "secondary",
    # targets
    "PENDING": "warning", "NEW": "secondary", "CONTACTED": "info", "QUALIFIED": "primary", "DEMO": "primary", "PROPOSAL": "warning", "NEGOTIATION": "warning", "WON": "success", "LOST": "danger", "OVERDUE": "danger", "ACHIEVED": "success", "ON_TRACK": "info", "AT_RISK": "warning", "MISSED": "danger",
}


@register.filter
def rich_text(value):
    """Task descriptions: CKEditor HTML (sanitised) or older plain text (escaped, line breaks kept)."""
    from core.richtext import render_rich_text

    return render_rich_text(value)


@register.filter
def inr(value):
    try:
        return f"Rs. {inr_format(value)}"
    except Exception:
        return "-"


@register.filter
def badge(value, label=None):
    key = str(value)
    text = (label or key).replace("_", " ").title()
    cls = BADGE.get(key, "secondary")
    return mark_safe(f'<span class="badge bg-{cls} status-badge">{text}</span>')


@register.filter
def get_item(mapping, key):
    try:
        return mapping.get(key)
    except Exception:
        return None


@register.simple_tag(takes_context=True)
def qs_without_page(context):
    """Query string for pagination links that preserves filters."""
    q = context["request"].GET.copy()
    q.pop("page", None)
    return q.urlencode()


@register.simple_tag
def tfmt(target, value):
    """Format a target figure: rupees for money targets, plain count for admission targets."""
    from targets.services import fmt

    return fmt(target, value)


@register.filter
def pct_class(status):
    return {"ACHIEVED": "bg-success", "ON_TRACK": "bg-e2e", "AT_RISK": "bg-warning", "MISSED": "bg-danger"}.get(status, "bg-secondary")


@register.filter
def status_label(value):
    return str(value).replace("_", " ").title()


@register.filter
def hm(seconds):
    """Seconds -> '7h 05m'."""
    try:
        s = int(seconds or 0)
    except (TypeError, ValueError):
        return "-"
    return f"{s // 3600}h {s % 3600 // 60:02d}m"


@register.filter
def pillcode(code):
    """Attendance code -> coloured pill."""
    if not code:
        return ""
    return mark_safe(f'<span class="code-pill c-{code}">{code}</span>')