from datetime import timedelta

from app import mail, services
from app.services import now, to_text
from conftest import login, make_book, make_user, post


def test_csv_reports(client, db):
    make_user(db, "admin@example.com", role="admin")
    member = make_user(db, "m@example.com")
    services.borrow_book(db, member, make_book(db, "=Sneaky Title"), 1)
    login(client, "admin@example.com")

    response = client.get("/admin/reports/borrowing.csv")
    assert response.status_code == 200
    assert response.mimetype == "text/csv"
    lines = response.get_data(as_text=True).splitlines()
    assert lines[0].startswith("loan_id,email,title")
    assert "'=Sneaky Title" in lines[1]

    assert client.get("/admin/reports/fines.csv").status_code == 200
    popular = client.get("/admin/reports/popular.csv").get_data(as_text=True)
    assert "times_borrowed" in popular
    assert client.get("/admin/reports/passwords.csv").status_code == 404


def test_admin_changes_role(client, db):
    make_user(db, "admin@example.com", role="admin")
    member = make_user(db, "m@example.com")
    login(client, "admin@example.com")

    post(client, f"/admin/users/{member}/role", {"role": "librarian"})
    role = db.execute("SELECT role FROM users WHERE id = ?", (member,)).fetchone()["role"]
    assert role == "librarian"


def test_librarian_cannot_download_reports(client, db):
    make_user(db, "lib@example.com", role="librarian")
    login(client, "lib@example.com")
    assert client.get("/admin/reports/fines.csv").status_code == 403


def test_due_date_reminders(db):
    user_id = make_user(db, "m@example.com")
    soon = services.borrow_book(db, user_id, make_book(db, "Due Soon"), 1)
    services.borrow_book(db, user_id, make_book(db, "Due Later"), 1)
    db.execute("UPDATE loans SET due_at = ? WHERE id = ?", (to_text(now() + timedelta(days=1)), soon))

    assert services.send_due_reminders(db) == 1
    assert "Due Soon" in mail.sent_emails[-1]["subject"]
    # not sent twice
    assert services.send_due_reminders(db) == 0


def test_recommendations_use_borrowing_history(db):
    user_id = make_user(db, "m@example.com")
    other = make_user(db, "o@example.com")
    hobbit = make_book(db, "The Hobbit", "J.R.R. Tolkien", "Fantasy")
    make_book(db, "The Silmarillion", "J.R.R. Tolkien", "Fantasy")
    make_book(db, "Mistborn", "Brandon Sanderson", "Fantasy")
    cookbook = make_book(db, "Cookbook", "Chef", "Cooking", {1: 2})

    # the cookbook is popular with other people
    services.borrow_book(db, other, cookbook, 1)
    services.return_book(db, services.borrow_book(db, user_id, hobbit, 1))

    titles = [book["title"] for book in services.recommendations(db, user_id)]
    assert "The Hobbit" not in titles
    assert titles[:3] == ["The Silmarillion", "Mistborn", "Cookbook"]


def test_recommendations_for_new_member_are_popular_books(db):
    user_id = make_user(db, "new@example.com")
    other = make_user(db, "o@example.com")
    make_book(db, "Quiet Book")
    popular = make_book(db, "Popular Book")
    services.borrow_book(db, other, popular, 1)

    titles = [book["title"] for book in services.recommendations(db, user_id)]
    assert titles[0] == "Popular Book"
