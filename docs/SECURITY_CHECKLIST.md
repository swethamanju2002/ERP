# Security checklist

Built in: server-side role checks on every view; scoped querysets (BDE sees own, Head sees team); CSRF; PBKDF2 hashing + 10-character password validators;
login lockout after 5 failures (15 min); 8-hour sessions, HttpOnly cookies; `X-Frame-Options: DENY`; uploads limited to PNG/JPEG/PDF by *content*,
5 MB, random server names, stored outside the web root and downloaded only through permission-checked views; append-only audit log, approval history
and ledger; Decimal arithmetic for money; DB constraints (unique invoice numbers, positive amounts, unique live payment references);
CSV formula-injection neutralised; no secrets in the repository.

Before go-live:
- [ ] `DJANGO_DEBUG=False`, unique 50+ char `DJANGO_SECRET_KEY`, correct `ALLOWED_HOSTS` / `CSRF_TRUSTED_ORIGINS`
- [ ] HTTPS everywhere, `SECURE_SSL_REDIRECT=True`; `manage.py check --deploy` clean
- [ ] PostgreSQL with a dedicated low-privilege user, not reachable from the internet
- [ ] `PRIVATE_MEDIA_ROOT` outside code/web root, not served by Nginx, permissions 700
- [ ] SMTP uses an app password; `.env` permissions 600; never committed
- [ ] Demo data/accounts NOT created (`seed_demo` refuses when DEBUG is off)
- [ ] Only the Founder manages users; Tech Admin has no financial rights
- [ ] `/django-admin/` restricted by network/IP or removed from URLs if not needed
- [ ] Backups scheduled, copied off-server, restore tested
- [ ] Audit Logs and Email Logs reviewed regularly; leavers' accounts deactivated immediately
- [ ] Accountant has reviewed invoice/tax settings before enabling GST
