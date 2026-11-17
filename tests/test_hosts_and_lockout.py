import logging

import pytest

from app import create_app, mail
from app.services import now, to_text
from conftest import PASSWORD, login, make_user

WRONG = "wrong-password"


# untrusted Host header

@pytest.fixture
def trusted_client(app):
    trusted = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret",
        "DATABASE": app.config["DATABASE"],
        "TRUSTED_HOSTS": ["library.example.com"],
    })
    return trusted.test_client()


@pytest.mark.parametrize("method,url", [
    ("get", "/"),
    ("post", "/auth/login"),
    ("get", "/api/books"),
    ("post", "/api/token"),
])
def test_untrusted_host_gets_plain_400(trusted_client, method, url):
    response = getattr(trusted_client, method)(url, headers={"Host": "evil.example"})
    assert response.status_code == 400
    assert response.get_data(as_text=True) == "Bad request."


def test_trusted_host_still_works(trusted_client, db):
    make_user(db, "ann@example.com")
    assert trusted_client.get("/", headers={"Host": "library.example.com"}).status_code == 200
    response = trusted_client.post(
        "/api/token", json={"email": "ann@example.com", "password": PASSWORD},
        headers={"Host": "library.example.com"},
    )
    assert response.status_code == 201


# blocked logins

def login_from(client, email, password):
    with client.session_transaction() as session:
        session["csrf_token"] = "test-csrf"
    return client.post(
        "/auth/login",
        data={"email": email, "password": password, "csrf_token": "test-csrf"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )


def attempts(db):
    return db.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0]


def test_blocked_attempts_are_not_counted_and_do_not_extend_the_lockout(client, db):
    make_user(db, "ann@example.com")
    for _ in range(5):
        assert login_from(client, "ann@example.com", WRONG).status_code == 200
    assert attempts(db) == 5

    for password in (WRONG, PASSWORD, WRONG):
        assert login_from(client, "ann@example.com", password).status_code == 429
    response = client.post(
        "/api/token", json={"email": "ann@example.com", "password": WRONG}, environ_base={"REMOTE_ADDR": "10.0.0.1"}
    )
    assert response.status_code == 429
    assert attempts(db) == 5

    # the window counts from the 5 real failures, not from the blocked tries
    db.execute("UPDATE login_attempts SET attempted_at = datetime('now', 'localtime', '-16 minutes')")
    assert login_from(client, "ann@example.com", PASSWORD).status_code == 302


# API next to a stale web session

def test_api_token_works_with_a_stale_session_cookie(client, db):
    make_user(db, "ann@example.com")
    login(client, "ann@example.com")
    token = client.post("/api/token", json={"email": "ann@example.com", "password": PASSWORD}).get_json()["token"]

    # the web session is now outdated (as after a password reset elsewhere)
    db.execute("UPDATE users SET session_version = session_version + 1")
    response = client.get("/api/loans", headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 200
    assert "loans" in response.get_json()
    # the stale web session itself is logged out
    assert client.get("/account").status_code == 302


# a missing send-emails cron job shows up in the logs

def test_warning_for_emails_waiting_too_long(db, caplog):
    mail.send_email("m@example.com", "Hello", "body", queue_only=True)
    with caplog.at_level(logging.WARNING):
        mail.retry_pending_emails(db)
    assert "were due more than" not in caplog.text

    mail.send_email("n@example.com", "Hello", "body", queue_only=True)
    db.execute(
        "UPDATE email_outbox SET next_attempt_at = datetime('now', 'localtime', '-20 minutes')"
        " WHERE status = 'pending'"
    )
    with caplog.at_level(logging.WARNING):
        assert mail.retry_pending_emails(db) == 1
    assert "1 pending email(s) were due more than 15 minutes ago" in caplog.text


def test_no_warning_for_emails_waiting_for_a_retry(db, caplog, monkeypatch):
    def broken_server(to, subject, body):
        raise OSError("down")

    monkeypatch.setattr(mail, "deliver", broken_server)
    mail.send_email("m@example.com", "Hello", "body")
    # created long ago, but its next try is still in the future: nothing is wrong
    db.execute("UPDATE email_outbox SET created_at = '2000-01-01 00:00:00'")
    with caplog.at_level(logging.WARNING):
        mail.retry_pending_emails(db)
    assert "were due more than" not in caplog.text
    assert db.execute("SELECT next_attempt_at FROM email_outbox").fetchone()[0] > to_text(now())
