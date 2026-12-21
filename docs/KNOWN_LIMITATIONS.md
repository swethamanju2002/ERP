# Known limitations (honest status)

**Verified in development:** 90 automated tests pass (`python manage.py test tests`); every reachable page was crawled for all six roles with no
server errors; PDF/XLSX/CSV exports, the monthly archive email with attachments, `run_daily_jobs`, and `check --deploy` with production-style settings were exercised;
dashboard and invoice screens were rendered in a headless browser.

**Not verified here (needs your environment):**
- Real SMTP delivery (tests use the in-memory/console backend); Gmail needs an App Password and has daily sending limits.
- Redis with a live Celery worker/beat (dev and tests use eager mode; the schedule is defined in `config/settings.py`).
- A live PostgreSQL server (tests ran on SQLite). On SQLite the unique constraint on target scope/period (`NULLS NOT DISTINCT`) is **not created** (Django warning W047); PostgreSQL creates it.
- Concurrency under real parallel load: invoice numbers, ledger ids and payment verification use row locks, atomic sequences and unique constraints, but no multi-process stress test is included.

**Not implemented:** multi-factor authentication (optional in the brief); payment-gateway integration and bank-statement import
(payments are verified manually by Founder/Finance); provider delivery webhooks (emails never auto-become "Delivered"); lead/conversion tracking.
GST is a configurable percentage only: get professional review before enabling it.

## HR / attendance / student modules
* Check-in is trusted (no GPS or IP restriction); the IP is stored for audit only.
* No attendance-regularisation request type: HR corrects missed days manually (audited).
* Payroll uses calendar days in the month and flat monthly PF/tax figures; statutory calculations (PF/ESI/TDS slabs) are not automated. Payslips are on-screen/print, not PDF.
* Leave balance is a single yearly paid-leave allowance, not separate casual/sick types.
* Students have read-only access; there is no assignment submission or fee payment inside the portal.

## Round 5 additions - verified vs not verified
**Verified by automated tests (Django test client, SQLite):** 308 tests run; 109 are new (`tests/test_round5.py`) covering profile validation, WFO/WFH attendance, WFH four-level approval, on-duty requests and attendance reports, lunch 45/60-minute alerts, availability, team report scoping, validation tests (assign, marks, publish, history), project review rules (students cannot complete), student leave and absence-alert exceptions (weekend, holiday, approved/pending leave, no duplicates), meetings visibility, call-recording upload / access / archive / checksum failure / retention, and 403/404 checks for other users' records (about 26 assertions; not an exhaustive per-URL IDOR matrix), plus a crawl that opens every new page for each role and checks anonymous users are redirected.
**Pre-existing failures (not caused by this upgrade, left untouched):** 3 of the original 199 tests fail on the uploaded snapshot (`ApprovalChainTests.test_chain_runs_in_order_and_ends_fully_approved`, `WeeklyTargetIncentiveTests...`, `TargetEmailTests.test_target_management_is_founder_only`). `makemigrations --check` also reports pending alterations in core/invoices/marketing/reports/taskboard because older migrations embed a machine-specific storage path; harmless, but worth cleaning up.
**Not verified here:** real SMTP delivery and a live Celery worker/beat (tests use in-memory email and eager tasks); PostgreSQL; the new pages in a real browser (templates were rendered by the test client only, no visual/mobile check); browser GPS behaviour for WFO check-in; very large audio files and archive runs on production volumes; a ZIP bomb beyond the simple size/entry limits.
**Behaviour to know:** the lunch warning is raised when the page polls (every 20 s while on lunch) or by the 5-minute job, so it can appear up to ~5 minutes late if nobody has the page open and Celery is not running; in-app lunch alerts are not e-mailed. Call recordings are protected by consent confirmation, role scoping and audit logs, but you must still take legal advice on recording consent in your jurisdiction.
