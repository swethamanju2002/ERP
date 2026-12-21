# Round 2 - hierarchy, lunch, corrections, task files, leads, incentives, trainer hub

## First-time setup
```
python manage.py makemigrations accounts core admissions targets hr taskboard learning leads marketing
python manage.py migrate
python manage.py run_daily_jobs        # daily (cron / PythonAnywhere task): overdue-task emails, lead follow-up digests, forgotten check-outs
```
Voice-note recording in the browser needs HTTPS (or localhost). On plain HTTP people can still upload an audio file.

## Roles (Users -> New user)
Founder, Manager, HR, Technical Lead, Team Lead, Developer, Intern, Employee, BDE Lead, BDE Employee, Testing Team Lead, Testing Team,
Technical Trainers Lead, Technical Trainer, Office Administrative (+ Finance, Technical Administrator, Student).
Everyone except Student gets attendance, requests, tasks and payslips. *Reports to* decides approvals and task allocation.

## Attendance: lunch and corrections
* Buttons: Check in -> Lunch -> End lunch -> Check out. The work clock pauses during lunch; a 60-minute countdown runs and turns red when over (HR Settings -> lunch minutes).
* One lunch per day. If nobody presses Lunch and the day is 6+ hours, the lunch minutes are deducted automatically (switchable in HR Settings).
* Forgot to check in/out: *Missed check-in/out* request -> **HR only** decides. On approval the times you gave become that day's attendance.

## Tasks
* Allocate page accepts a **voice note** (record in browser or upload), **images** (PNG/JPEG/WebP) and **documents** (PDF, Word, Excel, PowerPoint, TXT, CSV). Files are checked by content, stored privately and open only for people allowed to see the task.
* Assignees update status/progress (To do, In progress, Blocked, Completed - awaiting review) and can attach proof; the allocator accepts, sends back or changes the due date. HR can only view.
* Overdue emails: day 1 -> employee, allocator and reporting person (daily reminders); after *N* days (HR Settings, default 3) -> also HR, Manager and Founder, repeated every 3 days.

## BDE / lead process
1. Founder or Manager: **Leads -> Upload Sheet** (xlsx/CSV). Pick IT Training (students) or IT Services (companies), download the template if needed. Headings are matched automatically; you see a preview with duplicates and invalid rows before saving.
2. Assign the whole sheet to a **BDE Lead** or straight to any person (employee, intern, BDE).
3. BDE Lead: tick leads -> *Assign* to a team member, or *Distribute evenly* (least-loaded first). Members are the people whose *Reports to* is that BDE Lead.
4. Owners open a lead -> **Log a conversation** (call, WhatsApp, email, meeting, demo, visit) with outcome, notes and the **next follow-up date (mandatory for open leads)**. Everything appears on the lead's **timeline**.
5. Stages: New, Contacted, Qualified, Demo/Meeting, Proposal/Fee, Negotiation, Won, Lost (reason required). Wording differs for Training ("Admitted") and Services ("Project won").
6. Daily emails: owners get due/overdue follow-ups; BDE Leads get overdue counts per person. Dashboard shows funnels per business and team performance.

## Targets and incentives
Weekly (Mon-Sun), monthly and yearly targets. A revenue target can carry an **incentive %** (paid on verified revenue achieved once the minimum achievement % is reached).
For an individual target it goes to that BDE; for a team target to the team's BDE Lead. It is added to the payslip of the month in which the period ended.

## Trainer hub
Trainers see their batches (attendance pending today, syllabus pace vs plan, next topic, students below 75 % attendance, 14-day trend, class notes and homework).
The Trainers Lead sees every trainer, a leaderboard and creates batches.
