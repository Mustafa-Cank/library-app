import logging
import os
import smtplib
from datetime import datetime
from email.message import EmailMessage

from flask import current_app

logger = logging.getLogger(__name__)

# used by the tests to check what was sent
sent_emails = []


def send_email(to, subject, body):
    config = current_app.config

    if current_app.testing:
        sent_emails.append({"to": to, "subject": subject, "body": body})
        return

    if config["SMTP_HOST"]:
        msg = EmailMessage()
        msg["From"] = config["MAIL_FROM"]
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        with smtplib.SMTP(config["SMTP_HOST"], config["SMTP_PORT"]) as smtp:
            smtp.starttls()
            if config["SMTP_USER"]:
                smtp.login(config["SMTP_USER"], config["SMTP_PASSWORD"])
            smtp.send_message(msg)
        return

    # no SMTP server configured: write the email to a file so it can be read in development
    path = os.path.join(current_app.instance_path, "outbox.log")
    text = f"--- {datetime.now():%Y-%m-%d %H:%M} ---\nTo: {to}\nSubject: {subject}\n\n{body}\n\n"
    with open(path, "a", encoding="utf8") as f:
        f.write(text)
    # the body is not logged because it can contain verification links
    logger.info("email to %s written to %s: %s", to, path, subject)
