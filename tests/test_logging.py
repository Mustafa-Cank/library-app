import logging

from flask import abort

from app import mail
from conftest import PASSWORD, login, make_book, make_user, post


def add_broken_routes(app):
    app.config["PROPAGATE_EXCEPTIONS"] = False

    def broken():
        raise ValueError("boom in view")

    app.add_url_rule("/broken", "broken", broken)
    app.add_url_rule("/api/broken", "api_broken", broken)
    app.add_url_rule("/aborted", "aborted", lambda: abort(500))


def test_unhandled_error_shows_error_page_and_is_logged(app, client, caplog):
    add_broken_routes(app)
    with caplog.at_level(logging.ERROR):
        response = client.get("/broken")

    assert response.status_code == 500
    page = response.get_data(as_text=True)
    assert "Error 500" in page
    assert "Something went wrong" in page
    assert "boom in view" not in page
    errors = [r for r in caplog.records if r.levelno == logging.ERROR]
    assert errors and errors[0].exc_info is not None
    assert "boom in view" in caplog.text


def test_unhandled_api_error_returns_json(app, client):
    add_broken_routes(app)
    response = client.get("/api/broken")
    assert response.status_code == 500
    assert response.get_json() == {"error": "Something went wrong on our side. Please try again later."}


def test_abort_500_is_logged(app, client, caplog):
    add_broken_routes(app)
    with caplog.at_level(logging.ERROR):
        response = client.get("/aborted")
    assert response.status_code == 500
    assert "500 error on GET /aborted" in caplog.text


def test_failed_login_is_logged_without_password(client, db, caplog):
    make_user(db, "m@example.com")
    with caplog.at_level(logging.INFO):
        login(client, "m@example.com", "wrong-secret-pw")

    assert "failed login for 'm@example.com'" in caplog.text
    assert "wrong-secret-pw" not in caplog.text
    assert PASSWORD not in caplog.text


def test_successful_login_logs_user_id(client, db, caplog):
    user_id = make_user(db, "m@example.com")
    with caplog.at_level(logging.INFO):
        login(client, "m@example.com")
    assert f"user {user_id} logged in" in caplog.text
    assert PASSWORD not in caplog.text


def test_role_change_is_logged(client, db, caplog):
    admin = make_user(db, "admin@example.com", role="admin")
    member = make_user(db, "m@example.com")
    login(client, "admin@example.com")
    with caplog.at_level(logging.INFO):
        post(client, f"/admin/users/{member}/role", {"role": "librarian"})
    assert f"admin {admin} set role of user {member} to librarian" in caplog.text


def test_staff_checkout_and_return_are_logged(client, db, caplog):
    librarian = make_user(db, "lib@example.com", role="librarian")
    member = make_user(db, "m@example.com")
    book_id = make_book(db, isbn="9780141439587")
    login(client, "lib@example.com")

    with caplog.at_level(logging.INFO):
        post(client, "/staff/checkout", {"email": "m@example.com", "isbn": "9780141439587", "branch_id": 1})
        loan_id = db.execute("SELECT id FROM loans WHERE user_id = ?", (member,)).fetchone()[0]
        post(client, f"/staff/loans/{loan_id}/return")

    assert f"staff {librarian} checked out book {book_id} to user {member}" in caplog.text
    assert f"staff {librarian} returned loan {loan_id}" in caplog.text


def test_outbox_file_logs_subject_but_not_body(app, tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(app, "instance_path", str(tmp_path))
    app.testing = False
    try:
        with app.app_context(), caplog.at_level(logging.INFO):
            mail.send_email("m@example.com", "Please verify", "secret link http://x/verify/abc")
    finally:
        app.testing = True

    assert "Please verify" in caplog.text
    assert "verify/abc" not in caplog.text
    assert "verify/abc" in (tmp_path / "outbox.log").read_text(encoding="utf8")
