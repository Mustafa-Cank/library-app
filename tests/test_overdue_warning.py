import logging

import pytest

from app import mail
from conftest import make_user, post

WARNING = "were due more than 15 minutes ago"


@pytest.fixture(autouse=True)
def reset_warning_time(monkeypatch):
    # the time of the last warning is kept per process, so start every test without one
    monkeypatch.setattr(mail, "last_queue_warning", None)


def add_overdue_email(db):
    db.execute(
        "INSERT INTO email_outbox (to_addr, subject, body, status, next_attempt_at, created_at)"
        " VALUES ('old@example.com', 'Old', 'old body', 'pending',"
        " datetime('now', 'localtime', '-20 minutes'), datetime('now', 'localtime', '-20 minutes'))"
    )


def forgot(client):
    return post(client, "/auth/forgot", {"email": "ann@example.com"})


def warnings(caplog):
    return [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING and WARNING in r.getMessage()]


def test_queuing_a_reset_email_warns_about_overdue_emails(client, db, caplog):
    make_user(db, "ann@example.com")
    add_overdue_email(db)
    with caplog.at_level(logging.WARNING):
        assert forgot(client).status_code == 302

    assert warnings(caplog) == [f"1 pending email(s) {WARNING}, is send-emails run every minute?"]
    # only the count, never addresses or bodies
    assert "old@example.com" not in caplog.text and "old body" not in caplog.text
    assert "ann@example.com" not in warnings(caplog)[0]


def test_warning_is_logged_once_per_window(client, db, caplog, monkeypatch):
    make_user(db, "ann@example.com")
    add_overdue_email(db)
    seconds = [1000]
    monkeypatch.setattr(mail, "monotonic", lambda: seconds[0])

    with caplog.at_level(logging.WARNING):
        forgot(client)
        seconds[0] += 14 * 60
        forgot(client)
    assert len(warnings(caplog)) == 1

    # after 15 minutes it is logged again
    seconds[0] += 2 * 60
    with caplog.at_level(logging.WARNING):
        forgot(client)
    assert len(warnings(caplog)) == 2


def test_no_warning_when_nothing_is_overdue(client, db, caplog):
    make_user(db, "ann@example.com")
    with caplog.at_level(logging.WARNING):
        forgot(client)
        forgot(client)
    assert warnings(caplog) == []
    assert mail.last_queue_warning is None


def test_send_emails_still_warns_every_run(db, caplog):
    add_overdue_email(db)
    with caplog.at_level(logging.WARNING):
        mail.retry_pending_emails(db)
        add_overdue_email(db)
        mail.retry_pending_emails(db)
    assert len(warnings(caplog)) == 2
