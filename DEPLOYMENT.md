# Live deployment

This is the real, currently-live setup — for the general "how to deploy from scratch
on any host" walkthrough, see `backend/README-DEPLOY.md`. This file documents what's
actually running today: the exact URLs, how the three pieces are wired together, how
to ship a code change, what it costs, and how to back it up.

## The three pieces and how they connect

```
   Browser
      |
      v
  Vercel (frontend, static React build)
      |  API calls to VITE_API_BASE_URL (baked in at build time)
      v
  Render (backend, Django + gunicorn)
      |  DATABASE_URL
      v
  Neon (Postgres database)
```

- **Frontend (Vercel)** is a static build of `frontend/`. It doesn't know the backend's
  URL at runtime — Vite bakes `VITE_API_BASE_URL` into the JS bundle at *build* time, so
  changing that env var always requires a rebuild (a redeploy), not just a settings change.
- **Backend (Render)** talks to the database via `DATABASE_URL`, and only accepts
  requests from/for the frontend's origin because `ALLOWED_HOSTS`, `CORS_ALLOWED_ORIGINS`,
  `CSRF_TRUSTED_ORIGINS`, and `FRONTEND_URL` are all set to point at each other.
- **Database (Neon)** is a standalone Postgres instance — not tied to Render at all, so
  it could be pointed at from a different backend host later without any data migration.

## Live URLs

| What | URL |
|---|---|
| App (what users log into) | https://attendance-website-tan.vercel.app |
| Backend API | https://attendance-backend-65dn.onrender.com |
| Django admin panel (raw DB access, see below) | https://attendance-backend-65dn.onrender.com/admin/ |
| Database | Neon project — no public URL, managed from console.neon.tech |
| Frontend host dashboard | vercel.com → your project |
| Backend host dashboard | render.com → `attendance-backend` service |

## Deploying a code change

Both Vercel and Render are connected directly to the GitHub repo (`master` branch), so
**shipping a change is just a normal push**:

```bash
git add <files>
git commit -m "..."
git push
```

That's it — both platforms auto-detect the push and redeploy:
- **Render** rebuilds the backend (`pip install` → `collectstatic` → `migrate` →
  restart gunicorn). Takes ~1–2 minutes. Watch progress in the Render dashboard's
  **Logs** tab. Any new Django migration in your push runs automatically as part of
  this build — no manual step needed.
- **Vercel** rebuilds the frontend (`npm run build`). Takes under a minute. Watch
  progress in the Vercel dashboard's **Deployments** tab.

You don't need to trigger either manually, and you don't need to touch env vars again
unless you're changing the URLs themselves (e.g. moving to a custom domain) or adding a
brand-new setting that needs a value in production.

**If a deploy breaks something**: both Render and Vercel keep every previous deploy and
let you roll back to it with one click from their respective dashboards (Render:
service page → "Deploys" → pick an old one → "Redeploy"; Vercel: "Deployments" → pick
an old one → "Promote to Production") — faster than reverting the commit while you
figure out the fix.

## Cost

Everything is currently on free tiers — **$0/month today**.

| Service | Free tier limits | What it means here |
|---|---|---|
| **Neon** | 0.5 GB storage, autoscales to 2 CU, scales to zero when idle, 10 branches | Plenty of headroom for now. Scale-to-zero causes a brief (~1-2s) delay on the first query after idle — not noticeable in practice. |
| **Render** | 750 free instance-hours/month (shared across free services), spins down after ~15 min of no traffic | The backend sleeps when nobody's using the app; the *first* request after that wakes it up and takes ~30-50s. Every request after that is normal speed until it goes idle again. |
| **Vercel** | 100 GB bandwidth/month, generous build minutes | Comfortably enough for this app's traffic. Note: Vercel's free "Hobby" tier is officially meant for personal/non-commercial projects — using it for a paying business is a gray area worth knowing about, even though nothing technically blocks it today. |

**If/when you outgrow free tiers** (more real users, no tolerance for the cold-start
delay, more storage):

| Service | Next tier | Approx. cost |
|---|---|---|
| Render | Starter (always-on, no cold start, more RAM) | ~$7/month |
| Neon | Launch (more storage/compute) | ~$19/month and up, usage-based |
| Vercel | Pro (removes the commercial-use gray area, more bandwidth) | ~$20/month |

So realistically: **$0/month now**, and **roughly $7–46+/month** once the business
outgrows free tiers or you want to remove the Render cold-start delay — you can upgrade
each service independently and only when it actually starts to matter. These are each
provider's current list prices (as of now) — check their pricing pages before budgeting
long-term, since providers change these periodically.

## Backing up the live application

The `backup_data` management command already in this repo
(`backend/audit/management/commands/backup_data.py`) **only works for local SQLite** —
it won't work against the live Neon Postgres database. For the live database, use
Django's built-in data export instead, run from your own machine against the production
`DATABASE_URL`:

```powershell
cd "E:\attendance website\backend"
$env:DATABASE_URL = "paste-your-neon-connection-string-here"
..\venv\Scripts\python.exe manage.py dumpdata --exclude=contenttypes --exclude=auth.permission --exclude=sessions -o "backups\prod_backup_$(Get-Date -Format yyyyMMdd_HHmmss).json"
```

This exports every row in the production database (students, batches, invoices,
attendance, everything except Django's internal bookkeeping tables) to a single JSON
file on your machine. To restore from one of these later:

```powershell
$env:DATABASE_URL = "paste-your-neon-connection-string-here"
..\venv\Scripts\python.exe manage.py loaddata "backups\prod_backup_20260811_143146.json"
```

Note this captures **database rows only, not uploaded files** (course material PDFs,
client logos) — those live on Render's disk, which is already documented as ephemeral
(lost on redeploy) in `backend/README-DEPLOY.md`. If you start relying on uploaded
files for real business use, that's worth revisiting with proper file storage (S3 /
Cloudflare R2) rather than Render's local disk.

**Automatic safety net**: Neon also keeps its own point-in-time recovery history
independent of anything above — check console.neon.tech → your project → "Restore" for
how far back that currently goes on the free tier (typically a rolling window of a few
days). That covers "oops, deleted the wrong row an hour ago" without needing one of the
manual dumps above, but isn't a substitute for keeping periodic exports of your own,
since that window is limited and tied to Neon specifically.

There's no scheduled/automatic version of the manual backup above yet — it's a run-it-
yourself command for now. Worth doing before any risky change (bulk data edit, a
migration you're unsure about) and periodically otherwise.
