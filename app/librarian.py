import logging

from flask import Blueprint, flash, g, redirect, render_template, request, url_for

from . import services
from .auth import role_required
from .db import IntegrityError, get_db, insert
from .services import LibraryError

bp = Blueprint("librarian", __name__, url_prefix="/staff")
logger = logging.getLogger(__name__)


@bp.route("/")
@role_required("librarian", "admin")
def index():
    db = get_db()
    services.expire_holds(db)
    email = request.args.get("email", "").strip().lower()

    member_loans = []
    if email:
        member_loans = db.execute(
            """SELECT loans.*, books.title, branches.name AS branch_name
               FROM loans
               JOIN users ON users.id = loans.user_id
               JOIN copies ON copies.id = loans.copy_id
               JOIN books ON books.id = copies.book_id
               JOIN branches ON branches.id = copies.branch_id
               WHERE users.email = ? AND loans.returned_at IS NULL
               ORDER BY loans.due_at""",
            (email,),
        ).fetchall()

    overdue = db.execute(
        """SELECT loans.*, users.email, books.title, branches.name AS branch_name
           FROM loans
           JOIN users ON users.id = loans.user_id
           JOIN copies ON copies.id = loans.copy_id
           JOIN books ON books.id = copies.book_id
           JOIN branches ON branches.id = copies.branch_id
           WHERE loans.returned_at IS NULL AND loans.due_at < ?
           ORDER BY loans.due_at""",
        (services.to_text(services.now()),),
    ).fetchall()

    holds = db.execute(
        """SELECT reservations.*, users.email, books.title, branches.name AS branch_name
           FROM reservations
           JOIN users ON users.id = reservations.user_id
           JOIN books ON books.id = reservations.book_id
           JOIN branches ON branches.id = reservations.branch_id
           WHERE reservations.status = 'held'
           ORDER BY reservations.hold_expires_at"""
    ).fetchall()

    branches = db.execute("SELECT * FROM branches ORDER BY name").fetchall()
    return render_template(
        "staff/index.html", email=email, member_loans=member_loans,
        overdue=overdue, holds=holds, branches=branches,
    )


@bp.route("/checkout", methods=("POST",))
@role_required("librarian", "admin")
def checkout():
    db = get_db()
    email = request.form.get("email", "").strip().lower()
    isbn = request.form.get("isbn", "").replace("-", "").strip()
    branch_id = request.form.get("branch_id", type=int)

    member = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    book = db.execute("SELECT * FROM books WHERE isbn = ?", (isbn,)).fetchone()
    if member is None:
        flash("No member with that email.", "error")
    elif book is None:
        flash("No book with that ISBN.", "error")
    else:
        try:
            loan_id = services.borrow_book(db, member["id"], book["id"], branch_id)
            logger.info(
                "staff %s checked out book %s to user %s at branch %s (loan %s)",
                g.user["id"], book["id"], member["id"], branch_id, loan_id,
            )
            flash(f"Checked out '{book['title']}' to {member['email']}.")
        except LibraryError as e:
            flash(str(e), "error")
    return redirect(url_for("librarian.index", email=email))


@bp.route("/loans/<int:loan_id>/return", methods=("POST",))
@role_required("librarian", "admin")
def return_loan(loan_id):
    try:
        fine = services.return_book(get_db(), loan_id)
        logger.info("staff %s returned loan %s (fine %s)", g.user["id"], loan_id, fine)
        if fine:
            flash(f"Returned late. Fine of £{fine / 100:.2f} added.")
        else:
            flash("Book returned.")
    except LibraryError as e:
        flash(str(e), "error")
    return redirect(url_for("librarian.index", email=request.form.get("email", "")))


@bp.route("/books/new", methods=("GET", "POST"))
@role_required("librarian", "admin")
def new_book():
    if request.method == "POST":
        isbn = request.form.get("isbn", "").replace("-", "").replace(" ", "")
        title = request.form.get("title", "").strip()
        author = request.form.get("author", "").strip()
        genre = request.form.get("genre", "").strip()
        year = request.form.get("year", type=int)

        error = None
        if not isbn.isdigit() or len(isbn) not in (10, 13):
            error = "ISBN must be 10 or 13 digits."
        elif not title or not author or not genre:
            error = "Title, author and genre are required."

        if error is None:
            try:
                book_id = insert(
                    get_db(),
                    "INSERT INTO books (isbn, title, author, genre, year) VALUES (?, ?, ?, ?, ?)",
                    (isbn, title, author, genre, year),
                )
                flash("Book added. Now add some copies.")
                return redirect(url_for("books.detail", book_id=book_id))
            except IntegrityError:
                error = "A book with that ISBN already exists."
        flash(error, "error")

    return render_template("staff/new_book.html")


@bp.route("/books/<int:book_id>/copies", methods=("POST",))
@role_required("librarian", "admin")
def add_copy(book_id):
    branch_id = request.form.get("branch_id", type=int)
    db = get_db()
    branch = db.execute("SELECT 1 FROM branches WHERE id = ?", (branch_id,)).fetchone()
    book = db.execute("SELECT 1 FROM books WHERE id = ?", (book_id,)).fetchone()
    if branch and book:
        services.add_copy(db, book_id, branch_id)
        flash("Copy added.")
    else:
        flash("Unknown book or branch.", "error")
    return redirect(url_for("books.detail", book_id=book_id))
