import pytest

from app import mail, services
from app.services import LibraryError
from conftest import make_book, make_user


def setup_queue(db):
    """One copy, borrowed by A, with B and C waiting in that order."""
    a = make_user(db, "a@example.com")
    b = make_user(db, "b@example.com")
    c = make_user(db, "c@example.com")
    book_id = make_book(db, "Popular Book", copies={1: 1})
    loan_id = services.borrow_book(db, a, book_id, 1)
    res_b = services.reserve_book(db, b, book_id, 1)
    res_c = services.reserve_book(db, c, book_id, 1)
    return book_id, loan_id, (a, b, c), (res_b, res_c)


def reservation(db, reservation_id):
    return db.execute("SELECT * FROM reservations WHERE id = ?", (reservation_id,)).fetchone()


def copy_status(db, book_id):
    return db.execute("SELECT status FROM copies WHERE book_id = ?", (book_id,)).fetchone()["status"]


def test_cannot_reserve_when_a_copy_is_available(db):
    user_id = make_user(db, "m@example.com")
    book_id = make_book(db)
    with pytest.raises(LibraryError, match="available"):
        services.reserve_book(db, user_id, book_id, 1)


def test_cannot_reserve_twice(db):
    book_id, loan_id, users, reservations = setup_queue(db)
    with pytest.raises(LibraryError, match="already have a reservation"):
        services.reserve_book(db, users[1], book_id, 1)


def test_returned_copy_is_held_for_first_in_queue(db):
    book_id, loan_id, (a, b, c), (res_b, res_c) = setup_queue(db)
    assert services.queue_position(db, reservation(db, res_c)) == 2

    services.return_book(db, loan_id)

    assert reservation(db, res_b)["status"] == "held"
    assert reservation(db, res_c)["status"] == "waiting"
    assert services.queue_position(db, reservation(db, res_c)) == 1
    assert copy_status(db, book_id) == "held"
    assert mail.sent_emails[-1]["to"] == "b@example.com"

    # C and other people can't take the held copy
    with pytest.raises(LibraryError):
        services.borrow_book(db, c, book_id, 1)

    services.borrow_book(db, b, book_id, 1)
    assert reservation(db, res_b)["status"] == "fulfilled"
    assert copy_status(db, book_id) == "on_loan"


def test_expired_hold_goes_to_next_person(db):
    book_id, loan_id, (a, b, c), (res_b, res_c) = setup_queue(db)
    services.return_book(db, loan_id)
    held = reservation(db, res_b)
    hold_days = (services.from_text(held["hold_expires_at"]) - services.now()).days
    assert hold_days in (2, 3)  # 3 days minus a moment

    db.execute("UPDATE reservations SET hold_expires_at = '2000-01-01 00:00:00' WHERE id = ?", (res_b,))
    services.expire_holds(db)

    assert reservation(db, res_b)["status"] == "expired"
    assert reservation(db, res_c)["status"] == "held"
    assert copy_status(db, book_id) == "held"
    assert mail.sent_emails[-1]["to"] == "c@example.com"

    db.execute("UPDATE reservations SET hold_expires_at = '2000-01-01 00:00:00' WHERE id = ?", (res_c,))
    services.expire_holds(db)

    assert reservation(db, res_c)["status"] == "expired"
    assert copy_status(db, book_id) == "available"


def test_cancelling_a_hold_passes_copy_on(db):
    book_id, loan_id, (a, b, c), (res_b, res_c) = setup_queue(db)
    services.return_book(db, loan_id)

    services.cancel_reservation(db, res_b, b)

    assert reservation(db, res_b)["status"] == "cancelled"
    assert reservation(db, res_c)["status"] == "held"


def test_new_copy_goes_to_waiting_member(db):
    book_id, loan_id, (a, b, c), (res_b, res_c) = setup_queue(db)
    services.add_copy(db, book_id, 1)
    assert reservation(db, res_b)["status"] == "held"
