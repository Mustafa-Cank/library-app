import secrets
from collections import Counter
from datetime import datetime, timedelta

from .db import insert, transaction
from .mail import send_email

LOAN_DAYS = 14
MAX_ACTIVE_LOANS = 5
FINE_PER_DAY = 25  # pence
FINE_CAP = 1000
FINE_LIMIT = 500  # unpaid fines above this block borrowing
HOLD_DAYS = 3
REMINDER_DAYS = 2

TEST_CARD_OK = "4242424242424242"
TEST_CARD_DECLINED = "4000000000000002"


class LibraryError(Exception):
    pass


def now():
    return datetime.now().replace(microsecond=0)


def to_text(dt):
    return dt.isoformat(sep=" ")


def from_text(text):
    return datetime.fromisoformat(text)


def active_loan_count(db, user_id):
    row = db.execute(
        "SELECT COUNT(*) FROM loans WHERE user_id = ? AND returned_at IS NULL", (user_id,)
    ).fetchone()
    return row[0]


def unpaid_fines(db, user_id):
    row = db.execute(
        "SELECT COALESCE(SUM(amount_pence), 0) FROM fines WHERE user_id = ? AND paid_at IS NULL",
        (user_id,),
    ).fetchone()
    return row[0]


def calculate_fine(due_at, returned_at):
    days_late = (returned_at.date() - due_at.date()).days
    if days_late <= 0:
        return 0
    return min(days_late * FINE_PER_DAY, FINE_CAP)


def search_filters(q, genre, branch_id):
    """The WHERE part of a book search and its parameters."""
    sql = "books.withdrawn_at IS NULL"
    params = []
    if q:
        sql += " AND (books.title LIKE ? OR books.author LIKE ? OR books.isbn = ?)"
        like = f"%{q}%"
        params += [like, like, q.replace("-", "").replace(" ", "")]
    if genre:
        sql += " AND books.genre = ?"
        params.append(genre)
    if branch_id:
        sql += (
            " AND EXISTS (SELECT 1 FROM copies WHERE copies.book_id = books.id"
            " AND copies.branch_id = ? AND copies.withdrawn_at IS NULL)"
        )
        params.append(branch_id)
    return sql, params


def search_books(db, q="", genre="", branch_id=None, limit=100, offset=0):
    available_sql = (
        "SELECT COUNT(*) FROM copies WHERE copies.book_id = books.id"
        " AND copies.status = 'available' AND copies.withdrawn_at IS NULL"
    )
    params = []
    if branch_id:
        available_sql += " AND copies.branch_id = ?"
        params.append(branch_id)

    where, where_params = search_filters(q, genre, branch_id)
    sql = (
        f"SELECT books.*, ({available_sql}) AS available FROM books WHERE {where}"
        " ORDER BY books.title, books.id LIMIT ? OFFSET ?"
    )
    return db.execute(sql, params + where_params + [limit, offset]).fetchall()


def count_books(db, q="", genre="", branch_id=None):
    where, params = search_filters(q, genre, branch_id)
    return db.execute(f"SELECT COUNT(*) FROM books WHERE {where}", params).fetchone()[0]


def book_availability(db, book_id):
    return db.execute(
        """
        SELECT branches.id, branches.name,
               COUNT(copies.id) AS total,
               SUM(copies.status = 'available') AS available,
               (SELECT COUNT(*) FROM reservations
                 WHERE reservations.book_id = ? AND reservations.branch_id = branches.id
                   AND reservations.status = 'waiting') AS waiting
        FROM copies JOIN branches ON branches.id = copies.branch_id
        WHERE copies.book_id = ? AND copies.withdrawn_at IS NULL
        GROUP BY branches.id
        ORDER BY branches.name
        """,
        (book_id, book_id),
    ).fetchall()


