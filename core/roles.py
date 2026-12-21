"""Role constants shared by every app (kept dependency-free to avoid circular imports)."""
FOUNDER = "FOUNDER"
MANAGER = "MANAGER"
HR = "HR"
TECH_LEAD = "TECH_LEAD"
TECH_TEAM_LEAD = "TECH_TEAM_LEAD"
TEAM_LEAD = "TEAM_LEAD"
DEVELOPER = "DEVELOPER"
INTERN = "INTERN"
TECH_INTERN = "TECH_INTERN"
EMPLOYEE = "EMPLOYEE"
BDE_HEAD = "BDE_HEAD"  # shown as "BDE Lead"
BDE = "BDE"
TEST_LEAD = "TEST_LEAD"
TESTER = "TESTER"
TRAINER_LEAD = "TRAINER_LEAD"
TRAINER = "TRAINER"
OFFICE_ADMIN = "OFFICE_ADMIN"
MARKETING_LEAD = "MARKETING_LEAD"
DME = "DME"
MKT_INTERN = "MKT_INTERN"
FINANCE = "FINANCE"
TECH_ADMIN = "TECH_ADMIN"
STUDENT = "STUDENT"

CHOICES = [
    (FOUNDER, "Founder & CEO"),
    (MANAGER, "Manager"),
    (HR, "HR"),
    (TECH_LEAD, "Technical Lead"),
    (TECH_TEAM_LEAD, "Technical Team Lead"),
    (TEAM_LEAD, "Team Lead"),
    (DEVELOPER, "Developer"),
    (INTERN, "Intern"),
    (TECH_INTERN, "Technical Intern"),
    (EMPLOYEE, "Employee"),
    (BDE_HEAD, "BDE Lead"),
    (BDE, "BDE Employee"),
    (TEST_LEAD, "Testing Team Lead"),
    (TESTER, "Testing Team"),
    (TRAINER_LEAD, "Technical Trainers Lead"),
    (TRAINER, "Technical Trainer"),
    (OFFICE_ADMIN, "Office Administrative"),
    (MARKETING_LEAD, "Marketing Team Lead"),
    (DME, "Digital Marketing Executive"),
    (MKT_INTERN, "Digital Marketing Intern"),
    (FINANCE, "Finance / Accounts Executive"),
    (TECH_ADMIN, "Technical Administrator"),
    (STUDENT, "Student"),
]

# Roles that may see organisation-wide financial data.
FINANCIAL_VIEWERS = (FOUNDER, FINANCE)

INTERN_ROLES = (INTERN, TECH_INTERN, MKT_INTERN)  # employee IDs of these roles are E2E-I01, E2E-I02 ...

# Everyone who works for the organisation (all roles except STUDENT). They all get attendance, requests and tasks.
STAFF = tuple(code for code, _ in CHOICES if code != STUDENT)
NO_TEAM_TASKS = (TECH_INTERN,)  # roles that see only their own tasks (no Team Tasks page)
TEAM_TASK_VIEWERS = tuple(c for c in STAFF if c not in NO_TEAM_TASKS)
# Roles that may monitor every employee's attendance / see the employee directory.
HR_VIEWERS = (FOUNDER, MANAGER, HR)
# Roles that may edit HR records (salary, holidays, HR settings, manual attendance corrections).
HR_EDITORS = (FOUNDER, HR)
# Roles that may read salary data (employees always see their own payslips).
PAYROLL_VIEWERS = (FOUNDER, HR, FINANCE)
# Roles that may run batches / student attendance / syllabus tracking.
LEARNING_STAFF = (FOUNDER, MANAGER, HR, TRAINER_LEAD, TRAINER)
LEARNING_EDITORS = (FOUNDER, MANAGER, HR, TRAINER_LEAD)  # create/edit batches, add students
TRAINER_ROLES = (TRAINER_LEAD, TRAINER)
# The sales / lead-management line. Leads can be assigned to any BDE-team member (BDE, interns, employees).
LEAD_MANAGERS = (FOUNDER, MANAGER)  # upload sheets, assign to a BDE Lead or directly to anyone
SALES_REPORTERS = (FOUNDER, MANAGER, BDE_HEAD, BDE)  # the sales side files a daily report
SALES_REPORT_VIEWERS = (FOUNDER, MANAGER, HR, BDE_HEAD, BDE)  # Founder / Manager / HR see everyone, a BDE Lead sees the team, a BDE sees their own
LEAD_ROLES = (FOUNDER, MANAGER, BDE_HEAD, BDE, INTERN, EMPLOYEE, MARKETING_LEAD, DME, MKT_INTERN)  # marketing roles may log campaign leads (they only see their own)
# Roles a Manager may create (a Manager can never create Founder/Manager accounts).
MANAGER_CAN_CREATE = tuple(code for code, _ in CHOICES if code not in (FOUNDER, MANAGER))
# Roles that may open Users and create accounts. The Founder's accounts are active at once; Manager / HR accounts wait for the Founder's approval.
USER_CREATORS = (FOUNDER, MANAGER, HR)
USER_CREATORS_NEEDING_APPROVAL = (MANAGER,)  # HR accounts are active at once (remove HR from here to be the Founder-approved flow again)
USER_CREATORS_LIMITED = (MANAGER, HR)  # may not create / grant the Founder or Manager role
USER_EDITORS = (FOUNDER, HR)  # may open a user, edit it and send a password reset. HR cannot touch Founder / Manager / HR accounts, its own account or accounts awaiting approval.
USER_PROTECTED_FROM_HR = (FOUNDER, MANAGER, HR)

