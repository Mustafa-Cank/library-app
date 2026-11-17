import pytest

from app import create_app, mail
from conftest import PASSWORD, login, make_user, post


def register(client, email="ann@example.com"):
    return post(client, "/auth/register", {
        "name": "Ann", "email": email, "password": PASSWORD, "confirm": PASSWORD,
    })


def verify_link():
    body = mail.sent_emails[-1]["body"]
    return next(word for word in body.split() if "/auth/verify/" in word)


def test_register_verify_and_login(client):
    response = register(client)
    assert response.status_code == 302
    assert mail.sent_emails[-1]["to"] == "ann@example.com"

    response = login(client, "ann@example.com")
    assert response.status_code == 200
    assert b"verify your email" in response.data

    response = client.get(verify_link())
    assert response.status_code == 302

    response = login(client, "ann@example.com")
    assert response.status_code == 302
    assert client.get("/account").status_code == 200


def test_expired_verification_link_is_rejected(client, db):
    register(client)
    db.execute("UPDATE email_tokens SET expires_at = '2000-01-01 00:00:00'")

    response = client.get(verify_link(), follow_redirects=True)
    assert b"expired" in response.data
    user = db.execute("SELECT * FROM users WHERE email = 'ann@example.com'").fetchone()
    assert user["email_verified"] == 0


def test_duplicate_email_is_rejected(client, db):
    make_user(db, "ann@example.com")
    response = register(client)
    assert b"already registered" in response.data


def test_wrong_password(client, db):
    make_user(db, "ann@example.com")
    response = login(client, "ann@example.com", "wrong-password")
    assert b"Incorrect email or password" in response.data


def test_post_without_csrf_token_is_rejected(client, db):
    make_user(db, "ann@example.com")
    response = client.post("/auth/login", data={"email": "ann@example.com", "password": PASSWORD})
    assert response.status_code == 400


def test_secret_key_is_required(monkeypatch):
    monkeypatch.setenv("SECRET_KEY", "")
    with pytest.raises(RuntimeError):
        create_app()


def test_isbn_and_title_are_indexed(db):
    names = [row["name"] for row in db.execute("PRAGMA index_list(books)")]
    assert "idx_books_isbn" in names
    assert "idx_books_title" in names


def test_roles(client, db):
    make_user(db, "member@example.com")
    make_user(db, "librarian@example.com", role="librarian")
    make_user(db, "admin@example.com", role="admin")

    assert client.get("/staff/").status_code == 302  # not logged in -> login page

    login(client, "member@example.com")
    assert client.get("/staff/").status_code == 403
    assert client.get("/admin/").status_code == 403

    login(client, "librarian@example.com")
    assert client.get("/staff/").status_code == 200
    assert client.get("/admin/").status_code == 403

    login(client, "admin@example.com")
    assert client.get("/staff/").status_code == 200
    assert client.get("/admin/").status_code == 200
