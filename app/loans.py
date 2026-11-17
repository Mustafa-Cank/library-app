from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from . import services
from .auth import login_required
from .db import get_db
from .services import LibraryError

bp = Blueprint("loans", __name__)


@bp.route("/account")
@login_required
def account():
    db = get_db()
    services.expire_holds(db)
    user_id = g.user["id"]

    loans = db.execute(
        """SELECT loans.*, books.id AS book_id, books.title, books.author, branches.name AS branch_name
           FROM loans
           JOIN copies ON copies.id = loans.copy_id
           JOIN books ON books.id = copies.book_id
           JOIN branches ON branches.id = copies.branch_id
           WHERE loans.user_id = ? AND loans.returned_at IS NULL
           ORDER BY loans.due_at""",
        (user_id,),
    ).fetchall()

    history = db.execute(
        """SELECT loans.*, books.id AS book_id, books.title
           FROM loans
           JOIN copies ON copies.id = loans.copy_id
           JOIN books ON books.id = copies.book_id
           WHERE loans.user_id = ? AND loans.returned_at IS NOT NULL
           ORDER BY loans.returned_at DESC LIMIT 20""",
        (user_id,),
    ).fetchall()

    rows = db.execute(
        """SELECT reservations.*, books.title, branches.name AS branch_name
           FROM reservations
           JOIN books ON books.id = reservations.book_id
           JOIN branches ON branches.id = reservations.branch_id
           WHERE reservations.user_id = ? AND reservations.status IN ('waiting', 'held')
           ORDER BY reservations.created_at""",
        (user_id,),
    ).fetchall()
    reservations = [(row, services.queue_position(db, row)) for row in rows]

    fines = db.execute(
        """SELECT fines.*, books.title
           FROM fines
           JOIN loans ON loans.id = fines.loan_id
           JOIN copies ON copies.id = loans.copy_id
           JOIN books ON books.id = copies.book_id
           WHERE fines.user_id = ?
           ORDER BY fines.created_at DESC""",
        (user_id,),
    ).fetchall()

    return render_template(
        "account.html",
        loans=loans,
        history=history,
        reservations=reservations,
        fines=fines,
        unpaid=services.unpaid_fines(db, user_id),
        recommendations=services.recommendations(db, user_id),
        now=services.to_text(services.now()),
    )


@bp.route("/loans/<int:loan_id>/return", methods=("POST",))
@login_required
def return_loan(loan_id):
    db = get_db()
    loan = db.execute(
        "SELECT * FROM loans WHERE id = ? AND user_id = ?", (loan_id, g.user["id"])
    ).fetchone()
    if loan is None:
        abort(404)
    try:
        fine = services.return_book(db, loan_id)
        if fine:
            flash(f"Book returned late. A fine of £{fine / 100:.2f} was added to your account.", "error")
        else:
            flash("Book returned. Thank you!")
    except LibraryError as e:
        flash(str(e), "error")
    return redirect(url_for("loans.account"))


@bp.route("/reservations/<int:reservation_id>/cancel", methods=("POST",))
@login_required
def cancel_reservation(reservation_id):
    try:
        services.cancel_reservation(get_db(), reservation_id, g.user["id"])
        flash("Reservation cancelled.")
    except LibraryError as e:
        flash(str(e), "error")
    return redirect(url_for("loans.account"))


@bp.route("/fines/pay", methods=("GET", "POST"))
@login_required
def pay_fines():
    db = get_db()
    total = services.unpaid_fines(db, g.user["id"])
    if request.method == "POST":
        try:
            paid, reference = services.pay_fines(db, g.user["id"], request.form.get("card_number", ""))
            flash(f"Payment of £{paid / 100:.2f} received (test mode, reference {reference}).")
            return redirect(url_for("loans.account"))
        except LibraryError as e:
            flash(str(e), "error")
    return render_template("pay.html", total=total)
