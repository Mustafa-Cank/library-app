import logging
import os
import smtplib
from datetime import datetime, timedelta
from email.message import EmailMessage
from time import monotonic

from flask import current_app

from .db import get_db, in_transaction, insert

logger = logging.getLogger(__name__)

# used by the tests to check what was sent
sent_emails = []

MAX_ATTEMPTS = 5
BACKOFF_MINUTES = [1, 5, 15, 60]  # wait after the 1st, 2nd, 3rd and later failures
LEASE_MINUTES = 5  # an email being sent right now is left alone by other senders for this long
RETRY_RUN_SECONDS = 4 * 60  # a send-emails run stops claiming emails after this, well inside the lease
OVERDUE_WARNING_MINUTES = 15  # emails due for longer than this mean send-emails isn't run often enough
SMTP_TIMEOUT = 10  # seconds


def deliver(to, subject, body):
    """Actually send one email. Raises if it can't be sent.
    Tests replace this function to simulate a broken mail server."""
    config = current_app.config

    if current_app.testing:
        sent_emails.append({"to": to, "subject": subject, "body": body})
        return

    if config["SMTP_HOST"]:
        msg = EmailMessage()
        msg["From"] = config["MAIL_FROM"]
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(config["SMTP_HOST"], config["SMTP_PORT"], timeout=SMTP_TIMEOUT) as smtp:
            smtp.starttls()
            if config["SMTP_USER"]:
                smtp.login(config["SMTP_USER"], config["SMTP_PASSWORD"])
            smtp.send_message(msg)
        return

    # no SMTP server configured: write the email to a file so it can be read in development
    path = os.path.join(current_app.instance_path, "outbox.log")
    text = f"--- {datetime.now():%Y-%m-%d %H:%M} ---\nTo: {to}\nSubject: {subject}\n\n{body}\n\n"
    with open(path, "a", encoding="utf8") as f:
        f.write(text)
    # the body is not logged because it can contain verification links
    logger.info("email to %r written to %s: %s", to, path, subject)


def send_email(to, subject, body, db=None, queue_only=False):
    """Save the email in the outbox and try to send it straight away.

    Never raises because delivery failed: the email stays pending and is retried
    by `flask --app app send-emails`. When called inside transaction() the email is
    only queued, so it is saved (or rolled back) together with the transaction and
    sent by the next send-emails run. With queue_only=True it is always only queued,
    so the request doesn't wait for the mail server (used where the response time
    must not show whether an account exists).
    """
    from .services import now, to_text

    if db is None:
        db = get_db()
    current = now()

    if queue_only or in_transaction(db):
        email_id = insert(
            db,
            "INSERT INTO email_outbox (to_addr, subject, body, status, next_attempt_at, created_at)"
            " VALUES (?, ?, ?, 'pending', ?, ?)",
            (to, subject, body, to_text(current), to_text(current)),
        )
        logger.info("email %s to %r queued", email_id, to)
        if queue_only:
            # these wait for send-emails, so make a missing cron job visible in the web logs too
            warn_about_overdue_emails_now_and_then(db, current)
        return

    # next_attempt_at is set a bit ahead so a send-emails run doesn't pick it up meanwhile
    email_id = insert(
        db,
        "INSERT INTO email_outbox (to_addr, subject, body, status, next_attempt_at, created_at)"
        " VALUES (?, ?, ?, 'pending', ?, ?)",
        (to, subject, body, to_text(current + timedelta(minutes=LEASE_MINUTES)), to_text(current)),
    )
    row = db.execute("SELECT * FROM email_outbox WHERE id = ?", (email_id,)).fetchone()
    attempt_delivery(db, row)


def attempt_delivery(db, row):
    """Try to send one outbox row and record the result. Returns True if it was sent."""
    from .services import now, to_text

    try:
        deliver(row["to_addr"], row["subject"], row["body"])
    except Exception as e:
        record_failure(db, row, e)
        return False

    # clear the body so verification links don't stay in the database
    db.execute(
        "UPDATE email_outbox SET status = 'sent', sent_at = ?, body = '', next_attempt_at = NULL"
        " WHERE id = ?",
        (to_text(now()), row["id"]),
    )
    logger.info("email %s sent to %r", row["id"], row["to_addr"])
    return True


