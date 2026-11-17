import functools
import logging
import re
import secrets
from datetime import timedelta

from flask import Blueprint, abort, current_app, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from . import ratelimit
from .api import hash_token
from .db import IntegrityError, get_db, insert, transaction
from .mail import send_email
from .services import now, to_text

bp = Blueprint("auth", __name__, url_prefix="/auth")
logger = logging.getLogger(__name__)

VERIFY_HOURS = 24
RESET_HOURS = 1

# one @, a dot in the domain, no spaces or control characters anywhere
EMAIL_PATTERN = re.compile(r"[^@\s\x00-\x1f\x7f]+@[^@\s\x00-\x1f\x7f]+\.[^@\s\x00-\x1f\x7f]+")


def valid_email(email):
    return len(email) <= 254 and EMAIL_PATTERN.fullmatch(email) is not None


def external_url(endpoint, **values):
    """Full link for an email. Uses BASE_URL when it is set, so the Host header
    sent by the client can't change where the link points."""
    base_url = current_app.config.get("BASE_URL")
    if base_url:
        return base_url + url_for(endpoint, **values)
    return url_for(endpoint, _external=True, **values)


@bp.before_app_request
def load_logged_in_user():
    user_id = session.get("user_id")
    g.user = None
    if user_id is not None:
        user = get_db().execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        # session_version goes up when the password is reset, which logs out old sessions
        if user is None or session.get("session_version", 0) != user["session_version"]:
            session.clear()
        else:
            g.user = user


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


def send_verification_email(user_id, email, queue_only=False):
    db = get_db()
    token = secrets.token_urlsafe(32)
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
    db.execute(
        "INSERT INTO email_tokens (token, user_id, expires_at) VALUES (?, ?, ?)",
        (token, user_id, to_text(now() + timedelta(hours=VERIFY_HOURS))),
    )
    link = external_url("auth.verify", token=token)
    send_email(
        email,
        "Please verify your email",
        f"Welcome to the library!\n\nPlease verify your email address by opening this link:\n{link}\n\n"
        f"The link expires in {VERIFY_HOURS} hours.\n",
        queue_only=queue_only,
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
        elif not valid_email(email):
            error = "Please enter a valid email address."
        else:
            error = check_new_password(password, confirm)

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
        if ratelimit.email_request_blocked(get_db(), ratelimit.client_ip()):
            flash(ratelimit.EMAIL_BLOCKED_MESSAGE, "error")
            return render_template("auth/resend.html"), 429
        email = request.form.get("email", "").strip().lower()
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and not user["email_verified"] and valid_email(email):
            # only queued (sent by send-emails), so the response takes the same
            # time whether or not the account exists
            send_verification_email(user["id"], email, queue_only=True)
        # same message either way so nobody can check which emails are registered
        flash("If that account exists and isn't verified yet, we sent a new link.")
        return redirect(url_for("auth.login"))
    return render_template("auth/resend.html")


def check_new_password(password, confirm):
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if password != confirm:
        return "Passwords do not match."
    return None


def send_reset_email(user_id, email):
    db = get_db()
    token = secrets.token_urlsafe(32)
    # only the hash is stored, so a leaked database can't be used to reset passwords
    db.execute(
        "INSERT INTO password_resets (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
        (hash_token(token), user_id, to_text(now() + timedelta(hours=RESET_HOURS))),
    )
    link = external_url("auth.reset", token=token)
    send_email(
        email,
        "Reset your password",
        f"Someone asked to reset the password for your library account.\n\n"
        f"To choose a new password, open this link:\n{link}\n\n"
        f"The link expires in {RESET_HOURS} hour. If you didn't ask for this, you can ignore this email.\n",
        # only queued (sent by send-emails), so the response takes the same
        # time whether or not the account exists
        queue_only=True,
    )


def find_reset(token):
    return get_db().execute(
        "SELECT * FROM password_resets WHERE token_hash = ? AND used_at IS NULL AND expires_at > ?",
        (hash_token(token), to_text(now())),
    ).fetchone()


def use_reset(row, password_hash):
    """Set the new password and use up the token. Returns False if it was already used."""
    db = get_db()
    user_id = row["user_id"]
    with transaction(db):
        # checks used_at again, so the same link can't be used twice at the same time
        cur = db.execute(
            "UPDATE password_resets SET used_at = ? WHERE token_hash = ? AND used_at IS NULL",
            (to_text(now()), row["token_hash"]),
        )
        if cur.rowcount != 1:
            return False
        # the link proves the address works, and the new session_version logs out
        # every session that was logged in before the reset
        db.execute(
            "UPDATE users SET password_hash = ?, email_verified = 1, session_version = session_version + 1"
            " WHERE id = ?",
            (password_hash, user_id),
        )
        db.execute(
            "DELETE FROM password_resets WHERE user_id = ? AND token_hash != ?",
            (user_id, row["token_hash"]),
        )
        # log out API clients too
        db.execute("DELETE FROM api_tokens WHERE user_id = ?", (user_id,))
    return True


@bp.route("/forgot", methods=("GET", "POST"))
def forgot():
    if request.method == "POST":
        if ratelimit.email_request_blocked(get_db(), ratelimit.client_ip()):
            flash(ratelimit.EMAIL_BLOCKED_MESSAGE, "error")
            return render_template("auth/forgot.html"), 429
        email = request.form.get("email", "").strip().lower()
        user = get_db().execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
        if user and valid_email(email):
            send_reset_email(user["id"], email)
            logger.info("password reset requested for user %s", user["id"])
        # same message either way so nobody can check which emails are registered
        flash("If that account exists, we sent a link to reset the password.")
        return redirect(url_for("auth.login"))
    return render_template("auth/forgot.html")


@bp.route("/reset/<token>", methods=("GET", "POST"))
def reset(token):
    row = find_reset(token)
    if row is None:
        flash("This reset link is invalid or has expired. You can ask for a new one below.", "error")
        return redirect(url_for("auth.forgot"))

    if request.method == "POST":
        password = request.form.get("password", "")
        error = check_new_password(password, request.form.get("confirm", ""))
        if error is None:
            if not use_reset(row, generate_password_hash(password)):
                flash("This reset link is invalid or has expired. You can ask for a new one below.", "error")
                return redirect(url_for("auth.forgot"))
            session.clear()
            logger.info("password reset completed for user %s", row["user_id"])
            flash("Your password has been changed. You can log in now.")
            return redirect(url_for("auth.login"))
        flash(error, "error")

    return render_template("auth/reset.html")


@bp.route("/login", methods=("GET", "POST"))
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        db = get_db()
        ip = ratelimit.client_ip()
        # when blocked the password isn't even checked, so guessing gets nowhere
        if not ratelimit.start_login_attempt(db, email, ip):
            flash(ratelimit.BLOCKED_MESSAGE, "error")
            return render_template("auth/login.html"), 429
        user = db.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()

        error = None
        if user is None or not check_password_hash(user["password_hash"], password):
            error = "Incorrect email or password."
            logger.warning("failed login for %r", email[:254])
        else:
            ratelimit.clear_failed_logins(db, email, ip)
            if not user["email_verified"]:
                error = "Please verify your email before logging in."
                logger.info("login refused for unverified user %s", user["id"])

        if error is None:
            session.clear()
            session["user_id"] = user["id"]
            session["session_version"] = user["session_version"]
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
