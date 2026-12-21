# HR, Attendance, Tasks and Student Portal

## First-time setup
1. `python manage.py makemigrations accounts admissions hr taskboard learning` then `python manage.py migrate`.
2. Log in as Founder. Open **HR -> HR Settings**: working hours, late grace, hours for a full/half day, week-off days, paid leave per financial year.
3. **HR -> Holidays**: add the year's holidays.
4. **Users -> New user**: create HR, employees, trainers. Choose *Reports to* for each (this decides who approves their requests and who gives them tasks).
5. **HR -> Salary structures**: set monthly basic / HRA / allowances / deductions.
6. For students: **Learning -> Batches** (create batch, add admitted students), **Course Syllabus** (add topics), then press *Create login* next to a student in the batch. A Manager can do this too, but the Founder must approve the login.

## Accounts and approval
* Founder creates a user: active immediately. Manager creates a user: inactive, Founder gets an email and approves/rejects under *Users -> Pending approvals*.
* A Manager cannot create Founder or Manager accounts. Initial passwords must be changed at first login.

## Attendance rules
* Check-in starts the clock, check-out stops it. Several sessions per day are summed.
* Day status from hours worked: >= full-day hours = Present, >= half-day hours = Half day, less = Short hours (counted as absent for pay), none = Absent.
* Late = first check-in after start time + grace. Week-offs and holidays are never absent. Approved leave shows as L / CL / HL.
* A session left open is closed at the end of the working day (flag "Auto-closed"). Needs the daily job (`run_daily_jobs` or Celery beat).
* HR/Founder can correct any past day (reason required, audit-logged).

## Requests
Leave, Permission (max 4 h, optional monthly limit), Compensatory leave, Compensatory permission (needs the day you worked/will work extra).
Chain: reporting person -> HR **and** Manager (both must approve, either can go first) -> Founder.
A person never approves their own request or the same request twice; a stage with nobody to ask is skipped. Any rejection ends the request.
Compensatory leave never reduces the yearly paid-leave allowance.

## Payroll
earned gross = monthly gross x paid days / days in month; paid days = days in month - loss-of-pay days; loss of pay = absent days + approved leave beyond the paid allowance.
HR calculates drafts, then finalises (employees are emailed; finalised payslips never change). Payslips are visible only to the employee (after finalising), HR, Founder and Finance.

## Tasks
Reporting persons (and Founder/Manager for anyone) allocate tasks. The assignee updates status/progress (To do, In progress, Blocked, Submit for review). The allocator accepts (Done) or sends back with a comment.

## Student portal
Students see only their own batch attendance, syllabus coverage, pending topics and fee balance / next instalment.
