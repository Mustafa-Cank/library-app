import logging
import threading

import pytest

from app import create_app, mail
from app.db import get_db
from conftest import PASSWORD, login, make_user, post

NEW_PASSWORD = "new-password-456"
BASE_URL = "https://library.example.com"


def send_queued():
    mail.retry_pending_emails()


def link_from_last_email(path):
    body = mail.sent_emails[-1]["body"]
    return next(word for word in body.split() if path in word)


def reset_path():
    link = link_from_last_email("/auth/reset/")
    return link[link.index("/auth/reset/"):]


def request_reset(client, email="ann@example.com", base_url="http://localhost"):
    # base_url sets the Host header (and the cookie domain, so the csrf token still works)
    with client.session_transaction(base_url=base_url) as session:
        session["csrf_token"] = "test-csrf"
    return client.post("/auth/forgot", data={"email": email, "csrf_token": "test-csrf"}, base_url=base_url)


def reset(client, path, password=NEW_PASSWORD):
    return post(client, path, {"password": password, "confirm": password})


# links in emails and the Host header

def test_reset_link_uses_base_url_not_host_header(app, client, db):
    app.config["BASE_URL"] = BASE_URL
    make_user(db, "ann@example.com")
    assert request_reset(client, base_url="http://evil.example").status_code == 302
    send_queued()

    link = link_from_last_email("/auth/reset/")
    assert link.startswith(BASE_URL + "/auth/reset/")
    assert "evil.example" not in mail.sent_emails[-1]["body"]


def test_verification_link_uses_base_url(app, client, db):
    app.config["BASE_URL"] = BASE_URL
    with client.session_transaction(base_url="http://evil.example") as session:
        session["csrf_token"] = "test-csrf"
    client.post(
        "/auth/register",
        data={"name": "Ann", "email": "ann@example.com", "password": PASSWORD, "confirm": PASSWORD,
              "csrf_token": "test-csrf"},
        base_url="http://evil.example",
    )
    assert link_from_last_email("/auth/verify/").startswith(BASE_URL + "/auth/verify/")


def test_without_base_url_the_request_host_is_used(client, db):
    make_user(db, "ann@example.com")
    request_reset(client)
    send_queued()
    assert link_from_last_email("/auth/reset/").startswith("http://localhost/auth/reset/")


def test_trusted_hosts_from_environment(app, monkeypatch):
    monkeypatch.setenv("TRUSTED_HOSTS", "library.example.com, www.library.example.com")
    trusted = create_app({"TESTING": True, "SECRET_KEY": "test-secret", "DATABASE": app.config["DATABASE"]})
    assert trusted.config["TRUSTED_HOSTS"] == ["library.example.com", "www.library.example.com"]

    client = trusted.test_client()
    assert client.get("/auth/forgot", headers={"Host": "library.example.com"}).status_code == 200
    assert client.get("/auth/forgot", headers={"Host": "evil.example"}).status_code == 400
    assert client.post("/auth/forgot", headers={"Host": "evil.example"}).status_code == 400


def test_missing_base_url_is_logged_outside_testing(app, caplog):
    with caplog.at_level(logging.WARNING):
        create_app({"SECRET_KEY": "x" * 40, "DATABASE": app.config["DATABASE"], "BASE_URL": ""})
    assert "BASE_URL is not set" in caplog.text

    caplog.clear()
    with caplog.at_level(logging.WARNING):
        create_app({"SECRET_KEY": "x" * 40, "DATABASE": app.config["DATABASE"], "BASE_URL": BASE_URL})
    assert "BASE_URL" not in caplog.text


# secret key checks

def test_placeholder_secret_key_is_refused(app):
    with pytest.raises(RuntimeError, match="example value"):
        create_app({"SECRET_KEY": "change-me", "DATABASE": app.config["DATABASE"], "BASE_URL": BASE_URL})
    # tests may still use it
    create_app({"TESTING": True, "SECRET_KEY": "change-me", "DATABASE": app.config["DATABASE"]})


def test_short_secret_key_is_logged(app, caplog):
    with caplog.at_level(logging.WARNING):
        create_app({"SECRET_KEY": "short-key", "DATABASE": app.config["DATABASE"], "BASE_URL": BASE_URL})
    assert "shorter than 32 characters" in caplog.text
    assert "short-key" not in caplog.text


# sessions after a password reset

def test_reset_logs_out_other_sessions(app, db):
    make_user(db, "ann@example.com")
    first = app.test_client()
    login(first, "ann@example.com")
    assert first.get("/account").status_code == 200

    second = app.test_client()
    request_reset(second)
    send_queued()
    reset(second, reset_path())

    response = first.get("/account")
    assert response.status_code == 302
    assert "/auth/login" in response.headers["Location"]
    with first.session_transaction() as session:
        assert "user_id" not in session

    # logging in again with the new password works
    assert login(first, "ann@example.com", NEW_PASSWORD).status_code == 302
    assert first.get("/account").status_code == 200


def test_reset_verifies_the_email(client, db):
    user_id = make_user(db, "ann@example.com", verified=False)
    request_reset(client)
    send_queued()
    reset(client, reset_path())

    assert db.execute("SELECT email_verified FROM users WHERE id = ?", (user_id,)).fetchone()[0] == 1
    assert login(client, "ann@example.com", NEW_PASSWORD).status_code == 302


def test_same_reset_link_used_twice_at_once(app, db):
    make_user(db, "ann@example.com")
    request_reset(app.test_client())
    send_queued()
    path = reset_path()

    clients = [app.test_client() for _ in range(4)]
    for client in clients:
        with client.session_transaction() as session:
            session["csrf_token"] = "test-csrf"
    barrier = threading.Barrier(len(clients))
    results = []

    def use_link(client, password):
        barrier.wait()
        response = client.post(path, data={"password": password, "confirm": password, "csrf_token": "test-csrf"})
        results.append((response.headers["Location"], password))

    threads = [
        threading.Thread(target=use_link, args=(client, f"password-number-{i}"))
        for i, client in enumerate(clients)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    winners = [password for location, password in results if location.endswith("/auth/login")]
    assert len(winners) == 1
    assert len([1 for location, _ in results if location.endswith("/auth/forgot")]) == len(clients) - 1
    assert login(app.test_client(), "ann@example.com", winners[0]).status_code == 302


# forgot password and resend verification only queue their emails

def recording_deliver(calls):
    def deliver(to, subject, body):
        calls.append(to)
    return deliver


@pytest.mark.parametrize("url,verified", [("/auth/forgot", True), ("/auth/resend", False)])
def test_account_emails_are_only_queued(app, client, db, monkeypatch, url, verified):
    make_user(db, "ann@example.com", verified=verified)
    calls = []
    monkeypatch.setattr(mail, "deliver", recording_deliver(calls))

    post(client, url, {"email": "ann@example.com"})

    assert calls == []
    row = db.execute("SELECT * FROM email_outbox").fetchone()
    assert row["status"] == "pending"
    assert row["attempts"] == 0
    assert row["next_attempt_at"] <= row["created_at"]

    monkeypatch.undo()
    result = app.test_cli_runner().invoke(args=["send-emails"])
    assert "Sent 1 pending email(s)." in result.output
    assert mail.sent_emails[-1]["to"] == "ann@example.com"
    assert get_db().execute("SELECT status FROM email_outbox").fetchone()[0] == "sent"
