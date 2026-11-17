from conftest import make_book


def add_books(db):
    make_book(db, "The Hobbit", "J.R.R. Tolkien", "Fantasy", {1: 1}, isbn="9780547928227")
    make_book(db, "Dune", "Frank Herbert", "Science Fiction", {2: 1})
    make_book(db, "Emma", "Jane Austen", "Classic", {1: 1, 2: 1})


def test_search_by_title(client, db):
    add_books(db)
    response = client.get("/?q=hobbit")
    assert b"The Hobbit" in response.data
    assert b"Dune" not in response.data


def test_search_by_author(client, db):
    add_books(db)
    response = client.get("/?q=Herbert")
    assert b"Dune" in response.data
    assert b"The Hobbit" not in response.data


def test_search_by_isbn_with_hyphens(client, db):
    add_books(db)
    response = client.get("/?q=978-0-547-92822-7")
    assert b"The Hobbit" in response.data
    assert b"Emma" not in response.data


def test_filter_by_genre_and_branch(client, db):
    add_books(db)
    response = client.get("/?genre=Classic")
    assert b"Emma" in response.data
    assert b"Dune" not in response.data

    response = client.get("/?branch=2")
    assert b"Dune" in response.data
    assert b"Emma" in response.data
    assert b"The Hobbit" not in response.data


def test_book_page(client, db):
    book_id = make_book(db, "Emma", copies={1: 2})
    response = client.get(f"/books/{book_id}")
    assert b"Emma" in response.data
    assert b"2 of 2" in response.data
    assert client.get("/books/999").status_code == 404
