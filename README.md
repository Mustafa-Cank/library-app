# Library App

A multi-branch library management app built with Flask and SQLite.

Members can search the catalogue, borrow, return and reserve books, pay fines (test mode)
and get recommendations. Librarians check books in and out and manage the catalogue.
Admins get a dashboard, CSV reports and user management. There is also a small REST API.

I built it as a solo portfolio project. I developed it locally from September 2026 and first uploaded it to GitHub in November 2026.

## Tech stack

- Python, Flask 3.1, Gunicorn
- SQLite by default, with SQL migrations that are ready for PostgreSQL
- pytest (198 tests)
- Docker

## Setup

```bash
python -m venv .venv
.venv\Scripts\activate        # on macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env          # then set SECRET_KEY
flask --app app seed          # creates instance/library.sqlite with demo data
flask --app app run
```

Demo accounts (password `password123`):

| Email                 | Role      |
|-----------------------|-----------|
| admin@example.com     | admin     |
| librarian@example.com | librarian |
| member@example.com    | member    |

These accounts are demo data for local use only and must never be used on a real server.

Use `flask --app app init-db` instead of `seed` for an empty database.

The schema lives in `app/migrations/`. After pulling changes, run
`flask --app app migrate` to update an existing database without losing data.
See `docs/postgres.md` for notes on moving to PostgreSQL.

Without SMTP settings, emails (like verification links) are written to `instance/outbox.log`.
Password reset and "resend verification" emails only show up there after running
`flask --app app send-emails`, also in development.

Set `BASE_URL` (for example `https://library.example.com`) in production. Links in emails are
built from it; without it they use the `Host` header of the request, which a client can fake
to get a reset link pointing at another site. The app logs a warning at startup when it is
missing. `TRUSTED_HOSTS` (comma separated) can also restrict the host names the app answers to.

Behind a reverse proxy, set `TRUST_PROXY=1` so the client IP address (used by the
login rate limit) is read from the `X-Forwarded-For` header. Don't set it otherwise.

Logs go to stderr. Set `LOG_LEVEL` in `.env` (`DEBUG`, `INFO`, `WARNING`, `ERROR`, default `INFO`).

## Docker

```bash
docker build -t library-app .
docker run -p 8000:8000 -e SECRET_KEY=... -v library-data:/app/instance library-app
```

The container runs `flask --app app migrate` on start, then serves the app with gunicorn
on port 8000. The database and outbox log live in the `/app/instance` volume. Pass other
settings (`BASE_URL`, `SMTP_*`, `MAIL_FROM`, `LOG_LEVEL`...) with `-e` too, there is no `.env`
in the image. Set `-e BASE_URL=https://library.example.com` so links in emails point at your site.

The container health check requests `/` with the `Host` header from `HEALTH_HOST` (default
`localhost`). When `TRUSTED_HOSTS` is set, either include `localhost` in it or set
`-e HEALTH_HOST=library.example.com` (one of your trusted host names), otherwise the
container is reported unhealthy.

Gunicorn's access log is off by default, because the paths of verification and reset links
contain one-time tokens. Set `-e ACCESS_LOG=1` to turn it on, and keep those logs private.

Any command given after the image name runs instead of the web server (after the migration).
To add the demo data:

```bash
docker run --rm -e SECRET_KEY=... -v library-data:/app/instance library-app flask --app app seed
```

The daily job works the same way with `flask --app app send-reminders`. Password reset and
"resend verification" emails are only sent by `send-emails`, so run it every minute from the
host's cron (or any scheduler), against the same volume:

```bash
* * * * * docker run --rm -e SECRET_KEY=... -e BASE_URL=... -v library-data:/app/instance library-app flask --app app send-emails
```

Behind an HTTPS reverse proxy, also set `-e SESSION_COOKIE_SECURE=1 -e TRUST_PROXY=1`.

## Daily job

Run this once a day (cron or Windows Task Scheduler) to send due date reminders
and expire old holds:

```bash
flask --app app send-reminders
```

Emails are saved in the `email_outbox` table. Most are sent straight away; if sending fails
they are retried later (after 1, 5, 15 and 60 minutes, then marked `failed` after 5 tries).
Password reset and "resend verification" emails are never sent during the request (so the
response time doesn't show whether an account exists): they are only queued. Run this every
minute (cron or Windows Task Scheduler) so they arrive quickly and retries go out
(`send-reminders` does it too):

```bash
flask --app app send-emails
```

A run stops picking up new emails after 4 minutes and leaves the rest for the next run. The
email body (which can contain links) is cleared once the email is sent or marked `failed`.

## Rules

- Loans last 14 days, max 5 active loans per member.
- Late returns are fined 25p per day, capped at £10 per loan.
- Unpaid fines over £5 block borrowing.
- When a reserved book is returned it is held for the first person in the queue for 3 days.
- Email verification links expire after 24 hours, API tokens after 24 hours.
- Password reset links expire after 1 hour and work once. Resetting a password logs out all
  web sessions and API tokens of that account, and marks the email as verified.
- After 5 failed logins for the same email from the same IP address, or 20 failed logins
  from one IP address, logins (web and `POST /api/token`) are blocked for 15 minutes.
  A successful login clears the failures for that email and IP address. The per-account
  limit is per email and IP address on purpose: a limit per email alone would let anyone
  lock a member out by guessing wrong passwords for their address.
- "Forgot password" and "resend verification" together are limited to 5 requests per IP
  address per 15 minutes.
- Librarians can edit and delete books and remove copies from the book page. Copies that are
  on loan or on the hold shelf can't be removed, and a book can't be deleted while it has
  active loans, holds or reservations. Copies and books with loan or reservation history are
  withdrawn instead of deleted: they disappear from search, the API and stock counts, but the
  history and reports keep them. A withdrawn book keeps its ISBN, so the same ISBN can't be
  added again as a new book.

## Test payments

Payments are test mode only. Card `4242 4242 4242 4242` succeeds and
`4000 0000 0000 0002` is declined. No real payment provider is used.

## API

Get a token, then send it as `Authorization: Bearer <token>`.

| Method | Path                         | Description                          |
|--------|------------------------------|--------------------------------------|
| POST   | /api/token                   | `{"email", "password"}` → token      |
| GET    | /api/books?q=&genre=&branch= | search books (first 100 results)     |
| GET    | /api/books/<id>              | book with availability per branch    |
| GET    | /api/loans                   | your active loans                    |
| POST   | /api/loans                   | `{"book_id", "branch_id"}` borrow    |
| POST   | /api/loans/<id>/return       | return a loan                        |
| GET    | /api/reservations            | your reservations and queue position |
| POST   | /api/reservations            | `{"book_id", "branch_id"}` reserve   |
| GET    | /api/recommendations         | recommended books                    |

## Tests

```bash
pytest
```
