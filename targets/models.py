from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q


class Target(models.Model):
    ORG, TEAM, BDE = "ORG", "TEAM", "BDE"
    SCOPES = [(ORG, "Organisation"), (TEAM, "BDE Team"), (BDE, "Individual BDE")]
    REVENUE, ADMISSIONS, EMI_COLLECTION, EXPENSE_BUDGET, CLIENT_REVENUE = "REVENUE", "ADMISSIONS", "EMI_COLLECTION", "EXPENSE_BUDGET", "CLIENT_REVENUE"
    METRICS = [
        (REVENUE, "Revenue (verified collections)"), (ADMISSIONS, "Approved admissions"),
        (EMI_COLLECTION, "EMI collections"), (EXPENSE_BUDGET, "Expense budget (paid expenses)"),
        (CLIENT_REVENUE, "Client revenue (verified client collections)"),
    ]
    WEEK, MONTH, YEAR = "WEEK", "MONTH", "YEAR"
    PERIODS = [(WEEK, "Weekly (Mon-Sun)"), (MONTH, "Monthly"), (YEAR, "Annual (financial year)")]

    scope = models.CharField(max_length=5, choices=SCOPES, default=TEAM)
    team = models.ForeignKey("accounts.Team", null=True, blank=True, on_delete=models.CASCADE, related_name="targets")
    bde = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE, related_name="targets")
    course = models.ForeignKey("admissions.Course", null=True, blank=True, on_delete=models.CASCADE, related_name="targets")
    metric = models.CharField(max_length=15, choices=METRICS, default=REVENUE)
    period_type = models.CharField(max_length=5, choices=PERIODS, default=MONTH)
    period_start = models.DateField(db_index=True)
    period_end = models.DateField()
    target_value = models.DecimalField(max_digits=14, decimal_places=2)
    incentive_percent = models.DecimalField("Incentive (% of revenue achieved)", max_digits=5, decimal_places=2, default=Decimal("0.00"),
                                            help_text="Paid on the verified revenue achieved, once the minimum achievement below is reached. Goes into the salary of the BDE (or the team's BDE Lead for a team target).")
    incentive_min_achievement = models.DecimalField("Minimum achievement for incentive (%)", max_digits=5, decimal_places=2, default=Decimal("100.00"))

    achieved_notified_at = models.DateTimeField(null=True, blank=True)
    warning_notified_at = models.DateTimeField(null=True, blank=True)
    missed_notified_at = models.DateTimeField(null=True, blank=True)

    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-period_start", "scope", "id"]
        constraints = [
            models.CheckConstraint(condition=Q(target_value__gt=0), name="target_value_positive"),
            models.CheckConstraint(condition=Q(period_end__gte=models.F("period_start")), name="target_period_valid"),
            models.UniqueConstraint(
                fields=["scope", "team", "bde", "course", "metric", "period_type", "period_start"],
                name="uniq_target_scope_period", nulls_distinct=False,
            ),
        ]

    def __str__(self):
        return f"{self.scope_label} {self.get_metric_display()} {self.period_label}"

    @property
    def period_label(self):
        if self.period_type == self.WEEK:
            return f"week {self.period_start:%d %b} - {self.period_end:%d %b %Y}"
        if self.period_type == self.YEAR:
            return f"FY {self.period_start:%Y}-{self.period_end:%y}"
        return f"{self.period_start:%b %Y}"

    @property
    def scope_label(self):
        if self.scope == self.TEAM and self.team:
            return f"Team {self.team.name}"
        if self.scope == self.BDE and self.bde:
            return f"BDE {self.bde}"
        return "Organisation"

    @property
    def is_money(self):
        return self.metric != self.ADMISSIONS