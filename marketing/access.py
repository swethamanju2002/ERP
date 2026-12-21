"""Who may see / change what. Every view calls these - button visibility is never the only protection."""
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from core import roles as R
from .models import ApprovalStep, Campaign, ContentItem

SEE_ALL = (R.FOUNDER, R.MANAGER, R.MARKETING_LEAD)


def visible_content(user):
    qs = ContentItem.objects.select_related("created_by", "assigned_to", "campaign")
    if user.role in SEE_ALL:
        return qs
    if user.role == R.TEAM_LEAD:  # own work + the work of the people who report to them + anything waiting for / decided by them
        return qs.filter(Q(created_by=user) | Q(assigned_to=user) | Q(created_by__reports_to=user) | Q(assigned_to__reports_to=user))
    return qs.filter(Q(created_by=user) | Q(assigned_to=user))


def visible_campaigns(user):
    qs = Campaign.objects.select_related("created_by")
    if user.role in SEE_ALL:
        return qs
    return qs.filter(Q(created_by=user) | Q(team=user) | Q(created_by__reports_to=user)).distinct()


def get_content_or_403(user, pk):
    from django.shortcuts import get_object_or_404

    item = get_object_or_404(ContentItem.objects.select_related("created_by", "assigned_to", "campaign"), pk=pk)
    if not visible_content(user).filter(pk=item.pk).exists() and not ApprovalStep.objects.filter(content=item, designated=user).exists():
        raise PermissionDenied
    return item


def get_campaign_or_403(user, pk):
    from django.shortcuts import get_object_or_404

    c = get_object_or_404(Campaign.objects.select_related("created_by"), pk=pk)
    if not visible_campaigns(user).filter(pk=c.pk).exists():
        raise PermissionDenied
    return c


def can_edit_content(user, item):
    """Creator, assignee and the Marketing Team Lead may edit. Editing frozen content cancels its approvals (enforced in the model)."""
    return user.pk in (item.created_by_id, item.assigned_to_id) or user.role == R.MARKETING_LEAD


def can_delete_content(user, item):
    return item.status in (item.DRAFT, item.REVISION, item.REJECTED) and (user.pk == item.created_by_id or user.role == R.FOUNDER)


def can_publish(user):
    """Scheduling / recording publication. Interns can never do this; the content itself must also be fully approved (checked separately)."""
    return user.role in R.MARKETING_PUBLISHERS


def can_plan(user):
    return user.role in R.MARKETING_PLANNERS


def require(cond):
    if not cond:
        raise PermissionDenied
