import hashlib

from app import mail
from conftest import PASSWORD, login, make_user, post

NEW_PASSWORD = "new-password-456"


def forgot(client, email="ann@example.com"):
    response = post(client, "/auth/forgot", {"email": email})
    # the reset email is only queued, send-emails delivers it
    mail.retry_pending_emails()
    return response


def reset_link():
    body = mail.sent_emails[-1]["body"]
    word = next(word for word in body.split() if "/auth/reset/" in word)
    return word[word.index("/auth/reset/"):]


def reset(client, link, password=NEW_PASSWORD, confirm=None):
    return post(client, link, {"password": password, "confirm": confirm or password})


def test_forgot_sends_email_with_link(client, db):
    make_user(db, "ann@example.com")
    response = forgot(client)
    assert response.status_code == 302
    assert mail.sent_emails[-1]["to"] == "ann@example.com"
    assert client.get(reset_link()).status_code == 200


def test_forgot_page_and_login_link(client):
    assert client.get("/auth/forgot").status_code == 200
    assert b"/auth/forgot" in client.get("/auth/login").data


def test_unknown_email_gets_same_message_and_no_email(client, db):
    make_user(db, "ann@example.com")
    known = forgot(client, "ann@example.com")
    known_page = client.get(known.headers["Location"]).data
    count = len(mail.sent_emails)

    unknown = forgot(client, "nobody@example.com")
    unknown_page = client.get(unknown.headers["Location"]).data
    assert len(mail.sent_emails) == count
    assert known.headers["Location"] == unknown.headers["Location"]
    assert b"If that account exists" in known_page
    assert b"If that account exists" in unknown_page


def test_reset_changes_password(client, db):
    make_user(db, "ann@example.com")
    forgot(client)
    response = reset(client, reset_link())
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/auth/login")

    assert b"Incorrect email or password" in login(client, "ann@example.com", PASSWORD).data
    assert login(client, "ann@example.com", NEW_PASSWORD).status_code == 302


def test_reset_clears_session(client, db):
    make_user(db, "ann@example.com")
    login(client, "ann@example.com")
    forgot(client)
    reset(client, reset_link())
    with client.session_transaction() as session:
        assert "user_id" not in session


def test_token_is_stored_hashed(client, db):
    make_user(db, "ann@example.com")
    forgot(client)
    token = reset_link().rsplit("/", 1)[1]
    rows = db.execute("SELECT token_hash FROM password_resets").fetchall()
    assert len(rows) == 1
    assert rows[0]["token_hash"] != token
    assert rows[0]["token_hash"] == hashlib.sha256(token.encode()).hexdigest()


def test_expired_link_is_rejected(client, db):
    make_user(db, "ann@example.com")
    forgot(client)
    db.execute("UPDATE password_resets SET expires_at = '2000-01-01 00:00:00'")

    response = reset(client, reset_link())
    assert response.headers["Location"].endswith("/auth/forgot")
    assert client.get(reset_link()).headers["Location"].endswith("/auth/forgot")
    assert login(client, "ann@example.com", PASSWORD).status_code == 302


def test_link_can_only_be_used_once(client, db):
    make_user(db, "ann@example.com")
    forgot(client)
    link = reset_link()
    reset(client, link)

    response = reset(client, link, password="another-password")
    assert response.headers["Location"].endswith("/auth/forgot")
    assert login(client, "ann@example.com", NEW_PASSWORD).status_code == 302


def test_other_reset_links_are_removed(client, db):
    make_user(db, "ann@example.com")
    forgot(client)
    first = reset_link()
    forgot(client)
    second = reset_link()
    reset(client, second)

    assert reset(client, first).headers["Location"].endswith("/auth/forgot")
    assert db.execute("SELECT COUNT(*) FROM password_resets").fetchone()[0] == 1


def test_reset_revokes_api_tokens(client, db):
    make_user(db, "ann@example.com")
    token = client.post("/api/token", json={"email": "ann@example.com", "password": PASSWORD}).get_json()["token"]
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/api/loans", headers=headers).status_code == 200

    forgot(client)
    reset(client, reset_link())
    assert client.get("/api/loans", headers=headers).status_code == 401


def test_password_validation(client, db):
    make_user(db, "ann@example.com")
    forgot(client)
    link = reset_link()

    response = reset(client, link, password="short")
    assert b"at least 8 characters" in response.data
    response = reset(client, link, password=NEW_PASSWORD, confirm="something-else")
    assert b"do not match" in response.data

    # the link still works after a validation error
    assert reset(client, link).headers["Location"].endswith("/auth/login")


def test_csrf_is_required(client, db):
    make_user(db, "ann@example.com")
    assert client.post("/auth/forgot", data={"email": "ann@example.com"}).status_code == 400
    forgot(client)
    link = reset_link()
    response = client.post(link, data={"password": NEW_PASSWORD, "confirm": NEW_PASSWORD})
    assert response.status_code == 400
    assert login(client, "ann@example.com", PASSWORD).status_code == 302
