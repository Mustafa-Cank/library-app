"""Limits on failed logins and on requests that send emails.

Attempts are stored in the login_attempts table, so the limits work with
several worker processes and survive restarts.
"""
import logging
from datetime import timedelta

from flask import request

from .db import transaction
from .services import now, to_text

logger = logging.getLogger(__name__)

WINDOW_MINUTES = 15
MAX_FAILURES_PER_EMAIL = 5  # for the same email from the same ip
MAX_FAILURES_PER_IP = 20
MAX_EMAILS_PER_IP = 5  # forgot password and resend verification together
KEEP_HOURS = 24

BLOCKED_MESSAGE = f"Too many failed attempts. Please try again in {WINDOW_MINUTES} minutes."
EMAIL_BLOCKED_MESSAGE = f"Too many requests. Please try again in {WINDOW_MINUTES} minutes."


def client_ip():
    # behind a proxy this is only right when TRUST_PROXY=1 (see create_app)
    return request.remote_addr or ""


def window_start():
    return to_text(now() - timedelta(minutes=WINDOW_MINUTES))


def count(db, sql, params):
    return db.execute("SELECT COUNT(*) FROM login_attempts WHERE " + sql, params).fetchone()[0]


def record(db, kind, email, ip):
    db.execute(
        "INSERT INTO login_attempts (kind, email, ip, attempted_at) VALUES (?, ?, ?, ?)",
        (kind, email[:254], ip, to_text(now())),
    )
    # old rows are never needed again, so clean them up while we're here
    db.execute(
        "DELETE FROM login_attempts WHERE attempted_at < ?",
        (to_text(now() - timedelta(hours=KEEP_HOURS)),),
    )


def login_blocked(db, email, ip):
    since = window_start()
    per_email = count(
        db, "kind = 'login' AND email = ? AND ip = ? AND attempted_at > ?", (email[:254], ip, since)
    )
    per_ip = count(db, "kind = 'login' AND ip = ? AND attempted_at > ?", (ip, since))
    if per_email >= MAX_FAILURES_PER_EMAIL or per_ip >= MAX_FAILURES_PER_IP:
        logger.warning("login blocked for ip %s (%s for this email, %s for this ip)", ip, per_email, per_ip)
        return True
    return False


def start_login_attempt(db, email, ip):
    """Check the limit and count this login attempt, before the password is checked.
    Returns False when blocked. Check and insert run in one write transaction, so
    parallel requests can't all pass the check before any of them is counted.
    A successful login removes the row again with clear_failed_logins()."""
    with transaction(db):
        if login_blocked(db, email, ip):
            return False
        record(db, "login", email, ip)
    return True


def clear_failed_logins(db, email, ip):
    db.execute(
        "DELETE FROM login_attempts WHERE kind = 'login' AND email = ? AND ip = ?", (email[:254], ip)
    )


def email_request_blocked(db, ip):
    """Check the limit for requests that send an email, and count this one."""
    if count(db, "kind = 'email' AND ip = ? AND attempted_at > ?", (ip, window_start())) >= MAX_EMAILS_PER_IP:
        logger.warning("email request blocked for ip %s", ip)
        return True
    # the email isn't stored, so the table doesn't show which addresses were asked for
    record(db, "email", "", ip)
    return False
