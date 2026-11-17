import csv
import io
import logging

from flask import Blueprint, Response, abort, flash, g, redirect, render_template, request, url_for

from . import services
from .auth import role_required
from .db import IntegrityError, get_db

bp = Blueprint("admin", __name__, url_prefix="/admin")
logger = logging.getLogger(__name__)

REPORTS = {
    "borrowing": """
        SELECT loans.id AS loan_id, users.email, books.title, books.isbn, branches.name AS branch,
               loans.borrowed_at, loans.due_at, loans.returned_at
        FROM loans
        JOIN users ON users.id = loans.user_id
        JOIN copies ON copies.id = loans.copy_id
        JOIN books ON books.id = copies.book_id
        JOIN branches ON branches.id = copies.branch_id
        ORDER BY loans.borrowed_at DESC""",
    "fines": """
        SELECT fines.id AS fine_id, users.email, books.title,
               printf('%.2f', fines.amount_pence / 100.0) AS amount_gbp,
               fines.created_at, fines.paid_at, fines.payment_ref
        FROM fines
        JOIN users ON users.id = fines.user_id
        JOIN loans ON loans.id = fines.loan_id
        JOIN copies ON copies.id = loans.copy_id
        JOIN books ON books.id = copies.book_id
        ORDER BY fines.created_at DESC""",
    "popular": """
        SELECT books.title, books.author, books.isbn, books.genre, COUNT(loans.id) AS times_borrowed
        FROM books
        JOIN copies ON copies.book_id = books.id
        JOIN loans ON loans.copy_id = copies.id
        GROUP BY books.id
        ORDER BY times_borrowed DESC, books.title""",
}


@bp.route("/")
@role_required("admin")
def dashboard():
    db = get_db()
    current = services.to_text(services.now())

    def count(sql, params=()):
        return db.execute(sql, params).fetchone()[0]

    stats = {
        "Members": count("SELECT COUNT(*) FROM users"),
        "Books": count("SELECT COUNT(*) FROM books WHERE withdrawn_at IS NULL"),
        "Copies": count("SELECT COUNT(*) FROM copies WHERE withdrawn_at IS NULL"),
        "Active loans": count("SELECT COUNT(*) FROM loans WHERE returned_at IS NULL"),
        "Overdue loans": count(
            "SELECT COUNT(*) FROM loans WHERE returned_at IS NULL AND due_at < ?", (current,)
        ),
        "Waiting reservations": count("SELECT COUNT(*) FROM reservations WHERE status = 'waiting'"),
    }
    unpaid = count("SELECT COALESCE(SUM(amount_pence), 0) FROM fines WHERE paid_at IS NULL")
    paid = count("SELECT COALESCE(SUM(amount_pence), 0) FROM fines WHERE paid_at IS NOT NULL")

    branches = db.execute(
        """SELECT branches.*, COUNT(copies.id) AS copies
           FROM branches
           LEFT JOIN copies ON copies.branch_id = branches.id AND copies.withdrawn_at IS NULL
           GROUP BY branches.id ORDER BY branches.name"""
    ).fetchall()

    return render_template(
        "admin/dashboard.html", stats=stats, unpaid=unpaid, paid=paid,
        popular=services.popular_books(db, 10), branches=branches,
    )


@bp.route("/branches", methods=("POST",))
@role_required("admin")
def add_branch():
    name = request.form.get("name", "").strip()
    if not name:
        flash("Branch name is required.", "error")
    else:
        try:
            get_db().execute("INSERT INTO branches (name) VALUES (?)", (name,))
            flash(f"Branch '{name}' added.")
        except IntegrityError:
            flash("That branch already exists.", "error")
    return redirect(url_for("admin.dashboard"))


@bp.route("/users")
@role_required("admin")
def users():
    rows = get_db().execute("SELECT * FROM users ORDER BY created_at DESC").fetchall()
    return render_template("admin/users.html", users=rows)


@bp.route("/users/<int:user_id>/role", methods=("POST",))
@role_required("admin")
def change_role(user_id):
    role = request.form.get("role")
    if role not in ("member", "librarian", "admin"):
        abort(400)
    if user_id == g.user["id"]:
        flash("You can't change your own role.", "error")
    else:
        get_db().execute("UPDATE users SET role = ? WHERE id = ?", (role, user_id))
        logger.info("admin %s set role of user %s to %s", g.user["id"], user_id, role)
        flash("Role updated.")
    return redirect(url_for("admin.users"))


def clean_cell(value):
    # stop spreadsheet programs from running cell values as formulas
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@"):
        return "'" + value
    return value


@bp.route("/reports/<name>.csv")
@role_required("admin")
def report(name):
    if name not in REPORTS:
        abort(404)
    cur = get_db().execute(REPORTS[name])
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([column[0] for column in cur.description])
    for row in cur.fetchall():
        writer.writerow([clean_cell(value) for value in row])
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={name}.csv"},
    )
