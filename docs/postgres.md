# Moving to PostgreSQL

The app runs on SQLite. This page lists what is already prepared for PostgreSQL
and what still has to be done.

## Already portable

- `app/db.py` is the only module that imports `sqlite3`. Everything else uses
  `get_db()`, `transaction()`, `insert()` and `IntegrityError` from there.
- New ids come from `INSERT ... RETURNING id` (the `insert()` helper), not from
  `cursor.lastrowid`. PostgreSQL supports `RETURNING` the same way.
- The schema lives in numbered files in `app/migrations/`. Applied files are recorded in
  `schema_migrations`, and `flask --app app migrate` applies new ones. Each file is
  split into statements and run inside one transaction, which PostgreSQL also
  supports for DDL.
- Queries use standard SQL: `COALESCE`, `LIMIT`, `EXISTS`, joins and subqueries.
- Rows are read by column name (`row["title"]`), which works with dict-style rows
  from a PostgreSQL driver too.

## Remaining steps

1. **Driver and connection.** Add `psycopg` and choose the backend from the
   `DATABASE` setting (for example a `postgresql://` URL). `connect()` would open a
   PostgreSQL connection with a dict-style row factory and autocommit turned on, so
   `transaction()` keeps control of transactions.
2. **Placeholders.** Queries use `?`. Wrap the connection so `execute()` translates
   `?` to `%s` (and escapes literal `%` as `%%`), or rewrite the queries.
3. **Error class.** Point `IntegrityError` at `psycopg.errors.IntegrityError`
   (or catch `UniqueViolation` where that is what is meant).
4. **Transactions and locking.** Set `BEGIN_SQL` to plain `BEGIN`. SQLite's
   `BEGIN IMMEDIATE` locks the whole database; PostgreSQL needs row locks instead.
   `borrow_book`, `return_book`, `reserve_book`, `cancel_reservation` and
   `expire_holds` should read the rows they change with `SELECT ... FOR UPDATE`
   (copies, reservations, the member's loans) so two requests can't take the same copy.
   Run `tests/test_concurrency.py` against PostgreSQL to check this.
5. **Schema types.** Write PostgreSQL versions of the migrations:
   - `INTEGER PRIMARY KEY AUTOINCREMENT` becomes
     `INTEGER GENERATED ALWAYS AS IDENTITY PRIMARY KEY` (or `BIGINT`).
   - Timestamps are stored as ISO text (`TEXT`). Either keep `TEXT` (comparisons still
     work because the format sorts correctly) or move to `TIMESTAMP` and pass
     `datetime` objects instead of strings from `to_text()`.
   - Flags such as `email_verified` and `reminder_sent` are `INTEGER` 0/1; use
     `BOOLEAN` or keep `INTEGER`.
6. **SQLite-only SQL.** A few queries rely on SQLite behaviour:
   - `SUM(status = 'available')` adds up booleans. Use
     `SUM(CASE WHEN status = 'available' THEN 1 ELSE 0 END)` or `COUNT(*) FILTER (...)`.
   - `GROUP BY books.id` while selecting other `books` columns works in PostgreSQL only
     because `id` is the primary key; keep it that way.
   - The fines report in `admin.py` uses `printf('%.2f', ...)`. Use
     `to_char(...)` or `ROUND(amount_pence / 100.0, 2)`.
   - `LIKE` is case-insensitive in SQLite for ASCII but case-sensitive in PostgreSQL;
     use `ILIKE` for the book search.
7. **Database helpers in `db.py`.** `table_exists()` reads `sqlite_master`,
   `drop_all_tables()` uses `PRAGMA foreign_keys`, and `connect()` sets
   `PRAGMA foreign_keys = ON`. On PostgreSQL use `information_schema.tables`,
   `DROP TABLE ... CASCADE`, and nothing for foreign keys (always enforced).
8. **Data.** Copy existing data with a one-off script (read from SQLite, insert into
   PostgreSQL), then reset each identity sequence to `MAX(id) + 1`.
9. **Tests.** The tests create a SQLite file per test. Add a way to run them against a
   throwaway PostgreSQL database (for example one schema per test run).
