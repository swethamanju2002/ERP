"""Who may see whom: one place for team membership so availability, reports and approvals agree."""
from accounts.models import User
from core import roles as R


def subordinate_ids(user, include_self=False):
    """Everyone below `user`: reports (direct and indirect) plus members of any team the user heads."""
    seen, frontier = set(), {user.pk}
    while frontier:
        nxt = set(User.objects.filter(reports_to_id__in=frontier, is_active=True).values_list("pk", flat=True)) - seen - {user.pk}
        seen |= nxt
        frontier = nxt
    seen |= set(User.objects.filter(team__head=user, is_active=True).values_list("pk", flat=True)) - {user.pk}
    if include_self:
        seen.add(user.pk)
    return seen


def department_ids(user):
    """Department heads (e.g. Technical Lead) see everyone in their whole department, whichever team lead those people report to."""
    roles = R.DEPARTMENT_HEADS.get(user.role)
    if not roles:
        return set()
    return set(User.objects.filter(role__in=roles, is_active=True).values_list("pk", flat=True)) - {user.pk}


def teammate_ids(user):
    """Own team: yourself, your reporting person, people with the same reporting person / team, and everyone below you."""
    ids = subordinate_ids(user, include_self=True) | department_ids(user)
    if user.reports_to_id:
        ids.add(user.reports_to_id)
        ids |= set(User.objects.filter(reports_to_id=user.reports_to_id, is_active=True).values_list("pk", flat=True))
    if user.team_id:
        ids |= set(User.objects.filter(team_id=user.team_id, is_active=True).values_list("pk", flat=True))
    return ids


def visible_staff(user):
    """Staff accounts this person may see on the availability page."""
    qs = User.objects.filter(is_active=True, role__in=R.STAFF)
    if user.role in R.HR_VIEWERS:
        return qs
    return qs.filter(pk__in=teammate_ids(user))


def report_members(user):
    """People whose weekly / monthly performance this user may read (never the user's own row)."""
    qs = User.objects.filter(is_active=True, role__in=R.STAFF, track_attendance=True)
    if user.role in R.HR_VIEWERS:
        return qs
    return qs.filter(pk__in=subordinate_ids(user) | department_ids(user))