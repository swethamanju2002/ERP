"""Payroll from attendance.

net pay      = earned gross + sales incentive (from targets that ended this month) - fixed deductions
earned gross = monthly gross x paid days / days in month
paid days    = days in month - loss-of-pay days
loss of pay  = absent days (no hours, short hours, unapproved absence) + approved leave beyond the paid-leave allowance of the financial year
Week-offs, holidays and compensatory leave never reduce pay; permission hours within the monthly limit do not either, but approved permission hours ABOVE the monthly limit count as loss of pay (hours / full-day hours). Fixed deductions (PF, tax, other) are not pro-rated.
"""
import calendar
from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from accounts.models import User
from core.emailing import queue_email, site_url
from core.utils import fy_bounds, q2, today
from . import services
from .models import HRSettings, Payslip, Request, SalaryStructure


def compute(user, year, month, cfg=None):
    """Return the payslip numbers for one employee (does not save)."""
    cfg = cfg or HRSettings.load()
    sal = SalaryStructure.objects.get(user=user)
    start, end = services.month_range(year, month)
    dim = calendar.monthrange(year, month)[1]
    summ = services.month_grid(user, year, month)["summary"]
    fy_start, _ = fy_bounds(start)
    leave_this = sum(services.leave_days_in_range([user.pk], start, end, (Request.LEAVE,), cfg)[user.pk].values(), Decimal("0"))
    used_before = Decimal("0")
    if fy_start < start:
        prev_end = start - timedelta(days=1)
        used_before = sum(services.leave_days_in_range([user.pk], fy_start, prev_end, (Request.LEAVE,), cfg)[user.pk].values(), Decimal("0"))
    allowance_left = max(Decimal(cfg.annual_paid_leave) - used_before, Decimal("0"))
    paid_leave = min(leave_this, allowance_left)
    unpaid_leave = leave_this - paid_leave
    absent = Decimal(summ.get("absent", 0))
    perm_lop = Decimal("0")
    if cfg.monthly_permission_hours:
        from django.db.models import Sum

        hrs = Request.objects.filter(user=user, kind=Request.PERMISSION, status=Request.APPROVED, from_date__gte=start, from_date__lte=end).aggregate(t=Sum("hours"))["t"] or Decimal("0")
        extra = max(hrs - cfg.monthly_permission_hours, Decimal("0"))
        if extra and cfg.full_day_hours:
            perm_lop = (extra / Decimal(cfg.full_day_hours)).quantize(Decimal("0.1"))
    lop = min(absent + unpaid_leave + perm_lop, Decimal(dim))
    paid_days = Decimal(dim) - lop
    ratio = paid_days / Decimal(dim)
    basic, hra, allow = q2(sal.basic * ratio), q2(sal.hra * ratio), q2(sal.allowances * ratio)
    gross = basic + hra + allow
    from targets.services import incentives_for_user  # sales incentive earned on targets that ended inside this month

    items = incentives_for_user(user, start, end)
    incentive = q2(sum((a for _, a in items), Decimal("0")))
    incentive_note = "; ".join(f"{t.scope_label} {t.period_label}: {t.incentive_percent.normalize():f}% incentive = Rs. {a}" for t, a in items)[:255]
    net = max(gross + incentive - sal.pf_deduction - sal.tax_deduction - sal.other_deduction, Decimal("0.00"))
    return {
        "days_in_month": dim, "present_days": Decimal(summ.get("present", 0)), "paid_leave_days": paid_leave + Decimal(summ.get("comp_leave", 0)),
        "lop_days": lop, "paid_days": paid_days, "basic": basic, "hra": hra, "allowances": allow, "gross": gross, "incentive": incentive, "incentive_note": incentive_note,
        "pf_deduction": sal.pf_deduction, "tax_deduction": sal.tax_deduction, "other_deduction": sal.other_deduction, "net": q2(net),
    }


@transaction.atomic
def generate(year, month, actor, users=None):
    """Create/refresh DRAFT payslips for everyone with a salary structure. Finalised payslips are never touched."""
    if (year, month) > (today().year, today().month):
        raise ValueError("Payroll cannot be generated for a future month.")
    cfg = HRSettings.load()
    users = users or User.objects.filter(is_active=True, salary__isnull=False)
    made = skipped = 0
    for u in users:
        existing = Payslip.objects.filter(user=u, year=year, month=month).first()
        if existing and existing.status == Payslip.FINAL:
            skipped += 1
            continue
        vals = compute(u, year, month, cfg)
        Payslip.objects.update_or_create(user=u, year=year, month=month, defaults={**vals, "status": Payslip.DRAFT, "generated_by": actor, "generated_at": timezone.now()})
        made += 1
    return made, skipped


@transaction.atomic
def finalize(year, month, actor):
    qs = Payslip.objects.filter(year=year, month=month, status=Payslip.DRAFT).select_related("user")
    n = 0
    for p in qs:
        p.status, p.finalized_by, p.finalized_at = Payslip.FINAL, actor, timezone.now()
        p.save(update_fields=["status", "finalized_by", "finalized_at"])
        if p.user.email:
            queue_email(to=p.user.email, subject=f"Payslip for {calendar.month_name[month]} {year}", heading="Your payslip is ready",
                        lines=[f"Your payslip for {calendar.month_name[month]} {year} is available in the ERP."], action_url=site_url(f"/hr/payslips/{p.pk}/"),
                        action_label="View payslip", email_type="PAYSLIP", related_type="Payslip", related_id=p.pk)
        n += 1
    return n