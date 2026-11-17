from app import create_app, mail
from app.db import get_db
from conftest import PASSWORD, make_user

WRONG = "wrong-password"


def login_from(client, email, password, ip="10.0.0.1"):
    with client.session_transaction() as session:
        session["csrf_token"] = "test-csrf"
    return client.post(
        "/auth/login",
        data={"email": email, "password": password, "csrf_token": "test-csrf"},
        environ_base={"REMOTE_ADDR": ip},
    )


def api_login(client, email, password, ip="10.0.0.1"):
    return client.post(
        "/api/token", json={"email": email, "password": password}, environ_base={"REMOTE_ADDR": ip}
    )


def email_request(client, url, ip="10.0.0.1"):
    with client.session_transaction() as session:
        session["csrf_token"] = "test-csrf"
    return client.post(
        url, data={"email": "ann@example.com", "csrf_token": "test-csrf"}, environ_base={"REMOTE_ADDR": ip}
    )


def fail(client, email, times, ip="10.0.0.1"):
    for _ in range(times):
        assert login_from(client, email, WRONG, ip).status_code == 200


def test_five_failures_block_even_the_right_password(client, db):
    make_user(db, "ann@example.com")
    fail(client, "ann@example.com", 5)

    response = login_from(client, "ann@example.com", PASSWORD)
    assert response.status_code == 429
    assert b"Too many failed attempts" in response.data
    with client.session_transaction() as session:
        assert "user_id" not in session


def test_four_failures_are_not_blocked(client, db):
    make_user(db, "ann@example.com")
    fail(client, "ann@example.com", 4)
    assert login_from(client, "ann@example.com", PASSWORD).status_code == 302


def test_other_ip_is_not_blocked_by_the_email_rule(client, db):
    make_user(db, "ann@example.com")
    fail(client, "ann@example.com", 5)
    assert login_from(client, "ann@example.com", PASSWORD, ip="10.0.0.2").status_code == 302


def test_ip_wide_limit(client, db):
    make_user(db, "ann@example.com")
    for i in range(20):
        login_from(client, f"user{i}@example.com", WRONG)

    assert login_from(client, "ann@example.com", PASSWORD).status_code == 429
    assert login_from(client, "ann@example.com", PASSWORD, ip="10.0.0.2").status_code == 302


def test_block_ends_after_the_window(client, db):
    make_user(db, "ann@example.com")
    fail(client, "ann@example.com", 5)
    assert login_from(client, "ann@example.com", PASSWORD).status_code == 429

    db.execute("UPDATE login_attempts SET attempted_at = datetime('now', 'localtime', '-16 minutes')")
    assert login_from(client, "ann@example.com", PASSWORD).status_code == 302


def test_success_clears_failures(client, db):
    make_user(db, "ann@example.com")
    fail(client, "ann@example.com", 4)
    assert login_from(client, "ann@example.com", PASSWORD).status_code == 302
    assert db.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 0

    fail(client, "ann@example.com", 4)
    assert login_from(client, "ann@example.com", PASSWORD).status_code == 302


def test_old_attempts_are_pruned(client, db):
    db.execute(
        "INSERT INTO login_attempts (kind, email, ip, attempted_at)"
        " VALUES ('login', 'old@example.com', '10.0.0.9', '2000-01-01 00:00:00')"
    )
    fail(client, "ann@example.com", 1)
    emails = [row[0] for row in db.execute("SELECT email FROM login_attempts")]
    assert emails == ["ann@example.com"]


def test_api_token_is_limited_too(client, db):
    make_user(db, "ann@example.com")
    for _ in range(5):
        assert api_login(client, "ann@example.com", WRONG).status_code == 401

    response = api_login(client, "ann@example.com", PASSWORD)
    assert response.status_code == 429
    assert "Too many failed attempts" in response.get_json()["error"]
    # web and API share the same counter
    assert login_from(client, "ann@example.com", PASSWORD).status_code == 429
    assert api_login(client, "ann@example.com", PASSWORD, ip="10.0.0.2").status_code == 201


def test_api_success_clears_failures(client, db):
    make_user(db, "ann@example.com")
    for _ in range(4):
        api_login(client, "ann@example.com", WRONG)
    assert api_login(client, "ann@example.com", PASSWORD).status_code == 201
    assert db.execute("SELECT COUNT(*) FROM login_attempts").fetchone()[0] == 0


def test_forgot_and_resend_are_limited_per_ip(client, db):
    make_user(db, "ann@example.com", verified=False)
    for _ in range(3):
        assert email_request(client, "/auth/forgot").status_code == 302
    for _ in range(2):
        assert email_request(client, "/auth/resend").status_code == 302
    sent = len(mail.sent_emails)

    response = email_request(client, "/auth/forgot")
    assert response.status_code == 429
    assert b"Too many requests" in response.data
    assert email_request(client, "/auth/resend").status_code == 429
    assert len(mail.sent_emails) == sent

    assert email_request(client, "/auth/forgot", ip="10.0.0.2").status_code == 302


def test_forwarded_ip_is_ignored_without_trust_proxy(client, db):
    make_user(db, "ann@example.com")
    with client.session_transaction() as session:
        session["csrf_token"] = "test-csrf"
    client.post(
        "/auth/login",
        data={"email": "ann@example.com", "password": WRONG, "csrf_token": "test-csrf"},
        headers={"X-Forwarded-For": "203.0.113.5"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )
    assert db.execute("SELECT ip FROM login_attempts").fetchone()[0] == "10.0.0.1"


def test_trust_proxy_uses_forwarded_ip(app):
    proxied = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret",
        "DATABASE": app.config["DATABASE"],
        "TRUST_PROXY": True,
    })
    client = proxied.test_client()
    client.post(
        "/api/token",
        json={"email": "ann@example.com", "password": WRONG},
        headers={"X-Forwarded-For": "203.0.113.5"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )
    with proxied.app_context():
        assert get_db().execute("SELECT ip FROM login_attempts").fetchone()[0] == "203.0.113.5"
