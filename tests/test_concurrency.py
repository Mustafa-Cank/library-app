import threading

from app import services
from app.db import connect
from app.services import LibraryError
from conftest import make_book, make_user


def test_last_copy_cannot_be_borrowed_twice(app, db):
    book_id = make_book(db, copies={1: 1})
    user_ids = [make_user(db, f"user{i}@example.com") for i in range(8)]

    barrier = threading.Barrier(len(user_ids))
    results = []

    def try_to_borrow(user_id):
        # each thread uses its own connection, like separate web requests would
        with app.app_context():
            conn = connect(app.config["DATABASE"])
            try:
                barrier.wait()
                services.borrow_book(conn, user_id, book_id, 1)
                results.append("borrowed")
            except LibraryError:
                results.append("refused")
            finally:
                conn.close()

    threads = [threading.Thread(target=try_to_borrow, args=(user_id,)) for user_id in user_ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert results.count("borrowed") == 1
    assert results.count("refused") == len(user_ids) - 1
    loans = db.execute("SELECT COUNT(*) FROM loans").fetchone()[0]
    assert loans == 1


def test_failed_borrow_rolls_back(db):
    user_id = make_user(db, "m@example.com")
    book_id = make_book(db)
    services.borrow_book(db, user_id, book_id, 1)

    try:
        services.borrow_book(db, user_id, book_id, 1)
    except LibraryError:
        pass

    # the transaction must not be left open after an error
    assert not db.in_transaction
    assert db.execute("SELECT COUNT(*) FROM loans").fetchone()[0] == 1