def borrow_book(db, user_id, book_id, branch_id):
    expire_holds(db)

    # BEGIN IMMEDIATE takes the write lock straight away, so two people
    # can't both see the last copy as available at the same time
    with transaction(db):
        if active_loan_count(db, user_id) >= MAX_ACTIVE_LOANS:
            raise LibraryError(f"You can't have more than {MAX_ACTIVE_LOANS} books on loan.")
        if unpaid_fines(db, user_id) > FINE_LIMIT:
            raise LibraryError("You have more than £5.00 in unpaid fines. Please pay them before borrowing.")

        already = db.execute(
            """SELECT 1 FROM loans JOIN copies ON copies.id = loans.copy_id
               WHERE loans.user_id = ? AND copies.book_id = ? AND loans.returned_at IS NULL""",
            (user_id, book_id),
        ).fetchone()
        if already:
            raise LibraryError("You already have this book on loan.")

        hold = db.execute(
            """SELECT * FROM reservations
               WHERE user_id = ? AND book_id = ? AND branch_id = ? AND status = 'held'""",
            (user_id, book_id, branch_id),
        ).fetchone()

        if hold:
            copy_id = hold["held_copy_id"]
            db.execute("UPDATE copies SET status = 'on_loan' WHERE id = ?", (copy_id,))
        else:
            copy = db.execute(
                """SELECT id FROM copies
                   WHERE book_id = ? AND branch_id = ? AND status = 'available' AND withdrawn_at IS NULL
                   ORDER BY id LIMIT 1""",
                (book_id, branch_id),
            ).fetchone()
            if copy is None:
                raise LibraryError("No copies of this book are available at this branch.")
            copy_id = copy["id"]
            cur = db.execute(
                "UPDATE copies SET status = 'on_loan' WHERE id = ? AND status = 'available' AND withdrawn_at IS NULL",
                (copy_id,),
            )
            if cur.rowcount != 1:
                raise LibraryError("Sorry, that copy was just taken.")

        start = now()
        loan_id = insert(
            db,
            "INSERT INTO loans (copy_id, user_id, borrowed_at, due_at) VALUES (?, ?, ?, ?)",
            (copy_id, user_id, to_text(start), to_text(start + timedelta(days=LOAN_DAYS))),
        )
        db.execute(
            """UPDATE reservations SET status = 'fulfilled'
               WHERE user_id = ? AND book_id = ? AND branch_id = ? AND status IN ('waiting', 'held')""",
            (user_id, book_id, branch_id),
        )
    return loan_id


def return_book(db, loan_id):
    returned = now()
    with transaction(db):
        loan = db.execute(
            "SELECT * FROM loans WHERE id = ? AND returned_at IS NULL", (loan_id,)
        ).fetchone()
        if loan is None:
            raise LibraryError("This loan has already been returned.")

        db.execute("UPDATE loans SET returned_at = ? WHERE id = ?", (to_text(returned), loan_id))

        fine = calculate_fine(from_text(loan["due_at"]), returned)
        if fine:
            db.execute(
                "INSERT INTO fines (loan_id, user_id, amount_pence, created_at) VALUES (?, ?, ?, ?)",
                (loan_id, loan["user_id"], fine, to_text(returned)),
            )
        held_for = pass_copy_on(db, loan["copy_id"])

    if held_for:
        notify_hold(db, held_for)
    return fine


def pass_copy_on(db, copy_id):
    """Hold the copy for the first person in the queue, or make it available.
    Must be called inside a transaction. Returns the reservation id if a hold was made."""
    copy = db.execute("SELECT * FROM copies WHERE id = ?", (copy_id,)).fetchone()
    if copy["withdrawn_at"]:
        # a withdrawn copy is never held for anyone
        db.execute("UPDATE copies SET status = 'available' WHERE id = ?", (copy_id,))
        return None
    next_in_line = db.execute(
        """SELECT * FROM reservations
           WHERE book_id = ? AND branch_id = ? AND status = 'waiting'
           ORDER BY created_at, id LIMIT 1""",
        (copy["book_id"], copy["branch_id"]),
    ).fetchone()

    if next_in_line is None:
        db.execute("UPDATE copies SET status = 'available' WHERE id = ?", (copy_id,))
        return None

    expires = now() + timedelta(days=HOLD_DAYS)
    db.execute("UPDATE copies SET status = 'held' WHERE id = ?", (copy_id,))
    db.execute(
        "UPDATE reservations SET status = 'held', held_copy_id = ?, hold_expires_at = ? WHERE id = ?",
        (copy_id, to_text(expires), next_in_line["id"]),
    )
    return next_in_line["id"]


def notify_hold(db, reservation_id):
    row = db.execute(
        """SELECT users.email, users.name, books.title, branches.name AS branch_name,
                  reservations.hold_expires_at
           FROM reservations
           JOIN users ON users.id = reservations.user_id
           JOIN books ON books.id = reservations.book_id
           JOIN branches ON branches.id = reservations.branch_id
           WHERE reservations.id = ?""",
        (reservation_id,),
    ).fetchone()
    send_email(
        row["email"],
        f"Your reserved book is ready: {row['title']}",
        f"Hi {row['name']},\n\n'{row['title']}' is being held for you at {row['branch_name']}.\n"
        f"Please borrow it before {row['hold_expires_at'][:16]} or it will go to the next person.\n",
        db=db,
    )


