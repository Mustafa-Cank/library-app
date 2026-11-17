import pytest

from app import services
from app.db import transaction
from app.services import LibraryError
from conftest import PASSWORD, login, make_book, make_user, post


def staff(client, db):
    make_user(db, "lib@example.com", role="librarian")
    login(client, "lib@example.com")


def copy_ids(db, book_id):
    return [row[0] for row in db.execute("SELECT id FROM copies WHERE book_id = ? ORDER BY id", (book_id,))]


def borrow_and_return(db, book_id, email="old@example.com"):
    user_id = make_user(db, email)
    loan_id = services.borrow_book(db, user_id, book_id, 1)
    services.return_book(db, loan_id)


def book_form(**changes):
    data = {"isbn": "9781111111111", "title": "New Title", "author": "New Author", "genre": "Drama", "year": "1999"}
    data.update(changes)
    return data


def api_token(client, db):
    make_user(db, "api@example.com")
    response = client.post("/api/token", json={"email": "api@example.com", "password": PASSWORD})
    return {"Authorization": f"Bearer {response.get_json()['token']}"}


def test_members_and_anonymous_cannot_manage_books(client, db):
    book_id = make_book(db)
    copy_id = copy_ids(db, book_id)[0]
    urls = [f"/staff/books/{book_id}/edit", f"/staff/books/{book_id}/delete", f"/staff/copies/{copy_id}/delete"]

    assert client.get(urls[0]).status_code == 302
    for url in urls[1:]:
        assert post(client, url).status_code == 302

    make_user(db, "m@example.com")
    login(client, "m@example.com")
    assert client.get(urls[0]).status_code == 403
    for url in urls:
        assert post(client, url, book_form()).status_code == 403
    assert db.execute("SELECT COUNT(*) FROM copies").fetchone()[0] == 1
    assert db.execute("SELECT title FROM books").fetchone()[0] == "Test Book"


def test_staff_controls_only_shown_to_staff(client, db):
    book_id = make_book(db)
    make_user(db, "m@example.com")
    login(client, "m@example.com")
    page = client.get(f"/books/{book_id}").data
    assert b"Edit book" not in page and b"Remove" not in page

    staff(client, db)
    page = client.get(f"/books/{book_id}").data
    assert b"Edit book" in page and b"Delete book" in page and b"Remove" in page


def test_edit_book(client, db):
    staff(client, db)
    book_id = make_book(db)
    page = client.get(f"/staff/books/{book_id}/edit")
    assert page.status_code == 200
    assert b'value="Test Book"' in page.data

    response = post(client, f"/staff/books/{book_id}/edit", book_form(isbn="978-1111111111"))
    assert response.status_code == 302
    book = db.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    assert (book["isbn"], book["title"], book["author"], book["genre"], book["year"]) == (
        "9781111111111", "New Title", "New Author", "Drama", 1999,
    )


def test_edit_book_validation(client, db):
    staff(client, db)
    book_id = make_book(db)
    response = post(client, f"/staff/books/{book_id}/edit", book_form(isbn="123"))
    assert b"ISBN must be 10 or 13 digits" in response.data
    response = post(client, f"/staff/books/{book_id}/edit", book_form(title=""))
    assert b"Title, author and genre are required" in response.data
    assert db.execute("SELECT title FROM books").fetchone()[0] == "Test Book"


def test_edit_book_duplicate_isbn(client, db):
    staff(client, db)
    make_book(db, isbn="9782222222222")
    book_id = make_book(db)
    response = post(client, f"/staff/books/{book_id}/edit", book_form(isbn="9782222222222"))
    assert b"already exists" in response.data
    assert db.execute("SELECT title FROM books WHERE id = ?", (book_id,)).fetchone()[0] == "Test Book"


def test_edit_unknown_book_is_404(client, db):
    staff(client, db)
    assert client.get("/staff/books/999/edit").status_code == 404
    assert post(client, "/staff/books/999/edit", book_form()).status_code == 404
    assert post(client, "/staff/books/999/delete").status_code == 404
    assert post(client, "/staff/copies/999/delete").status_code == 404


