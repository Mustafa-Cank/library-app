import logging
import os
import secrets
import sys

from flask import Flask, abort, jsonify, render_template, request, session
from flask.logging import default_handler
from werkzeug.middleware.proxy_fix import ProxyFix


def load_env_file(path):
    if not os.path.exists(path):
        return
    with open(path, encoding="utf8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())


def configure_logging(level_name):
    level = getattr(logging, level_name.upper(), None)
    if not isinstance(level, int):
        level = logging.INFO
    root = logging.getLogger()
    root.setLevel(level)
    # only add our handler once, create_app can run many times (for example in tests)
    if not any(getattr(h, "library_handler", False) for h in root.handlers):
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
        handler.library_handler = True
        root.addHandler(handler)


def get_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]


def create_app(test_config=None):
    app = Flask(__name__, instance_relative_config=True)
    load_env_file(os.path.join(os.path.dirname(app.root_path), ".env"))

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        DATABASE=os.environ.get("DATABASE") or os.path.join(app.instance_path, "library.sqlite"),
        MAIL_FROM=os.environ.get("MAIL_FROM", "library@example.com"),
        SMTP_HOST=os.environ.get("SMTP_HOST", ""),
        SMTP_PORT=int(os.environ.get("SMTP_PORT", "587")),
        SMTP_USER=os.environ.get("SMTP_USER", ""),
        SMTP_PASSWORD=os.environ.get("SMTP_PASSWORD", ""),
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.environ.get("SESSION_COOKIE_SECURE") == "1",
        LOG_LEVEL=os.environ.get("LOG_LEVEL", "INFO"),
        TRUST_PROXY=os.environ.get("TRUST_PROXY") == "1",
    )
    if test_config:
        app.config.update(test_config)

    if not app.config["SECRET_KEY"]:
        raise RuntimeError("SECRET_KEY is not set. Copy .env.example to .env and set it.")

    configure_logging(app.config["LOG_LEVEL"])
    # app.logger passes records on to the root handler above, so drop Flask's own
    app.logger.removeHandler(default_handler)

    os.makedirs(app.instance_path, exist_ok=True)

    if app.config["TRUST_PROXY"]:
        # behind one reverse proxy: take the client ip from its X-Forwarded-For header
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1)

    from . import admin, api, auth, books, db, librarian, loans

    db.init_app(app)
    app.register_blueprint(auth.bp)
    app.register_blueprint(books.bp)
    app.register_blueprint(loans.bp)
    app.register_blueprint(librarian.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(api.bp)

    @app.before_request
    def check_csrf():
        # the API uses bearer tokens instead of cookies, so it doesn't need CSRF tokens
        if request.method != "POST" or request.path.startswith("/api/"):
            return
        expected = session.get("csrf_token")
        sent = request.form.get("csrf_token", "")
        if not expected or not secrets.compare_digest(expected, sent):
            abort(400)

    app.jinja_env.globals["csrf_token"] = get_csrf_token
    app.jinja_env.filters["money"] = lambda pence: f"£{(pence or 0) / 100:.2f}"
    app.jinja_env.filters["day"] = lambda value: value[:10] if value else ""

    def error_page(error, code, message):
        if request.path.startswith("/api/"):
            return jsonify(error=message), code
        return render_template("error.html", code=code, message=message), code

    @app.errorhandler(400)
    def bad_request(e):
        return error_page(e, 400, "Bad request. Please reload the page and try again.")

    @app.errorhandler(403)
    def forbidden(e):
        return error_page(e, 403, "You don't have permission to see this page.")

    @app.errorhandler(404)
    def not_found(e):
        return error_page(e, 404, "Page not found.")

    @app.errorhandler(500)
    def server_error(e):
        # Flask has already logged the traceback (app.log_exception) for unhandled
        # exceptions, so only log here when the 500 was raised on purpose with abort()
        if getattr(e, "original_exception", None) is None:
            app.logger.error("500 error on %s %s", request.method, request.path)
        return error_page(e, 500, "Something went wrong on our side. Please try again later.")

    return app
