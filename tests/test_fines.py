from datetime import datetime, timedelta

from app import services
from app.services import calculate_fine, now, to_text
from conftest import login, make_book, make_user, post


def test_calculate_fine():
    due = datetime(2026, 1, 10, 12, 0)
    assert calculate_fine(due, due) == 0
    assert calculate_fine(due, due - timedelta(days=2)) == 0
    assert calculate_fine(due, due + timedelta(hours=10)) == 0  # same day
    assert calculate_fine(due, due + timedelta(days=1)) == 25
    assert calculate_fine(due, due + timedelta(days=3)) == 75
    assert calculate_fine(due, due + timedelta(days=40)) == 1000
    assert calculate_fine(due, due + timedelta(days=365)) == 1000


def make_late_loan(db, user_id, days_late):
    loan_id = services.borrow_book(db, user_id, make_book(db), 1)
    db.execute(
        "UPDATE loans SET due_at = ? WHERE id = ?",
        (to_text(now() - timedelta(days=days_late)), loan_id),
    )
    return loan_id


def test_late_return_creates_fine(db):
    user_id = make_user(db, "m@example.com")
    loan_id = make_late_loan(db, user_id, 4)

    assert services.return_book(db, loan_id) == 100

    fine = db.execute("SELECT * FROM fines").fetchone()
    assert fine["amount_pence"] == 100
    assert fine["paid_at"] is None


def test_fine_is_capped_at_ten_pounds(db):
    user_id = make_user(db, "m@example.com")
    loan_id = make_late_loan(db, user_id, 90)
    assert services.return_book(db, loan_id) == 1000


def test_pay_fines_with_test_card(client, db):
    user_id = make_user(db, "m@example.com")
    services.return_book(db, make_late_loan(db, user_id, 30))
    login(client, "m@example.com")

    response = post(client, "/fines/pay", {"card_number": "4000 0000 0000 0002"})
    assert b"declined" in response.data
    assert services.unpaid_fines(db, user_id) == 750

    response = post(client, "/fines/pay", {"card_number": "4242 4242 4242 4242"})
    assert response.status_code == 302
    assert services.unpaid_fines(db, user_id) == 0
    fine = db.execute("SELECT * FROM fines").fetchone()
    assert fine["payment_ref"].startswith("test_")

    # after paying, borrowing works again
    services.borrow_book(db, user_id, make_book(db, "Next"), 1)