def record_failure(db, row, error):
    from .services import now, to_text

    attempts = row["attempts"] + 1
    # class name and a short message only, never the body
    message = f"{type(error).__name__}: {error}"[:200]

    if attempts >= MAX_ATTEMPTS:
        # it won't be sent any more, so drop the body (it can contain links)
        db.execute(
            "UPDATE email_outbox SET status = 'failed', attempts = ?, last_error = ?, next_attempt_at = NULL,"
            " body = '' WHERE id = ?",
            (attempts, message, row["id"]),
        )
        logger.error("email %s to %r failed after %s attempts: %s", row["id"], row["to_addr"], attempts, message)
        return

    wait = BACKOFF_MINUTES[min(attempts, len(BACKOFF_MINUTES)) - 1]
    db.execute(
        "UPDATE email_outbox SET attempts = ?, last_error = ?, next_attempt_at = ? WHERE id = ?",
        (attempts, message, to_text(now() + timedelta(minutes=wait)), row["id"]),
    )
    logger.warning(
        "email %s to %r not sent (attempt %s), retrying in %s min: %s",
        row["id"], row["to_addr"], attempts, wait, message,
    )


def warn_about_overdue_emails(db, current):
    """Log a warning when pending emails have been due for a while: probably no cron
    job runs send-emails. Returns True if it warned. Only counts are logged."""
    from .services import to_text

    overdue = db.execute(
        "SELECT COUNT(*) FROM email_outbox WHERE status = 'pending' AND next_attempt_at < ?",
        (to_text(current - timedelta(minutes=OVERDUE_WARNING_MINUTES)),),
    ).fetchone()[0]
    if not overdue:
        return False
    logger.warning(
        "%s pending email(s) were due more than %s minutes ago, is send-emails run every minute?",
        overdue, OVERDUE_WARNING_MINUTES,
    )
    return True


# monotonic() time of the last warning from a web request, None if there was none yet
last_queue_warning = None


def warn_about_overdue_emails_now_and_then(db, current):
    """Same check for web requests, but at most once every OVERDUE_WARNING_MINUTES
    per process, so a busy site doesn't fill the log."""
    global last_queue_warning
    if last_queue_warning is not None and monotonic() - last_queue_warning < OVERDUE_WARNING_MINUTES * 60:
        return
    if warn_about_overdue_emails(db, current):
        last_queue_warning = monotonic()


def retry_pending_emails(db=None):
    """Send pending emails that are due. Returns how many were sent."""
    from .services import now, to_text

    if db is None:
        db = get_db()
    current = now()
    rows = db.execute(
        "SELECT * FROM email_outbox WHERE status = 'pending' AND next_attempt_at <= ? ORDER BY id",
        (to_text(current),),
    ).fetchall()

    warn_about_overdue_emails(db, current)

    started = monotonic()
    sent = 0
    for row in rows:
        # slow mail servers could make a run take long; stop and leave the rest to the next run
        if monotonic() - started > RETRY_RUN_SECONDS:
            logger.warning("send-emails stopped after %s seconds, the rest is sent next run", RETRY_RUN_SECONDS)
            break
        # claim the row first, so a second send-emails running at the same time skips it.
        # The lease starts now, not when the run started, so it can't be over already.
        claimed = db.execute(
            "UPDATE email_outbox SET next_attempt_at = ?"
            " WHERE id = ? AND status = 'pending' AND next_attempt_at = ?",
            (to_text(now() + timedelta(minutes=LEASE_MINUTES)), row["id"], row["next_attempt_at"]),
        )
        if claimed.rowcount != 1:
            continue
        if attempt_delivery(db, row):
            sent += 1
    return sent
