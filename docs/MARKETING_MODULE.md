# Marketing Management Module

Lives inside the existing ERP (sidebar section **Marketing**). It reuses the user/role system, the task engine, the CRM leads, the notification centre and the audit log - no second user, task or lead model.

## Roles
| Role | Marketing powers |
|---|---|
| Founder | Sees everything. **Final approval** of content and campaigns. Marketing Settings. Reports. |
| Manager | Sees everything. **Mandatory approval** stage. Reports. |
| Marketing Team Lead | Creates campaigns/strategy, reviews (stage 3), plans the calendar, monitors everyone, reports, evaluates interns, sees all campaign leads. |
| Team Lead | Allocates daily marketing tasks, reviews content (stage 2), daily team reports, evaluates their interns. |
| Digital Marketing Executive | Creates posts/reels, writes captions/hashtags, uploads creatives, submits for approval, schedules/records publishing of *fully approved* content, enters analytics. |
| Digital Marketing Intern | Views tasks, uploads designs/videos/captions and proof, submits work, sees feedback. **Cannot approve or publish.** |

Set **Reports to** on every user (DMEs and interns report to a Team Lead; Team Leads to the Marketing Team Lead) - it decides who reviews first and who sees whose work.

## The approval chain (enforced in the Django model layer, not only in the UI)
`Creator → Team Lead → Marketing Team Lead → Manager → Founder → eligible to schedule/publish`
* **Manager and Founder are always required.** Founder can switch the Team Lead / Marketing Team Lead stages off in *Marketing Settings*; the Manager/Founder stages cannot be switched off.
* A stage is dropped only when the creator holds that role (a Team Lead's own post skips the Team Lead stage; a Marketing Team Lead's own post goes straight to Manager and Founder). If a required stage has nobody to approve, submission is refused - it is never silently skipped.
* Approve / Request revision / Reject. Revision and rejection need feedback and return the item to the creator with it. Every decision is stored (approver, stage, decision, date/time, comment) and mirrored in the audit log.
* Nobody approves their own submission; stages must be decided strictly in order.
* **Editing** content that is in approval, approved or scheduled (caption, hashtags, title, creative files, etc.) **cancels all approvals**, cancels scheduled publishing and returns it to Draft; it must be submitted again (new round).
* `ContentItem` / `Campaign` refuse to be saved as Scheduled/Published/Active unless `is_fully_approved()`; `PublishingRecord` refuses to be Scheduled/Published for unapproved content; a Published record needs a URL or proof (also a database check constraint). Approved/scheduled/published content and approval rows cannot be deleted through the app.
* Caveat: bulk `queryset.update()` or raw SQL bypass model code. No view uses them for status changes.

## Publishing (manual today, API-ready)
Schedule → post it on the platform yourself → **record the published URL or upload proof**. Failed / reschedule / cancel are supported. `marketing/publishers.py` is the plug-in point for Meta Graph / LinkedIn / YouTube APIs; until a publisher is configured and authenticated the screens say *Manual publishing (API not connected)* and nothing is ever shown as auto-published.

## Other parts
Campaigns (7 categories, budget, spend, team, expected/actual results, performance: content, leads, revenue, cost per lead, ROI), marketing tasks (reuse the task engine: start date, reference links, revision required, escalation to Team Lead → Manager → Founder), lead generation (CRM leads tagged with source + campaign; marketing users only see leads they logged, the Marketing Team Lead sees all campaign leads), reports (daily / weekly / monthly, PDF + Excel), analytics (manual entries labelled *Manual entry*; *API* appears only if an integration supplied it), daily reports, intern evaluation (auto metrics + rating, score out of 100), asset library (9 categories, previews).

## Notifications
Bell in the top bar and **Notifications** page for every role. Fired for: task allocation/updates, overdue tasks, content submitted / approval pending / approved / rejected / revision, publishing scheduled / published / failed, campaign deadline, daily report reminder, HR request steps, lead assignment, BDE follow-up reminders (due, overdue **and missing follow-up date**). Important ones are also emailed.

## Daily job
`python manage.py run_daily_jobs` (cron / scheduler, once a day) sends task and campaign deadline reminders, approval-delay reminders, "time to publish" reminders, daily-report reminders, overdue-task escalations, lead follow-up reminders and closes forgotten check-outs.

## Files
Images (15 MB), videos MP4/MOV/WebM (150 MB), documents PDF/Word/Excel/PowerPoint/TXT/CSV (25 MB) are validated by content, stored privately and served only through permission-checked views (videos support seeking). Your web server must allow request bodies of that size.
