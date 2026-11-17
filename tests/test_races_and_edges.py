import threading

from app import services
from app.db import connect
from app.services import LibraryError
from conftest import make_book, make_user


def test_remove_copy_and_borrow_racing(app, db):
    user_id = make_user(db, "m@example.com")

    for _ in range(5):
        book_id = make_book(db, copies={1: 1})
        copy_id = db.execute("SELECT id FROM copies WHERE book_id = ?", (book_id,)).fetchone()[0]
        barrier = threading.Barrier(2)
        results = {}

        def run(name, action):
            conn = connect(app.config["DATABASE"])
            try:
                barrier.wait()
                action(conn)
                results[name] = "ok"
            except LibraryError:
                results[name] = "refused"
            finally:
                conn.close()

        threads = [
            threading.Thread(target=run, args=("borrow", lambda conn: services.borrow_book(conn, user_id, book_id, 1))),
            threading.Thread(target=run, args=("remove", lambda conn: services.remove_copy(conn, copy_id))),
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        # exactly one of them wins, and the database agrees with it
        assert sorted(results.values()) == ["ok", "refused"]
        copy = db.execute("SELECT * FROM copies WHERE id = ?", (copy_id,)).fetchone()
        loans = db.execute("SELECT COUNT(*) FROM loans WHERE copy_id = ?", (copy_id,)).fetchone()[0]
        if results["borrow"] == "ok":
            assert copy["status"] == "on_loan" and copy["withdrawn_at"] is None and loans == 1
            services.return_book(db, db.execute(
                "SELECT id FROM loans WHERE copy_id = ?", (copy_id,)
            ).fetchone()[0])
        else:
            assert copy is None and loans == 0


def test_search_with_no_results(client, db):
    make_book(db, title="Something Else")
    response = client.get("/?q=nothing-matches")
    assert response.status_code == 200
    assert b"No books found." in response.data
    assert b"Page " not in response.data
    # a page number on an empty result is fine too
    assert client.get("/?q=nothing-matches&page=3").status_code == 200


def test_empty_catalogue(client):
    response = client.get("/?page=2")
    assert response.status_code == 200
    assert b"No books found." in response.data
    assert b"Page " not in response.data


def test_exactly_one_full_page(client, db):
    for i in range(20):
        make_book(db, title=f"Book {i:02d}")
    response = client.get("/")
    assert response.data.count(b"Book ") >= 20
    assert b"Page " not in response.data
    assert b"Next" not in response.data

    make_book(db, title="Book 20")
    response = client.get("/")
    assert b"Page 1 of 2" in response.data
