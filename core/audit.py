from django.utils import timezone

from .models import ApprovalRecord, AuditLog
from .utils import get_client_ip


def log_audit(action, *, actor=None, obj=None, object_type="", object_id="", previous=None, new=None, comment="", request=None, ip=None):
    if request is not None:
        if actor is None and getattr(request, "user", None) is not None and request.user.is_authenticated:
            actor = request.user
        ip = ip or get_client_ip(request)
    if obj is not None:
        object_type = object_type or obj.__class__.__name__
        object_id = object_id or str(obj.pk)
    return AuditLog.objects.create(
        actor=actor,
        actor_label=(actor.get_username() if actor else "")[:150],
        action=action,
        object_type=object_type,
        object_id=str(object_id),
        previous_values=previous,
        new_values=new,
        ip_address=ip,
        comment=comment or "",
    )


def record_approval(object_type, obj, actor, stage, action, from_status="", to_status="", comment="", label=""):
    return ApprovalRecord.objects.create(
        object_type=object_type,
        object_id=obj.pk,
        object_label=label or str(obj)[:100],
        stage=stage,
        action=action,
        from_status=from_status,
        to_status=to_status,
        actor=actor,
        actor_label=(actor.get_username() if actor else "system")[:150],
        comment=comment or "",
        created_at=timezone.now(),
    )
