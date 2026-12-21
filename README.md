# Errors2Experts ERP

Internal organisation-management and financial ERP for **Errors2Experts IT Training & IT Services**
(Django 5.2, Bootstrap 5, Chart.js, ReportLab, OpenPyXL, Celery/Redis optional). Internal use only. Students receive invoices, receipts and EMI reminders by email, and can also log in to a read-only **student portal** (attendance, syllabus, pending fees).

## What it does

| Area | Behaviour |
|---|---|
| Roles (RBAC, enforced server-side) | Founder, Manager, BDE Team Head, BDE, Finance, Technical Admin. Every record query is scoped by role; direct URLs return 403. |
| Admission workflow | BDE submits -> **draft invoice generated automatically** -> Manager approve/reject/correct -> **Founder final approval** -> invoice issued (number assigned, PDF stored) and **emailed to the student** (copy to admin email). |
| Manual invoice editing | The auto-draft can be edited by Founder/Manager/Finance (line items, discount, tax %, billing details, terms) with a mandatory reason, audit-logged. Edits are never overwritten by the automatic refresh. Issued invoices are immutable: corrections create numbered revisions (`-R1`), the old PDF is kept. |
| Payments | A screenshot is **not** income. Money counts only after the Founder (at final approval, with "receipt confirmed") or Finance verifies it. Verification posts the ledger entry and issues the receipt. Duplicate references are blocked in code and by a DB constraint. |
| EMI | Plans from the BDE's proposal, Decimal-exact schedule (rounding goes to the last installment, shown explicitly), editable schedule, status engine, configurable reminders, suppression once paid, overdue handling. |
| Targets | Founder sets monthly/annual targets (org, team, BDE, course; revenue, admissions, EMI, expense budget). **Achieved** email goes to the team + Founder + Manager when reached (also right after a payment is verified); a **warning** email goes N days before period end if not reached; a **missed** email after the period ends. Each email is sent exactly once. |
| Monthly archive | On the 1st of each month the previous month's books (15 reports as Excel + a PDF) are stored privately and **emailed to the admin email** (and Founder). Manual generation and re-generation (new version) are available under *Monthly Archives*. |
| Finance | Append-only ledger, expenses with Manager -> Founder approval (cash outflow only when paid), refunds with credit notes, reversals, Founder manual entries. |
| Reports | 18 reports, CSV / XLSX / PDF, date and status filters, confidentiality label, role restrictions. |
| Security | CSRF, hashed passwords, login rate limiting, private file storage with permission-checked downloads, content-sniffed uploads, immutable audit/approval history. |

## Quick start (development, no Redis, no PostgreSQL)

```bash
python -m venv .venv && source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                      # defaults work for development
python manage.py makemigrations accounts core admissions targets hr taskboard learning leads marketing   # first time after adding the HR / Task / Learning / Leads modules
python manage.py migrate
python manage.py createsuperuser                          # creates a FOUNDER account
python manage.py seed_demo --with-sample-admissions       # OPTIONAL demo users/data (development only; prints the demo password)
python manage.py runserver
```
Open http://127.0.0.1:8000/. In development emails are printed in the console and Celery tasks run immediately (no broker).
Without demo data: log in as the Founder, then create Teams, Users (Accounts -> Users), Courses, Expense categories and Targets.

Run the tests: `python manage.py test tests` (90 tests).

## HR, attendance, tasks and student portal (new modules)
Full guides: `docs/HR_MODULE.md`, `docs/ROUND2_GUIDE.md` (hierarchy, lunch, task files, leads, incentives, trainer hub) and `docs/MARKETING_MODULE.md` (marketing roles, approval chain, publishing, notifications).

