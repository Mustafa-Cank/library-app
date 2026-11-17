import pytest

from app import services
from conftest import login, make_book, make_user, post

WITHDRAWN = b"This book has been withdrawn from the catalogue."


@pytest.fixture
def withdrawn_book(db):
    book_id = make_book(db, title="Old Book", copies={1: 2})
    user_id = make_user(db, "old@example.com")
    services.return_book(db, services.borrow_book(db, user_id, book_id, 1))
    assert services.remove_book(db, book_id) is False
    return book_id


def assert_read_only(page):
    assert WITHDRAWN in page
    assert b"Old Book" in page
    for action in (b"Borrow", b"Reserve", b"Log in to borrow", b"Availability"):
        assert action not in page
    for control in (b"Edit book", b"Delete book", b"Add copy", b"Remove", b"/staff/books/", b"/staff/copies/"):
        assert control not in page


def test_visitor_sees_withdrawn_book_read_only(client, withdrawn_book):
    response = client.get(f"/books/{withdrawn_book}")
    assert response.status_code == 200
    assert_read_only(response.data)


def test_member_sees_withdrawn_book_read_only(client, db, withdrawn_book):
    make_user(db, "m@example.com")
    login(client, "m@example.com")
    assert_read_only(client.get(f"/books/{withdrawn_book}").data)


@pytest.mark.parametrize("role", ["librarian", "admin"])
def test_staff_controls_hidden_for_withdrawn_book(client, db, withdrawn_book, role):
    make_user(db, "staff@example.com", role=role)
    login(client, "staff@example.com")
    assert_read_only(client.get(f"/books/{withdrawn_book}").data)


def test_normal_book_has_no_withdrawn_message(client, db):
    book_id = make_book(db)
    page = client.get(f"/books/{book_id}").data
    assert WITHDRAWN not in page
    assert b"Availability" in page


def test_withdrawn_book_cannot_be_borrowed_reserved_or_changed(client, db, withdrawn_book):
    make_user(db, "lib@example.com", role="librarian")
    login(client, "lib@example.com")

    post(client, f"/books/{withdrawn_book}/borrow", {"branch_id": 1})
    post(client, f"/books/{withdrawn_book}/reserve", {"branch_id": 1})
    assert db.execute("SELECT COUNT(*) FROM loans WHERE returned_at IS NULL").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM reservations").fetchone()[0] == 0

    assert client.get(f"/staff/books/{withdrawn_book}/edit").status_code == 404
    assert post(client, f"/staff/books/{withdrawn_book}/delete").status_code == 404
    post(client, f"/staff/books/{withdrawn_book}/copies", {"branch_id": 1})
    assert db.execute(
        "SELECT COUNT(*) FROM copies WHERE book_id = ? AND withdrawn_at IS NULL", (withdrawn_book,)
    ).fetchone()[0] == 0


def test_withdrawn_book_still_hidden_from_search(client, withdrawn_book):
    assert b"Old Book" not in client.get("/?q=Old").data


def test_unknown_book_is_still_404(client):
    assert client.get("/books/999").status_code == 404
