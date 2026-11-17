import pytest

from app import db as db_module
from app.db import IntegrityError, connect, insert, migrate, migration_files, split_statements


def tables(conn):
    rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
    return {row[0] for row in rows}


def versions(conn):
    return [row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def all_versions():
    return [version for version, path in migration_files()]


def test_fresh_database_gets_all_migrations(app, tmp_path):
    conn = connect(str(tmp_path / "fresh.sqlite"))
    with app.app_context():
        applied = migrate(conn)
    assert applied == all_versions()
    assert applied[0] == "0001_initial"
    assert {"users", "books", "copies", "loans", "schema_migrations"} <= tables(conn)
    assert versions(conn) == all_versions()
    conn.close()


def test_migrate_twice_does_nothing_the_second_time(app, tmp_path):
    conn = connect(str(tmp_path / "again.sqlite"))
    with app.app_context():
        migrate(conn)
        conn.execute("INSERT INTO branches (name) VALUES ('Central')")
        assert migrate(conn) == []
    assert versions(conn) == all_versions()
    assert conn.execute("SELECT COUNT(*) FROM branches").fetchone()[0] == 1
    conn.close()


def test_old_database_without_migrations_table_is_detected(app, tmp_path):
    # a database created by the old schema.sql: same tables, no schema_migrations
    conn = connect(str(tmp_path / "legacy.sqlite"))
    with open(migration_files()[0][1], encoding="utf8") as f:
        conn.executescript(f.read())
    conn.execute("INSERT INTO branches (name) VALUES ('Central')")

    with app.app_context():
        applied = migrate(conn)

    assert "0001_initial" not in applied
    assert versions(conn) == all_versions()
    assert conn.execute("SELECT COUNT(*) FROM branches").fetchone()[0] == 1
    conn.close()


def test_failing_migration_is_rolled_back(app, tmp_path, monkeypatch):
    folder = tmp_path / "migrations"
    folder.mkdir()
    (folder / "0001_broken.sql").write_text(
        "CREATE TABLE things (id INTEGER PRIMARY KEY);\nINSERT INTO missing_table VALUES (1);\n"
    )
    monkeypatch.setattr(db_module, "MIGRATIONS_DIR", str(folder))
    conn = connect(str(tmp_path / "broken.sqlite"))

    with app.app_context(), pytest.raises(Exception):
        migrate(conn)

    assert "things" not in tables(conn)
    assert versions(conn) == []
    conn.close()


def test_split_statements_keeps_semicolons_in_strings():
    sql = "CREATE TABLE a (x TEXT DEFAULT 'a;b');\n-- comment\nINSERT INTO a VALUES ('c;d'); SELECT 1;\n"
    assert split_statements(sql) == [
        "CREATE TABLE a (x TEXT DEFAULT 'a;b');",
        "-- comment\nINSERT INTO a VALUES ('c;d');",
        "SELECT 1;",
    ]


def test_insert_returns_new_id_and_integrity_error_is_exported(db):
    branch_id = insert(db, "INSERT INTO branches (name) VALUES (?)", ("East",))
    assert db.execute("SELECT name FROM branches WHERE id = ?", (branch_id,)).fetchone()[0] == "East"
    with pytest.raises(IntegrityError):
        insert(db, "INSERT INTO branches (name) VALUES (?)", ("East",))


def test_migrate_command(app):
    with app.app_context():
        result = app.test_cli_runner().invoke(args=["migrate"])
    assert "up to date" in result.output
