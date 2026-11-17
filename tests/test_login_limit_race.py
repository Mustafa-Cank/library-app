import threading

from app import auth
from app import api
from conftest import PASSWORD, make_user

WRONG = "wrong-password"


def count_password_checks(monkeypatch, module):
    calls = []
    lock = threading.Lock()
    real = module.check_password_hash

    def counting(*args):
        with lock:
            calls.append(1)
        return real(*args)

    monkeypatch.setattr(module, "check_password_hash", counting)
    return calls


def run_together(count, target):
    barrier = threading.Barrier(count)
    results = []

    def run():
        barrier.wait()
        results.append(target())

    threads = [threading.Thread(target=run) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return results


def web_login(app, password=WRONG):
    client = app.test_client()
    with client.session_transaction() as session:
        session["csrf_token"] = "test-csrf"
    response = client.post(
        "/auth/login",
        data={"email": "ann@example.com", "password": password, "csrf_token": "test-csrf"},
        environ_base={"REMOTE_ADDR": "10.0.0.1"},
    )
    return response.status_code


def test_parallel_web_logins_check_at_most_five_passwords(app, db, monkeypatch):
    make_user(db, "ann@example.com")
    calls = count_password_checks(monkeypatch, auth)

    results = run_together(12, lambda: web_login(app))

    assert len(calls) <= 5
    assert results.count(429) >= 12 - 5
    assert results.count(200) == len(calls)
    assert web_login(app, PASSWORD) == 429


def test_parallel_api_logins_check_at_most_five_passwords(app, db, monkeypatch):
    make_user(db, "ann@example.com")
    calls = count_password_checks(monkeypatch, api)

    def api_login():
        return app.test_client().post(
            "/api/token", json={"email": "ann@example.com", "password": WRONG},
            environ_base={"REMOTE_ADDR": "10.0.0.1"},
        ).status_code

    results = run_together(12, api_login)

    assert len(calls) <= 5
    assert results.count(429) >= 12 - 5


def test_limit_ignores_case_and_spaces_in_the_email(client, db):
    make_user(db, "ann@example.com")
    variants = ["Ann@Example.com", " ann@example.com", "ANN@EXAMPLE.COM ", "\tann@example.com", "ann@example.COM"]

    def login_as(email, password):
        with client.session_transaction() as session:
            session["csrf_token"] = "test-csrf"
        return client.post(
            "/auth/login", data={"email": email, "password": password, "csrf_token": "test-csrf"},
            environ_base={"REMOTE_ADDR": "10.0.0.1"},
        )

    for email in variants:
        assert login_as(email, WRONG).status_code == 200
    assert login_as("ann@example.com", PASSWORD).status_code == 429
    assert db.execute("SELECT DISTINCT email FROM login_attempts").fetchall()[0][0] == "ann@example.com"