# Roles that may create (and edit / submit / cancel their own draft) admissions. The Founder role is the Founder & CEO (super admin).
ADMISSION_CREATORS = (BDE, FOUNDER, MANAGER)
# Roles that may open the Courses & Fees list (only Founder / Manager can change courses; everyone else is view-only).
COURSE_VIEWERS = (FOUNDER, MANAGER, FINANCE, BDE_HEAD, HR)

# ---- Marketing module ----------------------------------------------------------------------------------------------------------------------
MARKETING_ROLES = (MARKETING_LEAD, DME, MKT_INTERN)
MARKETING_VIEWERS = (FOUNDER, MANAGER, MARKETING_LEAD, TEAM_LEAD, DME, MKT_INTERN)  # may open the Marketing section (data is scoped per role)
MARKETING_CREATORS = (MARKETING_LEAD, TEAM_LEAD, DME, MKT_INTERN)  # may author content (Manager/Founder only approve)
MARKETING_PUBLISHERS = (FOUNDER, MANAGER, MARKETING_LEAD, TEAM_LEAD, DME)  # may schedule / record publishing of FULLY APPROVED content; interns never
MARKETING_PLANNERS = (FOUNDER, MANAGER, MARKETING_LEAD)  # strategy, campaigns, settings, reports
MARKETING_EVALUATORS = (MARKETING_LEAD, TEAM_LEAD, MANAGER, FOUNDER)  # may evaluate interns

# ---- Round 5: team reports, meetings, recordings, students ------------------------------------------------------------------------------------
TEAM_LEAD_ROLES = (TEAM_LEAD, TECH_LEAD, TECH_TEAM_LEAD, TEST_LEAD, TRAINER_LEAD, MARKETING_LEAD, BDE_HEAD)  # lead their own teammates
# Task allocation: every lead role can allocate to people who report to them (directly or indirectly), to members of a team they head,
# and to the roles listed here (their own line of work).
LEAD_TASK_TARGETS = {
    TEAM_LEAD: (DME, MKT_INTERN, TECH_INTERN),
    TECH_LEAD: (DEVELOPER, INTERN, EMPLOYEE, TECH_INTERN),
    TECH_TEAM_LEAD: (DEVELOPER, INTERN, EMPLOYEE, TECH_INTERN),
    TEST_LEAD: (TESTER, TECH_INTERN),
    TRAINER_LEAD: (TRAINER, TECH_INTERN),
    BDE_HEAD: (BDE, INTERN, EMPLOYEE, TECH_INTERN),
    MARKETING_LEAD: (MARKETING_LEAD, DME, MKT_INTERN, TEAM_LEAD, TECH_INTERN),
}
# Department heads see EVERY person (and their tasks, availability and reports) of the listed roles, i.e. the whole department, not only their own team.
# (A Technical Team Lead still sees only their own team.)
DEPARTMENT_HEADS = {
    TECH_LEAD: (TECH_TEAM_LEAD, DEVELOPER, INTERN, TECH_INTERN),  # NOT Testing or Trainer teams (they have their own leads)
}
REPORT_VIEWERS = (FOUNDER, MANAGER, HR) + TEAM_LEAD_ROLES  # may open the weekly / monthly team performance report (data is scoped per role)
MEETING_CREATORS = (FOUNDER, MANAGER, HR) + TEAM_LEAD_ROLES  # may create / edit / cancel meetings (others only see meetings they are invited to)
MEETING_VIEWERS_ALL = (FOUNDER, MANAGER, HR)  # see every meeting in the organisation
RECORDING_UPLOADERS = (BDE_HEAD, BDE, INTERN, EMPLOYEE)  # call-recording uploaders (the BDE line)
RECORDING_MONITORS = (FOUNDER, MANAGER, BDE_HEAD)  # listen / download (BDE Lead: own team only)
RECORDING_ADMINS = (FOUNDER, MANAGER)  # retention settings, archives, deletion log

# Everyone else files the "Daily productivity sheet" (the sales and marketing teams have their own report pages).
PRODUCTIVITY_REPORTERS = tuple(c for c in STAFF if c not in SALES_REPORTERS and c not in MARKETING_ROLES)
PRODUCTIVITY_VIEWERS = PRODUCTIVITY_REPORTERS + (FOUNDER, MANAGER)