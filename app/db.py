"""Database access.

This is the only module that talks to sqlite3 directly. The rest of the app uses
get_db(), transaction(), insert() and IntegrityError from here, so a PostgreSQL
backend only needs changes in this file (see docs/postgres.md).

Queries use ? placeholders. A PostgreSQL adapter would translate them to %s.
"""
import os
import sqlite3
from contextlib import contextmanager

import click
from flask import current_app, g
from werkzeug.security import generate_password_hash

IntegrityError = sqlite3.IntegrityError

# BEGIN IMMEDIATE takes the write lock straight away. PostgreSQL would use a plain
# BEGIN and lock the rows it changes with SELECT ... FOR UPDATE instead.
BEGIN_SQL = "BEGIN IMMEDIATE"

MIGRATIONS_DIR = os.path.join(os.path.dirname(__file__), "migrations")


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
    db.execute(BEGIN_SQL)
    try:
        yield
    except Exception:
        db.execute("ROLLBACK")
        raise
    db.execute("COMMIT")


def in_transaction(db):
    return db.in_transaction


def insert(db, sql, params=()):
    """Run an INSERT and return the id of the new row."""
    # fetchall() so the statement is finished before the caller commits
    return db.execute(sql + " RETURNING id", params).fetchall()[0][0]


def table_exists(db, name):
    row = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def split_statements(sql):
    """Split a SQL script into single statements (handles ; inside strings)."""
    statements = []
    current = ""
    for part in sql.split(";"):
        current += part + ";"
        if sqlite3.complete_statement(current):
            if current.replace(";", "").strip():
                statements.append(current.strip())
            current = ""
    return statements


def migration_files():
    names = sorted(name for name in os.listdir(MIGRATIONS_DIR) if name.endswith(".sql"))
    return [(name[:-4], os.path.join(MIGRATIONS_DIR, name)) for name in names]


def migrate(db):
    """Apply migrations that haven't run yet. Returns the versions applied."""
    from .services import now, to_text

    # several processes (for example containers starting together) can run this at
    # the same time: each step runs in a write transaction and checks again inside it
    with transaction(db):
        if not table_exists(db, "schema_migrations"):
            legacy = table_exists(db, "users")
            db.execute("CREATE TABLE schema_migrations (version TEXT PRIMARY KEY, applied_at TEXT)")
            if legacy:
                # database made by the old schema.sql: the tables from 0001 are already there
                db.execute(
                    "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                    ("0001_initial", to_text(now())),
                )

    applied = {row[0] for row in db.execute("SELECT version FROM schema_migrations")}
    done = []
    for version, path in migration_files():
        if version in applied:
            continue
        with open(path, encoding="utf8") as f:
            sql = f.read()
        # executescript() would commit on its own, so each statement is run with
        # execute() inside one transaction: a failing file leaves nothing behind
        with transaction(db):
            # another process may have applied it since `applied` was read
            if db.execute("SELECT 1 FROM schema_migrations WHERE version = ?", (version,)).fetchone():
                continue
            for statement in split_statements(sql):
                db.execute(statement)
            db.execute(
                "INSERT INTO schema_migrations (version, applied_at) VALUES (?, ?)",
                (version, to_text(now())),
            )
        done.append(version)
    return done


def drop_all_tables(db):
    tables = db.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
    ).fetchall()
    db.execute("PRAGMA foreign_keys = OFF")
    try:
        for row in tables:
            db.execute(f'DROP TABLE IF EXISTS "{row[0]}"')
    finally:
        db.execute("PRAGMA foreign_keys = ON")


def init_db():
    db = get_db()
    drop_all_tables(db)
    migrate(db)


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
        book_id = insert(
            db,
            "INSERT INTO books (isbn, title, author, genre, year) VALUES (?, ?, ?, ?, ?)",
            (isbn, title, author, genre, year),
        )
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


@click.command("migrate")
def migrate_command():
    """Apply database migrations that haven't run yet (keeps existing data)."""
    done = migrate(get_db())
    if done:
        click.echo("Applied: " + ", ".join(done))
    else:
        click.echo("Database is up to date.")


@click.command("send-reminders")
def send_reminders_command():
    """Send due date reminders and expire old holds. Run this once a day."""
    from . import mail, services

    db = get_db()
    services.expire_holds(db)
    count = services.send_due_reminders(db)
    click.echo(f"Sent {count} reminder(s).")
    # also retry emails that failed earlier
    retried = mail.retry_pending_emails(db)
    click.echo(f"Sent {retried} pending email(s) from the outbox.")


@click.command("send-emails")
def send_emails_command():
    """Retry pending emails in the outbox. Run this every few minutes."""
    from . import mail

    count = mail.retry_pending_emails(get_db())
    click.echo(f"Sent {count} pending email(s).")


def init_app(app):
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
    app.cli.add_command(seed_command)
    app.cli.add_command(migrate_command)
    app.cli.add_command(send_reminders_command)
    app.cli.add_command(send_emails_command)
