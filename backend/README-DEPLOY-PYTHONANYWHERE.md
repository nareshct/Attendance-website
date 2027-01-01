# Deploying to PythonAnywhere (free tier)

This replaced the original Render + Neon + Vercel setup (see git history from before
this migration if you ever need those old deploy docs back) with a single host:
PythonAnywhere serves the Django API, the Django admin, **and**
the built React frontend, all from one domain (`yourusername.pythonanywhere.com`).
Database is local SQLite (PythonAnywhere's free tier can't reach an external
Postgres host like Neon — outbound access is restricted to a small HTTPS
allowlist, no arbitrary TCP).

## Why this looks different from the Render setup

- **No Node.js on PythonAnywhere** → the frontend is built locally
  (`npm run build` → `frontend/dist`) and committed to git, not built on the host.
  `frontend/dist` is tracked in git for exactly this reason (see `.gitignore`).
- **No outbound SMTP** → password-reset/digest/backup emails go out via Resend's
  HTTP API instead (`config/email_backends.py`), since `api.resend.com` is on the
  allowlist and raw SMTP isn't.
- **No scheduled-tasks feature on the free tier** (confirm this yourself under the
  Tasks tab — PythonAnywhere's offerings change) → periodic management commands
  (`send_admin_digest`, `auto_archive_completed_students`, `backup_database`,
  `backup_files`) are triggered by hitting a token-gated URL
  (`/cron/<token>/<command>/`, see `config/views.py`) from a free external cron
  service instead of running natively on the host.
- **No managed database** → `backup_files` (zips `db.sqlite3` + `media/`, emails
  it) exists specifically because there's no Neon point-in-time recovery to lean
  on anymore.

## 1. First-time setup

1. Sign up at [pythonanywhere.com](https://www.pythonanywhere.com), free "Beginner" plan.
2. Open a **Bash console** (Consoles tab → Bash) and clone the repo:
   ```bash
   git clone https://github.com/<you>/<repo>.git attendance-website
   ```
3. Create a virtualenv and install dependencies (pick whichever Python 3.1x is
   closest to what's available — check `python3.13 --version` etc. first):
   ```bash
   mkvirtualenv --python=/usr/bin/python3.13 attendance-env
   cd attendance-website/backend
   pip install -r requirements.txt
   ```
   (`workon attendance-env` re-activates this virtualenv in future console sessions.)
4. Create `backend/.env` on the server (never commit this) with production values —
   see `.env.example` for the full list. At minimum:
   ```
   SECRET_KEY=<a long random string>
   DEBUG=False
   ALLOWED_HOSTS=yourusername.pythonanywhere.com
   CSRF_TRUSTED_ORIGINS=https://yourusername.pythonanywhere.com
   FRONTEND_URL=https://yourusername.pythonanywhere.com
   RESEND_API_KEY=<from resend.com>
   DEFAULT_FROM_EMAIL=<an address on a domain verified with Resend>
   CRON_TOKEN=<generate with: python -c "import secrets; print(secrets.token_urlsafe(32))">
   ADMINS=Admin One:admin1@example.com
   ```
   `CORS_ALLOWED_ORIGINS` isn't needed in production here — frontend and API now
   share an origin, so the browser never makes a cross-origin request to CORS-check.
5. Build the frontend **locally** (not on PythonAnywhere) and push it:
   ```bash
   cd frontend
   npm install
   VITE_API_BASE_URL= npm run build   # empty string = same-origin, relative /api/... calls
   git add dist
   git commit -m "Build frontend for deploy"
   git push
   ```
   Then on PythonAnywhere: `git pull` inside `attendance-website/`.
6. Run migrations and collect static files (Bash console, venv active):
   ```bash
   cd ~/attendance-website/backend
   python manage.py migrate
   python manage.py collectstatic --noinput
   python manage.py createsuperuser
   ```
7. Configure the web app (Web tab → "Add a new web app" → **Manual configuration**,
   matching Python version to the virtualenv):
   - **Source code** / **Working directory**: `/home/yourusername/attendance-website/backend`
   - **Virtualenv**: `/home/yourusername/.virtualenvs/attendance-env`
   - **WSGI configuration file** — replace its contents with:
     ```python
     import os
     import sys

     path = '/home/yourusername/attendance-website/backend'
     if path not in sys.path:
         sys.path.insert(0, path)

     os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')

     from django.core.wsgi import get_wsgi_application
     application = get_wsgi_application()
     ```
8. (Optional, perf-only) **Static files mappings** on the Web tab — PythonAnywhere
   serves these directly, bypassing Django/WhiteNoise entirely, which is slightly
   faster but purely an optimization; everything works correctly without this too:
   | URL | Directory |
   |---|---|
   | `/static/` | `/home/yourusername/attendance-website/backend/staticfiles` |
   | `/media/` | `/home/yourusername/attendance-website/backend/media` |
   | `/assets/` | `/home/yourusername/attendance-website/frontend/dist/assets` |

   Don't map `/` to `frontend/dist` — PythonAnywhere's static mappings match by
   literal file path with no fallback, so that would also swallow `/api/...` and
   `/master/...` requests before Django ever sees them. The SPA's `index.html` and
   any client-side route (e.g. a password-reset deep link) are served by Django's
   catch-all view instead (see `serve_spa` in `config/views.py`) — that part needs
   to go through Django regardless.
9. Hit **Reload** on the Web tab. Visit `https://yourusername.pythonanywhere.com/`.

## 2. Resend (email)

1. Sign up at [resend.com](https://resend.com) (free tier).
2. Verify a sending domain (Domains → Add Domain, add the DNS records it gives
   you) — `DEFAULT_FROM_EMAIL` must be an address on a verified domain, or Resend
   rejects the send. Resend's own sandbox domain (`onboarding@resend.dev`) works
   for testing but is rate-limited and not meant for real use.
3. Create an API key (API Keys → Create API Key) and put it in `backend/.env` as
   `RESEND_API_KEY`.
4. Sanity check from a Bash console: `python manage.py shell -c "from django.core.mail import send_mail; send_mail('test', 'body', None, ['you@example.com'])"`.

## 3. Scheduled tasks via external cron

PythonAnywhere's free tier has no scheduled-task feature (check the **Tasks** tab
yourself to confirm current state — this changes). Instead:

1. Generate a long random `CRON_TOKEN` (see step 4 above) and set it in `backend/.env`.
2. Sign up at a free external cron service, e.g. [cron-job.org](https://cron-job.org).
3. Add one job per command, each a simple GET to:
   `https://yourusername.pythonanywhere.com/cron/<CRON_TOKEN>/<command>/`

   | Command | Suggested schedule | Why |
   |---|---|---|
   | `send_admin_digest` | daily | no-op when nothing's overdue/due, safe to run daily |
   | `auto_archive_completed_students` | daily | no-op when nothing qualifies, safe to run daily |
   | `backup_database` | weekly | always sends an email — daily would spam admins' inboxes |
   | `backup_files` | weekly | same reason; complementary raw-file backup (db.sqlite3 + media/) |

   A wrong token or unrecognized command both return a plain 404 — nothing to
   distinguish "token wrong" from "command wrong" from the outside.

## 4. Deploying a code change

```bash
# locally
cd frontend && npm run build && git add dist && cd ..
git add <backend files>
git commit -m "..."
git push

# on PythonAnywhere (Bash console)
cd ~/attendance-website
git pull
workon attendance-env
cd backend
pip install -r requirements.txt   # only if requirements.txt changed
python manage.py migrate          # only if there are new migrations
python manage.py collectstatic --noinput   # only if static files changed
```
Then **Reload** the web app from the Web tab — PythonAnywhere doesn't auto-restart
on `git pull` the way Render/Vercel auto-redeploy on push.

## 5. Restoring a backup

For a `backup_database` attachment (a gzipped `dumpdata` JSON):
1. Decompress it: `python -c "import gzip,shutil; shutil.copyfileobj(gzip.open('backup.json.gz','rb'), open('restore.json','wb'))"`
2. Stop the web app (or at least avoid traffic during the restore — SQLite locks the file).
3. `python manage.py migrate` (builds the schema if restoring into a fresh database), then `python manage.py loaddata restore.json`.
4. Sanity-check row counts, e.g. `python manage.py shell -c "from students.models import Student; print(Student.objects.count())"`.
5. Clean up `restore.json` afterward — don't leave decompressed data lying around.

For a `backup_files` attachment (a zip of `db.sqlite3` + `media/`): stop the web
app, unzip, and replace `backend/db.sqlite3` and `backend/media/` with the
extracted copies.

## 6. Old hosts (Render/Neon/Vercel)

Retired as part of this migration — Render service, Vercel project, and Neon
database are all deleted, and `render.yaml`, `frontend/vercel.json`,
`.github/workflows/db-backup.yml`, `DEPLOYMENT.md`, and `backend/README-DEPLOY.md`
have all been removed from the repo. PythonAnywhere is the only host now.
