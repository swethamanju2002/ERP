"""IT Training / IT Services selector. The choice lives in the session and decides which sidebar, dashboard, lists and reports the user sees."""
from . import roles as R

TRAINING, SERVICES = "TRAINING", "SERVICES"
CHOICES = [(TRAINING, "IT Training"), (SERVICES, "IT Services")]
SWITCH_ROLES = (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)  # everyone else only ever works on IT Training / company-wide pages

# sidebar entries (by URL name) that belong to only one business; everything else is shared
SERVICES_ONLY = {
    "admissions:client_list", "admissions:client_create", "admissions:client_manager_queue", "admissions:client_founder_center", "admissions:client_payment_queue",
    "admissions:client_ledger", "admissions:client_bills", "admissions:client_plans", "admissions:client_upcoming", "admissions:client_overdue", "admissions:client_reminders",
}
TRAINING_ONLY = {
    "admissions:list", "admissions:create", "admissions:manager_queue", "admissions:founder_center", "admissions:course_list", "finance:payment_queue", "finance:ledger",
    "finance:refund_list", "invoices:list", "emi:plan_list", "emi:upcoming", "emi:overdue", "emi:reminders",
}


def current(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated or user.role not in SWITCH_ROLES:
        return TRAINING
    return request.session.get("business") if request.session.get("business") in (TRAINING, SERVICES) else TRAINING


# The selector is shown only on pages whose content depends on the choice (dashboard, admissions / clients, fees, EMI, reports, targets).
SWITCH_PAGES = ("/admissions/", "/emi/", "/invoices/", "/finance/payments/", "/finance/ledger/", "/finance/refunds/", "/reports/", "/targets/")


def switch_applies(path):
    return path == "/" or path.startswith(SWITCH_PAGES)


# Same page on the other side: Upcoming EMI <-> Upcoming EMI, Payment Verification <-> Payment Verification, ...
PAIRS = {
    "admissions:list": "admissions:client_list", "admissions:create": "admissions:client_create", "admissions:manager_queue": "admissions:client_manager_queue",
    "admissions:founder_center": "admissions:client_founder_center", "finance:payment_queue": "admissions:client_payment_queue", "finance:ledger": "admissions:client_ledger",
    "invoices:list": "admissions:client_bills", "emi:plan_list": "admissions:client_plans", "emi:upcoming": "admissions:client_upcoming", "emi:overdue": "admissions:client_overdue",
    "emi:reminders": "admissions:client_reminders",
}
TO_TRAINING = {v: k for k, v in PAIRS.items()}
# detail / child pages fall back to the list of the same area


def equivalent(path, target):
    """URL to open after switching to `target`: the matching page if there is one, the same page if it is shared (reports, targets, dashboard), else the list of the same area."""
    from urllib.parse import urlparse

    from django.urls import resolve, reverse
    from django.urls.exceptions import Resolver404

    try:
        match = resolve(urlparse(path).path)
    except Resolver404:
        return reverse("core:home")
    name, ns = match.view_name, match.namespace
    is_services = name in SERVICES_ONLY or name.startswith("admissions:client_")
    is_training = name in TRAINING_ONLY or (not is_services and ns in ("admissions", "emi", "invoices", "finance") and name not in SHARED_PAGES)
    if not (is_services or is_training):
        return path  # shared page (dashboard, reports, targets, HR ...): stay where you are
    if (target == SERVICES) == is_services:
        return path  # already on a page of that business
    table = PAIRS if target == SERVICES else TO_TRAINING
    if name in table:
        return reverse(table[name])
    area = {"emi": "emi:plan_list", "invoices": "invoices:list", "finance": "finance:payment_queue"}.get(ns, "admissions:list")
    if name.startswith("admissions:client_"):
        area = "admissions:list"
    if name == "admissions:client_payment_reverse":
        area = "finance:ledger"
    return reverse(PAIRS[area] if target == SERVICES else area)


SHARED_PAGES = {"finance:expense_list", "finance:expense_create", "finance:expense_detail", "finance:expense_action", "finance:expense_queue", "finance:category_list", "finance:category_form"}