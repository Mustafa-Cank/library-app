import re

from conftest import PASSWORD, make_book, make_user


def make_books(db, count, genre="Fiction"):
    for i in range(count):
        make_book(db, title=f"{genre} Book {i:02d}", genre=genre)


def titles(response):
    return re.findall(r'/books/\d+">([^<]+)</a>', response.get_data(as_text=True))


def links(response):
    return re.findall(r'href="(/\?[^"]*)"', response.get_data(as_text=True).replace("&amp;", "&"))


def test_three_pages(client, db):
    make_books(db, 45)
    first = client.get("/")
    assert len(titles(first)) == 20
    assert titles(first)[0] == "Fiction Book 00"
    assert b"Page 1 of 3" in first.data
    assert b"Previous" not in first.data
    assert links(first) == ["/?page=2"]

    second = client.get("/?page=2")
    assert len(titles(second)) == 20
    assert titles(second)[0] == "Fiction Book 20"
    assert b"Page 2 of 3" in second.data
    assert links(second) == ["/?page=1", "/?page=3"]

    third = client.get("/?page=3")
    assert titles(third) == [f"Fiction Book {i}" for i in range(40, 45)]
    assert b"Next" not in third.data
    assert links(third) == ["/?page=2"]


def test_filters_are_kept_in_page_links(client, db):
    make_books(db, 25, genre="Drama")
    make_books(db, 5, genre="Poetry")
    response = client.get("/?q=Book&genre=Drama&branch=1")
    assert b"Page 1 of 2" in response.data
    next_link = links(response)[0]
    assert "q=Book" in next_link and "genre=Drama" in next_link and "branch=1" in next_link
    assert "page=2" in next_link

    response = client.get(next_link)
    assert titles(response) == [f"Drama Book {i}" for i in range(20, 25)]


def test_invalid_page_values(client, db):
    make_books(db, 45)
    for value in ("0", "-3", "abc", ""):
        response = client.get(f"/?page={value}")
        assert b"Page 1 of 3" in response.data
        assert titles(response)[0] == "Fiction Book 00"

    response = client.get("/?page=99")
    assert response.status_code == 200
    assert b"Page 3 of 3" in response.data
    assert len(titles(response)) == 5


def test_no_pager_for_one_page(client, db):
    make_books(db, 20)
    response = client.get("/")
    assert len(titles(response)) == 20
    assert b"Page 1" not in response.data
    assert client.get("/?page=2").data.count(b"Fiction Book") == 20


def test_api_keeps_its_limit_of_100(client, db):
    make_books(db, 105)
    make_user(db, "api@example.com")
    token = client.post("/api/token", json={"email": "api@example.com", "password": PASSWORD}).get_json()["token"]
    response = client.get("/api/books", headers={"Authorization": f"Bearer {token}"})
    assert len(response.get_json()["books"]) == 100
