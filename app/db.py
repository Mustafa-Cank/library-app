import sqlite3
from contextlib import contextmanager

import click
from flask import current_app, g
from werkzeug.security import generate_password_hash


def connect(path):
    # isolation_level=None means autocommit, we open transactions ourselves with transaction()
    conn = sqlite3.connect(path, timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def close_db(e=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()


@contextmanager
def transaction(db):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
    except Exception:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def init_db():
    db = get_db()
    with current_app.open_resource("schema.sql") as f:
        db.executescript(f.read().decode("utf8"))


BRANCHES = ["Central Library", "Northside Branch", "Riverside Branch"]

BOOKS = [
    ("9780141439518", "Pride and Prejudice", "Jane Austen", "Classic", 1813),
    ("9780141439662", "Sense and Sensibility", "Jane Austen", "Classic", 1811),
    ("9780141441146", "Jane Eyre", "Charlotte Bronte", "Classic", 1847),
    ("9780141439556", "Wuthering Heights", "Emily Bronte", "Classic", 1847),
    ("9780451524935", "1984", "George Orwell", "Science Fiction", 1949),
    ("9780451526342", "Animal Farm", "George Orwell", "Classic", 1945),
    ("9780060850524", "Brave New World", "Aldous Huxley", "Science Fiction", 1932),
    ("9780441172719", "Dune", "Frank Herbert", "Science Fiction", 1965),
    ("9780547928227", "The Hobbit", "J.R.R. Tolkien", "Fantasy", 1937),
    ("9780544003415", "The Lord of the Rings", "J.R.R. Tolkien", "Fantasy", 1954),
    ("9780553573404", "A Game of Thrones", "George R.R. Martin", "Fantasy", 1996),
    ("9780756404741", "The Name of the Wind", "Patrick Rothfuss", "Fantasy", 2007),
    ("9780307474278", "The Da Vinci Code", "Dan Brown", "Thriller", 2003),
    ("9780307588371", "Gone Girl", "Gillian Flynn", "Thriller", 2012),
    ("9780062073488", "And Then There Were None", "Agatha Christie", "Mystery", 1939),
    ("9780062693662", "Murder on the Orient Express", "Agatha Christie", "Mystery", 1934),
    ("9780735211292", "Atomic Habits", "James Clear", "Non-fiction", 2018),
    ("9780062316097", "Sapiens", "Yuval Noah Harari", "Non-fiction", 2011),
]


def seed_demo_data(db):
    from .services import now, to_text

    for name in BRANCHES:
        db.execute("INSERT INTO branches (name) VALUES (?)", (name,))

    for i, (isbn, title, author, genre, year) in enumerate(BOOKS):
        cur = db.execute(
            "INSERT INTO books (isbn, title, author, genre, year) VALUES (?, ?, ?, ?, ?)",
            (isbn, title, author, genre, year),
        )
        book_id = cur.lastrowid
        # give every book a couple of copies spread over the branches
        db.execute("INSERT INTO copies (book_id, branch_id) VALUES (?, 1)", (book_id,))
        db.execute("INSERT INTO copies (book_id, branch_id) VALUES (?, ?)", (book_id, 2 + i % 2))
        if i % 3 == 0:
            db.execute("INSERT INTO copies (book_id, branch_id) VALUES (?, 1)", (book_id,))

    users = [
        ("admin@example.com", "Ada Admin", "admin"),
        ("librarian@example.com", "Lee Librarian", "librarian"),
        ("member@example.com", "Mo Member", "member"),
    ]
    for email, name, role in users:
        db.execute(
            "INSERT INTO users (email, name, password_hash, role, email_verified, created_at)"
            " VALUES (?, ?, ?, ?, 1, ?)",
            (email, name, generate_password_hash("password123"), role, to_text(now())),
        )


@click.command("init-db")
def init_db_command():
    """Create an empty database (deletes existing data)."""
    init_db()
    click.echo("Initialized the database.")


@click.command("seed")
def seed_command():
    """Recreate the database with demo branches, books and users."""
    init_db()
    seed_demo_data(get_db())
    click.echo("Database created with demo data.")


@click.command("send-reminders")
def send_reminders_command():
    """Send due date reminders and expire old holds. Run this once a day."""
    from . import services

    db = get_db()
    services.expire_holds(db)
    count = services.send_due_reminders(db)
    click.echo(f"Sent {count} reminder(s).")


def init_app(app):
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
    app.cli.add_command(seed_command)
    app.cli.add_command(send_reminders_command)