| Module | Who | What |
|---|---|---|
| Users | Founder, Manager | Every employee/student gets a username + password. **A Manager-created account stays inactive until the Founder approves it** (Users -> Pending approvals). First login forces a password change. |
| Attendance | every employee | Check in / out button (also in the top bar) with a live timer; several sessions per day; late marks; forgotten check-outs are closed automatically at end of day; month calendar + day log. |
| Requests | every employee | Leave, permission, compensatory leave, compensatory permission. Chain: **reporting person -> HR and Manager -> Founder**. |
| HR | HR, Founder (Manager read-only) | Live today board, monthly attendance sheet for everyone (CSV), manual corrections (audited), employees, salary structures, payroll from attendance, holidays, policy settings. |
| Tasks | reporting persons and their team | Reporting person allocates tasks to the people who report to them; the assignee updates progress/status; the allocator accepts or sends back. |
| Student portal | students | Own attendance, syllabus coverage (topics done / pending), fee balance and next instalment. Trainers/HR mark attendance and syllabus per batch. |

Roles added: `HR`, `Trainer`, `Employee`, `Student`. Set each person's *Reports to* when creating the user (or later under HR -> Employees).

## Email (SMTP)
Set in `.env`: `EMAIL_BACKEND=django.core.mail.backends.smtp.EmailBackend`, `EMAIL_HOST`, `EMAIL_PORT`, `EMAIL_USE_TLS`,
`EMAIL_HOST_USER`, `EMAIL_HOST_PASSWORD` (for Gmail use an *App Password*), `DEFAULT_FROM_EMAIL`.
Then in the app: *Settings -> Email* and send a test email. Set the **admin email** (receives organisation copies, EMI reminders and the monthly archive) under *Settings -> Organization*.
Status honesty: `Sent` means the SMTP server accepted the message; `Delivered` is reserved for provider confirmation and is not set automatically. Failed emails are retried (max 5 attempts) every 15 minutes.

## Scheduled jobs: choose one

**A. Celery + Redis (servers):** set `CELERY_BROKER_URL=redis://127.0.0.1:6379/0`, then run
`celery -A config worker -l info` and `celery -A config beat -l info`. Schedule (Asia/Kolkata): EMI status 00:30, EMI reminders 09:00,
target evaluation 18:00, monthly archive on the 1st at 06:00, email retry every 15 min.

**B. No Redis (e.g. PythonAnywhere):** schedule one daily task: `python manage.py run_daily_jobs`
(EMI statuses and reminders, target emails, failed-email retry, and last month's archive if missing). It is idempotent, so running it more than once a day is safe.
Manual month archive: `python manage.py send_monthly_report --month 2026-10 [--force]`.

## Invoice flow in practice
1. BDE submits the admission -> a **Draft** invoice (no number yet) appears in *Invoices & Receipts*.
2. Founder/Manager/Finance may press **Edit draft manually**, change items/discount/tax/terms and give a reason. (*Reset* rebuilds from admission data.)
3. Founder gives final approval in the *Founder Approval Center*: the draft is issued (number `E2E-INV-<FY>-00001`), the PDF is stored privately and emailed to the student; the organisation copy goes to the admin email.
4. Need a change later? Finance/Manager request a correction; the Founder creates a **revision** draft, edits, issues it; the old one is marked cancelled and kept.
5. Receipts (`RCP`/`ERC`) are issued only for verified money; credit notes (`CRN`) for approved refunds.
Tax is **off** until the Founder enables it in *Settings -> Payment & Tax*; no GSTIN or rate is assumed.

## Project layout
`config/` settings, URLs, Celery - `core/` roles, audit, emailing, documents, dashboards, settings pages - `accounts/` users, teams, login -
`admissions/` students, courses, workflow - `finance/` payments, ledger, expenses, refunds, metrics - `invoices/` models, PDF, lifecycle -
`emi/` plans, installments, reminders - `targets/` targets and notifications - `reports/` reports, exports, monthly archive - `templates/`, `static/` (Bootstrap, Chart.js and icons are bundled locally; no CDN) - `tests/` - `docs/`.

More: `docs/DEPLOYMENT.md`, `docs/BACKUP_RESTORE.md`, `docs/SECURITY_CHECKLIST.md`, `docs/KNOWN_LIMITATIONS.md`.


## Round 5
See `docs/ROUND5_GUIDE.md` (trainer/student modules, WFH & on-duty, lunch alerts, meetings, call recordings, team reports) and `docs/KNOWN_LIMITATIONS.md`.
