"""Small shared helpers: Decimal money, dates, financial-year logic, pagination."""
import calendar
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
from django.core.paginator import Paginator
from django.utils import timezone

TWO = Decimal("0.01")
ZERO = Decimal("0.00")


def D(value):
    """Convert anything to Decimal safely (never via float)."""
    if value is None or value == "":
        return Decimal("0")
    if isinstance(value, Decimal):
        return value
    return Decimal(str(value))


def q2(value):
    return D(value).quantize(TWO, rounding=ROUND_HALF_UP)


def today():
    return timezone.localdate()


def month_bounds(d):
    return d.replace(day=1), d.replace(day=calendar.monthrange(d.year, d.month)[1])


def add_months(d, n):
    m = d.month - 1 + n
    y = d.year + m // 12
    m = m % 12 + 1
    return d.replace(year=y, month=m, day=min(d.day, calendar.monthrange(y, m)[1]))


def fy_start_year(d):
    """Indian financial year runs 1 April - 31 March."""
    return d.year if d.month >= 4 else d.year - 1


def fy_label(d):
    y = fy_start_year(d)
    return f"{y}-{str(y + 1)[-2:]}"


def fy_bounds(d):
    y = fy_start_year(d)
    return date(y, 4, 1), date(y + 1, 3, 31)


def pct(actual, target):
    """Achievement % = actual / target x 100; zero target is handled safely."""
    target = D(target)
    if target <= 0:
        return Decimal("0.0")
    return (D(actual) / target * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)


def get_client_ip(request):
    if getattr(settings, "TRUST_PROXY_HEADERS", False):
        fwd = request.META.get("HTTP_X_FORWARDED_FOR")
        if fwd:
            return fwd.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR")


def paginate(request, qs, per_page=20):
    return Paginator(qs, per_page).get_page(request.GET.get("page"))


def fmt_hm(hours):
    """Decimal hours -> '1 h 44 m' (exact to the minute), '2 h', '45 m'."""
    from decimal import Decimal

    mins = int((Decimal(str(hours or 0)) * 60).quantize(Decimal("1")))
    h, m = divmod(mins, 60)
    return " ".join(x for x in (f"{h} h" if h else "", f"{m} m" if m else "") if x) or "0 m"


def span_hours(start_time, end_time):
    """Exact hours between two clock times of the same day (1:33 PM -> 5:17 PM = 1.7333 h = 1 h 44 m)."""
    from decimal import Decimal

    mins = (end_time.hour * 60 + end_time.minute) - (start_time.hour * 60 + start_time.minute)
    return (Decimal(mins) / Decimal(60)).quantize(Decimal("0.0001"))


def inr_format(value):
    """Indian digit grouping, e.g. 1234567.5 -> 12,34,567.50"""
    v = q2(value)
    sign = "-" if v < 0 else ""
    whole, frac = f"{abs(v):.2f}".split(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    return f"{sign}{whole}.{frac}"


def parse_int_list(text, default=()):
    out = []
    for part in str(text or "").replace(";", ",").split(","):
        part = part.strip()
        if part.lstrip("-").isdigit():
            out.append(int(part))
    return out or list(default)