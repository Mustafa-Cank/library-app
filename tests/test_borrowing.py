from datetime import timedelta

import pytest

from app import services
from app.services import LibraryError, from_text, now, to_text
from conftest import login, make_book, make_user, post


def late_return(db, user_id, days_late):
    book_id = make_book(db)
    loan_id = services.borrow_book(db, user_id, book_id, 1)
    db.execute(
        "UPDATE loans SET due_at = ? WHERE id = ?",
        (to_text(now() - timedelta(days=days_late)), loan_id),
    )
    return services.return_book(db, loan_id)


def test_borrow_sets_due_date_and_copy_status(db):
    user_id = make_user(db, "m@example.com")
    book_id = make_book(db)

    loan_id = services.borrow_book(db, user_id, book_id, 1)

    loan = db.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
    assert (from_text(loan["due_at"]) - from_text(loan["borrowed_at"])).days == 14
    copy = db.execute("SELECT * FROM copies WHERE id = ?", (loan["copy_id"],)).fetchone()
    assert copy["status"] == "on_loan"


def test_cannot_borrow_when_no_copies_left(db):
    first = make_user(db, "a@example.com")
    second = make_user(db, "b@example.com")
    book_id = make_book(db, copies={1: 1})

    services.borrow_book(db, first, book_id, 1)
    with pytest.raises(LibraryError):
        services.borrow_book(db, second, book_id, 1)


def test_cannot_borrow_same_book_twice(db):
    user_id = make_user(db, "m@example.com")
    book_id = make_book(db, copies={1: 2})
    services.borrow_book(db, user_id, book_id, 1)
    with pytest.raises(LibraryError, match="already have this book"):
        services.borrow_book(db, user_id, book_id, 1)


def test_max_five_active_loans(db):
    user_id = make_user(db, "m@example.com")
    for i in range(5):
        services.borrow_book(db, user_id, make_book(db, f"Book {i}"), 1)

    with pytest.raises(LibraryError, match="more than 5"):
        services.borrow_book(db, user_id, make_book(db, "Book 6"), 1)


def test_unpaid_fines_over_five_pounds_block_borrowing(db):
    user_id = make_user(db, "m@example.com")
    assert late_return(db, user_id, 21) == 525

    with pytest.raises(LibraryError, match="unpaid fines"):
        services.borrow_book(db, user_id, make_book(db, "Another"), 1)


def test_fines_of_exactly_five_pounds_do_not_block(db):
    user_id = make_user(db, "m@example.com")
    assert late_return(db, user_id, 20) == 500

    services.borrow_book(db, user_id, make_book(db, "Another"), 1)


def test_return_makes_copy_available(db):
    user_id = make_user(db, "m@example.com")
    book_id = make_book(db)
    loan_id = services.borrow_book(db, user_id, book_id, 1)

    assert services.return_book(db, loan_id) == 0

    copy = db.execute("SELECT status FROM copies WHERE book_id = ?", (book_id,)).fetchone()
    assert copy["status"] == "available"
    with pytest.raises(LibraryError):
        services.return_book(db, loan_id)


def test_borrow_and_return_on_the_website(client, db):
    make_user(db, "m@example.com")
    book_id = make_book(db, "Emma")
    login(client, "m@example.com")

    post(client, f"/books/{book_id}/borrow", {"branch_id": 1})
    response = client.get("/account")
    assert b"Emma" in response.data

    loan = db.execute("SELECT * FROM loans").fetchone()
    post(client, f"/loans/{loan['id']}/return")
    loan = db.execute("SELECT * FROM loans").fetchone()
    assert loan["returned_at"] is not None


def test_member_cannot_return_someone_elses_loan(client, db):
    owner = make_user(db, "owner@example.com")
    make_user(db, "other@example.com")
    loan_id = services.borrow_book(db, owner, make_book(db), 1)

    login(client, "other@example.com")
    response = post(client, f"/loans/{loan_id}/return")
    assert response.status_code == 404


def test_librarian_checkout_and_return(client, db):
    make_user(db, "lib@example.com", role="librarian")
    make_user(db, "m@example.com")
    make_book(db, "Emma", isbn="9780141439587")
    login(client, "lib@example.com")

    post(client, "/staff/checkout", {"email": "m@example.com", "isbn": "978-0141439587", "branch_id": 1})
    loan = db.execute("SELECT * FROM loans").fetchone()
    assert loan is not None

    post(client, f"/staff/loans/{loan['id']}/return")
    loan = db.execute("SELECT * FROM loans").fetchone()
    assert loan["returned_at"] is not None
