from django.urls import reverse

from . import roles as R
from .models import OrganizationSettings

ALL = tuple(code for code, _ in R.CHOICES)

# (section, label, url name, icon, roles)
NAV = [
    ("Main", "Dashboard", "core:home", "speedometer2", ALL),
    ("Main", "Notifications", "core:notifications", "bell", ALL),
    ("IT Training", "Admissions", "admissions:list", "mortarboard", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)),
    ("IT Training", "New Admission", "admissions:create", "plus-circle", R.ADMISSION_CREATORS),
    ("IT Training", "Manager Queue", "admissions:manager_queue", "inbox", (R.MANAGER,)),
    ("IT Training", "Founder Approval Center", "admissions:founder_center", "patch-check", (R.FOUNDER,)),
    ("IT Training", "Courses", "admissions:course_list", "journal-bookmark", R.COURSE_VIEWERS),
    ("Training Fees & EMI", "Payment Verification", "finance:payment_queue", "shield-check", (R.FOUNDER, R.FINANCE)),
    ("Training Fees & EMI", "Financial Ledger", "finance:ledger", "journal-text", (R.FOUNDER, R.FINANCE)),
    ("Training Fees & EMI", "Refunds", "finance:refund_list", "arrow-counterclockwise", (R.FOUNDER, R.FINANCE, R.MANAGER)),
    ("Training Fees & EMI", "Invoices & Receipts", "invoices:list", "file-earmark-text", (R.FOUNDER, R.MANAGER, R.FINANCE)),
    ("Training Fees & EMI", "EMI Plans", "emi:plan_list", "calendar2-check", (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD, R.BDE)),
    ("Training Fees & EMI", "Upcoming EMI", "emi:upcoming", "calendar-event", (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD, R.BDE)),
    ("Training Fees & EMI", "Overdue EMI", "emi:overdue", "exclamation-triangle", (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD, R.BDE)),
    ("Training Fees & EMI", "Reminder History", "emi:reminders", "bell", (R.FOUNDER, R.MANAGER, R.FINANCE)),
    ("IT Services", "Clients", "admissions:client_list", "briefcase", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)),
    ("IT Services", "New Client", "admissions:client_create", "building-add", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE)),
    ("IT Services", "Manager Queue", "admissions:client_manager_queue", "inbox", (R.MANAGER,)),
    ("IT Services", "Founder Approval Center", "admissions:client_founder_center", "patch-check", (R.FOUNDER,)),
    ("Services Fees & EMI", "Payment Verification", "admissions:client_payment_queue", "shield-check", (R.FOUNDER, R.FINANCE)),
    ("Services Fees & EMI", "Financial Ledger", "admissions:client_ledger", "journal-text", (R.FOUNDER, R.FINANCE)),
    ("Services Fees & EMI", "Invoices & Receipts", "admissions:client_bills", "file-earmark-text", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)),
    ("Services Fees & EMI", "EMI Plans", "admissions:client_plans", "calendar2-check", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)),
    ("Services Fees & EMI", "Upcoming EMI", "admissions:client_upcoming", "calendar-event", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)),
    ("Services Fees & EMI", "Overdue EMI", "admissions:client_overdue", "exclamation-triangle", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE, R.FINANCE)),
    ("Services Fees & EMI", "Reminder History", "admissions:client_reminders", "bell", (R.FOUNDER, R.MANAGER, R.FINANCE)),
    ("Company Finance", "Expenses", "finance:expense_list", "receipt", (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD)),
    ("Company Finance", "Expense Queue", "finance:expense_queue", "list-check", (R.FOUNDER, R.MANAGER)),
    ("Sales", "Targets", "targets:list", "bullseye", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE)),
    ("Sales", "Sales Performance", "targets:performance", "graph-up-arrow", (R.FOUNDER, R.MANAGER, R.BDE_HEAD, R.BDE)),
    ("Reports", "Reports", "reports:index", "bar-chart-line", (R.FOUNDER, R.MANAGER, R.FINANCE, R.BDE_HEAD)),
    ("Reports", "Monthly Archives", "core:archives", "archive", (R.FOUNDER, R.FINANCE)),
    ("My Work", "My Attendance", "hr:me", "fingerprint", R.STAFF),
    ("My Work", "My Requests", "hr:requests", "send", R.STAFF),
    ("My Work", "Approvals", "hr:approvals", "check2-square", R.STAFF),
    ("My Work", "On Duty", "hr:onduty", "briefcase", R.STAFF),
    ("My Work", "On-duty Approvals", "hr:onduty_approvals", "check2-circle", R.STAFF),
    ("My Work", "Lunch History", "hr:lunch_history", "cup-hot", R.STAFF),
    ("My Work", "Team Availability", "hr:team_status", "people", R.STAFF),
    ("My Work", "Meetings", "meetings:calendar", "calendar-event", R.STAFF),
    ("My Work", "Team Report", "hr:team_report", "clipboard-data", R.REPORT_VIEWERS),
    ("My Work", "Daily Report", "hr:daily_reports", "journal-check", R.PRODUCTIVITY_VIEWERS),
    ("My Work", "My Tasks", "taskboard:mine", "list-task", R.STAFF),
    ("My Work", "Team Tasks", "taskboard:team", "kanban", R.TEAM_TASK_VIEWERS),
    ("My Work", "My Payslips", "hr:my_payslips", "wallet2", R.STAFF),
    ("HR", "HR Dashboard", "hr:dashboard", "people", R.HR_VIEWERS),
    ("HR", "Attendance Monitor", "hr:attendance", "calendar-check", R.HR_VIEWERS),
    ("HR", "Employees", "hr:employees", "person-badge", R.HR_VIEWERS),
    ("HR", "Interviews", "hr:interviews", "person-lines-fill", R.HR_VIEWERS),
    ("HR", "Salary Structures", "hr:salary_list", "cash-coin", R.PAYROLL_VIEWERS),
    ("HR", "Payroll", "hr:payroll", "receipt-cutoff", R.PAYROLL_VIEWERS),
    ("HR", "Holidays", "hr:holidays", "calendar-heart", R.HR_VIEWERS),
    ("HR", "HR Settings", "hr:settings", "sliders", R.HR_EDITORS),
    ("Leads", "Lead Dashboard", "leads:dashboard", "funnel", R.LEAD_ROLES),
    ("Leads", "All Leads", "leads:list", "list-ul", R.LEAD_ROLES),
    ("Leads", "Follow-ups", "leads:followups", "telephone-outbound", R.LEAD_ROLES),
    ("Leads", "Sales Daily Reports", "leads:daily_reports", "journal-check", R.SALES_REPORT_VIEWERS),
    ("Leads", "Upload Sheet", "leads:import", "upload", R.LEAD_MANAGERS),
    ("Learning", "Trainer Hub", "learning:trainer_hub", "mortarboard", R.TRAINER_ROLES + (R.FOUNDER, R.MANAGER)),
    ("Calls", "Call Recordings", "recordings:list", "mic", R.RECORDING_UPLOADERS + R.RECORDING_MONITORS),
    ("Calls", "Recording Archives", "recordings:archives", "archive", R.RECORDING_MONITORS),
    ("Marketing", "Marketing Dashboard", "marketing:dashboard", "megaphone", R.MARKETING_VIEWERS),
    ("Marketing", "Content", "marketing:content_list", "images", R.MARKETING_VIEWERS),
    ("Marketing", "Content Approvals", "marketing:approvals", "patch-check", (R.TEAM_LEAD, R.MARKETING_LEAD, R.MANAGER, R.FOUNDER)),
    ("Marketing", "Content Calendar", "marketing:calendar", "calendar3", R.MARKETING_VIEWERS),
    ("Marketing", "Publishing", "marketing:publishing", "send-check", R.MARKETING_VIEWERS),
    ("Marketing", "Campaigns", "marketing:campaign_list", "bullseye", R.MARKETING_VIEWERS),
    ("Marketing", "Marketing Tasks", "marketing:tasks", "list-task", R.MARKETING_VIEWERS),
    ("Marketing", "Lead Generation", "marketing:leads", "funnel", R.MARKETING_VIEWERS),
    ("Marketing", "Upload Leads Sheet", "marketing:leads_import", "upload", R.MARKETING_ROLES),
    ("Marketing", "Daily Reports", "marketing:daily_reports", "journal-check", R.MARKETING_VIEWERS),
    ("Marketing", "Intern Performance", "marketing:interns", "mortarboard", R.MARKETING_EVALUATORS + (R.MKT_INTERN,)),
    ("Marketing", "Asset Library", "marketing:library", "folder2-open", R.MARKETING_VIEWERS),
    ("Marketing", "Analytics", "marketing:analytics", "graph-up-arrow", R.MARKETING_PLANNERS + (R.TEAM_LEAD, R.DME)),
    ("Marketing", "Marketing Reports", "marketing:reports", "file-earmark-bar-graph", R.MARKETING_PLANNERS + (R.TEAM_LEAD,)),
    ("Marketing", "Marketing Settings", "marketing:settings", "sliders", (R.FOUNDER,)),
    ("Learning", "Validation Tests", "learning:test_list", "clipboard-check", R.TRAINER_ROLES + (R.FOUNDER, R.MANAGER, R.HR)),
    ("Learning", "Student Projects", "learning:project_list", "folder-check", R.TRAINER_ROLES + (R.FOUNDER, R.MANAGER, R.HR)),
    ("Learning", "Student Leave", "learning:leave_list", "calendar2-x", R.TRAINER_ROLES + (R.FOUNDER, R.MANAGER, R.HR)),
    ("Learning", "Batches", "learning:batch_list", "collection", R.LEARNING_STAFF),
    ("Learning", "Course Syllabus", "learning:syllabus_courses", "journal-text", R.LEARNING_STAFF),
    ("My Learning", "My Attendance", "learning:my_attendance", "calendar-check", (R.STUDENT,)),
    ("My Learning", "My Syllabus", "learning:my_syllabus", "list-check", (R.STUDENT,)),
    ("My Learning", "Validation Results", "learning:my_validations", "clipboard-check", (R.STUDENT,)),
    ("My Learning", "My Projects", "learning:project_list", "folder-check", (R.STUDENT,)),
    ("My Learning", "Leave & Permission", "learning:leave_list", "calendar2-x", (R.STUDENT,)),
    ("Administration", "Users", "accounts:user_list", "people", R.USER_CREATORS),
    ("Administration", "Pending Approvals", "accounts:user_pending", "hourglass-split", (R.FOUNDER,)),
    ("Administration", "Change Approvals", "core:changes", "shield-check", (R.FOUNDER, R.MANAGER)),
    ("Administration", "Teams", "accounts:team_list", "diagram-3", (R.FOUNDER,)),
    ("Administration", "Email Logs", "core:email_logs", "envelope-check", (R.FOUNDER, R.TECH_ADMIN, R.FINANCE)),
    ("Administration", "Audit Logs", "core:audit_logs", "clipboard-data", (R.FOUNDER, R.TECH_ADMIN)),
    ("Administration", "Settings", "core:settings_home", "gear", (R.FOUNDER, R.TECH_ADMIN)),
]


