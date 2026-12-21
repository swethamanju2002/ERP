# Round 4 - status snapshot

## Finished in this snapshot
* **Dual roles** - Users -> New/Edit user has "Additional roles". A person with several roles switches between them in the top bar; approvals, notifications and assignment lists find them under every role they hold.
* **Delete old users** - "Delete this user" on the user edit page (Founder; refuses yourself, the last Founder, and anyone with records - disable those) and
  `python manage.py purge_demo_users --keep your_username` (add `--yes` to apply) removes the accounts that `seed_demo` created.
* **Manager changes need Founder approval** - batches, batch students, holidays, HR settings and targets proposed by a Manager wait on *Change approvals* (sidebar) and apply only after the Founder approves; nobody can approve their own request.
* **Office geofence + On duty (backend)** - 100 m radius around the office, distance recorded for every check-in/out, On duty check-in with a mandatory note, Presence model. Browser screens for it are NOT finished yet (see below).

## Not finished yet (next)
Check-in screens for location/On duty/status, Team status page, daily-report approval flow, weekly/monthly team-lead reports + review page, internal messaging, call recordings -> Google Drive,
student pages (admission / project / EMI), BDE message about overdue EMI, marketing "everyone sees progress" page and Founder/Manager-created campaigns for the Marketing Lead.
Run `python manage.py makemigrations` then `migrate` before using this snapshot.
