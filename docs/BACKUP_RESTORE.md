# Backup and restore

Back up: (1) the database, (2) `PRIVATE_MEDIA_ROOT` (payment proofs, invoice PDFs, monthly archives), (3) `.env` (stored separately and securely).

## Daily backup script
```bash
#!/bin/bash
set -e; D=/var/backups/e2e_erp/$(date +%F); mkdir -p $D
PGPASSWORD="$DB_PASSWORD" pg_dump -h 127.0.0.1 -U e2e_user -Fc e2e_erp > $D/db.dump
tar czf $D/private_media.tgz -C /var/lib/e2e_erp private
find /var/backups/e2e_erp -maxdepth 1 -mtime +30 -exec rm -rf {} +    # keep 30 days
```
Copy backups off the server (encrypted). SQLite: `sqlite3 db.sqlite3 ".backup out.db"`.

## Restore
```bash
sudo systemctl stop e2e-erp
dropdb e2e_erp && createdb -O e2e_user e2e_erp
pg_restore -h 127.0.0.1 -U e2e_user -d e2e_erp --no-owner db.dump
tar xzf private_media.tgz -C /var/lib/e2e_erp
python manage.py migrate && sudo systemctl start e2e-erp
```
Test a restore on a spare machine at least quarterly. The monthly archive email in the admin mailbox is an extra off-site copy of each month's books.