MOBILE_TAB_CANDIDATES = (  # (url name, label, bootstrap icon)
    ("core:home", "Home", "house-door"), ("taskboard:mine", "Tasks", "list-task"), ("hr:me", "Attendance", "fingerprint"),
    ("hr:requests", "Requests", "send"), ("admissions:list", "Admissions", "mortarboard"), ("core:notifications", "Alerts", "bell"),
)
NO_PREFIX_MATCH = {"core:home", "hr:dashboard", "taskboard:mine", "leads:dashboard", "marketing:dashboard"}  # their URL is a prefix of sibling pages


_ASSET_V = {"v": None, "t": 0}


def _asset_version():
    """Changes whenever app.js / app.css change, so browsers never keep serving an old copy after an update."""
    import time

    from django.conf import settings
    from django.contrib.staticfiles import finders

    if _ASSET_V["v"] and time.time() - _ASSET_V["t"] < 30:
        return _ASSET_V["v"]
    m = 0
    for rel in ("js/app.js", "css/app.css"):
        paths = [finders.find(rel)]
        if getattr(settings, "STATIC_ROOT", None):
            paths.append(str(settings.STATIC_ROOT) + "/" + rel)
        for pth in paths:
            try:
                import os

                m = max(m, int(os.path.getmtime(pth)))
            except (OSError, TypeError):
                pass
    _ASSET_V.update(v=str(m or 1), t=time.time())
    return _ASSET_V["v"]