def test_delete_unused_copy_is_hard_deleted(client, db):
    staff(client, db)
    book_id = make_book(db, copies={1: 2})
    first, second = copy_ids(db, book_id)
    response = post(client, f"/staff/copies/{first}/delete")
    assert response.headers["Location"].endswith(f"/books/{book_id}")
    assert copy_ids(db, book_id) == [second]


def test_delete_used_copy_is_withdrawn(client, db):
    staff(client, db)
    book_id = make_book(db)
    borrow_and_return(db, book_id)
    copy_id = copy_ids(db, book_id)[0]

    post(client, f"/staff/copies/{copy_id}/delete")
    copy = db.execute("SELECT * FROM copies WHERE id = ?", (copy_id,)).fetchone()
    assert copy["withdrawn_at"] is not None
    # a withdrawn copy can't be removed again
    assert post(client, f"/staff/copies/{copy_id}/delete").status_code == 404


def test_copy_on_loan_or_held_cannot_be_deleted(client, db):
    staff(client, db)
    book_id = make_book(db)
    copy_id = copy_ids(db, book_id)[0]
    a = make_user(db, "a@example.com")
    b = make_user(db, "b@example.com")
    loan_id = services.borrow_book(db, a, book_id, 1)

    response = post(client, f"/staff/copies/{copy_id}/delete")
    assert client.get(response.headers["Location"]).status_code == 200
    with pytest.raises(LibraryError, match="on loan"):
        services.remove_copy(db, copy_id)

    services.reserve_book(db, b, book_id, 1)
    services.return_book(db, loan_id)
    with pytest.raises(LibraryError, match="hold shelf"):
        services.remove_copy(db, copy_id)
    copy = db.execute("SELECT * FROM copies WHERE id = ?", (copy_id,)).fetchone()
    assert copy["withdrawn_at"] is None and copy["status"] == "held"


def test_withdrawn_copy_is_not_counted_or_borrowable(client, db):
    staff(client, db)
    book_id = make_book(db)
    borrow_and_return(db, book_id)
    post(client, f"/staff/copies/{copy_ids(db, book_id)[0]}/delete")

    assert services.search_books(db, "Test Book")[0]["available"] == 0
    assert services.book_availability(db, book_id) == []
    assert services.search_books(db, branch_id=1) == []
    member = make_user(db, "m@example.com")
    with pytest.raises(LibraryError, match="No copies"):
        services.borrow_book(db, member, book_id, 1)
    with pytest.raises(LibraryError, match="doesn't stock"):
        services.reserve_book(db, member, book_id, 1)


def test_reservation_queue_never_gets_a_withdrawn_copy(client, db):
    staff(client, db)
    book_id = make_book(db, copies={1: 2})
    first, second = copy_ids(db, book_id)
    borrow_and_return(db, book_id)  # gives the first copy a history
    a = make_user(db, "a@example.com")
    services.borrow_book(db, a, book_id, 1)  # takes the first available copy again
    post(client, f"/staff/copies/{second}/delete")  # unused: deleted

    # the only copy is on loan, so a reservation is allowed
    b = make_user(db, "b@example.com")
    reservation_id = services.reserve_book(db, b, book_id, 1)

    # even if a withdrawn copy ends up in pass_copy_on, it isn't held for anyone
    db.execute("UPDATE copies SET withdrawn_at = '2026-01-01 00:00:00' WHERE id = ?", (first,))
    with transaction(db):
        assert services.pass_copy_on(db, first) is None
    status = db.execute("SELECT status FROM reservations WHERE id = ?", (reservation_id,)).fetchone()[0]
    assert status == "waiting"


def test_delete_book_without_history(client, db):
    staff(client, db)
    book_id = make_book(db, copies={1: 2})
    response = post(client, f"/staff/books/{book_id}/delete")
    assert response.headers["Location"].endswith("/")
    assert db.execute("SELECT COUNT(*) FROM books").fetchone()[0] == 0
    assert db.execute("SELECT COUNT(*) FROM copies").fetchone()[0] == 0


