from django.conf import settings
from django.contrib.auth.models import AbstractUser, Group, UserManager as DjangoUserManager
from django.db import models

from core import roles as R


class Team(models.Model):
    name = models.CharField(max_length=100, unique=True)
    head = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="headed_teams")
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


def _role_q(value):
    """role == X (primary OR additional role)."""
    return models.Q(role=value) | models.Q(extra_roles__contains=f",{value},")


def _role_in_q(values):
    q = models.Q(role__in=list(values))
    for v in values:
        q |= models.Q(extra_roles__contains=f",{v},")
    return q


def _rewrite_q(q):
    new = models.Q()
    new.connector, new.negated = q.connector, q.negated
    for child in q.children:
        if isinstance(child, models.Q):
            new.children.append(_rewrite_q(child))
        elif child[0] == "role":
            new.children.append(_role_q(child[1]))
        elif child[0] == "role__in":
            new.children.append(_role_in_q(child[1]))
        else:
            new.children.append(child)
    return new


class RoleQuerySet(models.QuerySet):
    """People can hold several roles (primary + additional). Every `role=` / `role__in=` lookup on User therefore also matches additional roles,
    so approvers, notification recipients, assignable people etc. are found whichever hat they are wearing."""

    def _expand(self, args, kwargs):
        args = [_rewrite_q(a) if isinstance(a, models.Q) else a for a in args]
        extra = []
        rest = {}
        for k, v in kwargs.items():
            if k == "role":
                extra.append(_role_q(v))
            elif k == "role__in":
                extra.append(_role_in_q(v))
            else:
                rest[k] = v
        return args + extra, rest

    def filter(self, *args, **kwargs):
        a, k = self._expand(args, kwargs)
        return super().filter(*a, **k)

    def exclude(self, *args, **kwargs):
        a, k = self._expand(args, kwargs)
        return super().exclude(*a, **k)


class UserManager(DjangoUserManager):
    def get_queryset(self):
        return RoleQuerySet(self.model, using=self._db)

    def create_superuser(self, username, email=None, password=None, **extra_fields):
        extra_fields.setdefault("role", R.FOUNDER)
        return super().create_superuser(username, email, password, **extra_fields)



def _code_state(intern):
    import re

    from core.models import Sequence  # lazy: core.models is loaded after accounts

    pattern = re.compile(r"^E2E-I(\d+)$" if intern else r"^E2E-(?:EMP-)?(\d+)$")
    name = "intern_code" if intern else "staff_code"
    used = [int(m.group(1)) for c in User.objects.exclude(employee_code="").values_list("employee_code", flat=True) if (m := pattern.match(c))]
    seq = Sequence.objects.filter(name=name, scope="all").first()
    return name, max(used + [seq.last_value if seq else 0])


def _fmt(n, intern):
    return f"E2E-I{n:02d}" if intern else f"E2E-{n:02d}"


def peek_employee_code(intern=False):
    """The ID the next employee / intern would get (shown in the form; nothing is reserved)."""
    return _fmt(_code_state(intern)[1] + 1, intern)


def next_employee_code(intern=False):
    """Employees get E2E-01, E2E-02 ...; interns get E2E-I01, E2E-I02 ... (separate counters).
    The counter continues from the highest number already used (including old E2E-EMP-0005 style IDs)."""
    from core.models import Sequence

    while True:
        name, top = _code_state(intern)
        Sequence.objects.update_or_create(name=name, scope="all", defaults={"last_value": top})
        code = _fmt(Sequence.next(name, "all"), intern)
        if not User.objects.filter(employee_code=code).exists():
            return code