def birthdays_today():
    """Names only (nothing else about the person is shown). A 29 Feb birthday is wished on 28 Feb in non-leap years. Cached for 30 minutes."""
    from django.core.cache import cache
    from django.db.models import Q

    from accounts.models import User
    from core.utils import today

    t = today()
    key = f"birthdays:{t.isoformat()}"
    names = cache.get(key)
    if names is None:
        q = Q(date_of_birth__month=t.month, date_of_birth__day=t.day)
        if t.month == 2 and t.day == 28 and (t.year % 4 or (t.year % 100 == 0 and t.year % 400)):
            q |= Q(date_of_birth__month=2, date_of_birth__day=29)
        names = [u.get_full_name() or u.username for u in User.objects.filter(q, is_active=True, role__in=R.STAFF).order_by("first_name", "username")]
        cache.set(key, names, 1800)
    return names


def erp_context(request):
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {"org": OrganizationSettings.load(), "asset_v": _asset_version()}
    sections, by_name, all_items = {}, {}, []
    from . import business as B

    biz = B.current(request)
    hidden = B.SERVICES_ONLY if biz == B.TRAINING else B.TRAINING_ONLY
    founder_skip = ("admissions:manager_queue", "admissions:client_manager_queue")  # the Founder approves from the Approval Center instead
    for section, label, name, icon, allowed in NAV:
        if (user.role in allowed or (user.role == R.FOUNDER and section != "My Learning" and name not in founder_skip)) and name not in hidden:  # the Founder (super admin) sees every page
            url = reverse(name)
            if any(i["url"] == url or i["label"] == label for i in all_items):  # two entries may share a page (the Founder sees both)
                continue
            item = {"label": label, "url": url, "icon": icon, "active": False, "_prefix": name not in NO_PREFIX_MATCH}
            sections.setdefault(section, []).append(item)
            by_name[name] = item
            all_items.append(item)
    # Highlight exactly ONE place: the link whose URL is the longest match for this page
    # (so /admissions/clients/5/ lights up "Clients", not "Admissions" which is also a prefix).
    path = request.path
    matches = [it["url"] for it in all_items if path == it["url"] or (it["_prefix"] and it["url"] != "/" and path.startswith(it["url"]))]
    best = max(matches, key=len) if matches else None
    for it in all_items:
        it["active"] = best is not None and it["url"] == best
    # Bottom tab bar on phones: the first four of these that this role may open (the fifth tab is always "Menu").
    tabs = []
    for name, label, icon in MOBILE_TAB_CANDIDATES:
        if biz == B.SERVICES and name == "admissions:list":
            name, label = "admissions:client_list", "Clients"
        if name in by_name and len(tabs) < 4:
            tabs.append({"label": label, "url": by_name[name]["url"], "icon": icon, "active": by_name[name]["active"]})
    from .models import Notification

    unread_qs = Notification.objects.filter(user=user, read_at__isnull=True)
    labels = dict(R.CHOICES)
    ctx = {"org": OrganizationSettings.load(), "asset_v": _asset_version(), "show_business_switch": user.role in B.SWITCH_ROLES and B.switch_applies(request.path), "business": biz, "business_choices": B.CHOICES, "nav_sections": sections, "show_nav_filter": user.role in (R.FOUNDER, R.MANAGER), "mobile_tabs": tabs, "unread_count": unread_qs.count(), "recent_notifications": list(unread_qs[:6]),
           "role_options": [(r, labels[r]) for r in sorted(user.role_set, key=lambda x: (x != user.primary_role, x)) if r in labels]}
    if user.role in R.STAFF:
        ctx["birthdays_today"] = birthdays_today()
    if user.role in R.STAFF and user.track_attendance:
        from hr.services import today_state  # lazy: hr depends on core

        ctx["att"] = today_state(user)
    return ctx