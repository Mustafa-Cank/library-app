import logging
import re

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from . import services
from .auth import role_required
from .db import IntegrityError, get_db, insert, transaction
from .services import LibraryError

bp = Blueprint("librarian", __name__, url_prefix="/staff")
logger = logging.getLogger(__name__)

CONTROL_CHARACTERS = re.compile(r"[\x00-\x1f\x7f]")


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


def read_book_form():
    """Returns (isbn, title, author, genre, year) and an error message or None."""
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
    elif any(CONTROL_CHARACTERS.search(value) for value in (title, author, genre)):
        # these end up in CSV reports and emails, so no line breaks or tabs
        error = "Title, author and genre must be on one line."
    return (isbn, title, author, genre, year), error


def get_book_or_404(book_id):
    book = get_db().execute(
        "SELECT * FROM books WHERE id = ? AND withdrawn_at IS NULL", (book_id,)
    ).fetchone()
    if book is None:
        abort(404)
    return book


@bp.route("/books/new", methods=("GET", "POST"))
@role_required("librarian", "admin")
def new_book():
    if request.method == "POST":
        values, error = read_book_form()
        if error is None:
            try:
                book_id = insert(
                    get_db(),
                    "INSERT INTO books (isbn, title, author, genre, year) VALUES (?, ?, ?, ?, ?)",
                    values,
                )
                flash("Book added. Now add some copies.")
                return redirect(url_for("books.detail", book_id=book_id))
            except IntegrityError:
                error = "A book with that ISBN already exists."
        flash(error, "error")

    return render_template("staff/new_book.html")


@bp.route("/books/<int:book_id>/edit", methods=("GET", "POST"))
@role_required("librarian", "admin")
def edit_book(book_id):
    book = get_book_or_404(book_id)
    if request.method == "POST":
        values, error = read_book_form()
        if error is None:
            db = get_db()
            try:
                with transaction(db):
                    db.execute(
                        "UPDATE books SET isbn = ?, title = ?, author = ?, genre = ?, year = ? WHERE id = ?",
                        values + (book_id,),
                    )
                logger.info("staff %s edited book %s", g.user["id"], book_id)
                flash("Book updated.")
                return redirect(url_for("books.detail", book_id=book_id))
            except IntegrityError:
                error = "A book with that ISBN already exists."
        flash(error, "error")
        return render_template("staff/edit_book.html", book=book, form=request.form)

    return render_template("staff/edit_book.html", book=book, form=book)


@bp.route("/books/<int:book_id>/delete", methods=("POST",))
@role_required("librarian", "admin")
def delete_book(book_id):
    book = get_book_or_404(book_id)
    try:
        deleted = services.remove_book(get_db(), book_id)
    except LibraryError as e:
        flash(str(e), "error")
        return redirect(url_for("books.detail", book_id=book_id))
    if deleted:
        logger.info("staff %s deleted book %s", g.user["id"], book_id)
        flash(f"'{book['title']}' was deleted.")
    else:
        logger.info("staff %s withdrew book %s", g.user["id"], book_id)
        flash(f"'{book['title']}' was removed from the catalogue. Its loan history is kept.")
    return redirect(url_for("books.index"))


@bp.route("/copies/<int:copy_id>/delete", methods=("POST",))
@role_required("librarian", "admin")
def delete_copy(copy_id):
    copy = get_db().execute(
        "SELECT * FROM copies WHERE id = ? AND withdrawn_at IS NULL", (copy_id,)
    ).fetchone()
    if copy is None:
        abort(404)
    try:
        deleted = services.remove_copy(get_db(), copy_id)
        action = "deleted" if deleted else "withdrew"
        logger.info("staff %s %s copy %s of book %s", g.user["id"], action, copy_id, copy["book_id"])
        flash("Copy removed.")
    except LibraryError as e:
        flash(str(e), "error")
    return redirect(url_for("books.detail", book_id=copy["book_id"]))


@bp.route("/books/<int:book_id>/copies", methods=("POST",))
@role_required("librarian", "admin")
def add_copy(book_id):
    branch_id = request.form.get("branch_id", type=int)
    db = get_db()
    branch = db.execute("SELECT 1 FROM branches WHERE id = ?", (branch_id,)).fetchone()
    book = db.execute("SELECT 1 FROM books WHERE id = ? AND withdrawn_at IS NULL", (book_id,)).fetchone()
    if branch and book:
        services.add_copy(db, book_id, branch_id)
        flash("Copy added.")
    else:
        flash("Unknown book or branch.", "error")
    return redirect(url_for("books.detail", book_id=book_id))
