"""Verified client money. Kept apart from finance.metrics on purpose: student fees and client project money are reported separately."""
from decimal import Decimal

from django.db.models import Q

from core import roles as R
from core.utils import D

from .models import Client


def scope_clients(user, qs):
    if user.role in (R.FOUNDER, R.MANAGER, R.FINANCE):
        return qs
    if user.role == R.BDE_HEAD:
        return qs.filter(Q(created_by=user) | Q(created_by__team__head=user)).distinct()
    if user.role == R.BDE:
        return qs.filter(created_by=user)
    return qs.none()


def collection_entries(start=None, end=None, *, clients=None, bde=None, team=None):
    """[(date, client, kind, amount, method, reference)] of VERIFIED client money in the period."""
    from .models import ClientPayment

    clients = Client.objects.all() if clients is None else clients
    clients = clients.filter(status=Client.APPROVED)
    if bde:
        clients = clients.filter(created_by=bde)
    if team:
        clients = clients.filter(created_by__team=team)
    qs = ClientPayment.objects.filter(client__in=clients, status=ClientPayment.VERIFIED).select_related("client", "client__created_by", "installment")
    if start:
        qs = qs.filter(paid_on__gte=start)
    if end:
        qs = qs.filter(paid_on__lte=end)
    rows = [(p.paid_on, p.client, "Advance" if p.is_advance else (f"Instalment #{p.installment.number}" if p.installment_id else "Payment"), D(p.amount), p.get_method_display(), p.reference)
            for p in qs]
    return sorted(rows, key=lambda r: (r[0], r[1].pk))


def client_collections(start, end, *, bde=None, team=None):
    return sum((r[3] for r in collection_entries(start, end, bde=bde, team=team)), Decimal("0.00"))