def expire_holds(db):
    current = to_text(now())
    expired = db.execute(
        "SELECT 1 FROM reservations WHERE status = 'held' AND hold_expires_at < ? LIMIT 1", (current,)
    ).fetchone()
    if not expired:
        return

    new_holds = []
    with transaction(db):
        rows = db.execute(
            "SELECT * FROM reservations WHERE status = 'held' AND hold_expires_at < ?", (current,)
        ).fetchall()
        for row in rows:
            db.execute("UPDATE reservations SET status = 'expired' WHERE id = ?", (row["id"],))
            held_for = pass_copy_on(db, row["held_copy_id"])
            if held_for:
                new_holds.append(held_for)

    for reservation_id in new_holds:
        notify_hold(db, reservation_id)


def reserve_book(db, user_id, book_id, branch_id):
    with transaction(db):
        counts = db.execute(
            """SELECT COUNT(*) AS total, SUM(status = 'available') AS available
               FROM copies WHERE book_id = ? AND branch_id = ? AND withdrawn_at IS NULL""",
            (book_id, branch_id),
        ).fetchone()
        if counts["total"] == 0:
            raise LibraryError("This branch doesn't stock this book.")
        if counts["available"]:
            raise LibraryError("A copy is available at this branch, you can borrow it now.")

        on_loan = db.execute(
            """SELECT 1 FROM loans JOIN copies ON copies.id = loans.copy_id
               WHERE loans.user_id = ? AND copies.book_id = ? AND loans.returned_at IS NULL""",
            (user_id, book_id),
        ).fetchone()
        if on_loan:
            raise LibraryError("You already have this book on loan.")

        existing = db.execute(
            """SELECT 1 FROM reservations
               WHERE user_id = ? AND book_id = ? AND status IN ('waiting', 'held')""",
            (user_id, book_id),
        ).fetchone()
        if existing:
            raise LibraryError("You already have a reservation for this book.")

        reservation_id = insert(
            db,
            "INSERT INTO reservations (user_id, book_id, branch_id, created_at) VALUES (?, ?, ?, ?)",
            (user_id, book_id, branch_id, to_text(now())),
        )
    return reservation_id


def cancel_reservation(db, reservation_id, user_id):
    held_for = None
    with transaction(db):
        row = db.execute(
            """SELECT * FROM reservations
               WHERE id = ? AND user_id = ? AND status IN ('waiting', 'held')""",
            (reservation_id, user_id),
        ).fetchone()
        if row is None:
            raise LibraryError("Reservation not found.")
        db.execute("UPDATE reservations SET status = 'cancelled' WHERE id = ?", (reservation_id,))
        if row["status"] == "held":
            held_for = pass_copy_on(db, row["held_copy_id"])

    if held_for:
        notify_hold(db, held_for)


def queue_position(db, reservation):
    if reservation["status"] != "waiting":
        return None
    row = db.execute(
        """SELECT COUNT(*) FROM reservations
           WHERE book_id = ? AND branch_id = ? AND status = 'waiting'
             AND (created_at < ? OR (created_at = ? AND id <= ?))""",
        (
            reservation["book_id"],
            reservation["branch_id"],
            reservation["created_at"],
            reservation["created_at"],
            reservation["id"],
        ),
    ).fetchone()
    return row[0]


def add_copy(db, book_id, branch_id):
    with transaction(db):
        copy_id = insert(
            db,
            "INSERT INTO copies (book_id, branch_id, status) VALUES (?, ?, 'available')",
            (book_id, branch_id),
        )
        held_for = pass_copy_on(db, copy_id)
    if held_for:
        notify_hold(db, held_for)
    return copy_id


def remove_copy(db, copy_id):
    """Take a copy out of stock. A copy with loan or hold history is only marked
    withdrawn so the history stays, otherwise it is deleted.
    Returns True if it was deleted."""
    with transaction(db):
        copy = db.execute(
            "SELECT * FROM copies WHERE id = ? AND withdrawn_at IS NULL", (copy_id,)
        ).fetchone()
        if copy is None:
            raise LibraryError("Copy not found.")
        if copy["status"] == "on_loan":
            raise LibraryError("This copy is on loan. It can be removed after it is returned.")
        if copy["status"] == "held":
            raise LibraryError("This copy is on the hold shelf for a reservation.")

        used = db.execute(
            """SELECT 1 FROM loans WHERE copy_id = ?
               UNION SELECT 1 FROM reservations WHERE held_copy_id = ?""",
            (copy_id, copy_id),
        ).fetchone()
        if used:
            db.execute("UPDATE copies SET withdrawn_at = ? WHERE id = ?", (to_text(now()), copy_id))
            return False
        db.execute("DELETE FROM copies WHERE id = ?", (copy_id,))
        return True


