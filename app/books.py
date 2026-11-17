from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from . import services
from .auth import login_required
from .db import get_db
from .services import LibraryError

bp = Blueprint("books", __name__)

PER_PAGE = 20


@bp.route("/")
def index():
    db = get_db()
    q = request.args.get("q", "").strip()
    genre = request.args.get("genre", "")
    branch_id = request.args.get("branch", type=int)

    total = services.count_books(db, q, genre, branch_id)
    pages = max(1, (total + PER_PAGE - 1) // PER_PAGE)
    # a missing, invalid or too small page gives the first page, a too big one the last
    page = min(max(request.args.get("page", 1, type=int), 1), pages)
    books = services.search_books(
        db, q, genre, branch_id, limit=PER_PAGE, offset=(page - 1) * PER_PAGE
    )
    # for the page links, so they keep the search
    filters = {key: value for key, value in (("q", q), ("genre", genre), ("branch", branch_id)) if value}
    genres = [row["genre"] for row in db.execute(
        "SELECT DISTINCT genre FROM books WHERE withdrawn_at IS NULL ORDER BY genre"
    )]
    branches = db.execute("SELECT * FROM branches ORDER BY name").fetchall()
    return render_template(
        "books/index.html", books=books, genres=genres, branches=branches,
        q=q, genre=genre, branch_id=branch_id,
        page=page, pages=pages, filters=filters,
    )


@bp.route("/books/<int:book_id>")
def detail(book_id):
    db = get_db()
    services.expire_holds(db)
    book = db.execute("SELECT * FROM books WHERE id = ?", (book_id,)).fetchone()
    if book is None:
        abort(404)
    # a withdrawn book is only kept for the history: its page still opens (old links,
    # loan history) but read-only, and it is hidden from search, the API and recommendations
    staff_controls = g.user is not None and g.user["role"] in ("librarian", "admin") and not book["withdrawn_at"]

    my_loan = None
    my_reservation = None
    if g.user:
        my_loan = db.execute(
            """SELECT loans.* FROM loans JOIN copies ON copies.id = loans.copy_id
               WHERE loans.user_id = ? AND copies.book_id = ? AND loans.returned_at IS NULL""",
            (g.user["id"], book_id),
        ).fetchone()
        my_reservation = db.execute(
            """SELECT reservations.*, branches.name AS branch_name FROM reservations
               JOIN branches ON branches.id = reservations.branch_id
               WHERE user_id = ? AND book_id = ? AND status IN ('waiting', 'held')""",
            (g.user["id"], book_id),
        ).fetchone()

    position = None
    if my_reservation:
        position = services.queue_position(db, my_reservation)

    all_branches = db.execute("SELECT * FROM branches ORDER BY name").fetchall()
    copies = []
    if staff_controls:
        copies = db.execute(
            """SELECT copies.*, branches.name AS branch_name
               FROM copies JOIN branches ON branches.id = copies.branch_id
               WHERE copies.book_id = ? AND copies.withdrawn_at IS NULL
               ORDER BY branches.name, copies.id""",
            (book_id,),
        ).fetchall()
    return render_template(
        "books/detail.html",
        book=book,
        branches=services.book_availability(db, book_id),
        all_branches=all_branches,
        copies=copies,
        my_loan=my_loan,
        my_reservation=my_reservation,
        position=position,
    )


@bp.route("/books/<int:book_id>/borrow", methods=("POST",))
@login_required
def borrow(book_id):
    branch_id = request.form.get("branch_id", type=int)
    try:
        services.borrow_book(get_db(), g.user["id"], book_id, branch_id)
        flash(f"Book borrowed. Please return it within {services.LOAN_DAYS} days.")
    except LibraryError as e:
        flash(str(e), "error")
    return redirect(url_for("books.detail", book_id=book_id))


@bp.route("/books/<int:book_id>/reserve", methods=("POST",))
@login_required
def reserve(book_id):
    branch_id = request.form.get("branch_id", type=int)
    try:
        services.reserve_book(get_db(), g.user["id"], book_id, branch_id)
        flash("Book reserved. We'll email you when a copy is ready for you.")
    except LibraryError as e:
        flash(str(e), "error")
    return redirect(url_for("books.detail", book_id=book_id))
