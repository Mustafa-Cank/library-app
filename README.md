# Library App

A multi-branch library management app built with Flask and SQLite.

Members can search the catalogue, borrow, return and reserve books, pay fines (test mode)
and get recommendations. Librarians check books in and out and manage the catalogue.
Admins get a dashboard, CSV reports and user management. There is also a small REST API.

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

Use `flask --app app init-db` instead of `seed` for an empty database.

The schema lives in `app/migrations/`. After pulling changes, run
`flask --app app migrate` to update an existing database without losing data.
See `docs/postgres.md` for notes on moving to PostgreSQL.

Without SMTP settings, emails (like verification links) are written to `instance/outbox.log`.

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
settings (`SMTP_*`, `MAIL_FROM`, `LOG_LEVEL`...) with `-e` too, there is no `.env` in the image.

Any command given after the image name runs instead of the web server (after the migration).
To add the demo data:

```bash
docker run --rm -e SECRET_KEY=... -v library-data:/app/instance library-app flask --app app seed
```

The daily job works the same way with `flask --app app send-reminders`.

Behind an HTTPS reverse proxy, also set `-e SESSION_COOKIE_SECURE=1 -e TRUST_PROXY=1`.

## Daily job

Run this once a day (cron or Windows Task Scheduler) to send due date reminders
and expire old holds:

```bash
flask --app app send-reminders
```

Emails are saved in the `email_outbox` table and sent straight away. If sending fails
they are retried later (after 1, 5, 15 and 60 minutes, then marked `failed` after 5 tries).
Run this every few minutes to send retries (`send-reminders` does it too):

```bash
flask --app app send-emails
```

## Rules

- Loans last 14 days, max 5 active loans per member.
- Late returns are fined 25p per day, capped at £10 per loan.
- Unpaid fines over £5 block borrowing.
- When a reserved book is returned it is held for the first person in the queue for 3 days.
- Email verification links expire after 24 hours, API tokens after 24 hours.
- Password reset links expire after 1 hour and work once. Resetting a password logs out all API tokens.
- After 5 failed logins for the same email from the same IP address, or 20 failed logins
  from one IP address, logins (web and `POST /api/token`) are blocked for 15 minutes.
  A successful login clears the failures for that email and IP address.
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
