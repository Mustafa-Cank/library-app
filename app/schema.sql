DROP TABLE IF EXISTS fines;
DROP TABLE IF EXISTS reservations;
DROP TABLE IF EXISTS loans;
DROP TABLE IF EXISTS copies;
DROP TABLE IF EXISTS books;
DROP TABLE IF EXISTS branches;
DROP TABLE IF EXISTS api_tokens;
DROP TABLE IF EXISTS email_tokens;
DROP TABLE IF EXISTS users;

CREATE TABLE users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('member', 'librarian', 'admin')),
    email_verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE email_tokens (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);

CREATE TABLE api_tokens (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users (id) ON DELETE CASCADE,
    expires_at TEXT NOT NULL
);

CREATE TABLE branches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);

CREATE TABLE books (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    isbn TEXT NOT NULL,
    title TEXT NOT NULL,
    author TEXT NOT NULL,
    genre TEXT NOT NULL,
    year INTEGER
);

CREATE UNIQUE INDEX idx_books_isbn ON books (isbn);
CREATE INDEX idx_books_title ON books (title);

CREATE TABLE copies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id INTEGER NOT NULL REFERENCES books (id),
    branch_id INTEGER NOT NULL REFERENCES branches (id),
    status TEXT NOT NULL DEFAULT 'available' CHECK (status IN ('available', 'on_loan', 'held'))
);

CREATE INDEX idx_copies_book ON copies (book_id, branch_id, status);

CREATE TABLE loans (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    copy_id INTEGER NOT NULL REFERENCES copies (id),
    user_id INTEGER NOT NULL REFERENCES users (id),
    borrowed_at TEXT NOT NULL,
    due_at TEXT NOT NULL,
    returned_at TEXT,
    reminder_sent INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX idx_loans_user ON loans (user_id, returned_at);

CREATE TABLE reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users (id),
    book_id INTEGER NOT NULL REFERENCES books (id),
    branch_id INTEGER NOT NULL REFERENCES branches (id),
    status TEXT NOT NULL DEFAULT 'waiting'
        CHECK (status IN ('waiting', 'held', 'fulfilled', 'expired', 'cancelled')),
    created_at TEXT NOT NULL,
    held_copy_id INTEGER REFERENCES copies (id),
    hold_expires_at TEXT
);

CREATE INDEX idx_reservations_queue ON reservations (book_id, branch_id, status, created_at);

CREATE TABLE fines (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    loan_id INTEGER NOT NULL UNIQUE REFERENCES loans (id),
    user_id INTEGER NOT NULL REFERENCES users (id),
    amount_pence INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    paid_at TEXT,
    payment_ref TEXT
);

CREATE INDEX idx_fines_user ON fines (user_id, paid_at);
