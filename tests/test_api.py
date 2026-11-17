from datetime import datetime

from app.services import now
from conftest import PASSWORD, make_book, make_user


def get_token(client, email="m@example.com"):
    response = client.post("/api/token", json={"email": email, "password": PASSWORD})
    assert response.status_code == 201
    return response.get_json()


def auth(token):
    return {"Authorization": f"Bearer {token}"}


def test_token_expires_after_24_hours(client, db):
    make_user(db, "m@example.com")
    data = get_token(client)
    hours = (datetime.fromisoformat(data["expires_at"]) - now()).total_seconds() / 3600
    assert 23.9 < hours <= 24


def test_bad_login_and_unverified_user(client, db):
    make_user(db, "m@example.com")
    make_user(db, "new@example.com", verified=False)

    response = client.post("/api/token", json={"email": "m@example.com", "password": "nope"})
    assert response.status_code == 401
    response = client.post("/api/token", json={"email": "new@example.com", "password": PASSWORD})
    assert response.status_code == 403


def test_missing_invalid_and_expired_tokens(client, db):
    make_user(db, "m@example.com")
    assert client.get("/api/books").status_code == 401
    assert client.get("/api/books", headers=auth("made-up")).status_code == 401

    token = get_token(client)["token"]
    assert client.get("/api/books", headers=auth(token)).status_code == 200

    db.execute("UPDATE api_tokens SET expires_at = '2000-01-01 00:00:00'")
    assert client.get("/api/books", headers=auth(token)).status_code == 401


def test_search_borrow_and_return(client, db):
    make_user(db, "m@example.com")
    make_book(db, "Emma", "Jane Austen", "Classic")
    make_book(db, "Dune", "Frank Herbert", "Science Fiction")
    headers = auth(get_token(client)["token"])

    books = client.get("/api/books?q=emma", headers=headers).get_json()["books"]
    assert [book["title"] for book in books] == ["Emma"]
    book_id = books[0]["id"]

    detail = client.get(f"/api/books/{book_id}", headers=headers).get_json()
    assert detail["branches"][0]["available"] == 1

    response = client.post("/api/loans", json={"book_id": book_id, "branch_id": 1}, headers=headers)
    assert response.status_code == 201
    loan_id = response.get_json()["id"]

    loans = client.get("/api/loans", headers=headers).get_json()["loans"]
    assert loans[0]["title"] == "Emma"

    response = client.post("/api/loans", json={"book_id": book_id, "branch_id": 1}, headers=headers)
    assert response.status_code == 400

    response = client.post(f"/api/loans/{loan_id}/return", headers=headers)
    assert response.get_json() == {"returned": True, "fine_pence": 0}
    assert client.get("/api/loans", headers=headers).get_json()["loans"] == []


def test_api_reservations(client, db):
    a = make_user(db, "a@example.com")
    make_user(db, "b@example.com")
    book_id = make_book(db)
    from app import services
    services.borrow_book(db, a, book_id, 1)

    headers = auth(get_token(client, "b@example.com")["token"])
    response = client.post("/api/reservations", json={"book_id": book_id, "branch_id": 1}, headers=headers)
    assert response.status_code == 201

    reservations = client.get("/api/reservations", headers=headers).get_json()["reservations"]
    assert reservations[0]["queue_position"] == 1


def test_cannot_return_other_members_loan_via_api(client, db):
    owner = make_user(db, "owner@example.com")
    make_user(db, "other@example.com")
    from app import services
    loan_id = services.borrow_book(db, owner, make_book(db), 1)

    headers = auth(get_token(client, "other@example.com")["token"])
    assert client.post(f"/api/loans/{loan_id}/return", headers=headers).status_code == 404
