import functools
import logging
import secrets
from datetime import timedelta

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from .db import IntegrityError, get_db, insert
from .mail import send_email
from .services import now, to_text

bp = Blueprint("auth", __name__, url_prefix="/auth")
logger = logging.getLogger(__name__)

VERIFY_HOURS = 24


@bp.before_app_request
def load_logged_in_user():
    user_id = session.get("user_id")
    g.user = None
    if user_id is not None:
        g.user = get_db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def login_required(view):
    @functools.wraps(view)
    def wrapped(**kwargs):
        if g.user is None:
            return redirect(url_for("auth.login", next=request.path))
        return view(**kwargs)

    return wrapped


def role_required(*roles):
    def decorator(view):
        @functools.wraps(view)
        def wrapped(**kwargs):
            if g.user is None:
                return redirect(url_for("auth.login", next=request.path))
            if g.user["role"] not in roles:
                abort(403)
            return view(**kwargs)

        return wrapped

    return decorator


def send_verification_email(user_id, email):
    db = get_db()
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
    db.execute(
        "INSERT INTO email_tokens (token, user_id, expires_at) VALUES (?, ?, ?)",
        (token, user_id, to_text(now() + timedelta(hours=VERIFY_HOURS))),
    )
    link = url_for("auth.verify", token=token, _external=True)
    send_email(
        email,
        "Please verify your email",
        f"Welcome to the library!\n\nPlease verify your email address by opening this link:\n{link}\n\n"
        f"The link expires in {VERIFY_HOURS} hours.\n",
    )


@bp.route("/register", methods=("GET", "POST"))
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        error = None
        if not name:
            error = "Name is required."
        elif "@" not in email or "." not in email:
            error = "Please enter a valid email address."
        elif len(password) < 8:
            error = "Password must be at least 8 characters."
        elif password != confirm:
            error = "Passwords do not match."

        if error is None:
            db = get_db()
            try:
                user_id = insert(
                    db,
                    "INSERT INTO users (email, name, password_hash, created_at) VALUES (?, ?, ?, ?)",
                    (email, name, generate_password_hash(password), to_text(now())),
                )
            except IntegrityError:
                error = "That email is already registered."
            else:
                send_verification_email(user_id, email)
                flash("Account created! We sent you an email with a link to verify your address.")
                return redirect(url_for("auth.login"))

        flash(error, "error")

    return render_template("auth/register.html")


@bp.route("/verify/<token>")
def verify(token):
    db = get_db()
    row = db.execute("SELECT * FROM email_tokens WHERE token = ?", (token,)).fetchone()
    if row is None or row["expires_at"] < to_text(now()):
        flash("This verification link is invalid or has expired. You can ask for a new one below.", "error")
        return redirect(url_for("auth.resend"))

    db.execute("UPDATE users SET email_verified = 1 WHERE id = ?", (row["user_id"],))
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (row["user_id"],))
    flash("Your email is verified. You can log in now.")
    return redirect(url_for("auth.login"))


@bp.route("/resend", methods=("GET", "POST"))
def resend():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and not user["email_verified"]:
            send_verification_email(user["id"], email)
        # same message either way so nobody can check which emails are registered
        flash("If that account exists and isn't verified yet, we sent a new link.")
        return redirect(url_for("auth.login"))
    return render_template("auth/resend.html")


@bp.route("/login", methods=("GET", "POST"))
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

        error = None
        if user is None or not check_password_hash(user["password_hash"], password):
            error = "Incorrect email or password."
            logger.warning("failed login for %r", email[:254])
        elif not user["email_verified"]:
            error = "Please verify your email before logging in."
            logger.info("login refused for unverified user %s", user["id"])

        if error is None:
            session.clear()
            session["user_id"] = user["id"]
            logger.info("user %s logged in", user["id"])
            next_url = request.args.get("next", "")
            if next_url.startswith("/") and not next_url.startswith("//"):
                return redirect(next_url)
            return redirect(url_for("books.index"))

        flash(error, "error")

    return render_template("auth/login.html")


@bp.route("/logout", methods=("POST",))
def logout():
    session.clear()
    flash("You have been logged out.")
    return redirect(url_for("books.index"))
