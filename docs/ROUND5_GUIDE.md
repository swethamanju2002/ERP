# Round 5 upgrade - Trainer, Student, HR and Business Operations

Everything below was added **inside the existing project** (no new project, no replaced modules). Existing features were reused wherever they existed.

## 1. What was reused vs added
| Area | Reused (already existed) | Added |
|---|---|---|
| Lunch | `Attendance` + LUNCH sessions, `HRSettings.lunch_minutes` (60) | live used/remaining status, 45-min warning, exceeded alert, `LunchAlert` history (unique per user/day/kind), `/hr/lunch/` history, scheduler job |
| WFO / geofence | office geofence, GPS check-in/out | `User.work_mode` (WFO/WFH), `Attendance.work_mode`; WFH needs **no GPS and no geofence** |
| WFH approval | the leave approval chain (`hr.workflow`) | `Request` kind **WFH**: reporting person -> HR **and** Manager -> Founder, all must approve |
| On duty | on-duty check-in with a reason | `OnDutyRequest` (dates, duration/hours, location, reason, optional PDF/image), approval by reporting person / Manager / Founder (any one), HR notified; shown as **OD** (not absent) in reports |
| Availability | `Presence` (manual status) | computed Available / Busy / In meeting / On leave / On duty / Work from home / Offline, scoped per role |
| Notifications / email | `core.notify`, `queue_email`, `AuditLog` | used for every new event |
| Students | `Student`, `Batch`, `StudentAttendance` | validation tests, project submission + review, student leave, absence alerts |
| Meetings, call recordings | - | new apps `meetings`, `recordings` |
| Team lead reports | - | `/hr/team-report/` weekly + monthly, CSV export |

## 2. Rules you asked for in the latest message
* **WFH needs permission.** Raise *Work from home* under My Requests. It goes reporting person -> HR + Manager -> Founder; the employee works from home on those dates only when **all** have approved. An account whose own Work mode is WFH (set by HR/Founder) needs no request.
* **Team Lead report page** (`My Work > Team Report`): weekly or monthly; per teammate attendance, late, leave, WFH, on-duty, lunch overruns, hours, task on-time %, plus role activity (BDE admissions/conversations/recordings, trainer tests/projects reviewed). Team leads, Tech/Test/Trainers/Marketing leads and BDE Head see their own reporting line and team; HR, Manager and Founder see everyone (filter by lead).

## 3. Decisions where a requirement touched existing behaviour
1. **Team availability page** used to show everyone to every employee. It is now role-scoped (HR/Manager/Founder: all; others: self, reporting line, team).
2. **Creating a staff account** now requires phone, date of birth, designation, joining date and reporting manager (Founder exempt from the manager). Students are exempt. The user-creation payloads in existing tests (test_hr, test_marketing, test_round2) were updated for this.
3. **On-duty approval is optional by default** (`HR Settings > On-duty needs an approved request` = off) so today's behaviour does not change. Turn it on to make the geofence bypass depend on an approved request.
4. **Student absence rule**: only days *marked Absent* count; an unmarked working day, present, late or excused day breaks the run. Weekends, week-off days and holidays are skipped. Days under **approved** leave are not absences. A run that overlaps a **pending** request is held back until the request is decided. One alert per absence run (not repeated when it grows to 4 days).
5. **Only trainers complete projects**: the student's own trainer(s) and the Trainers Lead can approve / request changes / reject / complete; Founder, Manager and HR can view only. The service layer enforces this, not just the buttons.
6. **Recordings are never deleted before a verified archive** (size + SHA-256). Automatic deletion is **off** until Founder/Manager enable it.

## 4. Setup
```
pip install -r requirements.txt          # unchanged - no new dependency
python manage.py migrate                 # accounts 0003, hr 0002, learning 0002, meetings 0001, recordings 0001 (additive only; existing users default to WFO / Active)
python manage.py test tests              # 308 tests
```
No new environment variables. Existing ones still apply (`MAX_UPLOAD_MB`, e-mail settings, `CELERY_*`). Call-recording size, retention days, auto-delete and the consent wording are edited in the app (Recordings > Settings, Founder/Manager).

## 5. Scheduler (Celery beat - already in `config/settings.py`)
| Job | Schedule |
|---|---|
| `meetings.tasks.meeting_reminders_task` | every 5 min |
| `hr.tasks.lunch_alerts_task` | every 5 min |
| `learning.tasks.absence_check_task` | daily 10:30 |
| `recordings.tasks.monthly_archive_task` | 1st of month 02:30 |
| `recordings.tasks.retention_task` | daily 03:30 |

Without Celery: run `python manage.py run_daily_jobs` from cron (it now also runs lunch alerts, the absence check and the recording archive).

## 6. Where things are
Employee: My Work > Work from home / On Duty / Lunch History / Team Availability / Meetings / Team Report. Trainer: Learning > Validation Tests / Student Projects / Student Leave. Student: My Learning > Validation Results / My Projects / Leave & Permission. BDE: Calls > Call Recordings (+ Recording Archives for leads/management). Birthday banner appears at the top of every staff page (name only).
