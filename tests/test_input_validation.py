import pytest

from app import mail
from app.auth import valid_email
from conftest import PASSWORD, make_book, make_user, post


@pytest.mark.parametrize("email", [
    "ann@example.com",
    "ann.smith+library@mail.example.co.uk",
])
def test_valid_emails(email):
    assert valid_email(email)


@pytest.mark.parametrize("email", [
    "",
    "ann",
    "ann@example",
    "@example.com",
    "ann@.",
    "ann@@example.com",
    "ann@exa@mple.com",
    "ann smith@example.com",
    "ann@example.com\nBcc: x@evil.example",
    "ann\r@example.com",
    "ann@exam\tple.com",
    "ann\x00@example.com",
    "ann\x7f@example.com",
    "a" * 250 + "@example.com",
])
def test_invalid_emails(email):
    assert not valid_email(email)


def register(client, email):
    return post(client, "/auth/register", {"name": "Ann", "email": email, "password": PASSWORD, "confirm": PASSWORD})


@pytest.mark.parametrize("email", ["ann@example", "ann@@example.com", "ann smith@example.com", "ann\x01@example.com"])
def test_register_rejects_invalid_email(client, db, email):
    response = register(client, email)
    assert response.status_code == 200
    assert b"valid email address" in response.data
    assert db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0] == 0


@pytest.mark.parametrize("url,verified", [("/auth/forgot", True), ("/auth/resend", False)])
def test_no_email_to_an_invalid_stored_address(client, db, url, verified):
    # an address saved before validation was strict
    make_user(db, "bad@example", verified=verified)
    response = post(client, url, {"email": "bad@example"})
    assert response.status_code == 302
    assert db.execute("SELECT COUNT(*) FROM email_outbox").fetchone()[0] == 0
    assert mail.sent_emails == []


def staff(client, db):
    make_user(db, "lib@example.com", role="librarian")
    post(client, "/auth/login", {"email": "lib@example.com", "password": PASSWORD})


@pytest.mark.parametrize("field", ["title", "author", "genre"])
@pytest.mark.parametrize("bad", ["Line one\nLine two", "Line one\r\nBcc", "Tab\there", "Null\x00byte"])
def test_book_fields_reject_control_characters(client, db, field, bad):
    staff(client, db)
    book_id = make_book(db, title="Old Title")
    form = {"isbn": "9781111111111", "title": "New Title", "author": "Author", "genre": "Drama", "year": "2000"}
    form[field] = bad

    response = post(client, f"/staff/books/{book_id}/edit", form)
    assert b"must be on one line" in response.data
    assert db.execute("SELECT title FROM books WHERE id = ?", (book_id,)).fetchone()[0] == "Old Title"

    form["isbn"] = "9782222222222"
    response = post(client, "/staff/books/new", form)
    assert b"must be on one line" in response.data
    assert db.execute("SELECT COUNT(*) FROM books").fetchone()[0] == 1


def test_book_fields_are_still_trimmed(client, db):
    staff(client, db)
    post(client, "/staff/books/new", {
        "isbn": "9781111111111", "title": "  Spaced Title ", "author": " Author ", "genre": "Drama ", "year": "2000",
    })
    row = db.execute("SELECT title, author, genre FROM books").fetchone()
    assert tuple(row) == ("Spaced Title", "Author", "Drama")
