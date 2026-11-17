import functools
import hashlib
import secrets
from datetime import timedelta

from flask import Blueprint, g, jsonify, request
from werkzeug.security import check_password_hash

from . import ratelimit, services
from .db import get_db
from .services import LibraryError, now, to_text

bp = Blueprint("api", __name__, url_prefix="/api")

TOKEN_HOURS = 24


def hash_token(token):
    return hashlib.sha256(token.encode()).hexdigest()


def token_required(view):
    @functools.wraps(view)
    def wrapped(**kwargs):
        header = request.headers.get("Authorization", "")
        if not header.startswith("Bearer "):
            return jsonify(error="Missing bearer token"), 401
        user = get_db().execute(
            """SELECT users.* FROM api_tokens JOIN users ON users.id = api_tokens.user_id
               WHERE api_tokens.token_hash = ? AND api_tokens.expires_at > ?""",
            (hash_token(header[len("Bearer "):]), to_text(now())),
        ).fetchone()
        if user is None:
            return jsonify(error="Invalid or expired token"), 401
        g.api_user = user
        return view(**kwargs)

    return wrapped


@bp.route("/token", methods=("POST",))
def create_token():
    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    db = get_db()
    ip = ratelimit.client_ip()
    if ratelimit.login_blocked(db, email, ip):
        return jsonify(error=ratelimit.BLOCKED_MESSAGE), 429
    user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    if user is None or not check_password_hash(user["password_hash"], password):
        ratelimit.record_failed_login(db, email, ip)
        return jsonify(error="Invalid email or password"), 401
    if not user["email_verified"]:
        return jsonify(error="Email address not verified"), 403
    ratelimit.clear_failed_logins(db, email, ip)

    token = secrets.token_urlsafe(32)
    expires = now() + timedelta(hours=TOKEN_HOURS)
    db.execute("DELETE FROM api_tokens WHERE expires_at < ?", (to_text(now()),))
    db.execute(
        "INSERT INTO api_tokens (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (hash_token(token), user["id"], to_text(expires)),
    )
    return jsonify(token=token, expires_at=to_text(expires)), 201


@bp.route("/books")
@token_required
def list_books():
    books = services.search_books(
        get_db(),
        request.args.get("q", "").strip(),
        request.args.get("genre", ""),
        request.args.get("branch", type=int),
    )
    return jsonify(books=[dict(book) for book in books])


@bp.route("/books/<int:book_id>")
@token_required
def get_book(book_id):
    db = get_db()
    book = db.execute(
        "SELECT * FROM books WHERE id = ? AND withdrawn_at IS NULL", (book_id,)
    ).fetchone()
    if book is None:
        return jsonify(error="Book not found"), 404
    result = dict(book)
    result["branches"] = [dict(row) for row in services.book_availability(db, book_id)]
    return jsonify(result)


@bp.route("/loans")
@token_required
def list_loans():
    rows = get_db().execute(
        """SELECT loans.id, books.id AS book_id, books.title, copies.branch_id,
                  loans.borrowed_at, loans.due_at
           FROM loans
           JOIN copies ON copies.id = loans.copy_id
           JOIN books ON books.id = copies.book_id
           WHERE loans.user_id = ? AND loans.returned_at IS NULL
           ORDER BY loans.due_at""",
        (g.api_user["id"],),
    ).fetchall()
    return jsonify(loans=[dict(row) for row in rows])


@bp.route("/loans", methods=("POST",))
@token_required
def borrow():
    data = request.get_json(silent=True) or {}
    db = get_db()
    try:
        loan_id = services.borrow_book(db, g.api_user["id"], data.get("book_id"), data.get("branch_id"))
    except LibraryError as e:
        return jsonify(error=str(e)), 400
    loan = db.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
    return jsonify(dict(loan)), 201


@bp.route("/loans/<int:loan_id>/return", methods=("POST",))
@token_required
def return_loan(loan_id):
    db = get_db()
    loan = db.execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
    is_staff = g.api_user["role"] in ("librarian", "admin")
    if loan is None or (loan["user_id"] != g.api_user["id"] and not is_staff):
        return jsonify(error="Loan not found"), 404
    try:
        fine = services.return_book(db, loan_id)
    except LibraryError as e:
        return jsonify(error=str(e)), 400
    return jsonify(returned=True, fine_pence=fine)


@bp.route("/reservations")
@token_required
def list_reservations():
    db = get_db()
    rows = db.execute(
        """SELECT * FROM reservations
           WHERE user_id = ? AND status IN ('waiting', 'held') ORDER BY created_at""",
        (g.api_user["id"],),
    ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        item["queue_position"] = services.queue_position(db, row)
        result.append(item)
    return jsonify(reservations=result)


@bp.route("/reservations", methods=("POST",))
@token_required
def reserve():
    data = request.get_json(silent=True) or {}
    try:
        reservation_id = services.reserve_book(
            get_db(), g.api_user["id"], data.get("book_id"), data.get("branch_id")
        )
    except LibraryError as e:
        return jsonify(error=str(e)), 400
    return jsonify(id=reservation_id, status="waiting"), 201


@bp.route("/recommendations")
@token_required
def recommendations():
    books = services.recommendations(get_db(), g.api_user["id"])
    return jsonify(books=[dict(book) for book in books])
