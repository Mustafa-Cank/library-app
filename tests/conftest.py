import pytest
from werkzeug.security import generate_password_hash

from app import create_app, mail
from app.db import get_db, init_db
from app.services import now, to_text

PASSWORD = "password123"


@pytest.fixture
def app(tmp_path):
    app = create_app({
        "TESTING": True,
        "SECRET_KEY": "test-secret",
        "DATABASE": str(tmp_path / "test.sqlite"),
    })
    with app.app_context():
        init_db()
        get_db().execute("INSERT INTO branches (id, name) VALUES (1, 'Central'), (2, 'North')")
    mail.sent_emails.clear()
    yield app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def db(app):
    with app.app_context():
        yield get_db()


def make_user(db, email, role="member", verified=True):
    cur = db.execute(
        "INSERT INTO users (email, name, password_hash, role, email_verified, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (email, email.split("@")[0], generate_password_hash(PASSWORD), role, int(verified), to_text(now())),
    )
    return cur.lastrowid


def make_book(db, title="Test Book", author="Some Author", genre="Fiction", copies=None, isbn=None):
    if isbn is None:
        count = db.execute("SELECT COUNT(*) FROM books").fetchone()[0]
        isbn = str(9780000000001 + count)
    cur = db.execute(
        "INSERT INTO books (isbn, title, author, genre, year) VALUES (?, ?, ?, ?, 2000)",
        (isbn, title, author, genre),
    )
    book_id = cur.lastrowid
    for branch_id, count in (copies or {1: 1}).items():
        for _ in range(count):
            db.execute("INSERT INTO copies (book_id, branch_id) VALUES (?, ?)", (book_id, branch_id))
    return book_id


def post(client, url, data=None):
    with client.session_transaction() as session:
        session["csrf_token"] = "test-csrf"
    data = dict(data or {})
    data["csrf_token"] = "test-csrf"
    return client.post(url, data=data)


def login(client, email, password=PASSWORD):
    return post(client, "/auth/login", {"email": email, "password": password})
