# Production deployment

## Environment
Copy `.env.example` to `.env` and set: `DJANGO_DEBUG=False`, a long random `DJANGO_SECRET_KEY`
(`python -c "import secrets;print(secrets.token_urlsafe(60))"`), `DJANGO_ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS=https://erp.yourdomain`,
`SITE_URL=https://erp.yourdomain` (used in email links), SMTP settings, `DB_ENGINE=postgres` + DB_* values,
`PRIVATE_MEDIA_ROOT=/var/lib/e2e_erp/private` (outside the code and web root). The app refuses to start with DEBUG off and the default key.

## PostgreSQL
```sql
CREATE USER e2e_user WITH PASSWORD 'strong-password';
CREATE DATABASE e2e_erp OWNER e2e_user ENCODING 'UTF8';
```
Then `python manage.py migrate && python manage.py collectstatic --noinput && python manage.py createsuperuser`.
Use PostgreSQL in production (see KNOWN_LIMITATIONS: one uniqueness constraint is not created on SQLite).

## Gunicorn + Nginx (systemd)
```ini
# /etc/systemd/system/e2e-erp.service
[Service]
User=e2e
WorkingDirectory=/srv/e2e_erp
EnvironmentFile=/srv/e2e_erp/.env
ExecStart=/srv/e2e_erp/.venv/bin/gunicorn config.wsgi:application --workers 3 --bind unix:/run/e2e-erp.sock
```
```nginx
server {
  listen 443 ssl http2; server_name erp.yourdomain;
  # certificates: certbot --nginx -d erp.yourdomain
  client_max_body_size 10m;
  location / { proxy_pass http://unix:/run/e2e-erp.sock; proxy_set_header Host $host;
               proxy_set_header X-Forwarded-Proto https; proxy_set_header X-Forwarded-For $remote_addr; }
}
server { listen 80; server_name erp.yourdomain; return 301 https://$host$request_uri; }
```
Static files are served by WhiteNoise. **Never** expose `PRIVATE_MEDIA_ROOT` through Nginx: files are served only by permission-checked views.
`TRUST_PROXY_HEADERS=True` only if Nginx overwrites `X-Forwarded-For` (used for login rate limiting and audit IPs).

## Celery (optional)
Two more systemd units: `celery -A config worker -l info` and `celery -A config beat -l info` with the same `EnvironmentFile`, plus a Redis server.
Without Redis, run `python manage.py run_daily_jobs` from cron / PythonAnywhere daily.

## PythonAnywhere note
Set the env vars in the WSGI file or `.env`, map `/static/` to `staticfiles/`, and add the daily task `python manage.py run_daily_jobs`.

## After deploying
Log in as Founder -> *Settings*: organisation details, admin email, discount limit, reminder days, target warning days, tax (leave off unless advised),
then create users/teams/courses/categories/targets. Run `python manage.py check --deploy` (only the optional HSTS-preload notice should remain).