def test_delete_book_with_history_is_hidden(client, db):
    book_id = make_book(db, title="Old Book", genre="Gone")
    make_book(db, title="Other Book")
    borrow_and_return(db, book_id)
    headers = api_token(client, db)
    staff(client, db)

    response = post(client, f"/staff/books/{book_id}/delete")
    assert b"removed from the catalogue" in client.get(response.headers["Location"]).data
    book = db.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    assert book["withdrawn_at"] is not None
    assert db.execute(
        "SELECT COUNT(*) FROM copies WHERE book_id = ? AND withdrawn_at IS NULL", (book_id,)
    ).fetchone()[0] == 0

    page = client.get("/?q=Book").data
    assert b"Old Book" not in page and b"Other Book" in page
    assert b"Gone" not in client.get("/").data
    # the page still opens for everyone, read-only (see test_withdrawn_book_page.py)
    assert client.get(f"/books/{book_id}").status_code == 200
    post(client, "/auth/logout")
    assert b"has been withdrawn" in client.get(f"/books/{book_id}").data

    titles = [b["title"] for b in client.get("/api/books", headers=headers).get_json()["books"]]
    assert titles == ["Other Book"]
    assert client.get(f"/api/books/{book_id}", headers=headers).status_code == 404
    assert [b["id"] for b in services.popular_books(db)] == []
    member = db.execute("SELECT id FROM users WHERE email = 'api@example.com'").fetchone()[0]
    assert book_id not in [b["id"] for b in services.recommendations(db, member)]


def test_withdrawn_book_rejects_new_copies_and_edits(client, db):
    book_id = make_book(db)
    borrow_and_return(db, book_id)
    staff(client, db)
    post(client, f"/staff/books/{book_id}/delete")

    post(client, f"/staff/books/{book_id}/copies", {"branch_id": 1})
    assert db.execute(
        "SELECT COUNT(*) FROM copies WHERE book_id = ? AND withdrawn_at IS NULL", (book_id,)
    ).fetchone()[0] == 0
    assert client.get(f"/staff/books/{book_id}/edit").status_code == 404


def test_delete_book_refused_when_active(client, db):
    staff(client, db)
    book_id = make_book(db)
    a = make_user(db, "a@example.com")
    b = make_user(db, "b@example.com")
    loan_id = services.borrow_book(db, a, book_id, 1)

    response = post(client, f"/staff/books/{book_id}/delete")
    assert response.headers["Location"].endswith(f"/books/{book_id}")
    assert b"on loan" in client.get(response.headers["Location"]).data

    services.reserve_book(db, b, book_id, 1)
    services.return_book(db, loan_id)  # now held for b
    with pytest.raises(LibraryError):
        services.remove_book(db, book_id)

    other = make_book(db, title="Waiting Book")
    c = make_user(db, "c@example.com")
    services.borrow_book(db, c, other, 1)
    d = make_user(db, "d@example.com")
    services.reserve_book(db, d, other, 1)
    db.execute("UPDATE copies SET status = 'available' WHERE book_id = ?", (other,))
    with pytest.raises(LibraryError, match="active reservations"):
        services.remove_book(db, other)
    assert db.execute("SELECT COUNT(*) FROM books WHERE withdrawn_at IS NULL").fetchone()[0] == 2


def test_manage_book_requires_csrf(client, db):
    staff(client, db)
    book_id = make_book(db)
    copy_id = copy_ids(db, book_id)[0]
    assert client.post(f"/staff/books/{book_id}/edit", data=book_form()).status_code == 400
    assert client.post(f"/staff/books/{book_id}/delete").status_code == 400
    assert client.post(f"/staff/copies/{copy_id}/delete").status_code == 400
    assert db.execute("SELECT COUNT(*) FROM copies").fetchone()[0] == 1
