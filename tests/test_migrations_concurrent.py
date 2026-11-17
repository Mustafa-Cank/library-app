import threading

import pytest

from app import db as db_module
from app import services
from app.db import connect, migrate, migration_files


def versions(conn):
    return [row[0] for row in conn.execute("SELECT version FROM schema_migrations ORDER BY version")]


def all_versions():
    return [version for version, path in migration_files()]


def tables(conn):
    return {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def test_two_processes_migrating_at_once(tmp_path):
    path = str(tmp_path / "shared.sqlite")
    barrier = threading.Barrier(2)
    applied = []
    errors = []

    def run():
        conn = connect(path)
        try:
            barrier.wait()
            applied.append(migrate(conn))
        except Exception as e:
            errors.append(e)
        finally:
            conn.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    # every migration ran exactly once, split between the two
    assert sorted(applied[0] + applied[1]) == all_versions()
    conn = connect(path)
    assert versions(conn) == all_versions()
    conn.close()


def test_migration_applied_by_someone_else_meanwhile_is_skipped(tmp_path, monkeypatch):
    path = str(tmp_path / "interleaved.sqlite")
    first, second = connect(path), connect(path)
    real_files = db_module.migration_files
    calls = []

    def files_after_other_process_ran():
        # the first migrate() has read the applied versions; now a second
        # process applies everything before the first one carries on
        if not calls:
            calls.append(1)
            assert migrate(second) == all_versions()
        return real_files()

    monkeypatch.setattr(db_module, "migration_files", files_after_other_process_ran)
    assert migrate(first) == []
    assert versions(first) == all_versions()
    first.close()
    second.close()


def test_crash_while_marking_old_database_leaves_nothing_behind(tmp_path, monkeypatch):
    # a database created by the old schema.sql: same tables, no schema_migrations
    conn = connect(str(tmp_path / "legacy.sqlite"))
    with open(migration_files()[0][1], encoding="utf8") as f:
        conn.executescript(f.read())

    def crash():
        raise RuntimeError("killed")

    monkeypatch.setattr(services, "now", crash)
    with pytest.raises(RuntimeError):
        migrate(conn)
    # without the transaction, an empty schema_migrations would be left and the next
    # run would try to create the 0001 tables again
    assert "schema_migrations" not in tables(conn)

    monkeypatch.undo()
    applied = migrate(conn)
    assert "0001_initial" not in applied
    assert versions(conn) == all_versions()
    conn.close()