class User(AbstractUser):
    role = models.CharField("Primary role", max_length=20, choices=R.CHOICES, default=R.BDE)
    extra_roles = models.CharField("Additional roles", max_length=200, blank=True, default="", help_text="Stored as ,ROLE,ROLE, - use the form to change it.")
    phone = models.CharField(max_length=15, blank=True)
    team = models.ForeignKey(Team, null=True, blank=True, on_delete=models.SET_NULL, related_name="members")
    photo = models.ForeignKey("core.UploadedDocument", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")  # profile picture

    # --- HR profile -------------------------------------------------------
    employee_code = models.CharField(max_length=20, blank=True, db_index=True)
    designation = models.CharField(max_length=80, blank=True)
    joining_date = models.DateField(null=True, blank=True)
    reports_to = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="direct_reports",
                                   help_text="Reporting person: first approver of leave/permission requests and the person who allocates tasks.")
    shift_start = models.TimeField("Login time", null=True, blank=True, help_text="Expected check-in time. Leave empty to use the company working hours (HR Settings).")
    shift_end = models.TimeField("Logout time", null=True, blank=True, help_text="Expected check-out time. Leave empty to use the company working hours.")
    internship_start = models.DateField("Internship start date", null=True, blank=True)
    internship_end = models.DateField("Internship end date", null=True, blank=True, help_text="Founder, Manager, HR and the reporting person are reminded during the last 15 days.")
    date_of_birth = models.DateField(null=True, blank=True, help_text="Used only for the 'Wish Happy Birthday' reminder (name only is shown).")
    ACTIVE_EMP, PROBATION, NOTICE, INACTIVE_EMP = "ACTIVE", "PROBATION", "NOTICE", "INACTIVE"
    EMPLOYMENT_STATUSES = [(ACTIVE_EMP, "Active"), (PROBATION, "Probation"), (NOTICE, "Serving notice"), (INACTIVE_EMP, "Inactive / exited")]
    employment_status = models.CharField(max_length=10, choices=EMPLOYMENT_STATUSES, default=ACTIVE_EMP)
    WFO, WFH = "WFO", "WFH"
    WORK_MODES = [(WFO, "Work From Office (GPS + office geofence)"), (WFH, "Work From Home (no GPS needed)")]
    work_mode = models.CharField("Work mode", max_length=3, choices=WORK_MODES, default=WFO,
                                 help_text="Default mode. A WFO employee who needs to work from home on a day must raise a Work-from-home request "
                                           "(reporting person, HR, Manager and Founder must all approve).")
    track_attendance = models.BooleanField(default=True, help_text="Untick for people who do not check in (they are left out of attendance and payroll sheets).")

    # --- account approval (a Manager-created account stays inactive until the Founder approves it) ---
    APPROVED, PENDING, REJECTED = "APPROVED", "PENDING", "REJECTED"
    APPROVAL_STATUSES = [(APPROVED, "Approved"), (PENDING, "Awaiting Founder approval"), (REJECTED, "Rejected")]
    approval_status = models.CharField(max_length=10, choices=APPROVAL_STATUSES, default=APPROVED, db_index=True)
    created_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    approved_at = models.DateTimeField(null=True, blank=True)
    approval_note = models.CharField(max_length=255, blank=True)
    must_change_password = models.BooleanField(default=False)

    objects = UserManager()

    class Meta:
        ordering = ["first_name", "username"]

    def __str__(self):
        return self.get_full_name() or self.username

    # Dual-role helpers ----------------------------------------------------
    @property
    def is_intern(self):
        """Interns have IDs like E2E-I01 (the Employee / Intern choice at creation decides this, not the role)."""
        import re

        return bool(re.match(r"^E2E-I\d", self.employee_code or "", re.I))

    @property
    def extra_role_list(self):
        return [r for r in (self.extra_roles or "").split(",") if r]

    @property
    def role_set(self):
        """Every role this ACCOUNT holds (the primary one even while another role is active in this session)."""
        primary = getattr(self, "_primary_role", None) or self.role
        return {primary, *self.extra_role_list}

    @property
    def primary_role(self):
        return getattr(self, "_primary_role", None) or self.role

    def has_role(self, *roles):
        return bool(self.role_set & set(roles))

    def set_extra_roles(self, roles):
        roles = sorted({r for r in roles if r and r != self.primary_role})
        self.extra_roles = ("," + ",".join(roles) + ",") if roles else ""

    def role_names(self):
        labels = dict(R.CHOICES)
        return [labels[r] for r in [self.primary_role, *self.extra_role_list] if r in labels]

    # Role helpers -------------------------------------------------------
    @property
    def is_founder(self):
        return self.role == R.FOUNDER

    @property
    def is_manager(self):
        return self.role == R.MANAGER

    @property
    def is_bde_head(self):
        return self.role == R.BDE_HEAD

    @property
    def is_bde(self):
        return self.role == R.BDE

    @property
    def is_finance(self):
        return self.role == R.FINANCE

    @property
    def is_hr(self):
        return self.role == R.HR

    @property
    def is_student(self):
        return self.role == R.STUDENT

    @property
    def is_staff_member(self):
        """True for anyone who works for the organisation (not a student)."""
        return self.role in R.STAFF

    def save(self, *args, **kwargs):
        if getattr(self, "_primary_role", None):  # a session-level "active role" must never be written to the database
            self.role = self._primary_role
        if not self.employee_code and self.role in R.STAFF:
            self.employee_code = next_employee_code(intern=self.role in R.INTERN_ROLES)
        super().save(*args, **kwargs)
        # Mirror the role into a Django Group so Django's permission machinery / admin can use it.
        group, _ = Group.objects.get_or_create(name=self.get_role_display())
        if list(self.groups.values_list("pk", flat=True)) != [group.pk]:
            self.groups.set([group])