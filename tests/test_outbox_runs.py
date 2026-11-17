from datetime import timedelta

from app import mail, services
from app.services import from_text, to_text


class FakeClock:
    def __init__(self, start):
        self.current = start

    def now(self):
        return self.current

    def advance(self, minutes):
        self.current += timedelta(minutes=minutes)


def queue(count):
    for i in range(count):
        mail.send_email(f"m{i}@example.com", "Hello", "body", queue_only=True)


def test_lease_starts_when_each_email_is_claimed(db, monkeypatch):
    clock = FakeClock(services.now())
    monkeypatch.setattr(services, "now", clock.now)
    queue(2)
    leases = []

    def slow_server(to, subject, body):
        # what another send-emails run would see for this email right now
        row = db.execute("SELECT next_attempt_at FROM email_outbox WHERE to_addr = ?", (to,)).fetchone()
        leases.append(from_text(row[0]))
        # this mail server takes 10 minutes for each email
        clock.advance(10)

    monkeypatch.setattr(mail, "deliver", slow_server)
    start = clock.now()
    assert mail.retry_pending_emails(db) == 2

    assert leases[0] == start + timedelta(minutes=mail.LEASE_MINUTES)
    # claimed 10 minutes after the run started, so its lease runs from then
    assert leases[1] == start + timedelta(minutes=10 + mail.LEASE_MINUTES)
    assert leases[1] > clock.now() - timedelta(minutes=10)


def test_run_stops_claiming_after_its_time_budget(db, monkeypatch):
    queue(3)
    seconds = [0]
    monkeypatch.setattr(mail, "monotonic", lambda: seconds[0])

    def slow_server(to, subject, body):
        seconds[0] += 200
        mail.sent_emails.append(to)

    monkeypatch.setattr(mail, "deliver", slow_server)
    assert mail.retry_pending_emails(db) == 2
    assert mail.sent_emails == ["m0@example.com", "m1@example.com"]

    left = db.execute("SELECT * FROM email_outbox WHERE status = 'pending'").fetchall()
    assert [row["to_addr"] for row in left] == ["m2@example.com"]
    # not claimed, so the next run sends it straight away
    assert left[0]["next_attempt_at"] <= to_text(services.now())


def test_failed_email_body_is_cleared(db, monkeypatch):
    def broken_server(to, subject, body):
        raise OSError("down")

    monkeypatch.setattr(mail, "deliver", broken_server)
    mail.send_email("m@example.com", "Hello", "secret link http://x/auth/reset/abc")
    for _ in range(mail.MAX_ATTEMPTS - 1):
        db.execute("UPDATE email_outbox SET next_attempt_at = ? WHERE status = 'pending'", (to_text(services.now()),))
        mail.retry_pending_emails(db)

    row = db.execute("SELECT * FROM email_outbox").fetchone()
    assert row["status"] == "failed"
    assert row["body"] == ""
    assert row["last_error"] == "OSError: down"


def test_addresses_are_logged_with_repr(db, caplog):
    mail.send_email("bad\nname@example.com", "Hello", "body", queue_only=True)
    assert "'bad\\nname@example.com'" in caplog.text
    assert "bad\nname" not in caplog.text