def remove_book(db, book_id):
    """Delete a book and its copies. A book with loan or reservation history is
    withdrawn instead (hidden everywhere, history kept). Returns True if it was deleted."""
    with transaction(db):
        busy = db.execute(
            """SELECT 1 FROM copies
               WHERE book_id = ? AND withdrawn_at IS NULL AND status IN ('on_loan', 'held')""",
            (book_id,),
        ).fetchone()
        if busy:
            raise LibraryError("Some copies of this book are on loan or on the hold shelf.")
        waiting = db.execute(
            "SELECT 1 FROM reservations WHERE book_id = ? AND status IN ('waiting', 'held')", (book_id,)
        ).fetchone()
        if waiting:
            raise LibraryError("This book has active reservations.")

        used = db.execute(
            """SELECT 1 FROM loans JOIN copies ON copies.id = loans.copy_id WHERE copies.book_id = ?
               UNION SELECT 1 FROM reservations WHERE book_id = ?""",
            (book_id, book_id),
        ).fetchone()
        if used:
            current = to_text(now())
            db.execute(
                "UPDATE copies SET withdrawn_at = ? WHERE book_id = ? AND withdrawn_at IS NULL",
                (current, book_id),
            )
            db.execute("UPDATE books SET withdrawn_at = ? WHERE id = ?", (current, book_id))
            return False
        db.execute("DELETE FROM copies WHERE book_id = ?", (book_id,))
        db.execute("DELETE FROM books WHERE id = ?", (book_id,))
        return True


def pay_fines(db, user_id, card_number):
    card = card_number.replace(" ", "").replace("-", "")
    if card == TEST_CARD_DECLINED:
        raise LibraryError("Your card was declined (test mode).")
    if card != TEST_CARD_OK:
        raise LibraryError("Test mode only: please use the test card 4242 4242 4242 4242.")

    with transaction(db):
        total = unpaid_fines(db, user_id)
        if total == 0:
            raise LibraryError("You have no unpaid fines.")
        reference = "test_" + secrets.token_hex(8)
        db.execute(
            "UPDATE fines SET paid_at = ?, payment_ref = ? WHERE user_id = ? AND paid_at IS NULL",
            (to_text(now()), reference, user_id),
        )
    return total, reference


def send_due_reminders(db):
    limit = to_text(now() + timedelta(days=REMINDER_DAYS))
    rows = db.execute(
        """SELECT loans.id, loans.due_at, users.email, users.name, books.title
           FROM loans
           JOIN users ON users.id = loans.user_id
           JOIN copies ON copies.id = loans.copy_id
           JOIN books ON books.id = copies.book_id
           WHERE loans.returned_at IS NULL AND loans.reminder_sent = 0 AND loans.due_at <= ?""",
        (limit,),
    ).fetchall()

    for row in rows:
        send_email(
            row["email"],
            f"Reminder: '{row['title']}' is due on {row['due_at'][:10]}",
            f"Hi {row['name']},\n\nThis is a reminder that '{row['title']}' is due back on "
            f"{row['due_at'][:10]}.\nLate returns are fined 25p per day (up to £10).\n",
            db=db,
        )
        db.execute("UPDATE loans SET reminder_sent = 1 WHERE id = ?", (row["id"],))
    return len(rows)


def popular_books(db, limit=10):
    return db.execute(
        """SELECT books.id, books.title, books.author, books.genre, books.isbn,
                  COUNT(loans.id) AS times_borrowed
           FROM books
           JOIN copies ON copies.book_id = books.id
           JOIN loans ON loans.copy_id = copies.id
           WHERE books.withdrawn_at IS NULL
           GROUP BY books.id
           ORDER BY times_borrowed DESC, books.title
           LIMIT ?""",
        (limit,),
    ).fetchall()


def recommendations(db, user_id, limit=5):
    history = db.execute(
        """SELECT books.id, books.author, books.genre
           FROM loans
           JOIN copies ON copies.id = loans.copy_id
           JOIN books ON books.id = copies.book_id
           WHERE loans.user_id = ?""",
        (user_id,),
    ).fetchall()
    read_ids = {row["id"] for row in history}
    genres = Counter(row["genre"] for row in history)
    authors = Counter(row["author"] for row in history)

    books = db.execute(
        """SELECT books.*, COUNT(loans.id) AS times_borrowed
           FROM books
           LEFT JOIN copies ON copies.book_id = books.id
           LEFT JOIN loans ON loans.copy_id = copies.id
           WHERE books.withdrawn_at IS NULL
           GROUP BY books.id"""
    ).fetchall()

    scored = []
    for book in books:
        if book["id"] in read_ids:
            continue
        score = genres[book["genre"]] * 2 + authors[book["author"]] * 3
        scored.append((score, book["times_borrowed"], book))

    # best match first, then most popular, then by title
    scored.sort(key=lambda item: (-item[0], -item[1], item[2]["title"]))
    return [book for score, times, book in scored[:limit]]
