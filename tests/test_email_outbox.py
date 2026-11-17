import logging
import smtplib

from app import mail
from app.db import transaction
from app.services import from_text, now, to_text
from conftest import post


def outbox(db):
    return db.execute("SELECT * FROM email_outbox ORDER BY id").fetchall()


def make_due(db):
    # pretend the backoff time has passed
    db.execute("UPDATE email_outbox SET next_attempt_at = ? WHERE status = 'pending'", (to_text(now()),))


def broken_server(to, subject, body):
    raise smtplib.SMTPServerDisconnected("Connection unexpectedly closed")


def test_sent_email_is_marked_sent_and_body_is_cleared(db):
    mail.send_email("m@example.com", "Hello", "secret link http://x/verify/abc")

    assert mail.sent_emails[-1]["body"] == "secret link http://x/verify/abc"
    row = outbox(db)[0]
    assert row["status"] == "sent"
    assert row["sent_at"] is not None
    assert row["body"] == ""
    assert row["attempts"] == 0


def test_failed_delivery_stays_pending_with_backoff(db, monkeypatch, caplog):
    monkeypatch.setattr(mail, "deliver", broken_server)
    before = to_text(now())
    with caplog.at_level(logging.WARNING):
        mail.send_email("m@example.com", "Hello", "secret link http://x/verify/abc")

    row = outbox(db)[0]
    assert row["status"] == "pending"
    assert row["attempts"] == 1
    assert row["last_error"] == "SMTPServerDisconnected: Connection unexpectedly closed"
    assert row["next_attempt_at"] > before
    assert row["body"] == "secret link http://x/verify/abc"
    assert "not sent (attempt 1)" in caplog.text
    assert "verify/abc" not in caplog.text


def test_backoff_grows_with_each_failure(db, monkeypatch):
    monkeypatch.setattr(mail, "deliver", broken_server)
    mail.send_email("m@example.com", "Hello", "body")

    waits = []
    for _ in range(3):
        make_due(db)
        start = now()
        mail.retry_pending_emails(db)
        row = outbox(db)[0]
        waits.append(round((from_text(row["next_attempt_at"]) - start).total_seconds() / 60))
    assert waits == [5, 15, 60]
    assert outbox(db)[0]["attempts"] == 4


def test_retry_sends_pending_email_later(db, monkeypatch):
    monkeypatch.setattr(mail, "deliver", broken_server)
    mail.send_email("m@example.com", "Hello", "body text")
    monkeypatch.undo()

    # not due yet, so nothing happens
    assert mail.retry_pending_emails(db) == 0
    assert mail.sent_emails == []

    make_due(db)
    assert mail.retry_pending_emails(db) == 1
    assert mail.sent_emails == [{"to": "m@example.com", "subject": "Hello", "body": "body text"}]
    row = outbox(db)[0]
    assert row["status"] == "sent"
    assert row["body"] == ""
    assert row["attempts"] == 1

    # already sent, not sent again
    make_due(db)
    assert mail.retry_pending_emails(db) == 0


def test_five_failures_mark_email_failed_and_log_error(db, monkeypatch, caplog):
    monkeypatch.setattr(mail, "deliver", broken_server)
    mail.send_email("m@example.com", "Hello", "body")
    with caplog.at_level(logging.WARNING):
        for _ in range(4):
            make_due(db)
            mail.retry_pending_emails(db)

    row = outbox(db)[0]
    assert row["status"] == "failed"
    assert row["attempts"] == 5
    assert row["next_attempt_at"] is None
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert len(errors) == 1
    assert "failed after 5 attempts" in errors[0].getMessage()

    make_due(db)
    assert mail.retry_pending_emails(db) == 0


def test_registration_works_when_mail_server_is_down(client, db, monkeypatch):
    monkeypatch.setattr(mail, "deliver", broken_server)
    response = post(client, "/auth/register", {
        "name": "New", "email": "new@example.com", "password": "longpassword", "confirm": "longpassword",
    })

    assert response.status_code == 302
    assert db.execute("SELECT 1 FROM users WHERE email = 'new@example.com'").fetchone()
    row = outbox(db)[0]
    assert row["to_addr"] == "new@example.com"
    assert row["status"] == "pending"
    assert "/auth/verify/" in row["body"]


def test_email_inside_transaction_is_only_queued(db):
    with transaction(db):
        mail.send_email("m@example.com", "Hello", "body")
    assert mail.sent_emails == []
    assert outbox(db)[0]["status"] == "pending"

    assert mail.retry_pending_emails(db) == 1
    assert mail.sent_emails[0]["subject"] == "Hello"


def test_email_inside_rolled_back_transaction_is_dropped(db):
    try:
        with transaction(db):
            mail.send_email("m@example.com", "Hello", "body")
            raise RuntimeError("undo")
    except RuntimeError:
        pass
    assert outbox(db) == []


def test_send_emails_command(app, db, monkeypatch):
    monkeypatch.setattr(mail, "deliver", broken_server)
    mail.send_email("m@example.com", "Hello", "body")
    monkeypatch.undo()
    make_due(db)

    result = app.test_cli_runner().invoke(args=["send-emails"])
    assert "Sent 1 pending email(s)." in result.output
    assert outbox(db)[0]["status"] == "sent"
